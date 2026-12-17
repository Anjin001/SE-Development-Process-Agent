"""Summarise recorded failures without evaluating generated content or editing an attempt."""

import json
import sqlite3
from datetime import datetime, timezone

from ..outcome.protocol import redact
from .usage import provider_name


def _compact(value, limit=780):
    return str(redact(value or "")).strip()[:limit]


def task_issues(store, run, node=None):
    if not run:
        return []
    with store._lock:
        states = dict(store.db.execute("SELECT task_id,state FROM run_tasks WHERE run_id=?", (run,)))
        rows = store.db.execute(
            """SELECT seq,task,attempt,kind,created,body FROM outcome_journal
               WHERE run=? AND (? IS NULL OR task=?) AND (
               kind IN ('diagnosis','blocked','failed','problem','verified','checkout')
               OR (kind IN ('check','manual') AND json_extract(body,'$.status')='failed')
               ) ORDER BY seq""",
            (run, node, node),
        ).fetchall()
    groups, verified, latest = {}, {}, {}
    for seq, task, attempt, kind, stamp, body in rows:
        if kind == "verified":
            verified[task] = seq
            continue
        if kind == "checkout":
            latest[task] = attempt
            continue
        x = json.loads(body)
        # A failed test, the lead's diagnosis and a block on the same attempt are
        # one incident. Preserve the individual failing records as direct links.
        group = groups.setdefault(
            (task, attempt),
            dict(
                task=task,
                attempt=attempt,
                scope="task",
                checks=[],
                reason="",
                analysis="",
                category="执行受阻",
            ),
        )
        group.update(seq=seq, created=stamp)
        if kind in ("check", "manual"):
            name = x.get("command") or (x.get("spec") or {}).get("argv") or x.get("kind")
            cmd = " ".join(map(str, name)) if isinstance(name, list) else name
            reason = _compact(x.get("detail") or x.get("error"))
            group["checks"].append(
                dict(seq=seq, command=_compact(cmd, 190), detail=reason, step=x.get("subtask_ids", []))
            )
            group.update(category="实测失败" if kind == "check" else "手动命令失败", reason=reason)
        elif kind == "diagnosis":
            group["analysis"] = _compact(x.get("problem") or x.get("summary"))
        else:
            group["block"] = _compact(x.get("reason") or x.get("problem") or x.get("summary"))
            if not group["checks"]:
                group["category"] = {
                    "quota": "额度不足",
                    "context": "上下文过长",
                    "stalled": "修复未推进",
                    "execution": "执行中断",
                    "runtime": "执行中断",
                }.get(x.get("category"), "执行受阻")
    result = []
    for item in groups.values():
        key = item["task"]
        item["reason"] = item["reason"] or item["analysis"] or item.get("block") or "需查看当时的过程日志。"
        if verified.get(key, 0) > item["seq"] and states.get(key) == "done":
            item["follow"] = "节点已通过"
        elif latest.get(key) and latest[key] != item["attempt"]:
            item["follow"] = "已有后续尝试"
        elif states.get(key) == "running":
            item["follow"] = "节点执行中"
        else:
            item["follow"] = "待跟进"
        result.append(item)
    return result


def _time(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp()


def summary(server, job, q):
    """Node activity and interrupt counts across the two distinct event sources."""
    provider = provider_name(q.get("provider") or job.get("outcome_provider"))
    node = q.get("node") or None
    run = job.get("run_id")
    result = {"issues": task_issues(server.steward.db, run, node), "scopes": {}}
    path = server.usage_index.paths.get(provider)
    if path and path.is_file():
        con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=4)
        try:
            for scope, owner in (("task", run), ("workflow", job["id"])):
                if not owner:
                    continue
                where = "scope=? AND owner=? AND (? IS NULL OR node=?)"
                params = (scope, owner, node, node)
                clause = """ AND (kind IN ('prompt','human','failure')
                        OR (kind='cli' AND json_extract(body,'$.type')='result'))"""
                entries = con.execute(
                    "SELECT seq,node,kind,stamp,CASE WHEN kind='failure' OR "
                    "(kind='cli' AND json_extract(body,'$.is_error')) THEN body END FROM node_events WHERE "
                    + where
                    + clause
                    + " ORDER BY seq DESC",
                    params,
                ).fetchall()
                if entries:
                    result["scopes"][scope] = dict(count=len(entries), stamp=entries[0][3], seq=entries[0][0])
                completed = set()
                for seq, name, kind, stamp, failed in entries:
                    if failed:
                        body = json.loads(failed)
                        reason = body.get("message") or body.get("result") or body.get("errors")
                        result["issues"].append(
                            dict(
                                scope=scope,
                                task=name,
                                category="调用中断",
                                seq=seq,
                                created=_time(stamp),
                                reason=_compact(reason) or "执行器未返回有效回复。",
                                checks=[],
                                follow="后续已有回复" if name in completed else "待跟进",
                            )
                        )
                    elif kind == "cli":
                        completed.add(name)
        finally:
            con.close()
    result["issues"].sort(key=lambda x: (x["created"], x["seq"]), reverse=True)
    return redact(result)
