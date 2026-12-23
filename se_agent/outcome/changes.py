"""Amend the internal DAG in place, with immutable old plans and limited invalidation."""

from copy import deepcopy

from ..contracts import InvalidReference, InvalidState
from ..schedule import _topological


def impact(store, run, task, *, also=()):
    data, rows = store._task_map(store.db, run)
    tasks = {t["id"]: t for t in store.plan_tasks(data["project_id"], data["plan_id"], data["plan_version"])}
    roots = [task, *also]
    if any(t not in tasks for t in roots):
        raise InvalidReference("节点不存在")
    affected = list(
        dict.fromkeys(child for root in roots for child in (root, *store._descendants(tasks, root)))
    )
    return {
        "affected": affected,
        "retained": [t for t in tasks if t not in affected],
        "busy": [t for t in affected if rows[t]["state"] == "running"],
        "direct": list(dict.fromkeys(roots)),
        "revalidate": [t for t in affected if t not in roots and rows[t]["state"] == "done"],
    }


def reopen(store, run, task, reason, *, also=()):
    with store.tx() as db:
        current, rows = store._task_map(db, run)
        if current["state"] != "active" or not store.board.info(run):
            raise InvalidState("不能更改历史运行")
        scope = impact(store, run, task, also=also)
        if scope["busy"]:
            raise InvalidState("影响范围内的节点还在写入，请在停稳后操作。", **scope)
        approvals = {
            task_id: [aid, version]
            for task_id, aid, version in db.execute(
                "SELECT task_id,id,version FROM artifacts WHERE run_id=? AND status='approved'", (run,)
            )
            if task_id in scope["affected"]
        }
        for target in scope["affected"]:
            db.execute(
                "UPDATE artifacts SET status='superseded' WHERE run_id=? AND task_id=? "
                "AND status IN ('draft','approved')",
                (run, target),
            )
            db.execute(
                "UPDATE run_tasks SET state='waiting',blockers='[]' WHERE run_id=? AND task_id=?",
                (run, target),
            )
        store._emit(db, run, "task.reopened", task, payload={**scope, "reason": reason, "approvals": approvals})
        store._recompute(db, run)
        store._bump(db, run)
        return scope


def temporary_tasks(store, run):
    """IDs introduced by an amendment. Original product work remains in the plan."""
    return {
        r[0]
        for r in store.db.execute(
            "SELECT json_extract(payload,'$.new_task') FROM events "
            "WHERE run_id=? AND type='plan.adjusted' AND json_extract(payload,'$.new_task') IS NOT NULL",
            (run,),
        )
    }


def next_task_number(store, run):
    # Retired branches keep their original IDs, journal and Git refs forever.
    return 1 + max(
        (
            int(row[0][1:])
            for row in store.db.execute("SELECT task_id FROM run_tasks WHERE run_id=?", (run,))
            if row[0].startswith("T") and row[0][1:].isdigit()
        ),
        default=0,
    )


