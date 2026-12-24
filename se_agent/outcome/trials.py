"""Optional local comparisons, scoped to one attempt and its real run budget.

Only an explicit adoption may change the selected workspace. Trial check receipts
never enter the task's validation manifest or the set of approved artifacts.
"""

import json
import time
from subprocess import SubprocessError
from uuid import uuid4

from ..agent_client import AgentError, inspection_snapshot
from ..contracts import InvalidState
from . import landmarks
from .branches import Branch, changed, git
from .protocol import Blocked, digest, dump, object_reply, redact
from .runner import run_check


SCHEMA = """
CREATE TABLE IF NOT EXISTS outcome_trials(
 id TEXT PRIMARY KEY, run TEXT NOT NULL, task TEXT NOT NULL, parent TEXT NOT NULL REFERENCES attempts(id),
 identity TEXT NOT NULL, state TEXT NOT NULL, data TEXT NOT NULL, created REAL, updated REAL,
 UNIQUE(run,task,identity));
CREATE INDEX IF NOT EXISTS outcome_trials_parent ON outcome_trials(run,task,parent,state);
"""


def _frontier(worker):
    board = worker.board
    with board.store._lock:
        plan = board.db.execute("SELECT plan_version FROM runs WHERE id=?", (worker.run,)).fetchone()[0]
        policy = board.info(worker.run)
        return digest(
            worker.stamp, plan, policy.get("documents"), policy.get("entry"), policy.get("decisions"),
            worker.request.get("contract_amendments"), worker.task,
            [a["request_id"] for a in board.entries(worker.run, worker.tid)],
        )


def _branch(worker, source):
    branch = Branch(worker.branch.repo, worker.request)
    branch.init()
    if worker.policy.get("build_material"):
        from .materials import place

        place(branch.repo, branch.path, worker.policy["build_material"])
    branch.resume_checkout(source)
    branch.checkout = branch.head()
    branch.use_point(source)
    return branch


def _from(row):
    return dict(json.loads(row["data"]), id=row["id"], state=row["state"], parent=row["parent"])


def listing(db, run, task, attempt=None):
    return [
        {k: v for k, v in _from(r).items() if k in {
            "id", "state", "parent", "question", "base", "alternative", "probes", "reason", "calls", "seconds"
        }}
        for r in db.execute("SELECT * FROM outcome_trials WHERE run=? AND task=? AND (? IS NULL OR parent=?) "
                            "ORDER BY rowid DESC", (run, task, attempt, attempt))
    ]


def _save(worker, info, previous, state, **values):
    """An out-of-date result from a stopped or replaced worker cannot win."""
    changes = dict(info, state=state, **redact(values))
    with worker.board.store.tx() as db:
        worker.session._active(db)
        row = db.execute(
            "UPDATE outcome_trials SET state=?,data=?,updated=? WHERE run=? AND task=? AND id=? AND state=?",
            (state, dump(changes), time.time(), worker.run, worker.tid, info["id"], previous),
        )
        if not row.rowcount:
            raise InvalidState("试验状态已经变化，未采用过时结果。")
        if state != previous:
            worker.log("trial", dict(trial=info["id"], state=state, question=info["question"],
                                     reason=changes.get("reason"), base=info["base"],
                                     alternative=changes.get("alternative"), calls=changes.get("calls")))
    info.update(changes)


def _begin(worker, question, checks, source):
    # The attempt number is deliberately absent. An interrupted speculative call
    # isn't a reason to repeat it on the same files and evidence.
    stamp = _frontier(worker)
    identity = digest(worker.stamp, source["tree"], question, checks, stamp)
    info = dict(id=uuid4().hex, state="testing", parent=worker.aid, base=source["candidate"],
                source=source, stamp=stamp, question=question, calls=0, seconds=0, probes=[])
    with worker.board.store.tx() as db:
        worker.session._active(db)
        row = db.execute(
            "INSERT INTO outcome_trials VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(run,task,identity) DO NOTHING",
            (info["id"], worker.run, worker.tid, worker.aid, identity, "testing", dump(info), time.time(), time.time()),
        )
        if not row.rowcount:
            return
        worker.log("trial", dict(trial=info["id"], state="testing", question=question, base=info["base"]))
    return info


def _candidate(worker, branch, sha):
    return dict(base=branch.base, checkout=branch.checkout, candidate=sha, workspace=str(branch.path),
                tree=git(branch.path, "rev-parse", sha + "^{tree}"), inputs=worker.inputs,
                spec_ref=worker.request["spec_ref"])


