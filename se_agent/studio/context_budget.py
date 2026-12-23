"""Fit optional detail to the remaining *serialized* space in this call.

This is a soft character budget, not an execution requirement. Never shrink
the user's goal, decisions or instructions, the active task, unresolved
priority checks or test changes merely to fit a number.
"""

from __future__ import annotations

import json

from ..outcome.protocol import dump
from .transfer import failure_text


def _preview(text, size=320):
    if not isinstance(text, str) or len(text) <= size:
        return text
    return text[:size // 2] + " … " + text[-size // 2:]


def _checks(value):
    if (isinstance(value, dict) and value.get("reference") and value.get("status") == "passed"
            and isinstance(value.get("rows"), list)):
        return dict(passed=len(value["rows"]), remaining=[])
    if not isinstance(value, list) or not all(isinstance(i, dict) for i in value):
        return value
    passed = [v for v in value if v.get("status") == "passed"]
    if not passed:
        return value
    return dict(passed=len(passed), remaining=[v for v in value if v.get("status") != "passed"])


def _failures(row):
    """Only cross-reference records that remain visible in the prompt."""
    checks = row.get("checks") if isinstance(row, dict) else None
    if isinstance(checks, dict):
        index = checks.get("unresolved_or_unknown")
        if not isinstance(index, list):
            return
        checks = [item.get("record") for item in index if isinstance(item, dict)]
    if isinstance(checks, list):
        for item in checks:
            if (isinstance(item, dict) and isinstance(item.get("check_id"), str)
                    and item["check_id"] and item.get("status") == "failed"):
                yield item


def _open_failures(items, recent):
    if not isinstance(items, list) or not isinstance(recent, list):
        return items
    by_id = {(r["check_id"], r["commit_sha"]): failure_text(r)
             for row in recent for r in _failures(row) if isinstance(r.get("commit_sha"), str) and r["commit_sha"]}
    result = []
    for item in items:
        if isinstance(item, dict) and all(isinstance(item.get(k), str) for k in ("check", "commit", "problem")) and (
            len(item["problem"]) > 32 and by_id.get((item["check"], item["commit"])) == item["problem"]
        ):
            item = {**item, "problem": "见 recent 同编号检查"}
        result.append(item)
    return result


def _originals(checks, sources):
    """Read the unabridged values behind a history index, never a different turn."""
    if not isinstance(checks, dict) or not isinstance(checks.get("reference"), str):
        return {}
    try:
        raw = json.loads(sources[checks["reference"]])
    except (TypeError, ValueError, KeyError, RecursionError):
        return {}
    if not isinstance(raw, list):
        return {}
    return {(r["check_id"], r["commit_sha"]): r["detail"]
            for r in raw if isinstance(r, dict) and r.get("status") == "failed"
            and all(isinstance(r.get(k), str) and r[k] for k in ("check_id", "commit_sha", "detail"))}


def _prior_excerpt(entry, originals):
    record = entry.get("record") if isinstance(entry, dict) else None
    if not isinstance(record, dict) or record.get("status") != "failed":
        return entry
    key = record.get("check_id"), record.get("commit_sha")
    if not all(isinstance(v, str) for v in key) or key not in originals:
        return entry
    if isinstance(record.get("detail"), str) and len(record["detail"]) > 620:
        return dict(entry, record=dict(record, detail=_preview(record["detail"], 620)))
    return entry


def _recent(rows, sources):
    if not isinstance(rows, list):
        return rows
    result = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            return rows
        item = dict(row)
        if isinstance(item.get("earlier"), list):
            older = item["earlier"]
            item["earlier"] = dict(total=len(older), recent=_recent(older[:2], sources))
        if "checks" in item:
            item["checks"] = _checks(item["checks"])
        if isinstance(item.get("problem"), str):
            # A failure may also carry a separate diagnosis. Remove only
            # verbatim copies of the log, keeping the surrounding explanation.
            originals = _originals(row.get("checks"), sources)
            for record in _failures(row):
                detail = record.get("detail")
                if isinstance(detail, str) and len(detail) > 128:
                    note = "见检查 " + str(record["check_id"])
                    # The index may have already clipped the middle of this log.
                    # A matching prefix/suffix alone cannot identify the failure.
                    key = (record["check_id"], record.get("commit_sha"))
                    raw = originals.get(key) if isinstance(key[1], str) else None
                    if raw and len(raw) > 128 and raw in item["problem"]:
                        item["problem"] = item["problem"].replace(raw, note)
                    else:
                        item["problem"] = item["problem"].replace(detail, note)
            if originals and index + 1 < len(rows):
                # Previous failures keep their command, identity, symptom and
                # final error. The most recent failure keeps the longer excerpt.
                checks = item["checks"]
                entries = checks.get("unresolved_or_unknown")
                if isinstance(entries, list):
                    item["checks"] = dict(checks, unresolved_or_unknown=[
                        _prior_excerpt(entry, originals) for entry in entries
                    ])
        diagnostics = item.get("diagnostics")
        if isinstance(diagnostics, list) and all(isinstance(d, dict) for d in diagnostics):
            # Give the requester the actual answer. Disposable paths, log file
            # manifests and repeated argv are available in the original snapshot.
            reduced = []
            for record in diagnostics:
                kept = {k: v for k, v in record.items() if k not in ("cwd", "files", "started", "finished")}
                if isinstance(kept.get("spec"), dict) and kept.get("command") == kept["spec"].get("argv"):
                    kept.pop("command", None)
                if index + 1 < len(rows) and kept.get("status") == "passed" and kept.get("detail"):
                    kept["detail"] = _preview(kept["detail"], 380)
                reduced.append(kept)
            item["diagnostics"] = reduced
        for key in ("problem", "previous", "reason"):
            if key in item:
                item[key] = _preview(item[key], 740)
        if "result" in item:
            item["result"] = _preview(item["result"], 200)
        if "strategy" in item and item["strategy"] == item.get("previous"):
            item.pop("strategy")
        result.append(item)
    return result


def _board(value, task):
    if not isinstance(value, dict):
        return value
    current = task if isinstance(task, dict) else {}
    wanted = set(current.get("depends_on") or [])
    wanted.add(current.get("id") if isinstance(task, dict) else task if isinstance(task, str) else None)
    wanted.discard(None)
    result = {}
    for key in ("tasks", "results", "consultations"):
        rows = value.get(key)
        if not isinstance(rows, list):
            continue
        result[key] = [
            {k: _preview(v, 220) for k, v in row.items() if k not in ("paths", "files")}
            for row in rows if isinstance(row, dict) and any(row.get(k) in wanted for k in ("id", "task", "source", "target"))
        ]
    # A missing ID is not evidence of relevance.
    if not any(k for k in wanted):
        return {k: len(value[k]) for k in result}
    if isinstance(value.get("decisions"), list) and value["decisions"]:
        result["latest"] = _preview(value["decisions"][-1], 260)
    return result


def _choices(data, sources):
    """Only optional sources participate. Relevance decides which excerpt stays."""
    role = data.get("action")
    task = data.get("task")
    reviewing = role in ("review", "source_review", "clarify_review") or (
        isinstance(task, dict) and task.get("phase") == "verification")
    for key in ("blackboard", "board", "plan"):
        if data.get(key):
            yield key, _board(data[key], task), 0
    for key in ("previous", "history", "recent"):
        if data.get(key):
            yield key, _recent(data[key], sources), 1
    if role == "repair":
        # The first draft of a technical agreement and navigation hints can be
        # looked up. Keep current coordination, user decisions and task inline.
        if data.get("initial_agreements"):
            yield "initial_agreements", {}, 2
        code = data.get("repository_index")
        if isinstance(code, dict) and code.get("hints"):
            yield "repository_index", {k: v for k, v in code.items() if k != "hints"}, 2
        memories = data.get("working_memory")
        if isinstance(memories, list) and all(isinstance(m, dict) for m in memories):
            yield "working_memory", [
                {k: _preview(v, 110) if k == "observation" else v for k, v in m.items()} for m in memories
            ], 2
    if isinstance(data.get("handoff"), dict):
        handoff = data["handoff"]
        view = {k: handoff[k] for k in (
            "candidate", "next", "last_checks", "completed", "interrupted", "open_failures", "summary"
        ) if handoff.get(k) and not (k == "summary" and handoff[k] == data.get("summary"))}
        if view.get("open_failures"):
            view["open_failures"] = _open_failures(view["open_failures"], data.get("recent"))
        yield "handoff", view, 1
    for key in ("implementation_plan", "product_proposal", "specification"):
        doc = data.get(key)
        if not doc:
            continue
        relevance = 2 if reviewing == (key == "implementation_plan") else 3
        if isinstance(doc, dict) and "excerpts" in doc:
            yield key, {"excerpts": doc["excerpts"][:1]}, relevance
        else:
            yield key, {}, relevance + 1
    for key in ("checks", "evidence"):
        if data.get(key):
            yield key, _checks(data[key]), 4
    steps = data.get("subtasks")
    if isinstance(steps, list) and data.get("current_subtask") and not reviewing:
        yield "subtasks", [s if not isinstance(s, dict) or s.get("id") == data["current_subtask"]
                           else {k: s[k] for k in ("id", "title", "state") if k in s} for s in steps], 2


def fit(data, sources, target, prefix, *, enabled):
    """Keep reversible reductions, in descending order of usefulness per character."""
    data = dict(data)

    def size():
        return prefix + len(dump(data))

    before = size()
    stats = dict(target=target, initially=before, moved=[])
    if enabled and before > target:
        choices = []
        for name, small, priority in _choices(data, sources):
            original = data[name]
            if small == original:
                continue
            ref = original.get("reference") if isinstance(original, dict) else None
            key = ref or name
            raw = dump(original) if not isinstance(original, str) else original
            if key in sources and sources[key] != raw and not ref:
                key = "detail_" + name
            shortened = (dict(small) if isinstance(small, dict) else {"summary": small})
            shortened.update(reference=key, characters=len(sources.get(key, raw)))
            saved = len(dump(original)) - len(dump(shortened))
            if saved > len(key) + 5:
                choices.append((priority, -saved, name, shortened, key, raw))
        for _, _, name, replacement, key, raw in sorted(choices):
            if size() <= target:
                break
            sources.setdefault(key, raw)
            data[name] = replacement
            data["available_sources"] = list(sources)
            stats["moved"].append(name)
        # Even an excerpt can outweigh the remaining space after a long signed-off goal.
        for key in ("implementation_plan", "product_proposal", "specification"):
            if size() <= target:
                break
            value = data.get(key)
            if isinstance(value, dict) and value.get("reference") in sources and value.get("excerpts"):
                data[key] = dict(reference=value["reference"], characters=len(sources[value["reference"]]))
                if key not in stats["moved"]:
                    stats["moved"].append(key)
    used = size()
    stats.update(used=used, remaining=max(0, target - used), over=max(0, used - target), saved=before-used)
    return data, stats
