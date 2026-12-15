"""Double-click entry for the Windows portable workbench (no system Python)."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import errno
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Thread

APP = Path(__file__).resolve().parent
ROOT = APP.parent


def verify_files() -> bytes:
    manifest_bytes = (ROOT / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    for name, expected in manifest["sha256"].items():
        path = (ROOT / name).resolve()
        if (not path.is_relative_to(ROOT) or not path.is_file()
                or hashlib.sha256(path.read_bytes()).hexdigest() != expected):
            raise ValueError(f"文件缺失或校验失败：{name}。请重新解压原始 ZIP。")
    return hashlib.sha256(manifest_bytes).hexdigest().encode("ascii")


def data_directory_permission_error(folder: Path) -> ValueError:
    return ValueError(
        f"无法写入项目数据目录：{folder}。请确认当前账户有写入权限，"
        "或在解压目录用 Start.cmd --data-dir 指定另一个可写目录。"
        "做演示可用新的空目录，原数据不会被迁移。"
    )


@contextmanager
def single_instance(folder: Path, build_id: bytes, test_policy: bytes):
    """The OS releases the byte lock even if the user closes the console."""
    try:
        file = (folder / "workbench.lock").open("a+b")
    except PermissionError as error:
        raise data_directory_permission_error(folder) from error
    with file as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            lock.seek(1)
            value = lock.read(6)
            if not value.isdigit() or not 0 < int(value) <= 65535:
                raise ValueError("另一个工作台正在启动，请稍后重试。") from error
            # The first six positions remain digits so legacy launchers can still read the port.
            # A verified new launcher must not silently reuse a service from a different ZIP.
            if lock.read(65) != b"\n" + build_id:
                raise ValueError(
                    "同一数据目录已由旧版或不同版本的工作台占用，未打开旧窗口。"
                    "请在原启动窗口输入 q 并回车，再启动新包；"
                    "也可以用 --data-dir 指定独立数据目录做演示。"
                ) from error
            if lock.read(32) != test_policy:
                raise ValueError(
                    "同一数据目录的工作台已按不同的容器测试镜像设置启动，未切换设置。"
                    "请在原启动窗口输入 q 并回车后，用所需参数重新启动；"
                    "也可以用 --data-dir 指定另一个数据目录。"
                ) from error
            yield None, int(value)
            return
        lock.seek(0)
        lock.truncate(0)
        lock.write(b" ")
        lock.flush()
        yield lock, None


def open_page(port: int, no_browser: bool) -> None:
    url = f"http://127.0.0.1:{port}/"
    print(f"工作台地址：{url}", flush=True)
    if not no_browser:
        try:
            os.startfile(url)
        except OSError:
            print("浏览器没有自动打开，请复制上面的地址访问。")


def serve(folder: Path, port: int, no_browser: bool, lock, build_id: bytes, test_policy: bytes) -> None:
    sys.path.insert(0, str(APP))
    from se_agent.workbench import Handler, make_server

    class ConsoleHandler(Handler):
        def log_request(self, code="-", size="-"):
            # Keep the URL visible; never dump requests or project IDs to the console.
            if isinstance(code, int) and code >= 500:
                print(f"工作台请求失败（HTTP {code}），请查看页面提示。", flush=True)

    db = str(folder / "workbench.sqlite3")
    try:
        server = make_server(port, db)
    except OSError as error:
        if not port or error.errno not in (errno.EADDRINUSE, 10013, 10048):
            raise
        print(f"端口 {port} 已占用，已自动改用空闲端口。")
        server = make_server(0, db)
    server.RequestHandlerClass = ConsoleHandler
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Keep the six-digit port and build fingerprint in their original positions.
        lock.write(f"{server.server_port:06d}".encode("ascii") + b"\n" + build_id + test_policy)
        lock.flush()
        print("SE Agent  ·  软件开发工作台")
        print("项目数据：" + str(folder))
        if server.saved_settings_unavailable:
            print("无法读取曾保存的模型设置，请在工作台中重新配置。")
        elif server.agent is None:
            print("当前未配置模型，可离线体验。")
        else:
            print("已加载当前账户在此工作台保存的模型设置。")
        if os.environ.get("SE_AGENT_TEST_OFFLINE") == "1":
            print("容器测试镜像：仅用本地已有镜像，不自动下载；这不限制工作台或模型联网。")
        print("请保留此窗口。输入 q 并按回车可停止服务。")
        open_page(server.server_port, no_browser)
        while thread.is_alive():
            line = sys.stdin.readline() if sys.stdin is not None else ""
            if not line:  # Launched from a shortcut without an input console.
                thread.join()
                break
            if line.strip().lower() == "q":
                break
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        thread.join()
        server.workspace.dispatch.close()
        server.server_close()
        server.workspace.database.close()
    print("工作台已停止。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-browser", action="store_true", help="不打开默认浏览器")
    parser.add_argument("--port", type=int, default=8008, help="首选端口，0 为自动选择")
    parser.add_argument("--data-dir", type=Path, help="使用独立的本机数据目录")
    parser.add_argument("--check", action="store_true", help="仅检查包完整性和本机子进程")
    parser.add_argument("--offline-tests", action="store_true", help="容器测试镜像仅用本地已有镜像，不自动下载")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("端口应为 0–65535")
    default = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "SEDPA-Workbench"
    folder = (args.data_dir or default).resolve()
    if folder.is_relative_to(ROOT):
        raise ValueError("请将项目数据保存在便携包目录之外。")
    build_id = verify_files()
    # Ignore machine and checkout configuration; leave the user's system untouched.
    for key in list(os.environ):
        if key.upper().startswith(("SE_AGENT_", "PYTHON")):
            del os.environ[key]
    os.environ.update(
        SE_AGENT_ENV_FILE=str(APP / ".no-env"),
        SE_AGENT_MODEL_SETTINGS_DIR=str(folder / "models"),
        SE_AGENT_REVIEW_READ_ONLY="1", SE_AGENT_HARNESS="0",
        SE_AGENT_ENGINE="", SE_AGENT_SKIP_CONTAINER_TESTS="0",
        PYTHONNOUSERSITE="1", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
    )
    runtime = ROOT / "runtime"
    os.environ["PATH"] = str(runtime) + os.pathsep + os.environ.get("PATH", "")
    if args.check:
        cmd = Path(os.environ["SYSTEMROOT"]) / "System32" / "cmd.exe"
        probe = subprocess.run(
            [str(cmd), "/d", "/c", "python", "-B", "-X", "utf8", "-c",
             "import sqlite3,sys,se_agent;print(sys.executable)"],
            capture_output=True, encoding="utf-8", timeout=15, cwd=APP
        )
        if probe.returncode or Path(probe.stdout.strip()).resolve() != runtime / "python.exe":
            raise ValueError("子进程没有使用随包提供的 Python。")
        print("文件和子进程检查通过：runtime/python.exe")
        return
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except PermissionError as error:
        raise data_directory_permission_error(folder) from error
    except (FileExistsError, NotADirectoryError) as error:
        raise ValueError(
            f"项目数据位置不是文件夹：{folder}。选定的位置或上级路径中有普通文件。"
            "请用 Start.cmd --data-dir 选择另一个可写文件夹，不用删除原文件。"
        ) from error
    test_policy = b"\noffline-tests=1" if args.offline_tests else b"\noffline-tests=0"
    with single_instance(folder, build_id, test_policy) as (lock, active_port):
        if lock is None:
            print("此工作台已启动，正在复用原窗口。")
            open_page(active_port, args.no_browser)
            return
        if args.offline_tests:
            # Only the fresh service inherits this explicit setting, never an external override.
            os.environ["SE_AGENT_TEST_OFFLINE"] = "1"
        serve(folder, args.port, args.no_browser, lock, build_id, test_policy)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, sqlite3.Error, ImportError, subprocess.TimeoutExpired) as exc:
        print(f"未能启动工作台：{exc}", file=sys.stderr)
        raise SystemExit(1)
