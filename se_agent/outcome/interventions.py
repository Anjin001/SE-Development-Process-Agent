"""Count accepted operator requests, independently of the text displayed in chat."""

import time


def record(db, run, origin, request, task, kind):
    if not run or not request:
        return
    added = db.execute(
        "INSERT INTO outcome_interventions VALUES(?,?,?,?,?,?) ON CONFLICT DO NOTHING",
        (run, origin, request, task, kind, time.time()),
    )
    if added.rowcount:
        # Never backfill coverage for an older, partially observed run.
        db.execute("UPDATE outcome_observation SET recorded=recorded+1 WHERE run=?", (run,))


# Coverage starts at product approval, often before there is a run ID.  Keep the
# pre-run requests in the same ledger and attach them once when the graph starts.
SCHEMA = """
CREATE TABLE IF NOT EXISTS outcome_coverage(
 job TEXT PRIMARY KEY, started REAL NOT NULL, run TEXT UNIQUE, pending INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS outcome_observations(
 run TEXT, task TEXT, seq INTEGER PRIMARY KEY, kind TEXT, calls INTEGER, fingerprint TEXT);
CREATE INDEX IF NOT EXISTS outcome_observations_by_run ON outcome_observations(run,task,seq);
"""


def confirm(db, job):
    return db.execute(
        "INSERT INTO outcome_coverage(job,started) VALUES(?,?) ON CONFLICT DO NOTHING", (job, time.time())
    ).rowcount == 1


def attach(db, job, run):
    existing = db.execute(
        "SELECT pending FROM outcome_coverage WHERE job=? AND run IS NULL", (job,)
    ).fetchone()
    db.execute("INSERT INTO outcome_observation(run,recorded) VALUES(?,?)",
               (run, existing[0] if existing else 0))
    if existing:
        db.execute("UPDATE outcome_interventions SET run=? WHERE run=?", (run, "planning:" + job))
        db.execute("UPDATE outcome_coverage SET run=? WHERE job=?", (run, job))


def operator(db, row, kind, request=None, *, origin="control"):
    """Call at accepted state transitions. Initial sign-off and read-only views don't count."""
    from uuid import uuid4

    if row.get("execution_policy") != "outcome-v1" or row.get("status") in ("cancelled", "completed"):
        return
    job = row["id"]
    covered = db.execute("SELECT run FROM outcome_coverage WHERE job=?", (job,)).fetchone()
    if not covered:
        return
    identifier = request if isinstance(request, str) and request else uuid4().hex
    if covered[0]:
        record(db, covered[0], origin, identifier, None, kind)
    else:
        added = db.execute(
            "INSERT INTO outcome_interventions VALUES(?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            ("planning:" + job, origin, identifier, None, kind, time.time()),
        )
        if added.rowcount:
            db.execute("UPDATE outcome_coverage SET pending=pending+1 WHERE job=?", (job,))


def observe(db, run, task, seq, kind, body):
    """Remember the call count at the first actual observation. No command output is copied."""
    from .protocol import digest
    from ..studio.trace import _check_state

    if kind == "check":
        if body.get("started") is None or _check_state(body) not in ("passed", "failed"):
            return
        # carried_from names the source of the command, not a cached result.
        key = digest(body.get("commit_sha"), body.get("spec") or body.get("command"),
                     body.get("status"), body.get("detail"))
    elif kind == "prompt" and body.get("text") and body.get("action") in ("implement", "repair"):
        key = digest(body["action"], body["text"])
    elif kind in ("change", "context_reset", "restore", "trial_adopted", "handoff_scope"):
        key = None
    else:
        return
    db.execute(
        "INSERT INTO outcome_observations(run,task,seq,kind,calls,fingerprint) "
        "SELECT run,?,?,?,calls,? FROM outcome_runs WHERE run=?",
        (task, seq, kind, key, run),
    )


def report(db, job, run=None, *, detail=False):
    """No implicit zeros for legacy runs, partial tracking, or missing ledger entries."""
    coverage = db.execute("SELECT run,started,pending FROM outcome_coverage WHERE job=?", (job,)).fetchone()
    if not coverage or coverage[0] != run:
        return dict(complete=False, total=None, reason="coverage")
    key = run or "planning:" + job
    expected = db.execute("SELECT recorded FROM outcome_observation WHERE run=?", (run,)).fetchone() if run else (
        coverage[2],)
    counts = {kind: n for kind, n in db.execute(
        "SELECT kind,count(*) FROM outcome_interventions WHERE run=? GROUP BY kind", (key,)
    )}
    total = sum(counts.values())
    if not expected or total != expected[0]:
        return dict(complete=False, total=None, reason="missing", recorded=total)
    edits = db.execute(
        "SELECT count(*) FROM outcome_interventions i JOIN outcome_commands c "
        "ON c.run=i.run AND c.request_id=i.request WHERE i.run=? AND i.origin='tools' "
        "AND i.kind IN ('write','delete') AND c.result IS NOT NULL", (key,)
    ).fetchone()[0]
    facts = dict(complete=True, total=total, kinds=counts, human_edits=edits,
                 human_approvals=counts.get("decision", 0) + counts.get("confirm", 0),
                 product_changes=counts.get("decision", 0) + counts.get("requirements", 0),
                 started=coverage[1])
    if detail and run:
        facts.update(analysis(db, run))
    return facts


def analysis(db, run):
    first = None
    repeated = 0
    last = {}
    evidence = set()
    for task, seq, kind, calls, fingerprint in db.execute(
        "SELECT task,seq,kind,calls,fingerprint FROM outcome_observations WHERE run=? ORDER BY seq", (run,)
    ):
        if kind == "check":
            if first is None:
                first = calls
            if (task, fingerprint) not in evidence:
                last.pop(task, None)
            evidence.add((task, fingerprint))
        elif kind == "prompt":
            if last.get(task) == fingerprint:
                repeated += 1
            last[task] = fingerprint
        else:
            last.pop(task, None)
    attempts = db.execute("SELECT count(*) FROM attempts WHERE run_id=?", (run,)).fetchone()[0]
    return dict(calls_at_first_measurement=first, repeated_prompts=repeated, attempts=attempts,
                unrelated_reruns=retained_runs(db, run))


def retained_runs(db, run):
    """A conservative count: only previously accepted work explicitly retained across a change."""
    import json

    accepted, retained, count = set(), set(), 0
    events = db.execute(
        "SELECT task_id,type,payload FROM events WHERE run_id=? AND type IN "
        "('task.dispatched','task.reused','task.reopened','plan.adjusted','artifact.approved',"
        "'artifact.rejected','task.revalidation_requested','repair.withdrawn') ORDER BY seq", (run,)
    )
    for task, kind, raw in events:
        if kind in ("task.reused", "artifact.approved"):
            accepted.add(task)
        elif kind in ("task.reopened", "plan.adjusted"):
            scope = json.loads(raw)
            accepted.difference_update(scope.get("affected") or ())
            retained = accepted.intersection(scope.get("retained") or ())
        elif kind == "repair.withdrawn":
            retained.clear()
        else:
            if kind == "task.dispatched" and task in retained:
                count += 1
            accepted.discard(task)
            retained.discard(task)
    return count
