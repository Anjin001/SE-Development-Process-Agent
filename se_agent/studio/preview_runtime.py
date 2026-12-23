"""Desktop-initiated previews. The workbench WebView never hosts generated code."""

from __future__ import annotations

import csv
import io
import mimetypes
import os
import re
import shutil
import subprocess
import threading
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote, urlsplit

from ..contracts import InvalidState
from ..outcome.protocol import redact
from . import window_probe
from .preview_cache import local_path


@dataclass
class Running:
    kind: str
    directory: Path
    url: str = ""
    process: subprocess.Popen | None = None
    server: ThreadingHTTPServer | None = None

    def alive(self):
        return self.server is not None or (self.process is not None and self.process.poll() is None)

    def status(self):
        if self.kind == "app":
            return window_probe.status(self.process)
        return dict(state="listening" if self.alive() else "closed",
                    message="本地服务已启动，页面能否正常使用请在浏览器中查看。" if self.alive() else "本地服务已停止。")

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        if self.kind == "server" and self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)


def open_external(target):
    if hasattr(os, "startfile"):
        os.startfile(str(target))
    elif not webbrowser.open(target.as_uri() if isinstance(target, Path) else target):
        raise InvalidState("未找到系统默认浏览器，请检查本机的打开方式。")


def static_site(folder, name, names, port=0):
    # Only files shipped with this page. No browser request can select an OS path.
    prefix = PurePosixPath(name).parent
    allowed = {
        "/" + str(PurePosixPath(n).relative_to(prefix)): folder / n
        for n in names
        if PurePosixPath(n).is_relative_to(prefix)
    }
    first = "/" + PurePosixPath(name).name

    class Page(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                return self.send_error(403)
            try:
                path = unquote(urlsplit(self.path).path)
                file = allowed.get(first if path == "/" else path)
                if not file or not local_path(file).is_file():
                    return self.send_error(404)
                stream = file.open("rb")
            except (OSError, ValueError, InvalidState):
                return self.send_error(404)
            with stream:
                mime = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
                if file.suffix.lower() in (".mjs", ".js"):
                    mime = "text/javascript"
                if mime.startswith("text/"):
                    mime += "; charset=utf-8"
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(os.fstat(stream.fileno()).st_size))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                if self.command == "GET":
                    try:
                        shutil.copyfileobj(stream, self.wfile)
                    except (ConnectionError, OSError):
                        pass

    class PreviewServer(ThreadingHTTPServer):
        # SO_REUSEADDR can let a second listener take over a port on Windows.
        allow_reuse_address = os.name != "nt"

    try:
        server = PreviewServer(("127.0.0.1", port), Page)
    except OSError:
        if not port:
            raise
        server = PreviewServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True).start()
    return Running("page", folder, f"http://127.0.0.1:{server.server_port}{quote(first)}", server=server)


def _environment():
    # Do not forward provider tokens or user-configured Node and Python hooks.
    keep = {
        "SYSTEMROOT",
        "WINDIR",
        "PATH",
        "TEMP",
        "TMP",
        "APPDATA",
        "LOCALAPPDATA",
        "USERPROFILE",
        "HOME",
        "HOMEPATH",
        "HOMEDRIVE",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMDATA",
        "COMMONPROGRAMFILES",
        "LANG",
        "LC_ALL",
        "PATHEXT",
        "SYSTEMDRIVE",
        "COMSPEC",
        "USERNAME",
    }
    return {k: v for k, v in os.environ.items() if k.upper() in keep}


def _child(args, folder, server=False):
    common = dict(cwd=folder, env=_environment(), close_fds=True, shell=False)
    if not server:
        # A console product can print its URL and rely on Ctrl+C to shut down.
        # Give it its own console and normal streams. GUI products use their own window.
        return subprocess.Popen(args, **common, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
    return subprocess.Popen(
        args,
        **common,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def node_site(folder, path, *, timeout=15):
    node = shutil.which("node")
    if not node:
        raise InvalidState("此版本需要 Node.js。请安装项目要求的版本后重启工作台，或选择已打包的成品。")
    loader = Path(__file__).with_name("preview_node.js").resolve()
    process = _child([node, "--require", str(loader), str(path)], folder, server=True)
    result = Running("server", folder, process=process)
    ready = threading.Event()
    errors = []

    def drain():
        with process.stdout as stream:
            for line in iter(lambda: stream.readline(8192), b""):
                match = re.fullmatch(rb"SE_AGENT_PREVIEW_PORT=([1-9][0-9]{0,4})", line.strip())
                if match and not result.url and int(match[1]) <= 65535:
                    result.url = f"http://127.0.0.1:{int(match[1])}/"
                    ready.set()
                elif not result.url and len(errors) < 4:
                    errors.append(line.decode("utf8", "replace").strip()[:140])
        ready.set()

    threading.Thread(target=drain, daemon=True).start()
    if not ready.wait(timeout) or not result.url or not result.alive():
        result.stop()
        detail = next((s for s in errors if "Error" in s or "失败" in s), "")
        raise InvalidState("未能启动本地网页服务。请检查 Node.js 版本、依赖或入口文件。" + redact(detail))
    return result


def guide(folder, names, entry):
    """Give non-GUI tools a legible first screen without inferring or running shell commands."""
    text, tables = "", []
    if entry:
        with local_path(folder / entry).open("rb") as stream:
            text = redact(stream.read(65536).decode("utf-8-sig", "replace"))
    for name in sorted(names):
        if len(tables) >= 8:
            break
        if not name.lower().endswith(".csv") or not any(
            part.lower() in ("examples", "samples", "示例") for part in name.split("/")[:-1]
        ):
            continue
        try:
            with local_path(folder / name).open("rb") as source:
                raw = source.read(32768).decode("utf-8-sig", "replace")
            rows = []
            for row in csv.reader(io.StringIO(raw)):
                if len(rows) >= 10:
                    break
                rows.append([redact(cell[:160]) for cell in row[:12]])
            if rows:
                tables.append(dict(name=name, rows=rows))
        except (OSError, csv.Error, UnicodeError):
            continue
    return dict(text=text, examples=tables, files=names[:60])


def launch(entry, directory, names, *, port=0):
    path = local_path(directory / entry.file)
    kind = entry.kind
    if kind == "guide":
        return guide(directory, names, entry.file)
    if kind == "page" and not entry.package.direct:
        return static_site(directory, entry.file, names, port)
    if kind == "server":
        return node_site(directory, path)
    if kind == "app":
        if os.name != "nt":
            raise InvalidState("此成品是 Windows 程序，请在 Windows 工作台预览。")
        child = _child([str(path)], path.parent)
        try:
            code = child.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            return Running(kind, directory, process=child)
        if code:
            raise InvalidState(f"程序启动后退出（代码 {code}）。请检查同目录运行库和依赖。")
        return Running(kind, directory, process=child)
    if kind == "pdf" or (kind == "page" and entry.package.direct):
        open_external(path)
        return None
    raise InvalidState("暂不支持这种入口。请重新选择成品。")
