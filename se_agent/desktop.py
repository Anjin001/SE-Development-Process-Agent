"""Local application server owned by a single Windows desktop process.

The desktop transport has its own per-launch credential. The default web
server, database locations and test runner are left intact.
"""

from __future__ import annotations

import os
import re
import sys
from contextlib import contextmanager
from hmac import compare_digest
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

from .cli_registry import Registry, discover
from .workbench import Handler, make_server, source_database_lock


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
        if self.command == "GET":
            path = urlsplit(self.path).path
            if path == "/native/status":
                return self.respond(200, {"busy": busy(self.server)})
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


@contextmanager
def desktop_server(profile, ticket, *, db=None, worker=None):
    if not re.fullmatch(r"[0-9a-f]{64}", ticket):
        raise ValueError("应用启动凭据无效，请重新打开工作台。")
    profile = Path(profile).resolve()
    profile.mkdir(parents=True, exist_ok=True)
    db = Path(db).resolve() if db else profile / "workbench.sqlite3"
    if db.parent != profile and not db.is_file():
        raise ValueError("选定的历史数据库不存在。")
    with source_database_lock(str(db)):
        provider = None if worker else initial_executor(db)
        server = make_server(0, str(db), worker=worker, codebuddy=provider == "codebuddy")
        try:
            server.desktop = True
            server.desktop_key = ticket
            server.RequestHandlerClass = DesktopHandler
            server.steward.output_root = profile / "Projects"
            yield server
        finally:
            server.workspace.dispatch.close()
            server.server_close()
            server.workspace.database.close()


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
    args = parser.parse_args()
    os.environ.setdefault("SE_AGENT_BROWSER", "msedge")
    os.environ.setdefault("SE_AGENT_CODEX_MODEL", "gpt-6.2-sol")
    os.environ.setdefault("SE_AGENT_CODEX_REASONING_EFFORT", "low")
    control = take_control_pipe()
    ticket = control.readline().decode("ascii").strip()
    with desktop_server(args.profile, ticket, db=args.db) as server:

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
