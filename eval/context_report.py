"""Summarize one run from a read-only local snapshot, without printing prompt or file contents."""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3


def _size(value):
    return value if type(value) is int and value >= 0 else 0


def _lookup(stats, reads):
    if not reads:
        return
    stats["snapshots_with_tool_reads"] += 1
    for read in reads:
        stats["tool_requests"] += 1
        if read.get("found") is False:
            stats["misses"] += 1
        elif read.get("mode") in ("index", "outline"):
            stats["index_or_outline"] += 1
        elif read.get("hits") or _size(read.get("end")) > _size(read.get("start")):
            stats["returned_content"] += 1
        else:
            stats["other"] += 1


def _dispatch(db, run):
    """Count run-level events separately from node actions. Never infer actors from chat text."""
    columns = {row[1] for row in db.execute("PRAGMA table_info(events)")}
    if not {"run_id", "type", "payload"} <= columns:
        return None
    result = {"paused": Counter(), "resumed": Counter()}
    for kind, raw in db.execute(
        "SELECT type,payload FROM events WHERE run_id=? AND type IN ('run.paused','run.resumed')", (run,)
    ):
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            data = None
        origin = data.get("origin") if isinstance(data, dict) else None
        if origin not in ("operator", "system", "api", "repair", "decision", "revision"):
            origin = "unknown"
        result[kind.split(".")[1]][origin] += 1
    return {k: dict(v) for k, v in result.items()}


def report(path, run):
    """The run id is local to this DB. Do not construct a workbench service or run migrations."""
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA query_only = ON")
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("BEGIN")
        row = db.execute("SELECT project_id, state FROM runs WHERE id=?", (run,)).fetchone()
        if row is None:
            raise ValueError("找不到该轮次，请核对当前资料库和运行编号。")
        project, state = row
        receipts = db.execute(
            "SELECT count(*) FROM release_receipts WHERE project_id=? AND run_id=?", (project, run)
        ).fetchone()[0]
        tasks = dict(db.execute("SELECT state,count(*) FROM run_tasks WHERE run_id=? GROUP BY state", (run,)))
        actions = [dict(owner=o, intent=i, state=s, count=n) for o, i, s, n in db.execute(
            "SELECT owner,intent,state,count(*) FROM outcome_actions WHERE run=? GROUP BY 1,2,3 ORDER BY 1,2,3",
            (run,),
        )]
        stats = Counter(prompt_records=0, consultation_prompts=0, snapshots=0, with_budget=0, over_target=0,
                        snapshots_with_tool_reads=0, tool_requests=0, returned_content=0,
                        misses=0, index_or_outline=0, other=0, with_working_memory=0, with_maps=0)
        lengths, brief, parts, outcomes = Counter(), Counter(), Counter(), Counter()
        events = Counter(manual=0, blocked=0, diagnosis=0, shared_batches=0,
                         shared_check_references=0, inherited_plan_rechecks=0, checks_not_started=0)
        rows = db.execute(
            "SELECT j.kind,j.body,c.reads FROM outcome_journal j "
            "LEFT JOIN studio_contexts c ON c.seq=j.seq AND c.run=j.run AND c.project=? "
            "WHERE j.run=? AND j.kind IN ('prompt','consult_request','check','check_plan','manual','blocked','diagnosis') "
            "ORDER BY j.seq", (project, run),
        )
        for kind, body, reads in rows:
            if kind in ("manual", "blocked", "diagnosis"):
                events[kind] += 1
                continue
            item = json.loads(body)
            if kind == "check":
                outcomes[item.get("status") or "unknown"] += 1
                if item.get("execution") == "not_started" or item.get("failure_stage") == "declaration":
                    events["checks_not_started"] += 1
                elif item.get("carried_from"):
                    events["inherited_plan_rechecks"] += 1
                continue
            if kind == "check_plan":
                if item.get("evidence_from") and _size(item.get("shared")):
                    events["shared_batches"] += 1
                    events["shared_check_references"] += item["shared"]
                continue
            stats["prompt_records"] += 1
            stats["consultation_prompts"] += kind == "consult_request"
            if reads is None:
                continue
            stats["snapshots"] += 1
            _lookup(stats, json.loads(reads))
            selection = item.get("selection") or {}
            assignment = selection.get("assignment") or {}
            if assignment:
                brief[assignment.get("origin") or "unknown"] += 1
            stats["with_working_memory"] += bool(selection.get("memory"))
            stats["with_maps"] += bool((selection.get("repository") or {}).get("files"))
            budget = selection.get("budget") or {}
            if budget:
                stats["with_budget"] += 1
                stats["over_target"] += bool(_size(budget.get("over")))
                lengths["moved_to_sources"] += _size(budget.get("saved"))
            if _size(item.get("inline_chars")) and _size(item.get("full_chars")):
                lengths["paired_snapshots"] += 1
                lengths["sent"] += item["inline_chars"]
                lengths["equivalent_inline"] += item["full_chars"]
            for key, value in (selection.get("parts") or {}).items():
                parts[key] += _size(value)
        return dict(
            run=run, state=state, release_receipts=receipts, tasks=tasks, actions=actions, dispatch=_dispatch(db, run),
            context=dict(stats), brief_origins=dict(brief), characters=dict(lengths),
            largest_fields=dict(parts.most_common(8)), check_records=dict(outcomes), events=dict(events),
        )


def main():
    parser = argparse.ArgumentParser(description="只读统计单轮的上下文、检索、人工操作与实测记录。")
    parser.add_argument("database", type=Path, help="工作台资料库 workbench.sqlite3")
    parser.add_argument("run", help="执行画布对应的运行编号，例如 RUN-01")
    args = parser.parse_args()
    try:
        result = report(args.database, args.run)
    except (sqlite3.Error, OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
