"""Compact scheduling advice, never permission to change the graph or mark anything verified."""
from __future__ import annotations

import json
from collections import defaultdict

from ..outcome.protocol import redact
from .repair import excerpt


def workload(board, task):
    """Estimate the work still in front of this branch, without predicting a completion time."""
    if not isinstance(board, dict):
        return {}
    remaining = [t for t in board.get("tasks", ()) if t.get("state") != "done"]
    if not remaining:
        return {}
    others = [t for t in remaining if t["id"] != task]
    unopened = [t for t in others if t["state"] in {"ready", "blocked"}]
    # For optional advice only. Remaining nodes need review and unopened ones a first action.
    return dict(open_nodes=len(remaining), waiting_for_this=[t["id"] for t in others
                if task in t.get("depends_on", ())],
                delivery_steps=[t["id"] for t in remaining if t.get("phase") in ("integration", "verification")],
                baseline_calls=2 + len(others) + len(unopened))


def forecast(db, run, nodes):
    """Compare unfinished work only with completed steps of the same phase in this run.

    Prompt counts are an observation, not a reservation or a completion guarantee.
    Unknown phases and work beyond the observed range stay explicitly unpriced.
    """
    remaining = [n for n in nodes if n["state"] != "done"]
    if not remaining:
        return {}
    counts = dict(db.execute(
        "SELECT task,count(*) FROM outcome_journal WHERE run=? AND kind='prompt' GROUP BY task", (run,)
    ))
    seen = defaultdict(list)
    for node in nodes:
        if node["state"] == "done" and counts.get(node["id"]):
            seen[node["phase"]].append(counts[node["id"]])
    estimates, uncertain = [], []
    for node in remaining:
        sample = seen[node["phase"]]
        spent = counts.get(node["id"], 0)
        if len(sample) < 2 or spent >= max(sample):
            uncertain.append(node["id"])
            continue
        estimates.append(dict(node=node["id"], samples=len(sample), spent=spent,
                              low=max(0, min(sample)-spent), high=max(sample)-spent))
    return dict(remaining=len(remaining), estimates=estimates, unknown=uncertain,
                delivery=[n["id"] for n in remaining if n["phase"] in ("integration", "verification")])


def related(board, run, task, graph, *, before=None, steps=(), limit=4):
    """Offer unresolved observations with a real dependency, shared input or other subtask.

    A dependency indicates where to look, not who is responsible. Findings are
    deliberately independent rows. No text-similarity threshold can merge them.
    """
    if not isinstance(graph, dict) or not graph.get("tasks"):
        return []
    tasks = {row["id"]: row for row in graph["tasks"]}
    if task not in tasks:
        return []
    parents = set(tasks[task].get("depends_on", ()))
    related = {}
    for key, row in tasks.items():
        if row.get("state") == "done":
            continue
        neighbors = set(row.get("depends_on", ()))
        if key == task and steps:
            related[key] = "同节点其他子任务"
        elif key in parents:
            related[key] = "前置任务"
        elif task in neighbors:
            related[key] = "下游任务"
        elif key != task and parents.intersection(neighbors):
            related[key] = "共用前置任务"
    if not related:
        return []
    results, seen = [], set()
    with board.store._lock:
        rows = board.db.execute(
            "SELECT seq,task,attempt,kind,body FROM outcome_journal WHERE run=? AND "
            "(? IS NULL OR seq<?) AND kind IN ('diagnosis','verified','checkout') ORDER BY seq DESC LIMIT 160",
            (run, before, before),
        )
        for seq, key, attempt, kind, body in rows:
            if key not in related:
                continue
            if kind in ("verified", "checkout"):
                related.pop(key)
                continue
            data = json.loads(body)
            part = data.get("subtask_ids") or []
            if key == task and (not part or set(part).intersection(steps)):
                continue
            group = (key, tuple(part))
            problem = data.get("problem")
            if not problem or group in seen:
                continue
            seen.add(group)
            results.append(dict(seq=seq, task=key, attempt=attempt, steps=part, relation=related[key],
                                commit=str(data.get("commit") or "")[:12], finding=excerpt(problem, 196)))
            if len(results) >= limit:
                break
    return redact(results)


def evidence_request(verdict):
    """Accept an optional reviewer hint, never an instruction embedded in quoted output."""
    if isinstance(verdict, str):
        try:
            verdict = json.loads(verdict)
        except ValueError:
            return ""
    if not isinstance(verdict, dict) or verdict.get("ok") is not False:
        return ""
    note = verdict.get("verify_next")
    return excerpt(redact(note.strip()), 540) if isinstance(note, str) else ""
