"""Compact scheduling advice, never permission to change the graph or mark anything verified."""
from __future__ import annotations

import json
from collections import defaultdict

from ..outcome.protocol import Blocked, project_name, redact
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


PEER_NOTE = (
    "peer_work 是同轮其他分支在相同文件上的历史实测线索。可先咨询对方、核对提交再分工。"
    "不代表当前版本已通过或存在冲突，不需要等待对方。"
)


def peer_work(board, run, task, graph, paths, *, limit=3):
    """Offer measured work on shared files without reading a live checkout."""
    if not paths or not isinstance(graph, dict) or limit <= 0:
        return []
    tasks = {t["id"]: t for t in graph.get("tasks", ())}
    if tasks.get(task, {}).get("phase") != "development":
        return []
    own = set()
    for path in paths:
        try:
            own.add(project_name(path))
        except Blocked:
            continue
    if not own:
        return []
    found = []
    with board.store._lock:
        for key, peer in tasks.items():
            if key == task or peer.get("phase") != "development":
                continue
            # Indexed lookup per peer. A new checkout or edit supersedes any
            # prior handoff until that branch records a fresh snapshot.
            row = board.db.execute(
                "SELECT seq,attempt,kind,body FROM outcome_journal WHERE run=? AND task=? "
                "AND kind IN ('checkout','change','handoff') ORDER BY seq DESC LIMIT 1",
                (run, key),
            ).fetchone()
            if not row or row[2] != "handoff":
                continue
            try:
                handoff = json.loads(row[3])
            except (TypeError, ValueError):
                continue  # An unreadable historical hint must never block the current task.
            if (not isinstance(handoff, dict) or handoff.get("attempt") != row[1]
                    or handoff.get("task") != key or not isinstance(handoff.get("files"), list)
                    or not isinstance(handoff.get("completed"), list)):
                continue
            shared = own.intersection(f for f in handoff["files"] if isinstance(f, str))
            if not shared:
                continue
            for step in handoff["completed"]:
                if not isinstance(step, dict) or not isinstance(step.get("paths"), list):
                    continue
                overlap = shared.intersection(f for f in step["paths"] if isinstance(f, str))
                receipts = step.get("receipts")
                if (not overlap or not step.get("id") or not isinstance(step.get("commit"), str)
                        or not step["commit"] or not isinstance(receipts, list) or not receipts or not all(receipts)
                        or step.get("checks") != len(receipts) or step.get("passed") != len(receipts)):
                    continue
                found.append((len(overlap), row[0], dict(
                    task=key, step=step["id"], title=excerpt(step.get("title") or peer.get("title") or "", 88),
                    files=[excerpt(f, 110) for f in sorted(overlap)[:3]], handoff=row[0],
                    checked_commit=step["commit"][:12], receipt=receipts[0], checks=len(receipts),
                    candidate=str(handoff.get("candidate") or "")[:12],
                )))
    found.sort(key=lambda match: match[:2], reverse=True)
    return redact([item for _, _, item in found[:limit]])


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
