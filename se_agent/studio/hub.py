"""One desktop window. Project cards are read-only until their workspace is opened."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import ExitStack
from pathlib import Path
from threading import RLock
from types import SimpleNamespace

from ..outcome.protocol import redact
from . import usage
from .libraries import display_name, identity
from .monitor import snapshot
from .portal import project_cards


def stored_cards(path):
    with snapshot(path) as conn:
        conn.row_factory = sqlite3.Row
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "steward_jobs" not in tables:
            raise ValueError("请选择工作台主数据库 workbench.sqlite3。")
        jobs = [
            json.loads(row[0]) for row in conn.execute("SELECT payload FROM steward_jobs ORDER BY rowid DESC")
        ]

        def preference(owner):
            if "studio_preferences" not in tables:
                return {}
            record = conn.execute("SELECT data FROM studio_preferences WHERE owner=?", (owner,)).fetchone()
            return json.loads(record[0]) if record else {}

        return redact(project_cards(conn, jobs, preference))


class LibraryHub:
    """Keep the default workspace and opened libraries alive, never switch a global DB."""

    def __init__(self, owner, mount):
        self.owner = owner
        self.catalog = owner.catalog
        self.mount = mount
        self.active = {}
        self.indexes = {}
        self.lock = RLock()
        self.contexts = ExitStack()
        self.closed = False

    def attach(self, file):
        """Only the native chooser can provide a new path."""
        path = Path(file)
        if not path.is_absolute() or path.drive.startswith("\\\\") or not path.is_file():
            raise ValueError("请选择本机已有的主数据库。")
        path = path.resolve(strict=True)
        if path == self.catalog.default:
            return {"id": ""}
        cards = stored_cards(path)
        self.catalog.remember(path, display_name(path, cards))
        return dict(id=identity(path), projects=len(cards))

    def cards(self):
        projects, issues = [], []
        for entry in self.catalog.listing()["recent"]:
            uid = entry["id"]
            try:
                if not entry["available"]:
                    raise ValueError()
                rows = stored_cards(entry["path"])
                projects.extend(dict(item, library=uid, library_name=entry["name"]) for item in rows)
            except (OSError, sqlite3.Error, KeyError, ValueError, AttributeError, TypeError, RuntimeError):
                issues.append(dict(id=uid, title=entry["name"], missing=not entry["available"]))
        return dict(projects=projects, issues=issues)

    def report(self, uid, job):
        # Viewing costs must never restore jobs, start a CLI or write to a library.
        db = Path(self.catalog.location(uid))
        with snapshot(db) as conn:
            conn.row_factory = sqlite3.Row
            if not conn.execute("SELECT 1 FROM steward_jobs WHERE id=?", (job,)).fetchone():
                raise ValueError("该项目不属于这个项目库。")
            with self.lock:
                if uid not in self.indexes:
                    self.indexes[uid] = usage.UsageIndex(
                        {
                            provider: db.with_name(db.stem + suffix)
                            for provider, suffix in (
                                ("codebuddy", "-node-cli.sqlite3"),
                                ("codex", "-codex-cli.sqlite3"),
                            )
                        }
                    )
                index = self.indexes[uid]
            return usage.report(SimpleNamespace(db=conn, _lock=RLock()), index, job)

    def activate(self, uid):
        with self.lock:
            if self.closed:
                raise ValueError("工作台正在关闭。")
            path = Path(self.catalog.location(uid))
            if uid not in self.active:
                key = hashlib.sha256(str(path).upper().encode("utf8")).hexdigest()[:24].upper()
                home = self.catalog.home
                parent = home.parent if home.name == "Studio" and home.parent.name == "SE-Agent" else home
                profile = parent / "Libraries" / key
                secondary = self.contexts.enter_context(self.mount(profile, path))
                # The child's dispatcher stays live. All HTTP requests use the
                # single authenticated listener and re-check the actual Origin.
                secondary.server_close()
                secondary.server_port = self.owner.server_port
                self.active[uid] = secondary
            return self.active[uid]

    def get(self, uid):
        with self.lock:
            if self.closed or uid not in self.active:
                raise ValueError("请从项目列表重新进入该项目。")
            self.catalog.location(uid)
            return self.active[uid]

    def busy(self, check):
        if not self.lock.acquire(blocking=False):
            return True
        try:
            return any(check(server) for server in self.active.values())
        finally:
            self.lock.release()

    def forget(self, uid, check):
        with self.lock:
            server = self.active.get(uid)
            if server and check(server):
                raise ValueError("这个项目库仍在执行任务，暂停后可移除入口。")
            self.indexes.pop(uid, None)
            return self.catalog.forget(uid)

    def close(self):
        with self.lock:
            self.closed = True
            self.contexts.close()
            self.active.clear()
            self.indexes.clear()
