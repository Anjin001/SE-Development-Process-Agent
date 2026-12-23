"""Withdraw a directed repair without rewriting Git, losing work, or approving a new result."""

import json

from ..contracts import InvalidState
from .evidence import check_report
from .protocol import digest


def active_attempt(node):
    """The latest applicable branch can differ from the last row in the audit trail."""
    return next((a for a in reversed(node["attempts"]) if not a.get("parked")), {})


def _before(store, run, seq, affected):
    """Reconstruct only the approvals still in force immediately before an older reopen."""
    ids = {}
    for kind, task, raw in store.db.execute(
        "SELECT type,task_id,payload FROM events WHERE run_id=? AND seq<? "
        "AND type IN ('artifact.approved','task.reopened','repair.withdrawn') ORDER BY seq",
        (run, seq),
    ):
        payload = json.loads(raw)
        if kind == "artifact.approved":
            ids[task] = [payload["artifact_id"], payload["version"]]
        elif kind == "task.reopened":
            for tid in payload["affected"]:
                ids.pop(tid, None)
        else:
            ids.update(payload["approvals"])
    return {tid: ids[tid] for tid in affected if tid in ids}


def preview(store, run):
    """Read only. No filesystem or model work when a paused workspace refreshes."""
    current, nodes = store._task_map(store.db, run)
    if current["state"] != "active" or current["dispatch"] != "paused":
        return None
    change = store.db.execute(
        "SELECT seq,type,task_id,payload FROM events WHERE run_id=? AND type IN "
        "('task.reopened','plan.adjusted','repair.withdrawn') ORDER BY seq DESC LIMIT 1",
        (run,),
    ).fetchone()
    if not change or change["type"] != "task.reopened":
        return None
    seq, root = change["seq"], change["task_id"]
    scope = json.loads(change["payload"])
    event = store.db.execute(
        "SELECT payload FROM events WHERE run_id=? AND seq=? AND type='operator.repair' AND task_id=?",
        (run, seq - 1, root),
    ).fetchone()
    if not event:
        return None
    request = json.loads(event["payload"])["request_id"]
    original = store.db.execute(
        "SELECT state,payload FROM outcome_actions WHERE run=? AND task=? "
        "AND request_id=? AND intent='repair'",
        (run, root, request),
    ).fetchone()
    if not original or original["state"] not in ("attempted", "queued", "applied"):
        return None
    affected = scope["affected"]
    if not set(affected) <= nodes.keys() or any(
        nodes[tid]["state"] not in ("ready", "waiting", "blocked", "failed")
        or store.board.hold(run, tid)
        or store.board.tool_locks.get((run, tid))
        for tid in affected
    ):
        return None
    # Never withdraw a different request, or discard a later operator decision.
    parked = []
    for kind, task, attempt in store.db.execute(
        "SELECT type,task_id,attempt_id FROM events WHERE run_id=? AND seq>? "
        "AND (type LIKE 'operator.%' OR type IN ('task.dispatched','artifact.submitted','node.manual'))",
        (run, seq),
    ):
        if task in affected:
            if kind != "task.dispatched":
                return None
            parked.append(attempt)
    if any(
        entry["task"] in affected
        and entry["state"] in ("queued", "applied")
        and entry["request_id"] != request
        for entry in store.board.entries(run)
    ):
        return None
    prior = scope.get("approvals")
    if prior is None:
        prior = _before(store, run, seq, affected)
    if root not in prior or not prior.keys() <= set(affected):
        return None
    pending = [tid for tid in affected if tid not in prior]
    if not pending:
        return None
    approved = []
    for tid, (aid, version) in prior.items():
        row = store.db.execute(
            "SELECT task_id AS task,attempt_id AS attempt,commit_sha AS commit_sha FROM artifacts "
            "WHERE id=? AND version=? AND run_id=? AND task_id=? AND status='superseded' AND origin='agent'",
            (aid, version, run, tid),
        ).fetchone()
        if not row:
            return None
        approved.append(dict(row))
    return dict(
        token=digest(
            run,
            current["project_id"],
            current["plan_version"],
            current["revision"],
            seq,
            request,
            approved,
            pending,
            parked,
        ),
        request=request,
        root=root,
        reason=json.loads(original["payload"])["text"],
        approvals=prior,
        approved=approved,
        pending=pending,
        parked=parked,
    )


