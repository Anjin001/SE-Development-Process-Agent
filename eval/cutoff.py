"""Build a time-bounded replay from an offline workbench backup, without a model.

Never open the current task, checkout, approval, latest messages or materials.
A historical absence of a linked test is not evidence that an operation did not run.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from se_agent.studio.trace import _check_state, _source


def snapshot(connection, run, task, through, attempt=None):
    if type(through) is not int or through < 1:
        raise ValueError("the last visible event must be a positive sequence number")
    rows = connection.execute(
        "SELECT seq,attempt,kind,body FROM outcome_journal WHERE run=? AND task=? AND seq<=? "
        "AND (? IS NULL OR attempt=?) ORDER BY seq", (run, task, through, attempt, attempt)
    )
    view, points, facts = {}, [], []
    for seq, aid, kind, body in rows:
        if not aid:
            continue
        if aid != view.get("attempt"):
            view = dict(attempt=aid, through=through, run=run, task=task)
            points, facts = [], []
        view["last"] = seq
        item = json.loads(body)
        if kind == "change":
            view["commit"] = item.get("commit")
            points, facts = [], []
            view.pop("plan", None)
        if kind == "check_plan":
            view["plan"] = dict(seq=seq, planned=item.get("planned"), deferred=item.get("deferred"))
            points = []
        if kind == "check":
            state = _check_state(item)
            if item.get("started") is None:
                state = "unobserved"
            if view.get("commit") and item.get("commit_sha") != view.get("commit"):
                continue
            plan = _source(connection, run, (seq, task, aid, kind), item)
            points.append(dict(seq=seq, status=state, plan=plan, inherited_spec=bool(item.get("carried_from"))))
        if kind in ("consultation", "blocked", "handoff", "verified"):
            facts.append(dict(kind=kind, seq=seq))
    if not view:
        raise ValueError("no scoped history up to this point")
    advice = next((r["seq"] for r in reversed(facts) if r["kind"] == "consultation"), None)
    measured = [p for p in points if p["status"] in ("passed", "failed")]
    view.update(facts=facts, checks=points, passed=sum(p["status"] == "passed" for p in measured),
                failed=sum(p["status"] == "failed" for p in measured),
                linked=sum(bool(p["plan"]) for p in measured), latest_advice=advice,
                observations_after_advice=[p["seq"] for p in measured if p["seq"] > advice] if advice else None)
    return view


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--backup", type=Path, required=True)
    p.add_argument("--run", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--through", type=int, required=True)
    p.add_argument("--attempt")
    args = p.parse_args()
    uri = args.backup.resolve(strict=True).as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        print(json.dumps(snapshot(db, args.run, args.task, args.through, args.attempt), ensure_ascii=False))


if __name__ == "__main__":
    main()
