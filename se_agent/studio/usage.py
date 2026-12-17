"""Local usage accounting. Keep vendor data, estimates and manual debits separate."""

from __future__ import annotations

import json
import math
import sqlite3
import threading
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ..cli_registry import SUPPORTED
from ..contracts import InvalidReference
from ..outcome.protocol import dump, redact

UNITS = ("input", "output", "cached", "cache_write")
EMPTY_RATES = {"currency": "CNY", **{k: None for k in UNITS}}


def decimal(value, *, signed=False):
    if not isinstance(value, (str, float, int)) or isinstance(value, bool):
        raise InvalidReference("请填写数值。")
    try:
        n = Decimal(str(value))
        if not n.is_finite() or abs(n) > 10**12 or n and n < 0 and not signed:
            raise InvalidOperation
        return n.quantize(Decimal("0.00000001"))
    except (InvalidOperation, ValueError):
        raise InvalidReference("数值超出范围。") from None


def pref(store, owner, default=None):
    with store._lock:
        data = store.db.execute("SELECT data FROM studio_preferences WHERE owner=?", (owner,)).fetchone()
        return json.loads(data[0]) if data else default


def save(store, owner, data):
    with store.tx() as db:
        db.execute(
            "INSERT INTO studio_preferences VALUES(?,?) ON CONFLICT(owner) DO UPDATE SET data=excluded.data",
            (owner, dump(data)),
        )
    return data


def provider_name(value):
    if value not in SUPPORTED:
        raise InvalidReference("请选择已接入的执行器。")
    return value


def rates(store, body):
    provider = provider_name(body.get("provider"))
    currency = body.get("currency")
    if currency not in ("CNY", "USD"):
        raise InvalidReference("请选择人民币或美元。")
    values = {k: str(decimal(body[k])) if body.get(k) not in ("", None) else None for k in UNITS}
    return save(store, "rates:" + provider, dict(currency=currency, **values))


def record_debit(store, job, body):
    provider = provider_name(body.get("provider"))
    uid = body.get("request_id")
    amount = decimal(body.get("amount"), signed=True)
    note = str(redact(body.get("note") or "")).strip()
    if not isinstance(uid, str) or not 1 <= len(uid) <= 160 or not amount or not 0 < len(note) <= 800:
        raise InvalidReference("请填写非零的积分变动、账单来源或冲正原因。")
    fields = (provider, str(amount), note)
    with store.tx() as db:
        before = db.execute(
            "SELECT provider,amount,note FROM studio_cost_entries WHERE job=? AND uid=?", (job, uid)
        ).fetchone()
        if before and tuple(before) != fields:
            raise InvalidReference("这笔记录已经登记，请核对原始凭据。")
        if not before:
            db.execute(
                "INSERT INTO studio_cost_entries VALUES(?,?,?,?,?,?)",
                (job, uid, *fields, store.now().isoformat()),
            )
        return {"duplicate": bool(before)}


def estimate(text):
    """An offline estimate of visible text. Excludes system prompts and hidden context."""
    if not text:
        return 0
    text = text if isinstance(text, str) else dump(text)
    ascii_count = len(text.encode("ascii", "ignore"))
    return math.ceil(ascii_count / 4 + len(text) - ascii_count)


def count(data, *keys):
    for k in keys:
        value = data.get(k)
        if type(value) is int and value >= 0:
            return value
    return None


def measured(event):
    """Codex includes cached reads in input. Anthropic-style usage has distinct buckets."""
    value = event.get("usage")
    if not isinstance(value, dict):
        return None
    inp = count(value, "input_tokens", "prompt_tokens", "inputTokens")
    out = count(value, "output_tokens", "completion_tokens", "outputTokens")
    if inp is None or out is None:
        return None
    details = value.get("input_tokens_details") or value.get("prompt_tokens_details") or {}
    separate = count(value, "cache_read_input_tokens")
    cached = (
        count(value, "cached_input_tokens")
        or (count(details, "cached_tokens") if isinstance(details, dict) else 0)
        or 0
    )
    return dict(
        input=max(0, inp - (cached if separate is None else 0)),
        output=out,
        cached=min(cached, inp) if separate is None else separate,
        cache_write=count(value, "cache_creation_input_tokens") or 0,
    )


def vendor_number(event, *keys):
    for name in keys:
        amount = event.get(name)
        if isinstance(amount, (int, float)) and not isinstance(amount, bool) and 0 <= amount < 1e12:
            return amount
    return None


