"""Read saved workbench progress without constructing a dispatcher or recovering work."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from time import time

from ..outcome.protocol import redact


def _brief(value, limit=120):
    return " ".join(redact(str(value or "")).split())[:limit]


def _detail(conn, job):
    run = job.get("run_id")
    pid = job.get("project_id")
    row = dict(
        id=job["id"],
        status=job["status"],
        stage=job.get("stage"),
        gate=job.get("gate"),
        phase=job.get("phase", 1),
        updated=job.get("activity_at") or job["created"],
        activity=_brief(job.get("activity")),
        provider=_brief(job.get("outcome_provider"), 36),
        calls=job.get("planning_calls", 0),
        limit=job["settings"].get("max_calls"),
        tasks=[],
    )
    if not run:
        return row
    usage = conn.execute(
        """SELECT calls,json_extract(settings,'$.max_calls'),json_extract(settings,'$.provider')
           FROM outcome_runs WHERE run=?""",
        (run,),
    ).fetchone()
    if usage:
        row.update(calls=usage[0], limit=usage[1], provider=usage[2] or row["provider"])
    row["tasks"] = [
        dict(id=tid, state=state, title=_brief(title, 82))
        for tid, state, title in conn.execute(
            """SELECT t.task_id,t.state,p.title FROM runs r JOIN plan_tasks p
               ON p.project_id=r.project_id AND p.plan_id=r.plan_id AND p.plan_version=r.plan_version
               JOIN run_tasks t ON t.run_id=r.id AND t.task_id=p.id
               WHERE r.id=? AND r.project_id=? AND t.state!='retired' ORDER BY p.position,p.id""",
            (run, pid),
        )
    ]
    # Expose only the affected entry points, never a proposal or the private discussion.
    if job["status"] not in ("completed", "cancelled") and conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='studio_decisions'"
    ).fetchone():
        opened = {r[0] for r in conn.execute(
            "SELECT task FROM studio_decisions WHERE run=? AND state='open'", (run,)
        )}
        row["choices"] = [t["id"] for t in row["tasks"] if t["id"] in opened]
    if job["status"] not in ("running", "pausing"):
        return row
    event = conn.execute(
        """SELECT created_at,task_id,type,substr(payload,1,1600) FROM events WHERE run_id=?
           AND type IN ('worker.progress','worker.check_finished','task.succeeded','task.failed','node.verified',
                       'node.prompt','node.reply','node.test_change','node.change','node.blocked')
           ORDER BY seq DESC LIMIT 1""",
        (run,),
    ).fetchone()
    if event:
        created, tid, kind, body = event
        when = datetime.fromisoformat(created.replace("Z", "+00:00")).timestamp()
        if when >= int(row["updated"]):
            activity = {
                "worker.check_finished": "已完成一次实测，正在核对结果",
                "task.succeeded": "任务完成",
                "node.verified": "已核实分支成果",
                "node.prompt": "已发送任务，等待执行器回复",
                "node.reply": "已收到回复，正在核对",
                "node.test_change": "已记录检查方式的调整",
                "node.change": "已保存本轮改动",
                "node.blocked": "正在分析阻塞原因",
                "task.failed": "正在核对失败原因",
            }.get(kind)
            if kind == "worker.progress":
                try:
                    activity = _brief(json.loads(body).get("message"))
                except (TypeError, ValueError, AttributeError):
                    activity = None
                if not activity or activity.startswith("终端 ·"):
                    activity = "正在执行项目命令"
            row.update(updated=when, activity=(f"{tid} · " if tid else "") + activity)
    return row


@contextmanager
def snapshot(db):
    path = Path(db)
    if (
        not path.is_absolute()
        or path.drive.startswith("\\\\")
        or not path.is_file()
        or path.resolve() != path
    ):
        raise ValueError("请选择本机文件。")
    # A short read transaction sees a consistent, committed WAL snapshot.
    # No shared global connection, launcher, migration, or live repository access.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.15)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("BEGIN")
        yield conn


def _released_desktop(db):
    """Recognize a released Windows workspace without acquiring its lock.

    source_database_lock writes one space under a mandatory first-byte lock.
    A second handle can read that marker only after release, including a crash.
    Missing, legacy and unreadable markers give us no evidence of shutdown.
    """
    path = Path(db)
    if os.name != "nt" or path.name.casefold() != "workbench.sqlite3":
        return False
    marker = path.with_name("workbench.lock")
    try:
        if marker.is_file() and marker.resolve() == marker:
            with marker.open("rb", buffering=0) as handle:
                return handle.read(2) == b" "
    except (OSError, RuntimeError):
        pass
    return False


def _task_outline(conn, run, row):
    """Only expose display fields. The complete plan and private messages stay in the store."""
    if not run or not row["tasks"]:
        return
    columns = {c[1] for c in conn.execute("PRAGMA table_info(plan_tasks)")}
    if not {"completion_condition", "depends_on"}.issubset(columns):
        return  # Older libraries only have task titles.
    tasks = {t["id"]: t for t in row["tasks"]}
    for key, deps, goal in conn.execute(
        """SELECT p.id,p.depends_on,p.completion_condition FROM plan_tasks p JOIN runs r
           ON p.project_id=r.project_id AND p.plan_id=r.plan_id AND p.plan_version=r.plan_version
           WHERE r.id=?""", (run,)
    ):
        if key in tasks:
            tasks[key].update(dependencies=[k for k in json.loads(deps or "[]") if k in tasks],
                              goal=_brief(goal, 420))
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='outcome_attempts'").fetchone():
        return
    defaults = conn.execute("SELECT json_extract(settings,'$.subtasks') FROM outcome_runs WHERE run=?", (run,)).fetchone()
    saved = json.loads(defaults[0]) if defaults and defaults[0] else None
    steps = saved if isinstance(saved, dict) else {}
    for key, source in conn.execute(
        """SELECT task,json_extract(data,'$.subtasks') FROM outcome_attempts
           WHERE run=? ORDER BY rowid""", (run,)
    ):
        if source and key in tasks:
            candidates = json.loads(source)
            if isinstance(candidates, list) and candidates:
                steps[key] = candidates
    for key, task in tasks.items():
        task["steps"] = [
            dict(id=_brief(s.get("id"), 72), title=_brief(s.get("title"), 135), state=_brief(s.get("state"), 32))
            for s in (steps.get(key) or []) if isinstance(s, dict)
        ]


def inspect_database(db, *, selected=None):
    with snapshot(db) as conn:
        released = _released_desktop(db)
        groups = {}
        for (body,) in conn.execute("SELECT payload FROM steward_jobs ORDER BY rowid DESC"):
            job = json.loads(body)
            groups.setdefault(job.get("project_id") or job["id"], []).append(job)
        projects = []
        for group in groups.values():
            original = group[-1]
            if selected is not None and not any(x["id"] == selected for x in group):
                continue
            config = conn.execute(
                "SELECT data FROM studio_preferences WHERE owner=?", ("project:" + original["id"],)
            ).fetchone()
            pref = json.loads(config[0]) if config else {}
            if pref.get("archived") and selected is None:
                continue
            if selected is None:
                chosen = next((x for x in group if x["status"] not in ("completed", "cancelled")), group[0])
            else:
                chosen = next(x for x in group if x["id"] == selected)
            detail = _detail(conn, chosen)
            if selected is not None:
                detail["round"] = len(group) - group.index(chosen)
                _task_outline(conn, chosen.get("run_id"), detail)
            if released and detail["status"] in ("running", "pausing"):
                detail["host_closed"] = True
            projects.append(
                dict(
                    detail,
                    title=_brief(pref.get("title") or original.get("title"), 135),
                    rounds=len(group),
                )
            )
        return projects


def overview(catalog):
    primary = dict(
        id="default", path=str(catalog.default), name="默认项目库", available=catalog.default.is_file()
    )
    libraries = [primary, *catalog.listing()["recent"]]
    projects = []
    issues = []
    for entry in libraries:
        if entry["id"] == "default" and not entry["available"]:
            continue
        try:
            if not entry["available"]:
                raise ValueError("不可用")
            items = inspect_database(entry["path"])
            projects.extend(dict(item, library=entry["id"]) for item in items)
        except (ValueError, TypeError, KeyError, OSError, sqlite3.Error, RuntimeError, AttributeError):
            issues.append(
                dict(
                    library=entry["id"],
                    title=entry["name"],
                    reason="暂时无法读取，稍后会自动刷新。" if entry["available"] else "文件已移动或不可用。",
                )
            )
    return dict(projects=projects, issues=issues, checked=time())


def live_project(catalog, query):
    """A deep link identifies one exact library and iteration, never the latest matching name."""
    uid = query.get("library")
    path = catalog.default if uid == "default" else catalog.location(uid)
    if not query.get("job"):
        raise ValueError("请选择要查看的轮次。")
    rows = inspect_database(path, selected=query["job"])
    if not rows:
        raise ValueError("未找到这一轮的记录。")
    return dict(project=dict(rows[0], library=uid), checked=time())


def live_history(catalog, query):
    """Read an existing job's log. Never mount an active workspace from the monitor."""
    from threading import RLock
    from types import SimpleNamespace

    from ..cli_registry import SUPPORTED, event_paths
    from .history import summary
    from .portal import transcript

    uid = query.get("library")
    database = catalog.default if uid == "default" else catalog.location(uid)
    with snapshot(database) as conn:
        item = conn.execute("SELECT payload FROM steward_jobs WHERE id=?", (query.get("job"),)).fetchone()
        if not item:
            raise ValueError("未找到此项目")
        job = json.loads(item[0])
        if query.get("stream") == "trace":
            from .trace import listing

            return listing(SimpleNamespace(db=conn, _lock=RLock()), job, query)
        provider = job.get("bound_provider") or job.get("outcome_provider")
        if provider not in SUPPORTED:
            provider = "codebuddy"
        paths = event_paths(database)
        path = paths[provider]
        if path.is_symlink() or path.resolve() != path or path.parent != Path(database).parent:
            raise ValueError("工作台事件路径无效")
        store = SimpleNamespace(db=conn, _lock=RLock())
        adapter = SimpleNamespace(usage_index=SimpleNamespace(paths=paths), steward=SimpleNamespace(db=store))
        q = dict(provider=provider, scope=query.get("scope") or ("task" if job.get("run_id") else "workflow"))
        if q["scope"] == "task" and query.get("node"):
            q["node"] = query["node"]
        stats = summary(adapter, job, dict(q, layout=query.get("layout")))
        if query.get("stream") == "issues":
            return dict(stats, events=[], provider=provider)
        q.update(
            tail="1",
            stream="tools" if query.get("stream") == "tools" else "full",
            before=query.get("before"),
            after=query.get("after"),
        )
        events = transcript(adapter, job, q)
        return dict(stats, **events, provider=provider)
