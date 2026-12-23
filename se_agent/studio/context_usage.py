"""On-demand, per-call Codex usage. Never infer a context window from billing totals."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from ..contracts import InvalidReference
from .usage import count


def _trace(database, run, task, prompt, created):
    """Correlate by local project DB, run, node, actual text and timestamp. Fail closed on ties."""
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        params = ("task", run, task)
        candidates = db.execute(
            "SELECT seq FROM node_events WHERE scope=? AND owner=? AND node=? AND kind='prompt' "
            "AND abs(strftime('%s',stamp)-?)<5 AND json_extract(body,'$')=? LIMIT 2",
            (*params, created, prompt),
        ).fetchall()
        if len(candidates) != 1:
            return {}
        cursor = db.execute(
            "SELECT kind,body,stamp FROM node_events WHERE scope=? AND owner=? AND node=? AND seq>? AND "
            "(kind IN ('prompt','failure') OR (kind='cli' AND json_extract(body,'$.type') IN "
            "('thread.started','turn.completed','turn.failed','result'))) ORDER BY seq LIMIT 6",
            (*params, candidates[0][0]),
        )
        info = {}
        for kind, raw, stamp in cursor:
            if kind != "cli":
                break
            event = json.loads(raw)
            if event["type"] == "thread.started":
                if info:
                    return {}
                info.update(thread=event.get("thread_id"), stamp=stamp)
            elif event["type"] == "turn.completed":
                value = event.get("usage") or {}
                if isinstance(value, dict):
                    info["cumulative"] = {k: count(value, k) for k in (
                        "input_tokens", "cached_input_tokens", "output_tokens"
                    )}
            else:
                break
        return info


def _local_file(thread, stamp):
    if not isinstance(thread, str) or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", thread):
        return None
    root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
    if not root.is_absolute() or root.drive.startswith("\\\\") or root.resolve() != root:
        return None
    when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    when = when.astimezone(timezone.utc) if when.tzinfo else when.replace(tzinfo=timezone.utc)
    matches = []
    for day in {when.date(), when.astimezone().date()}:
        folder = root / day.strftime("%Y/%m/%d")
        if folder.resolve() != folder:
            continue
        for path in folder.glob("rollout-*-" + thread + ".jsonl"):
            if path.resolve() == path and path.is_file():
                matches.append(path)
    return matches[0] if len(matches) == 1 else None


def _sample(path, thread, prompt):
    """Count only the matched user turn. Expose numeric measurements, never rollout text."""
    matched = False
    peak, current, compactions = None, None, 0
    with path.open("rb") as stream:
        if path.stat().st_size > 64 * 1024 * 1024:
            return None
        header = json.loads(stream.readline(1024 * 1024))
        if header.get("type") != "session_meta" or header.get("payload", {}).get("id") != thread:
            return None
        for line in stream:
            if not line.endswith(b"\n"):
                break  # A live trace can end in an incomplete record.
            if not any(term in line for term in (b'"user"', b'"token_count"', b'"compacted"', b'"turn_aborted"')):
                continue
            record = json.loads(line)
            kind, item = record.get("type"), record.get("payload") or {}
            if not isinstance(item, dict):
                continue
            if kind == "response_item" and item.get("role") == "user":
                if matched:
                    break
                matched = any(isinstance(part, dict) and part.get("type") == "input_text"
                              and str(part.get("text") or "").replace("\r\n", "\n") == prompt.replace("\r\n", "\n")
                              for part in item.get("content") or [])
            elif matched and kind == "compacted":
                compactions += 1
            elif matched and kind == "event_msg" and item.get("type") == "turn_aborted":
                break
            elif matched and kind == "event_msg" and item.get("type") == "token_count":
                info = item.get("info") or {}
                last = info.get("last_token_usage") or {}
                total = count(last, "total_tokens")
                window = count(info, "model_context_window")
                if not total or not window:
                    continue
                current = dict(tokens=total, window=window)
                if not peak or total / window > peak["tokens"] / peak["window"]:
                    peak = current
    if peak:
        return dict(peak=peak, latest=current, compactions=compactions)


def inspect(store, index, run, project, seq):
    with store._lock:
        row = store.db.execute(
            "SELECT j.task,j.created,j.body FROM outcome_journal j JOIN studio_contexts c "
            "ON c.run=j.run AND c.seq=j.seq AND c.task=j.task WHERE j.kind='prompt' "
            "AND j.run=? AND c.project=? AND j.seq=?", (run, project, seq)
        ).fetchone()
    if not row:
        raise InvalidReference("未找到该项目的调用记录。")
    result = {}
    path = index.paths.get("codex")
    if not path or not path.is_file():
        return result
    try:
        prompt = json.loads(row[2]).get("text")
        if not isinstance(prompt, str) or not prompt:
            return result
        link = _trace(path, run, row[0], prompt, row[1])
        if link.get("cumulative"):
            result["cumulative"] = link["cumulative"]
        if link.get("thread"):
            source = _local_file(link["thread"], link["stamp"])
            if source:
                sample = _sample(source, link["thread"], prompt)
                if sample:
                    result["context"] = sample
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, RuntimeError, AttributeError, OverflowError):
        # Optional local telemetry may be disabled, rotated, incomplete or in another format.
        pass
    return result