class UsageIndex:
    """Index complete prompt/result pairs incrementally. Never count streaming text twice."""

    def __init__(self, paths):
        self.paths = {k: Path(v) for k, v in paths.items()}
        self.lock = threading.Lock()
        self.cache = {}

    def _read(self, con, provider, scope, owner):
        key = provider, scope, owner
        seq, records = self.cache.get(key, (0, {}))
        latest = (
            con.execute(
                "SELECT max(seq) FROM node_events WHERE scope=? AND owner=?", (scope, owner)
            ).fetchone()[0]
            or 0
        )
        if latest < seq:
            seq, records = 0, {}
        if latest > seq:
            rows = con.execute(
                "SELECT seq,node,kind,body,stamp FROM node_events WHERE scope=? AND owner=? AND seq>? AND seq<=?"
                " AND (kind IN ('prompt','failure') OR (kind='cli' AND ("
                "json_extract(body,'$.type') IN ('turn.completed','result') OR "
                "json_extract(body,'$.message.content[0].type') IN ('tool_use','tool_result','text'))))"
                " ORDER BY seq",
                (scope, owner, seq, latest),
            )
            for number, node, kind, raw, stamp in rows:
                data = json.loads(raw)
                group = records.setdefault(node, [])
                if kind == "prompt":
                    if group and not group[-1]["ended"]:
                        group[-1].update(error=True, interrupted=True)
                    group.append(
                        dict(
                            seq=number,
                            node=node,
                            scope=scope,
                            owner=owner,
                            provider=provider,
                            started=stamp,
                            ended=None,
                            reported=None,
                            estimated=dict(input=estimate(data), output=0),
                            tool_input=0,
                            tool_output=0,
                            visible_units=0,
                            credits=None,
                            usd=None,
                            error=False,
                        )
                    )
                    continue
                if not group or group[-1]["ended"] or not isinstance(data, dict):
                    continue
                call = group[-1]
                if kind == "failure":
                    call.update(ended=stamp, error=True, interrupted=True)
                    continue
                message = data.get("message")
                parts = message.get("content") if isinstance(message, dict) else None
                if isinstance(parts, list):
                    for part in parts:
                        if not isinstance(part, dict):
                            continue
                        if part.get("type") == "tool_use":
                            cost = estimate(part.get("input")) + estimate(part.get("name"))
                            call["tool_output"] += cost
                            call["estimated"]["output"] += cost
                        elif part.get("type") == "tool_result":
                            cost = estimate(part.get("content"))
                            call["tool_input"] += cost
                            call["estimated"]["input"] += cost
                        elif part.get("type") == "text" and message.get("role") == "assistant":
                            text = part.get("text") or ""
                            if isinstance(text, str):
                                call["visible_units"] += 4 * len(text) - 3 * len(
                                    text.encode("ascii", "ignore")
                                )
                                call["estimated"]["output"] = call["tool_output"] + math.ceil(
                                    call["visible_units"] / 4
                                )
                if actual := measured(data):
                    call["reported"] = actual
                if data.get("type") == "result":
                    # The visible text stream and the final reply usually overlap.
                    call["estimated"]["output"] = call["tool_output"] + max(
                        math.ceil(call["visible_units"] / 4), estimate(data.get("result"))
                    )
                    call.update(
                        ended=stamp,
                        error=bool(data.get("is_error")),
                        credits=vendor_number(data, "credits_used", "credits_consumed", "cost_credits"),
                        usd=vendor_number(data, "total_cost_usd", "cost_usd"),
                    )
            self.cache[key] = latest, records
        return [item for group in records.values() for item in group]

    def calls(self, owners):
        data = []
        with self.lock:
            for provider, path in self.paths.items():
                if not path.is_file():
                    continue
                con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=4)
                try:
                    for scope, owner in owners:
                        data.extend(self._read(con, provider, scope, owner))
                finally:
                    con.close()
            return sorted((dict(row) for row in data), key=lambda r: (r["started"], r["seq"]))


def charge(bucket, rate):
    value = Decimal(0)
    for k in UNITS:
        if bucket.get(k):
            if rate[k] is None:
                return None
            value += Decimal(str(rate[k])) * bucket[k]
    return float(value / 1_000_000)


def summarize(calls, rate):
    actual = {k: 0 for k in UNITS}
    estimated = dict(input=0, output=0)
    for row in calls:
        target = actual if row["reported"] is not None else estimated
        for k, v in (row["reported"] or row["estimated"]).items():
            target[k] += v
    reported = sum(c["reported"] is not None for c in calls)
    result = dict(
        calls=len(calls),
        completed=sum(bool(c["ended"]) for c in calls),
        failed=sum(bool(c.get("error")) for c in calls),
        reported_calls=reported,
        estimated_calls=len(calls) - reported,
        actual=actual,
        estimated=estimated,
        currency=rate["currency"],
        price_on_reported=charge(actual, rate) if reported else None,
        price_on_estimated=charge(estimated, rate) if len(calls) > reported else None,
    )
    for field in ("credits", "usd"):
        values = [c[field] for c in calls if c[field] is not None]
        result[field] = round(sum(values), 8) if values else None
        result[field + "_calls"] = len(values)
    return result


def report(store, index, job, *, run=None):
    with store._lock:
        runs = [
            r[0]
            for r in store.db.execute(
                "SELECT run FROM outcome_runs WHERE json_extract(settings,'$.job')=?", (job,)
            )
        ]
        if run and run not in runs:
            raise InvalidReference("运行与所选项目不符。")
        entries = [
            dict(row)
            for row in store.db.execute(
                "SELECT * FROM studio_cost_entries WHERE job=? ORDER BY rowid DESC", (job,)
            )
        ]
        prices = {p: pref(store, "rates:" + p, EMPTY_RATES) for p in SUPPORTED}
    targets = [("task", run)] if run else [("workflow", job), *(("task", r) for r in runs)]
    calls = index.calls(targets)
    summaries = {}
    nodes = {}
    for provider, rate in prices.items():
        provider_calls = [r for r in calls if r["provider"] == provider]
        debits = [e for e in entries if e["provider"] == provider]
        if provider_calls or debits:
            summaries[provider] = dict(
                **summarize(provider_calls, rate),
                manual_credits=float(sum(Decimal(e["amount"]) for e in debits)) if debits else None,
            )
        for row in provider_calls:
            k = (provider, row["scope"], row["owner"], row["node"])
            nodes.setdefault(k, []).append(row)
    return dict(
        job=job,
        runs=runs,
        providers=summaries,
        rates=prices,
        ledger=entries,
        nodes=[
            dict(provider=p, scope=s, owner=o, node=n, **summarize(records, prices[p]))
            for (p, s, o, n), records in nodes.items()
        ],
        calls=calls,
    )
