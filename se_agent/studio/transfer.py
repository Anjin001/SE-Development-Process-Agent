"""A readable handover distilled from the durable attempt, never an approval."""

from __future__ import annotations

import json
from collections import Counter

from ..outcome.protocol import dump, redact


def _brief(text, limit=420):
    text = str(text or "").strip()
    return text if len(text) <= limit else text[:limit // 2] + " … " + text[-limit // 2:]


def failure_text(check):
    return _brief(check.get("hint") or check.get("detail"), 620)


def retained_review(board, run, task, prior):
    """Carry only the last independent return on this exact recovery line."""
    if not prior or prior.get("seed") or prior.get("verified"):
        return None
    if "review_feedback" in prior:
        return prior["review_feedback"]
    if not prior.get("attempt"):
        return None
    # Legacy attempts only recorded this event as a diagnosis. The caller
    # already matched the task, base, spec and upstream versions.
    with board.store._lock:
        row = board.db.execute(
            "SELECT body FROM outcome_journal WHERE run=? AND task=? AND attempt=? "
            "AND kind='diagnosis' AND json_extract(body,'$.problem') LIKE '独立复核反馈：%' "
            "ORDER BY seq DESC LIMIT 1", (run, task, prior["attempt"])
        ).fetchone()
    if row:
        item = json.loads(row[0])
        return dict(commit=item.get("commit"), problem=item["problem"])


def prior_returns(board, run, task, attempt, previous, seq, latest):
    """Summarize review returns on the active checkout, excluding the live finding.

    Only the worker's matched restore can cross an attempt boundary. A repair
    seed is another task's work. Do not infer a relation from adjacent events.
    """
    if not isinstance(seq, int) or not latest.get("problem"):
        return None
    previous = previous or {}
    ancestor = None if previous.get("seed") or previous.get("verified") else previous.get("attempt")
    with board.store._lock:
        rows = board.db.execute(
            "SELECT seq,kind,body FROM outcome_journal WHERE run=? AND task=? AND seq<=? "
            "AND (kind='verified' OR (kind='diagnosis' AND attempt IN (?,?))) "
            "ORDER BY seq DESC LIMIT 129", (run, task, seq, attempt, ancestor)
        ).fetchall()
    if not rows or rows[0][0] != seq or rows[0][1] != "diagnosis":
        return None
    anchor = json.loads(rows[0][2])
    if any(anchor.get(k) != latest.get(k) for k in ("problem", "commit", "subtask_ids")):
        return None
    # Older journals have the coordinator's prefix but no explicit review flag.
    prefix = "独立复核反馈："

    def returned(item):
        return item.get("review", str(item.get("problem")).startswith(prefix)) is True

    if not returned(anchor):
        return None
    samples, count, limited = [], 0, False
    for number, kind, body in rows[1:]:
        if kind == "verified":
            break
        item = json.loads(body)
        if not returned(item) or item.get("subtask_ids") != anchor.get("subtask_ids"):
            continue
        count += 1
        # Quote a short piece of the review, never full logs or current truth.
        text = " ".join(redact(str(item.get("problem") or "")).removeprefix(prefix).split())
        sample = dict(seq=number, commit=str(item.get("commit") or "")[:12],
                      finding=text[:190] + ("…" if len(text) > 190 else ""))
        if not samples:
            samples.append(sample)
        elif samples[0]["finding"] != sample["finding"]:
            samples[1:] = [sample]
    else:
        limited = len(rows) == 129
    if count:
        return dict(count=count, limited=limited, examples=samples[::-1])


def with_review(details, feedback):
    """Two recent turns can age out a review while its findings still matter."""
    if not feedback or not feedback.get("problem"):
        return details
    for key in ("recent", "previous"):
        for row in details.get(key) or []:
            if isinstance(row, dict) and (
                (row.get("commit") == feedback.get("commit") and row.get("problem") == feedback["problem"])
                or row.get("diagnosis") == feedback["problem"]
            ):
                return details
    return dict(details, review_feedback=feedback)


def acceptance_progress(data):
    """Distinguish a partial green batch from a completed recheck after a pause."""
    notes = []
    previous = data.get("failed_checks") or []
    results = data.get("last_results") or []
    if previous and results and all(c.get("status") == "passed" for c in results):
        notes.append(f"最近通过的是部分检查，仍有 {len(previous)} 项待确认修复结果")
    waiting = data.get("unrun_checks") or []
    if waiting:
        notes.append(f"上次请求中有 {len(waiting)} 项尚未执行，工作台会接着验证")
    return "。".join(notes)


def build(attempt, *, event="progress", problem=None):
    board, task = attempt.board, attempt.task
    data = board.get(attempt.aid) or {}
    prev = attempt.previous or {}
    steps = attempt.steps or []
    active = attempt.current
    waiting = [step for step in steps if step.get("state") != "checked"]
    if not active or active.get("state") == "checked":
        active = waiting[0] if waiting else None
    checks = data.get("last_results") or []
    failed = [c for c in checks if c.get("status") != "passed"]
    if event == "verified":
        checks = data.get("verified_checks") or checks
        failed = []
    checks_by_status = Counter(str(c.get("status", "unknown")) for c in checks)
    done = [
        dict(id=s["id"], title=s["title"], commit=s.get("commit"), passed=s.get("passed"), checks=s.get("checks"),
             summary=_brief(s.get("summary"), 220), paths=s.get("paths", []), receipts=s.get("check_ids", []))
        for s in steps if s.get("state") == "checked"
    ]
    origin = data.get("origin") or {}
    latest = data.get("candidate") or origin.get("commit") or prev.get("candidate")
    revisions = data.get("test_revisions", [])
    with board.store._lock:
        actions = board.entries(attempt.run, attempt.tid)
        evidence = board.db.execute(
            "SELECT seq,kind,body FROM outcome_journal WHERE run=? AND task=? AND kind IN "
            "('diagnosis','blocked','correction','consultation') ORDER BY seq DESC LIMIT 5",
            (attempt.run, attempt.tid)
        ).fetchall()
    tried = []
    consultations = []
    for row in evidence:
        note = json.loads(row["body"])
        if row["kind"] == "consultation":
            consultations.append(dict(seq=row["seq"], target=note.get("target"), answer=_brief(note.get("answer"))))
            continue
        item = dict(seq=row["seq"], issue=_brief(note.get("problem") or note.get("reason"), 240),
                    strategy=_brief(note.get("strategy"), 180))
        tried.append(item)
    instructions = [
        dict(request=r["request_id"], state=r["state"], step=r["payload"].get("subtask"),
             text=r["payload"]["text"])
        for r in actions if r["payload"].get("text") and r["intent"] in ("note", "amend")
    ]
    if problem and event == "blocked":
        next_action = "先核对中断现场、未保存的改动与最近实测，沿用有效成果"
    elif event == "verified":
        next_action = "提交与实测已送交工作台，最终状态以调度记录为准"
    elif failed or problem:
        next_action = "优先定位上次未通过的一项，确认改动或新证据后复验"
    elif active:
        next_action = active["id"] + " · " + active["title"]
    elif steps:
        next_action = "核对各子任务的衔接和剩余验收项"
    else:
        next_action = task["completion_condition"]
    if task.get("phase") == "verification" and event != "verified":
        progress = acceptance_progress(data)
        if progress:
            next_action = progress if next_action == task["completion_condition"] else next_action.rstrip("。") + "。" + progress
    return redact(dict(
        event=event, task=attempt.tid, title=task["title"], goal=task["completion_condition"],
        attempt=attempt.aid, restored_from=origin.get("attempt") or prev.get("attempt"), base=attempt.request["base_commit"],
        checkout=attempt.branch.checkout, candidate=latest, inputs=attempt.inputs, completed=done,
        remaining=[dict(id=s["id"], title=s["title"]) for s in waiting],
        focus=active and {k: active.get(k) for k in ("id", "title", "acceptance", "tests")},
        summary=_brief(data.get("summary") or prev.get("summary")), files=data.get("paths") or attempt.restored or [],
        checks=dict(status=dict(checks_by_status), receipts=[c.get("check_id") for c in checks],
                    commits=list(dict.fromkeys(c.get("commit_sha") for c in checks if c.get("commit_sha"))),
                    deferred=(data.get("check_plan") or {}).get("deferred", 0)),
        open_failures=[dict(check=c.get("check_id"), problem=failure_text(c),
                            commit=c.get("commit_sha")) for c in failed],
        interrupted=_brief(problem) if event == "blocked" else "", earlier=tried, consultations=consultations,
        revised_checks=[_brief(r.get("reason")) for r in revisions], instructions=instructions,
        tools=data.get("tool_history", []),
        next=_brief(next_action), warning="只继承工作进度。候选、历史复测和曾经的失败不代表当前版本的验收结论。",
    ))


def brief(snapshot):
    """Do not re-inject the full attempt or the previous response."""
    if not snapshot:
        return {}
    result = {k: v for k, v in snapshot.items() if v and k in (
        "restored_from", "candidate", "summary", "open_failures", "interrupted", "next", "warning"
    )}
    result["completed"] = [s["id"] for s in snapshot["completed"]]
    result["last_steps"] = [
        {k: s[k] for k in ("id", "commit", "summary", "passed")} for s in snapshot["completed"][-2:]
    ]
    result["changed"] = snapshot["files"][:10]
    result["last_checks"] = {k: snapshot["checks"][k] for k in ("status", "deferred", "commits")}
    if snapshot["earlier"] and (snapshot["open_failures"] or snapshot["restored_from"]):
        result["earlier_attempts"] = snapshot["earlier"][:2]
    return result


def record(attempt, event, problem=None):
    recap = build(attempt, event=event, problem=problem)
    attempt.record(handoff=recap)
    attempt.log("handoff", recap)
    return recap


def for_call(attempt, reading):
    data = attempt.board.get(attempt.aid) or {}
    if not (data.get("candidate") or attempt.previous or data.get("last_results") or
            any(s.get("state") == "checked" for s in attempt.steps)):
        return
    snapshot = build(attempt)
    reading.transfer = brief(snapshot)
    if getattr(attempt, "resume", {}).get("fresh"):
        # Keep the complete recap addressable, but don't put a rejected
        # hypothesis back into the live brief through the handoff summary.
        reading.transfer.pop("earlier_attempts", None)
        if not data.get("summary"):
            reading.transfer.pop("summary", None)
        reading.transfer["last_steps"] = [
            {k: v for k, v in row.items() if k != "summary"} for row in reading.transfer["last_steps"]
        ]
    repair = (reading.assignment or {}).get("repair")
    if reading.enabled and repair and repair.get("text"):
        # The same observation is already inline in recent. Retain the open
        # check IDs, commitments, and any *different* failure in the handoff.
        reading.transfer.pop("earlier_attempts", None)
        if reading.transfer.get("open_failures"):
            reading.transfer["open_failures"] = [
                dict(item, problem="见本次 recent 的实测节选")
                if item.get("check") and item["check"] == repair["issue"].get("check") else item
                for item in snapshot["open_failures"]
            ]
    reading.catalog["transfer"] = dump(snapshot)
    if reading.enabled:
        reading.sources["transfer"] = reading.catalog["transfer"]


def listing(store, run, task, before=None):
    with store._lock:
        rows = store.db.execute(
            "SELECT seq,body,created FROM outcome_journal WHERE run=? AND kind='handoff' "
            "AND (? IS NULL OR task=?) AND (? IS NULL OR seq<?) ORDER BY seq DESC LIMIT 21",
            (run, task, task, before, before)
        ).fetchall()
    entries = [dict(seq=r["seq"], created=r["created"], **json.loads(r["body"])) for r in rows[:20]]
    return dict(transfers=entries, before=entries[-1]["seq"] if len(rows) > 20 else None)
