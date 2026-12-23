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
