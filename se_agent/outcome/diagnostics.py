"""Recognize the same failure across attempts without treating fresh IDs as evidence."""

import json
import re

from .protocol import digest, dump, object_reply, redact, stable_problem


_SIGNAL = re.compile(r"(?i)\b(?:[\w.]*error|[\w.]*exception|fail(?:ed|ure)?|fatal|expected|actual|timed out)\b"
                     r"|失败|异常|错误|超时|不符|预期|实际值")
_LOCATION = re.compile(r"(?i)(?:\bline\s+|:)\d+\b")


def diagnostic_excerpt(text, limit=980, *, cwd=None):
    """Rank lines for display only. Never classify execution or replace the receipt."""
    if len(text) <= limit:
        return text
    if isinstance(cwd, str) and len(cwd) > 2:
        for separator in ("\\", "/"):
            text = text.replace(cwd.rstrip("\\/") + separator, "." + separator)
    if len(text) <= limit:
        return text
    lines = [line.rstrip() for line in text.splitlines()]
    signals = [i for i, line in enumerate(lines) if _SIGNAL.search(line)]
    if not signals or len(lines) < 3:
        return text[:limit // 3] + " … " + text[-(limit - limit // 3 - 3):]
    # Prefer distinct diagnostics over repeated traces. Keep the nearest
    # context, the first line and the final result in their original order.
    order = [len(lines) - 1]
    for i in reversed(signals):
        if lines[i].startswith((" ", "\t")):
            continue
        order.append(i)
        location = next((k for k in range(i - 1, max(-1, i - 4), -1) if _LOCATION.search(lines[k])), None)
        if location is not None:
            order.append(location)
    order.extend([0, *reversed(signals)])
    order.extend(i + n for n in (-1, -2, 1) for i in reversed(signals))
    order.extend(reversed(range(len(lines))))
    selected, seen, left = {}, set(), limit
    for i in order:
        if not 0 <= i < len(lines) or not (key := lines[i].strip()) or key in seen:
            continue
        line = lines[i]
        if len(line) > 220 and not _SIGNAL.search(line) and not _LOCATION.search(line):
            continue
        if len(line) > 220:
            line = line[:86] + " … " + line[-128:]
        if len(line) + 3 > left:
            continue
        left -= len(line) + 3
        selected[i] = line
        seen.add(key)
    return "\n".join(("… " if i and i - 1 not in selected else "") + selected[i] for i in sorted(selected))


def normalize(value):
    if isinstance(value, dict):
        return {k: normalize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [normalize(v) for v in value]
    return stable_problem(value) if isinstance(value, str) else value


def cause(error):
    """Older output verification errors carry problems rather than a top-level message."""
    return normalize(
        redact({k: error[k] for k in ("code", "message", "problems", "details") if error.get(k)})
    )


def failure_key(candidate, error):
    records = [
        {
            "spec": item.get("spec"),
            "status": item.get("status"),
            "exit": item.get("exit_code"),
            "detail": stable_problem(item.get("detail", "")) if item.get("status") != "passed" else "",
            "inputs": item.get("test_inputs"),
        }
        for item in candidate.get("last_results") or []
        if isinstance(item, dict)
    ]
    return digest(
        "cause",
        candidate.get("base"),
        candidate.get("inputs"),
        candidate.get("tree"),
        candidate.get("diagnostic_evidence"),
        cause(error),
        records,
    )


def remedy_key(decision, tid):
    """Only fields with an effect count. Model commentary and wrapper IDs do not."""
    action = {
        k: decision[k]
        for k in ("strategy", "repair", "depends_on", "withdraw", "agreement", "review", "recovery")
        if k in decision and decision[k] is not None
    }
    action.update(target=decision.get("target") or tid, role=decision.get("role") or "steward")
    return digest(normalize(redact(action)))


def coordination_key(entries):
    """Operator edits can change the environment. A repeated dispatch alone cannot."""
    signals = []
    for item in entries:
        payload = item["payload"]
        signal = (item["intent"], normalize(payload))
        if item["owner"] != "steward":
            signal += (item["request_id"],)
        if signal not in signals:
            signals.append(signal)
    return signals


def recent_failures(board, rid, tid, limit=6):
    """Summarize actions and observed results across retries, never replay whole prompts."""
    with board.store._lock:
        rows = board.db.execute(
            "SELECT attempt,kind,body FROM outcome_journal WHERE run=? AND task=? "
            "AND (kind IN ('diagnosis','blocked','correction') OR "
            "(kind='check' AND json_extract(body,'$.status')!='passed') OR "
            "(kind='reply' AND json_extract(body,'$.action')='diagnosis')) "
            "ORDER BY seq DESC LIMIT ?",
            (rid, tid, limit),
        ).fetchall()
    summary = []
    for aid, kind, raw in reversed(rows):
        data = json.loads(raw)
        item = {"attempt": aid, "kind": kind}
        if kind == "check":
            item.update(command=dump(data.get("spec"))[:420], result=str(data.get("detail") or "")[-680:])
        elif kind == "reply":
            # A request for a product discussion can contain mutually exclusive
            # options. Keep it in the audit trail, never replay it as a repair.
            try:
                diagnosis = object_reply(data.get("text"))
            except ValueError:
                continue
            if "decision_request" in diagnosis:
                continue
            item.update(decision=dump(diagnosis)[:750])
        else:
            item.update(result=str(data.get("problem") or data.get("reason") or "")[-680:])
            if data.get("strategy"):
                item["strategy"] = str(data["strategy"])[:440]
        summary.append(item)
    return summary
