"""Workbench-owned probes. Generated code runs in the configured test container."""
import os
from pathlib import Path, PurePosixPath
import re
from shutil import which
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


def inspect_image(runtimes=("python",)):
    image = os.environ.get("SE_AGENT_TEST_IMAGE", "").strip()
    if image.startswith("-"):
        return None, "测试镜像覆盖值无效。"
    try:
        if not image:
            local = _docker_images("ls", "--format", "{{.Repository}}:{{.Tag}}")
            if local.returncode:
                return None, _docker_image_error(local.stderr)
            available = set(local.stdout.splitlines())
            runtime = "-".join(sorted(set(runtimes)))
            preferred = [f"se-agent-test-{runtime}:local"]
            if runtime == "python":
                preferred.extend(f"python:{version}{variant}" for version in ("3.12", "3.13", "3.11", "3.14")
                                 for variant in ("", "-slim"))
            elif runtime == "node":
                preferred.extend(f"node:{version}{variant}" for version in ("24", "22")
                                 for variant in ("", "-slim", "-alpine"))
            image = next((name for name in preferred if name in available), "")
            if not image:
                return None, f"工作台找不到适用于 {runtime} 的本地测试镜像，测试尚未运行。"
        result = _docker_images("inspect", "--format", "{{.Id}}", "--", image)
    except FileNotFoundError:
        return None, "工作台找不到 Docker 命令，集成测试尚未运行。"
    except subprocess.TimeoutExpired:
        return None, "Docker 引擎在 15 秒内没有回应，测试尚未运行。"
    except OSError as exc:
        return None, f"工作台无法调用 Docker：{exc}"
    image_id = result.stdout.strip()
    if result.returncode or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        return None, _docker_image_error(result.stderr, f"无法读取本地测试镜像 {image}。")
    return image_id, ""


def _docker_cli():
    if os.name == "nt" and not which("docker"):
        desktop_cli = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Docker/Docker/resources/bin/docker.exe"
        if desktop_cli.is_file():
            return str(desktop_cli)
    return "docker"


def _docker_image_error(stderr, fallback="工作台无法读取本地测试镜像列表。"):
    detail = stderr.strip()[-400:]
    if re.search(r"failed to connect to the docker API|cannot connect to the docker daemon|error during connect", detail, re.I):
        return "Docker 命令可用，但 Docker 引擎未连接，测试尚未运行。请检查 Docker Desktop 的启动状态。"
    return f"{fallback} {detail}".strip()


def _docker_images(*args):
    return subprocess.run([_docker_cli(), "image", *args], capture_output=True,
                          encoding="utf-8", errors="replace", timeout=15)


def run_check(workspace, image, kind, path, command):
    name = "se-agent-test-" + uuid4().hex
    docker = _docker_cli()
    args = [docker, "run", "--rm", "--name", name, "--pull", "never", "--network", "none",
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
            subprocess.run([docker, "rm", "-f", name], capture_output=True, timeout=10, check=False)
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
