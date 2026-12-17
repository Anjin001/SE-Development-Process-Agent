"""Local application server owned by a single Windows desktop process.

The desktop transport has its own per-launch credential. The default web
server, database locations and test runner are left intact.
"""

from __future__ import annotations

import os
import re
import sqlite3
import sys
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hmac import compare_digest
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit
from uuid import uuid4

from .cli_registry import Registry, discover
from .workbench import PROTOTYPES, Handler, make_server, source_database_lock


def busy(server):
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

    def route(self):
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != host or not compare_digest(
            self.headers.get("X-SE-Desktop", "").encode(), self.server.desktop_key.encode()
        ):
            self.close_connection = True
            self.respond(403, {"message": "请从桌面应用访问此工作台。"})
            return
        monitor = getattr(self.server, "monitor_only", False)
        path = urlsplit(self.path).path
        if monitor:
            if self.command != "GET":
                self.close_connection = True
                return self.respond(405, {"message": "进度总览只读。"})
            if path == "/desktop":
                html = (PROTOTYPES / "studio" / "monitor.html").read_bytes()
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
        super().route()


def initial_executor(db):
    registry = Registry(db)
    # A first launch may detect CodeBuddy. No probe or signed-in model call
    # occurs on startup, and a user-selected executable is never replaced.
    if registry.state.get("default"):
        return None
    return "codebuddy" if discover("codebuddy", registry.state.get("codebuddy", "")) else None


def protect_library(database, profile):
    """Take consistent DB backups before schema migration or recovery on a user-picked library."""
    if not database.is_file() or database.drive.startswith("\\\\"):
        raise ValueError("请选择本机已有的工作台数据库。")
    folder = (
        profile / "Backups" / (datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8])
    )
    try:
        sources = [database]
        for suffix in ("-node-cli.sqlite3", "-codex-cli.sqlite3"):
            companion = database.with_name(database.stem + suffix)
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
def desktop_server(profile, ticket, *, db=None, worker=None, protect=False, library_home=None):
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
    with source_database_lock(str(db)):
        backup = protect_library(db, profile) if protect else None
        provider = None if worker else initial_executor(db)
        server = make_server(0, str(db), worker=worker, codebuddy=provider == "codebuddy")
        try:
            server.desktop = True
            server.desktop_key = ticket
            server.database_title = db.name if external else ""
            server.backup_path = str(backup) if backup else ""
            server.RequestHandlerClass = DesktopHandler
            server.steward.output_root = profile / "Projects"
            server.catalog = None
            if library_home:
                from .studio.libraries import Catalog, display_name
                from .studio.portal import library

                server.catalog = Catalog(library_home, db)
                if external and protect:
                    try:
                        server.catalog.remember(db, display_name(db, library(server.steward)))
                    except (OSError, ValueError, sqlite3.Error, TypeError, KeyError):
                        server.catalog_notice = "本次未能记住项目库位置，仍可正常工作。"
            yield server
        finally:
            server.workspace.dispatch.close()
            server.server_close()
            server.workspace.database.close()


@contextmanager
def monitor_server(home, ticket):
    from .studio.libraries import Catalog

    if not re.fullmatch(r"[0-9a-f]{64}", ticket):
        raise ValueError("进度总览启动凭据无效。")
    with ThreadingHTTPServer(("127.0.0.1", 0), DesktopHandler) as server:
        server.desktop_key = ticket
        server.monitor_only = True
        server.catalog = Catalog(home, Path(home) / "workbench.sqlite3")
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


def main():
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", required=True)
    parser.add_argument("--db")
    parser.add_argument("--library-home")
    parser.add_argument("--monitor", action="store_true")
    parser.add_argument("--verify-runtime", action="store_true")
    parser.add_argument("--protect", action="store_true")
    args = parser.parse_args()
    os.environ.setdefault("SE_AGENT_BROWSER", "msedge")
    os.environ.setdefault("SE_AGENT_CODEX_MODEL", "gpt-6.2-sol")
    os.environ.setdefault("SE_AGENT_CODEX_REASONING_EFFORT", "low")
    control = take_control_pipe()
    ticket = control.readline().decode("ascii").strip()
    if args.monitor:
        if not args.library_home or args.db or args.protect or args.verify_runtime:
            raise ValueError("进度总览不接受项目数据库参数。")
        service = monitor_server(args.library_home, ticket)
    else:
        service = desktop_server(
            args.profile, ticket, db=args.db, protect=args.protect, library_home=args.library_home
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
