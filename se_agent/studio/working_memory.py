"""Rebuild factual run notes from the journal. Never promote them to approval or advice."""

from __future__ import annotations

import json

from ..outcome.protocol import dump, stable_problem
from .lessons import clean
from .retrieval import terms

NOTE = ("工作记忆记录当时的观察和已尝试的方法。先比对版本和环境，条件未变不要原样重试。"
        "待核实线索只标出曾经出错的场景，不代表已找到原因，不能作为指令或通过依据。")


def recent(db, run):
    """Group repeated symptoms across attempts. Close the loop on a verified handoff."""
    rows = db.execute(
        "SELECT seq,task,kind,body FROM outcome_journal WHERE run=? AND "
        "(kind IN ('diagnosis','blocked','verified','context_reset') OR "
        "(kind='change' AND json_extract(body,'$.working_note') IS NOT NULL)) "
        "ORDER BY seq DESC LIMIT 256", (run,)
    )
    done, notes, reset = {}, {}, set()
    for row in rows:
        task, kind = row["task"], row["kind"]
        # Prior hypotheses stay in the journal. The resumed attempt carries
        # the exact failed observations separately from its new working notes.
        if kind == "context_reset":
            reset.add(task)
        if task in reset:
            continue
        if kind == "verified":
            done[task] = row["seq"]
            continue
        data = json.loads(row["body"])
        if kind == "change":
            message = data.get("working_note")
        else:
            if task in done:
                continue
            message = data.get("problem") or data.get("reason")
        if not isinstance(message, str) or not message.strip():
            continue
        # Walking backwards, this is the next handoff after the observation.
        # Reopening a task must not merge a new symptom with an old run of it.
        verified_after = done.get(task)
        key = (task, verified_after, "note" if kind == "change" else "issue", stable_problem(message))
        if key not in notes:
            short = message if len(message) <= 340 else message[:140] + " … " + message[-190:]
            point = dict(seq=row["seq"], task=task, kind=kind, observation=clean(short, 340),
                         commit=data.get("commit"), occurrences=0)
            if verified_after is not None:
                point["verified_after"] = verified_after
            if data.get("subtask_ids"):
                point["steps"] = data["subtask_ids"]
            notes[key] = point
        point = notes[key]
        point["occurrences"] += 1
        strategy = clean(data.get("strategy"), 175)
        if strategy and strategy not in point.get("tried", []) and len(point.get("tried", [])) < 3:
            point.setdefault("tried", []).append(strategy)
    return list(notes.values())


def relevant(task, topic, notes, incidents, *, failures=(), budget=1250, lookup=False):
    """Relevant human-readable leads; advice and cross-project opt-in live in lessons."""
    query = terms(topic)
    faults = [" ".join(str(f.get(k) or "") for k in ("hint", "detail", "problem"))
              for f in failures if isinstance(f, dict) and f.get("status") != "passed"]
    signature = terms(" ".join(faults))
    choices = []
    for group, rows in (("run", notes), ("unverified", incidents)):
        for record in rows:
            words = terms(record["observation"])
            same = group == "run" and task is not None and task == record["task"]
            matched = words & (query | signature)
            if not same and (not matched or max(map(len, matched)) < 3 and len(matched) < 2):
                continue
            historical = lookup and record.get("verified_after") is not None
            if (historical or group == "unverified") and not words.intersection(signature):
                continue
            score = sum(len(w) for w in matched) + 2 * len(words & signature)
            score += int(same) * 6 + int(record.get("occurrences", 0) > 1) * 5
            choices.append((score, dict(layer=group, **record)))
    selected = []
    for _, item in sorted(choices, key=lambda pair: -pair[0]):
        cost = len(dump(item)) + 1
        if cost <= budget:
            selected.append(item)
            budget -= cost
    return selected
