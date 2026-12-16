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
    }


def reopen(store, run, task, reason, *, also=()):
    with store.tx() as db:
        current, rows = store._task_map(db, run)
        if current["state"] != "active" or not store.board.info(run):
            raise InvalidState("不能更改历史运行")
        scope = impact(store, run, task, also=also)
        if scope["busy"]:
            raise InvalidState("影响范围内的节点还在写入，请在停稳后操作。", **scope)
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
        store._emit(db, run, "task.reopened", task, payload={**scope, "reason": reason})
        store._recompute(db, run)
        store._bump(db, run)
        return scope


def amend(store, run, task, *, reason, depends_on=None, repair=None, fields=None, preview=False):
    """Insert a focused repair upstream of its consumer or change real dependencies."""
    with store.tx() as db:
        current, _ = store._task_map(db, run)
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
        links = depends_on if isinstance(depends_on, dict) else None
        if links is not None and not links:
            raise InvalidReference("请保留调整的节点及其依赖。")
        if isinstance(depends_on, str):
            depends_on = [depends_on]
        if links is None and depends_on is not None:
            if (
                (not repair and consumer["phase"] != "development")
                or not isinstance(depends_on, list)
                or any(
                    not isinstance(d, str) or d not in graph or graph[d]["phase"] != "development"
                    for d in depends_on
                )
            ):
                raise InvalidReference("请指定有效的开发任务依赖")
            if not repair:
                consumer["depends_on"] = list(dict.fromkeys(depends_on))
        if repair:
            if not isinstance(repair, str) or not repair.strip():
                raise InvalidReference("请填写明确的临时修复目标。")
            extra = deepcopy(consumer)
            extra.update(
                id=f"T{len(tasks) + 1}",
                title=str(repair),
                phase="development",
                role="develop",
                completion_condition=reason + "\n测试用例：复现原问题，修改后运行原失败场景。",
            )
            if depends_on is not None and links is None:
                extra["depends_on"] = list(dict.fromkeys(depends_on))
            if fields:
                extra.update({k: v.strip() for k, v in fields.items()})
            extra["outputs"][0]["id"] = f"OUT-{len(tasks) + 1:02d}"
            tasks.insert(tasks.index(consumer), extra)
            # A new branch may run independently. Do not disconnect earlier predecessors.
            consumer["depends_on"] = [d for d in consumer["depends_on"] if d not in extra["depends_on"]] + [
                extra["id"]
            ]
        elif depends_on is None and not fields:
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
                if (
                    key not in graph
                    or graph[key]["phase"] != "development"
                    or not isinstance(targets, list)
                    or any(
                        not isinstance(d, str) or d not in graph or graph[d]["phase"] != "development"
                        for d in targets
                    )
                ):
                    raise InvalidReference("依赖图包含未知任务或无效连接，请核对节点编号。")
                graph[key]["depends_on"] = list(dict.fromkeys(targets))
        used = {d for t in tasks if t["phase"] == "development" for d in t["depends_on"]}
        # Always include every development tip in the integration candidate.
        integration["depends_on"] = list(
            dict.fromkeys([t["id"] for t in tasks if t["phase"] == "development" and t["id"] not in used])
        )
        _topological(tasks)
        also = [
            k for k, old in original_deps.items() if graph[k]["depends_on"] != old and k != consumer["id"]
        ]
        if preview:
            return dict(
                version=plan["version"],
                new_task=extra["id"] if repair else None,
                tasks=tasks,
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
                **scope,
            ),
        )
        store._recompute(db, run)
        return {"version": plan["version"], "new_task": extra["id"] if repair else None, **scope}
