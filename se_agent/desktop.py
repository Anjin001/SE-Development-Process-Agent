"""Local application server owned by a single Windows desktop process.

The desktop transport has its own per-launch credential. The default web
server, database locations and test runner are left intact.
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import sys
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from hmac import compare_digest
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from .cli_registry import Registry, discover, event_paths
from .limits import MAX_JSON_BODY_BYTES
from .workbench import (
    PROTOTYPES,
    Handler,
    SourceDatabaseInUse,
    SourceDatabaseOccupied,
    make_server,
    source_database_lock,
)


def busy(server):
    if getattr(server, "hub", None) and server.hub.busy(busy):
        return True
    pipeline = server.steward
    if not pipeline.db._lock.acquire(blocking=False):
        return True
    try:
        return bool(
            pipeline.threads
            or pipeline.db.board.tool_locks
            or server.workspace.dispatch.busy
            or any(row["status"] in ("running", "pausing") for row in pipeline._all())
        )
    finally:
        pipeline.db._lock.release()


class DesktopHandler(Handler):
    def log_message(self, *args):
        # No prompt fragments or repository paths in process logs.
        pass

    def reject_library(self, code, message):
        # Windows may reset a connection with an unread POST, hiding the error
        # from the desktop. Drain only a bounded authenticated request body.
        if self.command == "POST":
            self.close_connection=True
            try:
                size=int(self.headers.get("Content-Length",0))
                if 0 < size <= MAX_JSON_BODY_BYTES:
                    self.rfile.read(size)
            except ValueError:
                pass
        return self.respond(code, {"message": message})

    def route(self):
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != host or not compare_digest(
            self.headers.get("X-SE-Desktop", "").encode(), self.server.desktop_key.encode()
        ):
            self.close_connection = True
            self.respond(403, {"message": "请从桌面应用访问此工作台。"})
            return
        path = urlsplit(self.path).path
        if path == "/native/project-preview" and not getattr(self.server, "monitor_only", False):
            from .studio.project_preview import route

            return route(self)
        if path in ("/native/progress/records", "/native/progress/project") and self.command == "GET":
            from .studio.monitor import live_history, live_project

            try:
                query = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
                read = live_project if path.endswith("/project") else live_history
                if not self.server.catalog:
                    raise ValueError("没有项目库")
                return self.respond(200, read(self.server.catalog, query))
            except (TypeError, KeyError, ValueError, OSError, RuntimeError, sqlite3.Error):
                return self.respond(400, {"message": "暂时无法读取该项目的记录。"})
        hub = getattr(self.server, "hub", None)
        if hub and path.startswith("/lib/"):
            # This handler belongs to a single request. Restore both fields for
            # HTTP keep-alive, even when the child rejects a request.
            match = re.fullmatch(r"/lib/([0-9a-f]{24})(/(?:workspace/.*|native/release/.*))", path)
            if not match:
                return self.reject_library(404, "无效的项目库地址。")
            root, original = self.server, self.path
            try:
                self.server = hub.get(match[1])
            except (ValueError, OSError):
                return self.reject_library(409, "项目库未打开，请从项目列表重新进入。")
            try:
                self.path = original[len("/lib/") + 24 :]
                return self.local_route()
            finally:
                self.server, self.path = root, original
        if hub and (path.startswith("/native/hub/") or path in ("/native/progress", "/desktop/overview")):
            return self.hub_route(hub, path)
        self.local_route()

    def hub_route(self, hub, path):
        try:
            if self.command == "GET":
                if path == "/native/hub/projects":
                    return self.respond(200, hub.cards())
                if path == "/native/progress":
                    from .studio.monitor import overview

                    return self.respond(200, overview(hub.catalog))
                if path == "/desktop/overview":
                    page = (PROTOTYPES / "studio" / "monitor.html").read_bytes()
                    return self.respond(200, page, "text/html; charset=utf-8")
                m = re.fullmatch(r"/native/hub/usage/([a-f0-9]{24})/([a-f0-9]{32})", path)
                if m:
                    return self.respond(200, hub.report(m[1], m[2]))
            if self.command == "POST":
                if path == "/native/hub/attach":
                    token = hashlib.sha256(("choose:" + self.server.desktop_key).encode("ascii")).hexdigest()
                    if not compare_digest(self.headers.get("X-SE-Chooser", "").encode(), token.encode()):
                        self.close_connection = True
                        return self.reject_library(403, "请从桌面工作台选择本机数据库。")
                    return self.respond(200, hub.attach(self.body()["path"]))
                self.require_local_json()
                m = re.fullmatch(r"/native/hub/(activate|forget)/([a-f0-9]{24})", path)
                if m:
                    self.body()
                    if m[1] == "forget":
                        return self.respond(200, hub.forget(m[2], busy))
                    child = hub.activate(m[2])
                    return self.respond(200, dict(id=m[2], backed_up=bool(child.backup_path)))
            self.close_connection = True
            return self.reject_library(404, "无效的项目库操作。")
        except SourceDatabaseOccupied:
            return self.respond(
                409,
                {
                    "code": "occupied",
                    "message": "这个项目库已在其他进程中打开。可直接查看实时进度，原进程退出后再连接即可编辑。",
                },
            )
        except PermissionError:
            return self.respond(403, {"message": "请从当前桌面工作台操作。"})
        except (ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error, OSError) as exc:
            message = (
                str(exc)
                if isinstance(exc, ValueError) and str(exc).startswith(("请", "未", "历史", "工作", "这个"))
                else "暂时无法打开项目库，请检查数据库文件和本机环境。"
            )
            return self.respond(400, {"message": message})

    def local_route(self):
        monitor = getattr(self.server, "monitor_only", False)
        path = urlsplit(self.path).path
        if monitor:
            if self.command != "GET":
                self.close_connection = True
                return self.respond(405, {"message": "进度总览只读。"})
            if path == "/desktop":
                html = (PROTOTYPES / "studio" / "monitor.html").read_bytes()
                if getattr(self.server, "occupied", False):
                    html = html.replace(b"<body>", b'<body data-occupied="true">', 1)
                return self.respond(200, html, "text/html; charset=utf-8")
            if path == "/native/progress":
                from .studio.monitor import overview

                return self.respond(200, overview(self.server.catalog))
            if not (
                path
                in {
                    "/native/status",
                    "/desktop/monitor.js",
                    "/desktop/monitor.css",
                    "/desktop/reader.css",
                    "/desktop/details.css",
                    "/desktop/highlight.js",
                    "/desktop/dialogue.js",
                    "/desktop/incidents.js",
                    "/desktop/trace.js",
                    "/desktop/trace.css",
                    "/desktop/watchlog.js",
                    "/desktop/live-project.js",
                    "/desktop/visual.js",
                    "/desktop/skin.css",
                    "/desktop/mark.svg",
                }
                or path.startswith("/native/library/")
            ):
                return self.respond(404, {"message": "请进入项目工作台操作。"})
        if self.command == "GET":
            if path == "/native/status":
                return self.respond(200, {"busy": False if monitor else busy(self.server)})
            if path.startswith("/native/library/") and self.server.catalog:
                try:
                    location = self.server.catalog.location(path[len("/native/library/") :])
                except ValueError as exc:
                    return self.respond(404, {"message": str(exc)})
                return self.respond(200, {"database": location})
            if path.startswith("/native/release/"):
                ref = re.fullmatch(r"/native/release/([a-f0-9]{32})/([a-f0-9]{16})", path)
                if ref:
                    pid, uid = ref.groups()
                    with self.server.steward.db._lock:
                        matches = self.server.workspace.delivery.releases(pid)
                    for entry in matches:
                        if entry.get("release_id") == uid and entry.get("release_directory"):
                            target = Path(entry["release_directory"])
                            if (
                                target.is_absolute()
                                and not target.drive.startswith("\\\\")
                                and target.is_dir()
                            ):
                                return self.respond(200, {"directory": str(target.resolve())})
                return self.respond(404, {"message": "交付目录已移动或不存在。"})
        if path == "/workspace/iteration-source" and self.command == "POST":
            from .studio.incoming import route

            return route(self)
        super().route()


def initial_executor(db):
    registry = Registry(db)
    # A first launch may detect CodeBuddy. No probe or signed-in model call
    # occurs on startup, and a user-selected executable is never replaced.
    if registry.state.get("default"):
        return None
    return "codebuddy" if discover("codebuddy", registry.state.get("codebuddy", "")) else None


def _storage_root(home):
    """An optional local data drive for new workspaces, recovery copies and scratch files."""
    import json
    from .contracts import InvalidState
    from .studio.preview_cache import local_path

    try:
        settings = local_path(Path(home).resolve() / "workbench-storage.json")
        directory = json.loads(settings.read_text("utf-8-sig"))["directory"]
        root = local_path(Path(directory))
        if root.is_dir() and root.parent != root:
            return root
    except (OSError, ValueError, TypeError, RuntimeError, KeyError, InvalidState):
        pass
    return None


def _desktop_temp(home):
    """Scope temporary files to the desktop process and its children."""
    import tempfile
    from .contracts import InvalidState
    from .studio.preview_cache import local_path

    root = _storage_root(home)
    if root:
        try:
            folder = local_path(root / "Temp")
            folder.mkdir(exist_ok=True)
            with tempfile.TemporaryFile(dir=folder):
                pass
        except (OSError, RuntimeError, InvalidState):
            return
        tempfile.tempdir = str(folder)
        os.environ.update(TMP=str(folder), TEMP=str(folder), TMPDIR=str(folder))


def protect_library(database, profile):
    """Take consistent DB backups before schema migration or recovery on a user-picked library."""
    if not database.is_file() or database.drive.startswith("\\\\"):
        raise ValueError("请选择本机已有的工作台数据库。")
    # A launcher may place this one recovery copy next to the chosen library.
    # No path is accepted from the renderer or inherited by a task.
    from .studio.libraries import identity

    if os.environ.get("SE_AGENT_LOCAL_BACKUP_ONCE") == identity(database):
        os.environ.pop("SE_AGENT_LOCAL_BACKUP_ONCE", None)
        profile = database.parent / ".se-agent-recovery"
        destination = profile / "Backups"
        if destination.resolve() != destination:
            raise ValueError("项目库旁的备份目录指向了其他位置，请检查后重试。")
    folder = (
        profile / "Backups" / (datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8])
    )
    try:
        sources = [database]
        for companion in event_paths(database).values():
            if companion.is_file() and not companion.is_symlink() and companion.resolve() == companion:
                sources.append(companion)
        for source in sources:
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=5)) as original:
                if source == database:
                    structure = {col[1] for col in original.execute("PRAGMA table_info(steward_jobs)")}
                    if not {"id", "payload"}.issubset(structure):
                        raise ValueError(
                            "没有找到项目记录。请选择原工作台的主数据库，通常为 workbench.sqlite3。"
                        )
                folder.mkdir(parents=True, exist_ok=True)
                with closing(sqlite3.connect(folder / source.name)) as snapshot:
                    original.backup(snapshot)
                    if snapshot.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        raise ValueError("备份核对未通过，未打开历史库。")
        return folder
    except (sqlite3.Error, OSError) as exc:
        raise ValueError("历史库备份失败，未启动项目。请检查所选文件和可用磁盘空间。") from exc


@contextmanager
def desktop_server(profile, ticket, *, db=None, worker=None, protect=False, library_home=None, preview_index=None):
    if not re.fullmatch(r"[0-9a-f]{64}", ticket):
        raise ValueError("应用启动凭据无效，请重新打开工作台。")
    profile = Path(profile).resolve()
    profile.mkdir(parents=True, exist_ok=True)
    external = bool(db)
    db = Path(db).resolve() if db else profile / "workbench.sqlite3"
    if protect and not external:
        raise ValueError("请指定要打开的历史数据库。")
    if db.parent != profile and not db.is_file():
        raise ValueError("选定的历史数据库不存在。")
    # Keep database identity and existing repository bindings independent of storage preferences.
    data = profile
    storage = _storage_root(library_home or profile)
    if storage:
        from .studio.libraries import identity
        from .studio.preview_cache import local_path

        data = local_path(storage / identity(db))
        local_path(data / "Projects")
        local_path(data / "Backups")
    with source_database_lock(str(db)):
        backup = protect_library(db, data) if protect else None
        provider = None if worker else initial_executor(db)
        server = make_server(0, str(db), worker=worker, codebuddy=provider == "codebuddy")
        try:
            server.desktop = True
            server.desktop_key = ticket
            server.database_title = db.name if external else ""
            server.backup_path = str(backup) if backup else ""
            server.RequestHandlerClass = DesktopHandler
            server.steward.output_root = data / "Projects"
            server.catalog = None
            server.hub = None
            if library_home:
                from .studio.libraries import Catalog, display_name
                from .studio.portal import library

                server.catalog = Catalog(library_home, db, preview_index=preview_index)
                if not external and server.catalog.default == db:
                    from .studio.hub import LibraryHub

                    def mount(destination, path):
                        return desktop_server(
                            destination,
                            ticket,
                            db=path,
                            protect=True,
                            library_home=library_home,
                            preview_index=preview_index,
                            worker=worker,
                        )

                    server.hub = LibraryHub(server, mount)
                if external and protect:
                    try:
                        server.catalog.remember(db, display_name(db, library(server.steward)))
                    except (OSError, ValueError, sqlite3.Error, TypeError, KeyError):
                        server.catalog_notice = "本次未能记住项目库位置，仍可正常工作。"
            from .studio.incoming import Incoming
            from .studio.project_preview import ProjectPreviews

            server.previews = ProjectPreviews(library_home or profile, db, server.catalog)
            server.steward.incoming = Incoming()
            try:
                yield server
            finally:
                server.steward.incoming.close()
                server.previews.close()
        finally:
            if getattr(server, "hub", None):
                server.hub.close()
            server.workspace.dispatch.close()
            server.server_close()
            server.workspace.database.close()


@contextmanager
def monitor_server(home, ticket, *, preview_index=None):
    from .studio.libraries import Catalog

    if not re.fullmatch(r"[0-9a-f]{64}", ticket):
        raise ValueError("进度总览启动凭据无效。")
    with ThreadingHTTPServer(("127.0.0.1", 0), DesktopHandler) as server:
        server.desktop_key = ticket
        server.monitor_only = True
        server.catalog = Catalog(home, Path(home) / "workbench.sqlite3", preview_index=preview_index)
        yield server


@contextmanager
def desktop_or_viewer(profile, ticket, *, library_home, preview_index=None, **options):
    """Only a desktop launch can fall back to a reader. Mounts, CLI and checks still require ownership."""
    with ExitStack() as stack:
        try:
            server = stack.enter_context(desktop_server(
                profile, ticket, library_home=library_home, preview_index=preview_index, **options
            ))
        except SourceDatabaseOccupied:
            database = Path(options["db"]).resolve() if options.get("db") else Path(profile).resolve() / "workbench.sqlite3"
            if not library_home or database != Path(library_home).resolve() / "workbench.sqlite3" or not database.is_file():
                raise
            server = stack.enter_context(monitor_server(library_home, ticket, preview_index=preview_index))
            server.occupied = True
        yield server


def take_control_pipe():
    """Keep the desktop stop signal separate from stdin inherited by Git and build tools.

    On Windows a read pending on the host pipe can keep the child command from
    completing even when the command never explicitly reads stdin.
    """
    fd = sys.stdin.fileno()
    control = os.fdopen(os.dup(fd), "rb", buffering=0)
    try:
        with open(os.devnull, "rb") as empty:
            # Child processes must be able to read EOF from the null device.
            # Closing fd 0 on exec would instead leave sys.stdin as None on POSIX.
            # The original control pipe is the non-inheritable duplicate above.
            os.dup2(empty.fileno(), fd, inheritable=True)
    except BaseException:
        control.close()
        raise
    return control


def main(*, preview_index=None):
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", required=True)
    parser.add_argument("--db")
    parser.add_argument("--library-home")
    parser.add_argument("--monitor", action="store_true")
    parser.add_argument("--verify-runtime", action="store_true")
    parser.add_argument("--protect", action="store_true")
    args = parser.parse_args()
    if not args.monitor:
        _desktop_temp(args.library_home or args.profile)
    os.environ.setdefault("SE_AGENT_BROWSER", "msedge")
    os.environ.setdefault("SE_AGENT_CODEX_MODEL", "gpt-6.2-sol")
    os.environ.setdefault("SE_AGENT_CODEX_REASONING_EFFORT", "low")
    control = take_control_pipe()
    ticket = control.readline().decode("ascii").strip()
    if args.monitor:
        if not args.library_home or args.db or args.protect or args.verify_runtime:
            raise ValueError("进度总览不接受项目数据库参数。")
        service = monitor_server(args.library_home, ticket, preview_index=preview_index)
    else:
        factory = desktop_server if args.verify_runtime else desktop_or_viewer
        service = factory(
            args.profile, ticket, db=args.db, protect=args.protect, library_home=args.library_home,
            preview_index=preview_index,
        )
    with service as server:
        if args.verify_runtime:
            import json

            from .studio.doctor import local_check

            report = local_check()
            (Path(args.profile) / "runtime-check.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
            )
            if not report["ready"]:
                raise RuntimeError("本机运行环境检查未通过，请查看 runtime-check.json。")

        def watch():
            # A normal exit sends a single stop line. Losing the parent pipe
            # closes the local listener as well. A subsequent launch recovers
            # eligible jobs from the transactional checkpoints.
            try:
                control.readline()
            finally:
                control.close()
                server.shutdown()

        Thread(target=watch, daemon=True).start()
        print("READY " + str(server.server_port), flush=True)
        server.serve_forever(poll_interval=0.2)


if __name__ == "__main__":
    main()
