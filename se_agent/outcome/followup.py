"""Follow an operator request or advice to the actual prompt, plan and measured receipt."""

from contextlib import contextmanager
import json
import time

from ..contracts import InvalidReference, InvalidState
from .protocol import digest


SCHEMA = """
CREATE TABLE IF NOT EXISTS outcome_followups(
 run TEXT, task TEXT, attempt TEXT, origin TEXT, uid TEXT, prompt INTEGER, plan INTEGER, receipt INTEGER,
 check_id TEXT, revision TEXT, status TEXT, PRIMARY KEY(run,task,origin,uid,receipt));
CREATE TABLE IF NOT EXISTS outcome_chat_receipts(
 run TEXT, request TEXT, signature TEXT NOT NULL, kind TEXT, state TEXT, created REAL,
 PRIMARY KEY(run,request));
"""


def _event(db, run, task, attempt, seq, kind):
    if type(seq) is not int:
        return
    row = db.execute(
        "SELECT body FROM outcome_journal WHERE run=? AND task=? AND attempt=? AND seq=? AND kind=?",
        (run, task, attempt, seq, kind),
    ).fetchone()
    return json.loads(row[0]) if row else None


def link(db, run, task, attempt, seq, check):
    """Only a real, bound receipt can advance the display. Never grant approval here."""
    from ..studio.trace import _check_state, _source

    state = _check_state(check)
    if state not in ("failed", "passed") or check.get("started") is None or not check.get("plan_seq"):
        return
    plan_seq = _source(db, run, (seq, task, attempt, "check"), check)
    plan = _event(db, run, task, attempt, plan_seq, "check_plan")
    if not plan or not plan.get("prompt_seq"):
        return
    prompt_seq = plan["prompt_seq"]
    prompt = _event(db, run, task, attempt, prompt_seq, "prompt")
    if (not prompt or prompt_seq >= plan_seq or prompt.get("action") not in ("repair", "implement")
            or prompt.get("trial_id")):
        return
    for origin, key in (("request", "instruction_ids"), ("advice", "advice_refs")):
        for uid in prompt.get(key) or ():
            if origin == "request":
                command = db.execute(
                    "SELECT payload FROM outcome_actions WHERE run=? AND task=? AND attempt=? AND request_id=?",
                    (run, task, attempt, uid),
                ).fetchone()
                if not command:
                    continue
                step = json.loads(command[0]).get("subtask")
                if step and step not in check.get("subtask_ids", ()):
                    continue
            else:
                advice = _event(db, run, task, attempt, uid, "consultation")
                if (not advice or uid >= prompt_seq
                        or not _source(db, run, (uid, task, attempt, "consultation"), advice)
                        or not set(advice.get("subtask_ids", ())).issubset(check.get("subtask_ids", ()))):
                    continue
            db.execute(
                "INSERT INTO outcome_followups VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                (run, task, attempt, origin, str(uid), prompt_seq, plan_seq, seq, check["check_id"],
                 check["commit_sha"], state),
            )


def links(db, run, *, origin="request", task=None, uid=None):
    """Join against the original records. A pruned or missing receipt is not a pass."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='outcome_followups'").fetchone():
        return {}
    records = {}
    for node, aid, key, prompt, plan, seq, check, commit, status in db.execute(
        "SELECT f.task,f.attempt,f.uid,f.prompt,f.plan,f.receipt,f.check_id,f.revision,f.status "
        "FROM outcome_followups f JOIN outcome_journal j ON j.run=f.run AND j.task=f.task "
        "AND j.attempt=f.attempt AND j.seq=f.receipt AND j.kind='check' "
        "AND json_extract(j.body,'$.check_id')=f.check_id AND json_extract(j.body,'$.commit_sha')=f.revision "
        "AND json_extract(j.body,'$.plan_seq')=f.plan AND json_extract(j.body,'$.status')=f.status "
        "JOIN outcome_journal p ON p.seq=f.plan AND p.run=f.run AND p.task=f.task AND p.attempt=f.attempt "
        "AND p.kind='check_plan' AND json_extract(p.body,'$.prompt_seq')=f.prompt "
        "JOIN outcome_journal q ON q.seq=f.prompt AND q.run=f.run AND q.task=f.task AND q.attempt=f.attempt "
        "AND q.kind='prompt' WHERE f.run=? AND f.origin=? AND (? IS NULL OR f.task=?) "
        "AND (? IS NULL OR f.uid=?) ORDER BY f.receipt",
        (run, origin, task, task, uid, str(uid)),
    ):
        last = records.get((node, key))
        if not last or last["plan"] != plan:
            last = records[node, key] = dict(attempt=aid, prompt=prompt, plan=plan, commit=commit, passed=0, failed=0)
        last[status] += 1
        last.update(seq=seq, check_id=check)
    return records


def attach(db, run, actions, task=None):
    receipts = links(db, run, task=task) if actions else {}
    for action in actions:
        found = receipts.get((action["task"], action["request_id"]))
        if found and found["attempt"] == action["attempt"]:
            action["measured"] = found
    return actions


@contextmanager
def claim(board, run, request, kind, payload):
    """Local idempotency across windows and restarts. Unknown effects stay unknown."""
    if not request:
        yield True
        return
    if not isinstance(request, str) or not request.strip() or len(request) > 160:
        raise InvalidReference("需要本次操作的编号。")
    signature = digest(kind, payload)
    key = (run, request)
    with board.store.tx() as db:
        current = db.execute("SELECT signature,state FROM outcome_chat_receipts WHERE run=? AND request=?", key).fetchone()
        if current:
            if current[0] != signature:
                raise InvalidReference("这个编号已用于其他操作。")
            if current[1] != "completed" and key not in board.inflight:
                event = db.execute("SELECT 1 FROM outcome_actions WHERE run=? AND request_id=?",
                                   (run, digest("lead", run, request))).fetchone()
                if not event:
                    raise InvalidState("上次操作已登记但结果不明。请先核对现有记录，工作台未再次调用。")
        else:
            db.execute("INSERT INTO outcome_chat_receipts VALUES(?,?,?,?,?,?)",
                       (*key, signature, kind, "processing", time.time()))
            board.inflight.add(key)
    if current:
        yield False
        return
    try:
        yield True
        with board.store.tx() as db:
            db.execute("UPDATE outcome_chat_receipts SET state='completed' WHERE run=? AND request=?", key)
    finally:
        with board.store._lock:
            board.inflight.discard(key)
