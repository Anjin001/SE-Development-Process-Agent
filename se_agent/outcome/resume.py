"""A recovery request selects a tree, context and/or observation independently.

The existing task remains the sole authority for dispatch and approval. A selected
point supplies files only. Even after a rewind, decisions and counterexamples come
from the current run.
"""

import json
from contextlib import contextmanager
from subprocess import SubprocessError

from ..agent_client import inspection_snapshot
from ..contracts import InvalidReference, InvalidState
from . import landmarks
from .branches import changed, git
from .protocol import Blocked, digest


def options(board, run, task):
    """Compact hints for the steward. A point ID is not a capability to read arbitrary files."""
    with board.store._lock:
        parked = board.parked(run)
        return [
            dict(id=p["id"], kind=p["kind"], candidate=p["candidate"][:10], attempt=p["attempt"])
            for p in landmarks.history(board.db, run, task) if p["attempt"] not in parked
        ][:6]


def suggested(pipeline, project, run, task, raw, *, automatic=False):
    """Resolve optional natural-language advice on the host. No model may supply a path or a Git ref."""
    if not isinstance(raw, dict):
        return None
    choice = {k: True for k in ("fresh", "observe") if raw.get(k) is True}
    if isinstance(raw.get("point"), str) and raw["point"]:
        view = landmarks.preview(pipeline, project, run, task, point=raw["point"])
        if not view["same_inputs"] or not view.get("state_id") or view["archived"]:
            raise InvalidReference("本次来源缺失或与输入不符。请沿用现有代码，核实差异后再选择。")
        position = next(i for i, p in enumerate(view["points"]) if p["id"] == raw["point"])
        newer = view["points"][:position]
        if automatic and (view["pending"] or any(p["kind"] in ("handback", "preserved") for p in newer)):
            raise InvalidReference("所选版本后有人工或未提交改动。先保留现在的代码并查清改动。")
        choice.update(point=raw["point"], state_id=view["state_id"])
    return choice or None


def bind(board, db, current, task, state, choice, attempt):
    if not isinstance(choice, dict) or not any(choice.get(k) for k in ("fresh", "point", "observe")):
        raise InvalidReference("请选择本次要恢复的内容。")
    for option in ("fresh", "observe"):
        if option in choice and type(choice[option]) is not bool:
            raise InvalidReference("请核对本次恢复选项。")
    run = current["id"]
    if state == "running" or not board.ready(run, task) or not attempt:
        raise InvalidState("请等待当前操作停稳，交还后再选择恢复位置。")
    if any(item["payload"].get("recovery") for item in board.pending(run, task)):
        raise InvalidState("已有待执行的恢复请求，请先查看进度。")
    row = db.execute(
        "SELECT stamp,data FROM outcome_attempts WHERE run=? AND task=? AND attempt=?", (run, task, attempt)
    ).fetchone()
    if not row or not json.loads(row[1]).get("checkout"):
        raise InvalidState("此处还没有可继续的工作副本。")
    if point := choice.get("point"):
        if not isinstance(point, str) or not isinstance(choice.get("state_id"), str):
            raise InvalidReference("恢复文件前请先比较当前工作区。")
        saved = landmarks.load(db, run, task, point)
        if saved["stamp"] != row[0] or saved["attempt"] in board.parked(run):
            raise InvalidState("上游版本已改变或该路线已撤回，请先核对差异。")
    return dict(attempt=attempt, stamp=row[0], version=current["plan_version"])