def _validate(pipeline, current, scope):
    """Recheck the original proof and every input edge against the proposed approvals."""
    pid, run = current["project_id"], current["id"]
    store = pipeline.db
    verifier = pipeline.workspace.delivery.verifier(pid)
    plan = store.plan_tasks(pid, current["plan_id"], current["plan_version"])
    tasks = {t["id"]: t for t in plan}
    for tid, (aid, version) in scope["approvals"].items():
        task = tasks[tid]
        row = store.db.execute(
            "SELECT a.*,v.checks FROM attempts a JOIN attempt_validation v ON v.attempt_id=a.id "
            "JOIN artifacts f ON f.attempt_id=a.id WHERE a.state='succeeded' AND a.task_id=? "
            "AND a.run_id=? AND f.id=? AND f.version=? AND f.status='approved'",
            (tid, run, aid, version),
        ).fetchone()
        artifacts = store._approved_inputs(store.db, run, [tid])
        if (
            not row
            or task["phase"] == "verification"
            or len(artifacts) != 1
            or artifacts[0]["id"] != aid
            or artifacts[0]["output_id"] != task["outputs"][0]["id"]
        ):
            raise InvalidState(tid + " 未找到对应版本的已批准成果，本次没有调整。")
        inputs = store._approved_inputs(store.db, run, task["depends_on"])
        if {item["task_id"] for item in inputs} != set(task["depends_on"]):
            raise InvalidState(tid + " 依赖的版本已改变，请检查最新编排。")
        error = check_report(
            store, current, task, row, artifacts, json.loads(row["checks"]), row["checkout_commit"]
        )
        if error:
            raise InvalidState(tid + " 不能恢复。" + error["message"])
        commit = artifacts[0]["commit_sha"]
        if not verifier.exists(commit) or not all(
            verifier.is_ancestor(i["commit_sha"], commit) for i in inputs
        ):
            raise InvalidState(tid + " 的提交或依赖无法核实，请检查项目版本库。")


def withdraw(pipeline, project, run, body):
    """A failed check remains pending. The paused job never restarts as a side effect."""
    from .operations import _active, identify

    store = pipeline.db
    with store.tx() as db:
        state, policy, job = identify(pipeline, project, run)
        _active(state, policy, job)
        if job["status"] != "paused":
            raise InvalidState("请先暂停，等待当前操作结束。")
        scope = preview(store, run)
        if not scope or scope["token"] != body.get("token"):
            raise InvalidState("这次派发或相关节点已变化，请刷新后再查看影响。")
        current, _ = store._task_map(db, run)
        for tid, (aid, version) in scope["approvals"].items():
            db.execute(
                "UPDATE artifacts SET status='approved' WHERE run_id=? AND task_id=? AND id=? "
                "AND version=? AND status='superseded'",
                (run, tid, aid, version),
            )
        db.execute(
            "UPDATE outcome_actions SET state='withdrawn' WHERE run=? AND request_id=?",
            (run, scope["request"]),
        )
        # Validate with the tentative input graph inside this transaction. Any error rolls it back.
        _validate(pipeline, current, scope)
        for tid in scope["approvals"]:
            db.execute(
                "UPDATE run_tasks SET state='done', blockers='[]' WHERE run_id=? AND task_id=?",
                (run, tid),
            )
        store._emit(db, run, "repair.withdrawn", scope["root"], payload=scope)
        from .interventions import record

        record(db, run, "control", scope["request"], scope["root"], "withdraw_repair")
        store._recompute(db, run)
        store._bump(db, run)
        text = "已撤回对 " + scope["root"] + " 的改派，恢复 " + str(len(scope["approved"])) + " 个已通过节点"
        detail = "、".join(scope["pending"]) + " 仍需实测。原分支和对话已保留，项目仍暂停。"
        pipeline._event(job["id"], text, detail)
        return dict(summary=text, detail=detail, pending=scope["pending"])