def amend(
    store, run, task, *, reason, depends_on=None, repair=None, fields=None, withdraw=None, preview=False
):
    """Insert a focused repair upstream of its consumer or change real dependencies."""
    with store.tx() as db:
        current, states = store._task_map(db, run)
        if not reason or not store.board.info(run) or current["state"] != "active":
            raise InvalidState("需要活动运行和调整依据")
        pid = current["project_id"]
        plan = store.get_plan(pid, current["plan_id"], current["plan_version"])["plan"]
        tasks = plan["tasks"]
        graph = {t["id"]: t for t in tasks}
        if task not in graph:
            raise InvalidReference("未找到要调整的任务")
        consumer = graph[task]
        integration = next(t for t in tasks if t["phase"] == "integration")
        if repair and consumer["phase"] == "verification":
            # A repair needs to reach integration before the final acceptance.
            consumer = integration
        if fields is not None:
            if not isinstance(fields, dict) or not set(fields) <= {"title", "completion_condition", "role"}:
                raise InvalidReference("可修改任务名称、职责和验收方式。")
            if any(not isinstance(v, str) or not v.strip() for v in fields.values()):
                raise InvalidReference("请填写需要更新的内容。")
            if not repair:
                consumer.update({k: v.strip() for k, v in fields.items()})
        original_deps = {k: t["depends_on"][:] for k, t in graph.items()}
        retired = None
        if withdraw is not None:
            if (
                not isinstance(withdraw, str)
                or withdraw == task
                or withdraw not in graph
                or withdraw not in temporary_tasks(store, run)
                or graph[withdraw]["phase"] != "development"
            ):
                raise InvalidReference("请选择临时任务撤回，目标应是继续负责的节点。")
            if states[withdraw]["state"] == "done":
                raise InvalidReference("这项工作已通过复核，保留其提交并在后续分支中调整。")
            if store.board.hold(run, withdraw):
                raise InvalidState("临时任务处于人工接管中，交还后才可撤回。")
            retired = graph.pop(withdraw)
            tasks.remove(retired)
            # Splice the original inputs back into every surviving consumer.
            for survivor in tasks:
                survivor["depends_on"] = list(
                    dict.fromkeys(
                        parent
                        for dep in survivor["depends_on"]
                        for parent in (retired["depends_on"] if dep == withdraw else [dep])
                    )
                )
        links = depends_on if isinstance(depends_on, dict) else None
        if links is not None and not links:
            raise InvalidReference("请保留调整的节点及其依赖。")
        if isinstance(depends_on, str):
            depends_on = [depends_on]
        if links is None and depends_on is not None:
            if not isinstance(depends_on, list) or any(
                not isinstance(d, str) or d not in graph or graph[d]["phase"] != "development"
                for d in depends_on
            ):
                raise InvalidReference("请指定有效的开发任务依赖")
            if not repair:
                if consumer["phase"] == "verification":
                    raise InvalidReference("验收必须基于集成结果。请调整开发分支或集成前的依赖。")
                consumer["depends_on"] = list(dict.fromkeys(depends_on))
        if repair:
            if not isinstance(repair, str) or not repair.strip():
                raise InvalidReference("请填写明确的临时修复目标。")
            serial = next_task_number(store, run)
            extra = deepcopy(consumer)
            extra.update(
                id=f"T{serial}",
                title=str(repair),
                phase="development",
                role="develop",
                completion_condition=reason + "\n测试用例：复现原问题，修改后运行原失败场景。",
            )
            if depends_on is not None and links is None:
                extra["depends_on"] = list(dict.fromkeys(depends_on))
            if fields:
                extra.update({k: v.strip() for k, v in fields.items()})
            extra["outputs"][0]["id"] = f"OUT-{serial:02d}"
            tasks.insert(tasks.index(consumer), extra)
            # A new branch may run independently. Do not disconnect earlier predecessors.
            consumer["depends_on"] = [d for d in consumer["depends_on"] if d not in extra["depends_on"]] + [
                extra["id"]
            ]
        elif depends_on is None and not fields and not retired:
            raise InvalidReference("请说明依赖变化或修复目标")
        if links:
            # A reviewer may describe the entire changed subgraph, e.g.
            # {"T13":["T12"],"T1":["T13"]}. Do not also insert T13 upstream of T12.
            if repair:
                graph[extra["id"]] = extra
                if (
                    extra["id"] in links
                    or consumer["id"] in links
                    or any(extra["id"] in (v if isinstance(v, list) else [v]) for v in links.values())
                ):
                    consumer["depends_on"] = original_deps[consumer["id"]][:]
            for key, targets in links.items():
                targets = [targets] if isinstance(targets, str) else targets
                if key in graph and graph[key]["phase"] == "verification" and targets == [integration["id"]]:
                    continue
                if (
                    key not in graph
                    or graph[key]["phase"] not in ("development", "integration")
                    or not isinstance(targets, list)
                    or any(
                        not isinstance(d, str) or d not in graph or graph[d]["phase"] != "development"
                        for d in targets
                    )
                ):
                    raise InvalidReference(
                        f"{key} 的前置任务 {targets} 无效。请连接现有开发节点，集成自动汇合全部分支。"
                    )
                graph[key]["depends_on"] = list(dict.fromkeys(targets))
        used = {d for t in tasks if t["phase"] == "development" for d in t["depends_on"]}
        # Always include every development tip in the integration candidate.
        integration["depends_on"] = list(
            dict.fromkeys([t["id"] for t in tasks if t["phase"] == "development" and t["id"] not in used])
        )
        _topological(tasks)
        also = [
            k
            for k, old in original_deps.items()
            if (k == withdraw or graph[k]["depends_on"] != old) and k != consumer["id"]
        ]
        if preview:
            return dict(
                version=plan["version"],
                new_task=extra["id"] if repair else None,
                tasks=tasks,
                withdrawn=withdraw,
                **impact(store, run, consumer["id"], also=also),
            )
        # A delegated repair needs the failed candidate, not just its predecessor
        # commits. Pin it as untrusted work in progress, never as approved output.
        seed = None
        if repair and extra["depends_on"] == original_deps[consumer["id"]]:
            row = db.execute(
                "SELECT b.attempt,json_extract(b.data,'$.candidate') AS sha "
                "FROM outcome_attempts b JOIN attempts a ON a.id=b.attempt "
                "WHERE b.run=? AND b.task=? AND a.state='failed' "
                "ORDER BY a.number DESC LIMIT 1",
                (run, consumer["id"]),
            ).fetchone()
            if row and row["sha"]:
                seed = dict(task=consumer["id"], attempt=row["attempt"], sha=row["sha"])
        scope = reopen(store, run, consumer["id"], reason, also=also)
        old = plan["version"]
        plan["version"] = store._next_plan_version(pid, plan["id"])
        store._insert_plan(db, pid, plan)
        db.execute(
            "INSERT INTO outcome_plans SELECT project,plan,?,settings FROM outcome_plans "
            "WHERE project=? AND plan=? AND version=?",
            (plan["version"], pid, plan["id"], old),
        )
        if repair:
            db.execute(
                "INSERT INTO run_tasks(run_id,task_id,state) VALUES(?,?,'waiting')", (run, extra["id"])
            )
        if retired:
            db.execute("UPDATE run_tasks SET state='retired' WHERE run_id=? AND task_id=?", (run, withdraw))
            db.execute("DELETE FROM dispatch_queue WHERE run_id=? AND task_id=?", (run, withdraw))
            db.execute(
                "UPDATE outcome_actions SET state='withdrawn' WHERE run=? AND task=? AND state='queued'",
                (run, withdraw),
            )
        db.execute("UPDATE runs SET plan_version=? WHERE id=?", (plan["version"], run))
        store._emit(
            db,
            run,
            "plan.adjusted",
            task,
            payload=dict(
                reason=reason,
                before=old,
                version=plan["version"],
                new_task=extra["id"] if repair else None,
                repair_seed=seed,
                withdrawn=withdraw,
                **scope,
            ),
        )
        store._recompute(db, run)
        return {
            "version": plan["version"],
            "new_task": extra["id"] if repair else None,
            "withdrawn": withdraw,
            **scope,
        }
