"""Version-bound, read-only project discovery and opt-in desktop preview sessions."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile

from ..contracts import DomainError, InvalidReference, InvalidState
from ..outcome.protocol import file_sha256, redact
from . import preview_runtime as runtime
from .libraries import identity
from .monitor import snapshot
from .preview_cache import Package, local_path, prepare, safe_name
from .preview_sources import LOCAL_TYPES, candidates, find_entries, released


def project_record(db, job, release):
    if not isinstance(job, str) or not re.fullmatch(r"[a-f0-9]{32}", job):
        raise InvalidReference("请从项目卡片进入预览。")
    if not isinstance(release, str) or (release and not re.fullmatch(r"[a-f0-9]{16}", release)):
        raise InvalidReference("请选择有效的发布版本。")
    with snapshot(db) as conn:
        conn.row_factory = sqlite3.Row
        record = conn.execute("SELECT payload FROM steward_jobs WHERE id=?", (job,)).fetchone()
        if not record:
            raise InvalidReference("当前项目库里没有这一轮记录。")
        row = json.loads(record[0])
        if row.get("id") != job:
            raise InvalidReference("项目记录与卡片不一致。")
        receipt = released(conn, row, release)
    return row, receipt


def _write(path, data):
    local_path(path.parent).mkdir(parents=True, exist_ok=True)
    temp = path.with_name(uuid4().hex + ".tmp")
    try:
        with temp.open("x", encoding="utf8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
        temp.replace(local_path(path))
    finally:
        temp.unlink(missing_ok=True)


def _cache_root(home):
    """A per-profile offline drive can hold large previews without moving the library."""
    configured = os.getenv("SE_AGENT_PREVIEW_DIR")
    location = home / "location.json"
    if not configured and location.is_file():
        try:
            configured = json.loads(local_path(location).read_text("utf8"))["directory"]
            if not isinstance(configured, str) or not Path(configured).is_absolute():
                configured = None
        except (InvalidState, KeyError, TypeError, OSError, ValueError):
            configured = None
    return Path(configured) if configured else home / "Cache"


class ProjectPreviews:
    """Scope previews by database, job and release, even before a library is mounted."""

    def __init__(self, home, database, catalog=None, cache=None):
        self.home = Path(home).resolve() / "ProjectPreviews"
        self.database = Path(database).resolve()
        self.catalog = catalog
        self.cache = Path(cache) if cache else _cache_root(self.home)
        self._active = {}
        self._lock = threading.RLock()
        self._closed = False

    def close(self):
        with self._lock:
            self._closed = True
            for running in self._active.values():
                running.stop()
            self._active.clear()

    def _database(self, body):
        uid = body.get("library") or ""
        if not isinstance(uid, str) or (uid and (not self.catalog or not re.fullmatch("[0-9a-f]{24}", uid))):
            raise InvalidReference("无效的项目库。")
        return Path(self.catalog.location(uid)) if uid else self.database

    def _link(self, db, job, version):
        scope = hashlib.sha256(f"{identity(db)}:{job}:{version}".encode()).hexdigest()[:24]
        path = local_path(self.home / "Links" / (scope + ".json"))
        saved = {}
        source = path
        index = getattr(self.catalog, "preview_index", None)
        if index and not source.exists():
            source = local_path(index / "ProjectPreviews" / "Links" / path.name)
        if source.is_file() and source.stat().st_size < 65536:
            saved = json.loads(source.read_text("utf8"))
        return scope, path, saved

    def _context(self, body):
        db = self._database(body)
        job = body.get("job")
        release = body.get("release") or ""
        row, receipt = project_record(db, job, release)
        version = receipt["release_id"] if receipt else "draft"
        return (*self._link(db, job, version), row, receipt)

    def versions(self, body):
        """Lightweight metadata only. Do not hash or extract packages on list refresh."""
        db = self._database(body)
        selected, _ = project_record(db, body.get("job"), body.get("release") or "")
        project = selected.get("project_id")
        versions = []
        with snapshot(db) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for saved_job in conn.execute("SELECT payload FROM steward_jobs ORDER BY rowid DESC"):
                row = json.loads(saved_job[0])
                if row["id"] != selected["id"] and (not project or row.get("project_id") != project):
                    continue
                records = {}
                for table in ("release_receipts", "workspace_releases"):
                    if not project or not row.get("run_id") or table not in tables:
                        continue
                    for raw in conn.execute(
                        f"SELECT payload FROM {table} WHERE project_id=? AND run_id=? ORDER BY rowid DESC",
                        (project, row["run_id"]),
                    ):
                        r = json.loads(raw[0])
                        if r.get("release_directory") and re.fullmatch(
                            "[a-f0-9]{16}", r.get("release_id", "")
                        ):
                            records.setdefault(r["release_id"], r)
                for version, receipt in (records or {"": {}}).items():
                    _, _, saved = self._link(db, row["id"], version or "draft")
                    local = saved.get("local")
                    common = dict(
                        job=row["id"],
                        phase=row.get("phase", 1),
                        status=row["status"],
                        created=row.get("created"),
                        goal=redact(str(row.get("title") or ""))[:160],
                        release=version,
                        commit=receipt.get("git_commit", "")[:9],
                    )
                    if local:
                        versions.append(
                            dict(
                                **common,
                                kind="local",
                                label=Path(local["path"]).name,
                                note=local.get("note", ""),
                            )
                        )
                    if version or not local:
                        versions.append(dict(**common, kind="release" if version else "pending"))
        versions.sort(key=lambda v: v["phase"], reverse=True)
        return dict(versions=versions)

    @staticmethod
    def _options(receipt, saved, *, original=False):
        link = saved.get("local")
        if link and not original:
            path = local_path(link["path"])
            if path.suffix.lower() not in LOCAL_TYPES:
                raise InvalidState("此本机入口类型暂不受支持。")
            return find_entries(Package(path, safe_name(path.name), link["sha"], "local"))
        return candidates(receipt)

    def bind(self, body, file, *, note=""):
        """Called exclusively by the authenticated native file picker or local setup."""
        with self._lock:
            _, path, saved, _, _ = self._context(body)
            selected = local_path(file)
            if selected.suffix.lower() not in LOCAL_TYPES or not selected.is_file():
                raise InvalidReference("请选本机的 EXE、ZIP、HTML 或 PDF 文件。")
            saved["local"] = dict(path=str(selected), sha=file_sha256(selected), note=str(note)[:400])
            options = self._options(None, saved)
            if not options:
                raise InvalidState("此文件没有可预览的入口。")
            saved.pop("local_selected", None)
            _write(path, saved)
            return dict(ok=True)

    def match_delivery(self, body, file):
        """Label a previously exported package only if it matches a recorded product."""
        with self._lock:
            _, path, saved, _, receipt = self._context(body)
            digest = file_sha256(local_path(file))
            if not any(v.package.sha == digest for v in candidates(receipt)):
                raise InvalidState("此文件与这一版的交付记录不一致。")
            saved["exported"] = digest
            _write(path, saved)

    def handle(self, body):
        with self._lock:
            if self._closed:
                raise InvalidState("工作台正在退出。")
            op = body.get("op")
            if op == "versions":
                return self.versions(body)
            scope, path, saved, row, receipt = self._context(body)
            if op == "unlink":
                saved.pop("local", None)
                saved.pop("local_selected", None)
                _write(path, saved)
                return dict(ok=True)
            if op == "status":
                item = self._active.get((scope, body.get("entry")))
                return dict(ok=True, running=bool(item and item.alive()),
                            observation=item.status() if item else dict(state="closed", message="没有正在跟踪的预览进程。"))
            if op == "stop":
                key = (scope, body.get("entry"))
                item = self._active.get(key)
                if item and item.url:
                    item.stop()
                    self._active.pop(key, None)
                return dict(ok=True)
            if op not in ("inspect", "open", "folder"):
                raise InvalidReference("无法识别这个预览操作。")
            original = body.get("original") is True
            link = saved.get("local") if not original else None
            selection = "local_selected" if link else "selected"
            meta = dict(
                job=row["id"],
                phase=row.get("phase", 1),
                title=row["title"][:120],
                release=(receipt or {}).get("release_id"),
                local=bool(link),
                note=(link or {}).get("note", ""),
                choices=[],
            )
            try:
                entries = self._options(receipt, saved, original=original)
            except (InvalidState, OSError, BadZipFile) as exc:
                if op != "inspect":
                    raise
                meta["issue"] = (
                    str(exc) if isinstance(exc, InvalidState) else "无法读取成品，请核对文件位置或重选入口。"
                )
                return meta
            if op == "inspect":
                for entry in entries:
                    running = self._active.get((scope, entry.id))
                    meta["choices"].append(
                        dict(
                            **entry.summary(),
                            preferred=saved.get(selection) == entry.id,
                            matched=not link and saved.get("exported") == entry.package.sha,
                            running=bool(running and running.alive()),
                        )
                    )
                return meta
            entry = next((e for e in entries if e.id == body.get("entry")), None)
            if not entry:
                raise InvalidState("预览入口已更新，请重新选择。")
            key = scope, entry.id
            running = self._active.get(key)
            if running and not running.alive():
                self._active.pop(key)
                running = None
            if op == "folder":
                directory, _, reused = prepare(self.cache / scope, entry.package, inspect_folder=True)
                runtime.open_external(directory)
                return dict(ok=True, reused=reused)
            if (
                entry.kind in ("app", "server")
                and saved.get(selection) != entry.id
                and body.get("confirm") is not True
            ):
                raise InvalidState("首次运行这个版本前，请确认程序和来源。")
            already_open = reused = running is not None
            ports = saved.get("page_ports") or {}
            port = ports.get(entry.id, 0) if isinstance(ports, dict) else 0
            if type(port) is not int or not 1024 <= port <= 65535:
                port = 0
            if not running:
                directory, names, reused = prepare(self.cache / scope, entry.package)
                result = runtime.launch(entry, directory, names, port=port)
                if isinstance(result, dict):
                    return dict(ok=True, guide=result, reused=reused)
                running = result
                if running:
                    self._active[key] = running
            if running and running.url:
                runtime.open_external(running.url)
            # A static site's browser data belongs to its origin. Keep the first
            # port for this exact entry even if a temporary fallback was needed.
            bound = running.server.server_port if running and running.server else 0
            if bound and not port:
                saved["page_ports"] = {**(ports if isinstance(ports, dict) else {}), entry.id: bound}
            if saved.get(selection) != entry.id or (bound and not port):
                saved[selection] = entry.id
                _write(path, saved)
            return dict(
                ok=True,
                reused=reused,
                temporary_port=bool(bound and port and bound != port),
                running=bool(running and running.alive()),
                observation=running.status() if running else None,
                already_open=bool(running and not running.url and already_open),
                url=running.url if running else "",
            )


def route(handler):
    """No generic browser route and no arbitrary path or command from the renderer."""
    server = handler.server
    try:
        if handler.command != "POST":
            return handler.respond(405, {"message": "请从桌面项目卡片进入预览。"})
        chooser = handler.headers.get("X-SE-Chooser", "")
        if chooser:
            from hmac import compare_digest

            token = hashlib.sha256(("choose:" + server.desktop_key).encode("ascii")).hexdigest()
            if not compare_digest(chooser.encode(), token.encode()):
                return handler.reject_library(403, "请使用本机文件选择窗口。")
        else:
            handler.require_local_json()
        body = handler.body()
        if not isinstance(body, dict):
            raise InvalidReference("无效的预览请求。")
        if chooser:
            result = server.previews.bind(body, body["path"])
        else:
            result = server.previews.handle(body)
        handler.respond(200, result)
    except (DomainError, PermissionError) as exc:
        handler.problem(exc)
    except (BadZipFile, NotImplementedError, RuntimeError):
        handler.problem(InvalidState("无法展开此交付包。请确认文件完整，或选择已解压的程序。"))
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, AttributeError):
        handler.problem(InvalidState("未能打开预览，请检查所在磁盘、项目库和成品位置。"))