def activate(worker, old):
    board = worker.board
    pending = board.pending(worker.run, worker.tid)
    order = next((x for x in pending if x["payload"].get("recovery")), None)
    if not order:
        return {}, None
    choice, anchor = (order["payload"][k] for k in ("recovery", "resume_anchor"))
    reason = None
    saved = None
    if choice.get("point") and old:
        try:
            root = landmarks.folder(worker.branch.repo, old)
            if digest(*landmarks._work(root)) != choice["state_id"]:
                reason = "比较后当前工作区有新变化，保留最新文件，撤回旧恢复选择。"
            if not reason:
                with board.store._lock:
                    saved = landmarks.load(board.db, worker.run, worker.tid, choice["point"])
                landmarks.verify(landmarks.folder(worker.branch.repo, saved), saved)
        except (OSError, ValueError, SubprocessError, InvalidReference, InvalidState, Blocked):
            reason = "所选来源或当前工作区已无法核对，撤回这次选择，保留原有工作。"
    with board.store.tx() as db:
        latest = board.pending(worker.run, worker.tid)
        plan = db.execute("SELECT plan_version FROM runs WHERE id=?", (worker.run,)).fetchone()[0]
        if (not old or old["attempt"] != anchor["attempt"] or worker.stamp != anchor["stamp"]
                or plan != anchor["version"] or not latest or latest[-1]["request_id"] != order["request_id"]):
            reason = "已收到新的输入或用户指令，原恢复选择只保留在历史中。"
        elif choice.get("point") and not reason:
            if not saved or saved["stamp"] != worker.stamp or saved["attempt"] in board.parked(worker.run):
                reason = "来源已撤回或不再匹配本次输入。"
        if reason:
            db.execute("UPDATE outcome_actions SET state='superseded' WHERE run=? AND request_id=? AND state='queued'",
                       (worker.run, order["request_id"]))
            worker.log("recovery_skipped", dict(summary=reason, request_id=order["request_id"]))
            return {}, None
    return dict(choice, request_id=order["request_id"]), saved


def restore(worker, old, saved):
    branch = worker.branch
    current = landmarks.folder(branch.repo, old)
    before = landmarks._work(current)
    if digest(*before) != worker.resume["state_id"]:
        raise Blocked("operator", "比较后工作区已被修改，原目录未变。请核对差异后再选恢复位置。")
    # Protect uncommitted edits even when the chosen code predates the handback.
    if before[1]:
        protected = landmarks.protect(current, old)
        with worker.board.store.tx() as db:
            landmarks.remember(db, worker.run, worker.tid, old["attempt"], worker.stamp,
                               "preserved", protected, worker.resume["request_id"])
    source = landmarks.folder(branch.repo, saved)
    landmarks.verify(source, saved)
    restored = branch.use_point(saved)
    if landmarks._work(current) != before:
        raise Blocked("operator", "恢复期间工作区发生变化，已保留两个版本，请核对。")
    worker.record(origin=dict(point=saved["point"], attempt=saved["attempt"], commit=saved["candidate"],
                              previous=old["attempt"], pending=list(before[1])))
    return restored


def facts(old, row):
    """Retain observations and links. Do not recycle the proposed cause as the next assignment."""
    return dict(
        source=old.get("attempt"), commit=old.get("candidate"), restored=row.get("restored"),
        checks=[r for r in old.get("last_results") or [] if r.get("status") != "passed"],
        evidence_at=old.get("pending_diagnosis"),
        problem="保留已确认的需求和实测反例。根据当前分支独立核对，旧诊断只供查阅。",
    )


@contextmanager
def implementation_call(worker, context, guide):
    """Ask for missing observations against a disposable copy before considering edits."""
    observation = worker.resume.pop("observe", False)
    latest = worker.history[-1] if worker.history else {}
    proof = latest.get("verify_next")
    if proof and not worker.board.pending(worker.run, worker.tid):
        observation = not worker.board.repeated(
            worker.run, worker.tid, digest("observation", worker.stamp, latest.get("commit"), proof), "check"
        )
    if not observation:
        yield guide, context, {}
        return
    branch = worker.branch
    sha, paths = branch.save("Preserve source before independent observation")
    worker.save_candidate(sha, paths)
    with inspection_snapshot(branch.path, sha) as snapshot:
        if snapshot is None:
            raise Blocked("isolation", "暂时无法创建补测副本，原代码已保留。")
        worker.log("observe", dict(commit=sha, summary="先在独立副本补测，当前代码保持不变。", reason=proof))
        yield (
            "本次先补测。在副本检查现有实现，返回可执行的 checks 和判断依据，保留原始断言。"
            "如需修改实现，先用最小可复现检查说明原因。副本中的文件改动不会被采用。\n" + guide,
            dict(context, observation=proof or "按本次要求补充实测", commit=sha),
            dict(folder=snapshot, observation=True),
        )
        if git(branch.path, "rev-parse", "HEAD") != sha or changed(branch.path, sha):
            raise Blocked("operator", "观察过程中原分支已改变，保留改动并重新核实。")
