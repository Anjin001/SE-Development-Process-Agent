"""Bind native CLI logs and interruptions to the durable run and its takeover owner."""

from ..contracts import InvalidState
from .executors import for_run
from .operations import _active, identify


def channel(pipeline, runtime, target, project):
    """Resolve the executor that actually owns the call, including a run-local fallback."""
    scope, rid, tid = target
    if scope != "task" or not isinstance(rid, str):
        return runtime, None
    with pipeline.db._lock:
        info = pipeline.db.board.info(rid)
        if not info:
            return runtime, None
        job = pipeline._read(info["job"])
        pid = job["project_id"]
        if project and project != pid:
            raise InvalidState("所选项目与节点不符。")
        state, _, _ = identify(pipeline, pid, rid, tid)
        agent = for_run(pipeline, rid)
        if getattr(agent, "execution_backend", None) != info["provider"] or not hasattr(agent, "events"):
            # A different adapter must not receive commands for this run.
            raise InvalidState("这次运行的 CLI 当前不可用。可在节点对话查看已保存的提示和结果。")
        return agent, dict(
            job=job["id"],
            project=pid,
            run=rid,
            task=tid,
            active=job["run_id"] == rid and state["state"] == "active" and job["stage"] == "develop",
        )


def interruptible(pipeline, pid, rid, tid):
    agent = for_run(pipeline, rid)
    probe = getattr(agent, "interruptible", None)
    if not probe:
        return {}
    return probe(("task", rid, tid), pid)


def interrupt(pipeline, pid, rid, tid, body):
    """A stop request may only touch the exact invocation seen by its takeover owner."""
    store = pipeline.db
    with store._lock:
        state, info, job = identify(pipeline, pid, rid, tid)
        _active(state, info, job)
        node = state["tasks"][tid]
        latest = (node["attempts"] or [{}])[-1]
        hold = store.board.hold(rid, tid)
        if (
            not hold
            or hold["state"] != "requested"
            or hold["owner"] != body.get("owner")
            or hold["request_id"] != body.get("hold_id")
            or node["state"] != "running"
            or not latest.get("id")
            or latest["id"] != body.get("attempt_id")
        ):
            raise InvalidState("接管状态已改变，请核对当前节点与尝试。")
        token = body.get("call_token")
        if not token or interruptible(pipeline, pid, rid, tid).get("stop_token") != token:
            raise InvalidState("该调用已结束或已切换。没有停止其他调用。")
        agent = for_run(pipeline, rid)
    # The process may exit here. The adapter rechecks its call token under its
    # own lock immediately before touching a process handle, never by image name.
    agent.control(("task", rid, tid), "stop_call", project_id=pid, call_token=token)
    from .interventions import record

    with store.tx() as db:
        record(db, rid, "tools", body.get("request_id") or token, tid, "interrupt")
    store.board.put(
        rid,
        tid,
        latest["id"],
        "manual",
        dict(action="interrupt", request_id=body.get("request_id"), status="requested"),
    )
    pipeline._event(job["id"], tid + " 已请求停止本次调用", "保留工作区，停稳后由接管窗口处理。")
    return dict(state="requested", request_id=body.get("request_id"))
