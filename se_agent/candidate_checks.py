"""Workbench-owned probes. Generated code runs in the configured test container."""
import os
from pathlib import PurePosixPath
import re
import subprocess
from uuid import uuid4


# The service and its client share the container loopback; no ports are published.
WEB_PROBE = """
import os, subprocess, sys, time
from http.client import HTTPConnection, HTTPException

port = '18081'
server = subprocess.Popen([sys.executable, '-B', '-m', 'app.main'],
                          env={**os.environ, 'PORT': port})
try:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError(f'server exited with {server.returncode} before health check')
        client = HTTPConnection('127.0.0.1', int(port), timeout=1)
        try:
            client.request('GET', '/health')
            reply = client.getresponse()
            if 200 <= reply.status < 300:
                print('GET /health', reply.status)
                break
        except (OSError, HTTPException):
            pass
        finally:
            client.close()
        time.sleep(0.15)
    else:
        raise RuntimeError('GET /health did not return 2xx within 20 seconds')
finally:
    server.terminate()
    try:
        server.wait(timeout=2)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()
"""

ENTRY_CHECKS = {
    "cli_help": ("app/cli.py", ["python", "-B", "-m", "app.cli", "--help"]),
    "library_import": ("app/__init__.py", ["python", "-B", "-c",
                       "import app; from pathlib import Path; "
                       "assert Path(app.__file__).resolve() == Path('app/__init__.py').resolve()"]),
    "web_health": ("app/main.py", ["python", "-B", "-c", WEB_PROBE]),
}


def evidence(kind, path, status, detail, *, exit_code=None, **metadata):
    return dict(check_id=f"{kind}:{path}", kind=kind, path=path, status=status,
                detail=detail, exit_code=exit_code, commit_sha=None, **metadata)


def test_paths(outputs):
    return [output["path"] for output in outputs
            if output.get("path", "").startswith("tests/")
            and (output["path"].endswith((".test.mjs", ".test.cjs", ".test.js"))
                 or re.fullmatch(r"(test_.*|.*_test)\.py", PurePosixPath(output["path"]).name))]


def inspect_image():
    image = os.environ.get("SE_AGENT_TEST_IMAGE", "").strip()
    if not image or image.startswith("-"):
        return None, "请将 SE_AGENT_TEST_IMAGE 设置为含项目运行依赖的本地 Docker 镜像。"
    try:
        result = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", "--", image],
                                capture_output=True, encoding="utf-8", errors="replace", timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"无法检查测试镜像 {image}，请确认 Docker 已启动：{exc}"
    image_id = result.stdout.strip()
    if result.returncode or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        return None, f"无法读取本地测试镜像 {image}，请确认 Docker 和镜像可用：{result.stderr.strip()[-400:]}"
    return image_id, ""


def run_check(workspace, image, kind, path, command):
    name = "se-agent-test-" + uuid4().hex
    args = ["docker", "run", "--rm", "--name", name, "--pull", "never", "--network", "none",
            "--read-only", "--tmpfs", "/tmp:rw,size=128m", "--cap-drop", "ALL", "--security-opt",
            "no-new-privileges", "--pids-limit", "64", "--memory", "512m", "--cpus", "1",
            "--mount", f"type=bind,source={workspace.resolve()},target=/work,readonly",
            "-w", "/work", "--entrypoint", command[0], image, *command[1:]]
    display = command if kind != "web_health" else ["python", "-m", "app.main", "(GET /health)"]
    metadata = {"image": image, "command": display}
    try:
        result = subprocess.run(args, capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    except subprocess.TimeoutExpired:
        try:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=10, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return evidence(kind, path, "failed", "测试执行超过 60 秒", **metadata)
    except OSError as exc:
        return evidence(kind, path, "blocked", f"无法启动测试容器，请检查 Docker：{exc}", **metadata)
    log = (result.stdout + "\n" + result.stderr).strip()
    detail = log[-1400:]
    if result.returncode in (125, 126, 127):
        status = "blocked"
        detail = f"请确认测试容器可以运行 {command[0]}。{detail}"
    elif result.returncode:
        status = "failed"
    elif kind == "cli_help" and not result.stdout.strip():
        status, detail = "failed", "--help 成功退出但没有输出帮助正文。"
    elif kind == "unit_tests" and not (
            re.search(r"\bRan [1-9]\d* tests?\b", log) if command[0] == "python"
            else re.search(r"(?m)^\s*#?\s*(?:ℹ\s*)?(?:tests|pass) [1-9]\d*\s*$", log)):
        status, detail = "failed", "没有观测到实际执行的测试用例。" + detail
    else:
        status, detail = "passed", detail or "命令正常退出"
    return evidence(kind, path, status, detail, exit_code=result.returncode, **metadata)


def test_command(path):
    target = PurePosixPath(path)
    if target.suffix == ".py":
        return ["python", "-B", "-m", "unittest", "discover", "-s", str(target.parent), "-p", target.name]
    return ["node", "--test", path]