def _check_parent(worker, info):
    original = info["source"]
    folder = landmarks.folder(worker.branch.repo, original)
    return (git(folder, "rev-parse", "HEAD") == info["base"] and not changed(folder, info["base"])
            and _frontier(worker) == info["stamp"] and worker.board.ready(worker.run, worker.tid))


def _compare(worker, info, branch, sha, specs, side):
    """Use identical probes, with clean state and separate outputs on each side."""
    rows = []
    with inspection_snapshot(branch.path, sha) as tree:
        if not tree:
            raise InvalidState("暂时无法检出试验副本。")
        for spec in specs:
            worker.guard()
            if not _check_parent(worker, info):
                raise SkipTrial("工作区或任务要求已变化，停止消耗本轮试验预算。")
            started = worker.board.begin(worker.run)
            dest = branch.home / "evidence" / uuid4().hex
            tick = time.monotonic()
            try:
                if worker.policy.get("build_material"):
                    from .materials import place

                    place(branch.repo, tree, worker.policy["build_material"], spec)
                from .supplements import stage_check

                stage_check(worker.board, worker.run, branch.repo, tree, spec)
                result = run_check(tree, spec, dest, worker.progress, git_repo=branch.path,
                                   baseline=branch.checkout, accounting=(worker.board, worker.run))
            finally:
                worker.board.charge(worker.run, started)
                info["seconds"] += time.monotonic() - tick
            seq = worker.log("trial_check", dict(trial=info["id"], side=side, commit=sha,
                                                 command=spec, result=result, folder=dest.name))
            rows.append(dict(seq=seq, side=side, status=result.get("status"), check=result.get("check_id"),
                             detail=str(result.get("detail") or "")[-720:]))
            if result.get("status") != "passed":
                break
    return rows


def _promote(worker, info):
    """Prepare a clean checkout before a single switch and history write.

    The small durable 'adopting' record is an intent, not a pointer. After an
    interruption we copy the same immutable Git tree, never repeat the trial.
    """
    if not _check_parent(worker, info):
        _save(worker, info, "adopting", "superseded", reason="父版本、接管状态或上游约定有变化，保留原分支。")
        return False
    saved = info["selected"]
    landmarks.verify(landmarks.folder(worker.branch.repo, saved), saved)
    chosen = _branch(worker, saved)
    paths = sorted(changed(chosen.path, chosen.checkout))
    git(chosen.path, "update-ref", "refs/se-agent/points/" + saved["candidate"], saved["candidate"])
    current = _check_parent(worker, info)
    with worker.board.store.tx():
        worker.guard()
        if (not current or _frontier(worker) != info["stamp"] or not worker.board.ready(worker.run, worker.tid)
                or worker.board.pending(worker.run, worker.tid)):
            _save(worker, info, "adopting", "superseded", reason="采用前收到新决定或修改，保留方案供比较。")
            return False
        _save(worker, info, "adopting", "adopted", adopted_by=worker.aid)
        worker.record(workspace=str(chosen.path), checkout=chosen.checkout, ref=chosen.ref,
                      candidate=saved["candidate"], tree=saved["tree"], paths=paths,
                      origin=dict(trial=info["id"], attempt=info["parent"], commit=saved["candidate"],
                                  prior=info["base"]), verified=None, verified_checks=[], proof=None,
                      last_results=[], check_plan={}, regression_manifest=[])
    worker.branch = chosen
    worker.attempt_checks.clear()
    worker.source_cache.clear()
    worker.log("trial_adopted", dict(trial=info["id"], commit=saved["candidate"], paths=paths,
                                     summary="已采用独立副本，原分支保留。等待重新实测和复核。"))
    return True


def reconcile(worker, old):
    """No open trial ever becomes the next restore candidate by finishing last."""
    if not old or old.get("seed"):
        return
    with worker.board.store._lock:
        rows = worker.board.db.execute(
            "SELECT * FROM outcome_trials WHERE run=? AND task=? AND parent=? AND state IN ('testing','adopting')",
            (worker.run, worker.tid, old["attempt"]),
        ).fetchall()
    for row in rows:
        info = _from(row)
        if info["state"] == "testing":
            _save(worker, info, "testing", "interrupted", reason="试验中断。先检查已有输出，不重新派发。")
        elif info["base"] != old.get("candidate") or worker.resume or worker.board.pending(worker.run, worker.tid):
            _save(worker, info, "adopting", "superseded", reason="已选择其他来源或收到新要求。")
        elif _promote(worker, info):
            worker.history.append(dict(previous=info["question"], strategy=info["reason"],
                                       commit=info["alternative"], reason="从已确认的采用意图继续，仍需正式复验。"))
            return


class SkipTrial(Exception):
    """An optional call would consume the reserve for normal implementation/review."""


def _ask(worker, info, guide, context, *, branch, choose=False):
    tick = time.monotonic()
    try:
        return worker.ask(guide, dict(context, trial_id=info["id"], question=info["question"]),
                          write=not choose, folder=branch.path if not choose else branch,
                          label="trial_choice" if choose else "trial_edit", trial=info)
    finally:
        info["seconds"] += time.monotonic() - tick


def _test(worker, info, specs, source):
    challenger = _branch(worker, source)
    _save(worker, info, "testing", "testing", workspace=str(challenger.path))
    reply = _ask(
        worker, info,
        "在这个隔离副本尝试另一种可逆做法，保持原有验收条件。只使用本地测试数据，不发布、迁移或接触真实服务。"
        "完成后简述改动、预期差别与风险。工作台会对两种实现执行同一份检查。",
        dict(checks=specs, commit=info["base"]), branch=challenger,
    )
    sha, paths = challenger.save("Isolated comparison " + worker.tid)
    candidate = _candidate(worker, challenger, sha)
    _save(worker, info, "testing", "testing", alternative=sha, selected=candidate, summary=str(reply)[:1600])
    if source["tree"] == candidate["tree"]:
        return False, "试验未产生不同的文件，保留现有实现。"
    if not _check_parent(worker, info):
        return False, "比较前收到了新的改动或决定，原进度保留。"
    base = _compare(worker, info, worker.branch, info["base"], specs, "base")
    _save(worker, info, "testing", "testing", probes=base)
    alternative = _compare(worker, info, challenger, sha, specs, "alternative")
    probes = base + alternative
    _save(worker, info, "testing", "testing", probes=probes)
    if len(alternative) != len(specs) or not all(r["status"] == "passed" for r in alternative):
        return False, "备选实现仍有未通过的比较项，保留两边的结果。"
    if not _check_parent(worker, info):
        return False, "比较期间原分支或决定已变化，保留结果，不采用。"
    with inspection_snapshot(challenger.path, sha) as snapshot:
        if not snapshot:
            return False, "无法读取备选副本。"
        verdict = _ask(
            worker, info,
            '作为主理人对照原始承诺、比较结果和实际变更，判断是否值得换用备选副本。'
            '只有明确采用才答 {"adopt":true,"reason":"依据和待查风险"}。否则说明保留原实现的理由。'
            '试验不能代替正式复验。不要把两条路线的结果合成通过。',
            dict(base=info["base"], commit=sha, paths=paths, checks=specs, results=probes,
                 proposal=info["summary"]), branch=snapshot, choose=True,
        )
    try:
        choice = object_reply(verdict)
    except (TypeError, ValueError):
        return False, str(verdict)[:800] or "未选用备选方案。"
    reason = str(choice.get("reason") or "").strip()
    return choice.get("adopt") is True and bool(reason), reason or "未确认采用，保留现有实现。"


def compare(worker, request, specs, sha):
    """An optional, bounded detour in the current task, never a second dispatch queue."""
    question = request.get("question") if isinstance(request, dict) else request
    if not isinstance(question, str) or not question.strip() or not specs:
        return "请先明确待比较的问题和能看出差异的操作，可直接继续当前路线。"
    if worker.board.pending(worker.run, worker.tid):
        return "收到新的要求，优先处理当前分支。"
    source = _candidate(worker, worker.branch, sha)
    info = _begin(worker, redact(question.strip()), specs, source)
    if not info:
        return "此版本和问题已登记试验，请核对先前证据或换一种方法。"
    try:
        adopt, reason = _test(worker, info, specs, source)
        if adopt:
            _save(worker, info, "testing", "adopting", reason=reason)
            _promote(worker, info)
        else:
            _save(worker, info, "testing", "retained", reason=reason)
    except (Blocked, AgentError) as exc:
        if info["state"] == "testing":
            _save(worker, info, "testing", "interrupted", reason=str(exc))
        raise
    except (SkipTrial, ValueError, OSError, SubprocessError) as exc:
        if info["state"] not in ("testing", "adopting"):
            raise
        _save(worker, info, info["state"], "interrupted", reason=str(exc))
    return dict(trial=info["id"], selected=info["state"] == "adopted", observations=info["probes"],
                reason=info["reason"], next="核对采用的候选并重新实测，试验结果不能用作正式验收。")
