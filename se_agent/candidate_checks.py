"""Workbench-owned probes. Generated code runs in the configured test container."""
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
from uuid import uuid4


# The service and its client share the container loopback; no ports are published.
WEB_PROBE = """
import os, subprocess, sys, time
from http.client import HTTPConnection, HTTPException


def _tail():
    # 服务自己退出时，原来的提示只有「server exited with 0 before health check」，
    # 模型看不到它自己那行 traceback，下一轮往往是原样重写一遍。
    # 把子进程的 stderr 一起带回去，报错才指得出是哪一行。
    try:
        with open('server.error.log', 'rb') as handle:
            text = handle.read()[-1800:].decode('utf-8', 'replace')
    except OSError:
        return ''
    return '\\n' + text.strip()


port = '18081'
_log = open('server.error.log', 'wb')
server = subprocess.Popen([sys.executable, '-B', '-m', 'app.main'],
                          env={**os.environ, 'PORT': port},
                          stdout=_log, stderr=subprocess.STDOUT)
try:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError(f'server exited with {server.returncode} before health check: '
                               + _tail())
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
        raise RuntimeError('GET /health did not return 2xx within 20 seconds: ' + _tail())
finally:
    server.terminate()
    try:
        server.wait(timeout=2)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()
    _log.close()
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


HOST_RUNNER_ENV = "SE_AGENT_TEST_RUNNER"
_DOCKER_BIN = None


def docker_ready():
    """判断这台机器上是否真的能用 Docker 执行容器。

    只看到 docker.exe 还不够：Docker Desktop 没启动时命令在、守护进程不在。
    所以这里真的问一次守护进程，问不到就当没有。
    """
    global _DOCKER_BIN
    if _DOCKER_BIN is None:
        _DOCKER_BIN = shutil.which("docker") or ""
    if not _DOCKER_BIN:
        return False
    try:
        result = subprocess.run([_DOCKER_BIN, "info", "--format", "{{.ServerVersion}}"],
                                capture_output=True, encoding="utf-8", errors="replace", timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and bool(result.stdout.strip())


def test_runner():
    """选择测试执行方式：docker（隔离容器，默认）或 host（当前解释器直接跑）。

    由 SE_AGENT_TEST_RUNNER 决定；没有设置时沿用容器方式。工作台启动时会用
    docker_ready() 检查本机是否真的能用 Docker，没有就自动设成 host（见
    ensure_test_runner），这样缺 Docker 的机器上项目不会卡死。
    """
    return "host" if os.environ.get(HOST_RUNNER_ENV, "").strip().lower() == "host" else "docker"


def ensure_test_runner():
    """在服务启动时把执行方式定下来，并返回一句可以直接打印的说明。

    没有 Docker 的机器上，如果什么都不做，任何带单元测试的项目都会在
    「请设置 SE_AGENT_TEST_IMAGE」上直接失败，用户要自己找到环境变量才能用。
    这里在启动阶段探测一次：探测不到就自动切到宿主机执行器，并在启动日志里
    说清楚当前用的是哪种方式。
    """
    choice = os.environ.get(HOST_RUNNER_ENV, "").strip().lower()
    if choice in ("host", "docker"):
        return f"测试执行方式：{'宿主机解释器' if choice == 'host' else 'Docker 容器'}（由 {HOST_RUNNER_ENV} 指定）"
    if docker_ready():
        os.environ[HOST_RUNNER_ENV] = "docker"
        return "测试执行方式：Docker 容器（已检测到可用的 Docker）"
    os.environ[HOST_RUNNER_ENV] = "host"
    return ("测试执行方式：宿主机解释器（未检测到可用的 Docker，已自动降级；"
            f"如需容器隔离，请安装并启动 Docker 后设置 {HOST_RUNNER_ENV}=docker）")


def inspect_image(runtimes=("python",)):
    if test_runner() == "host":
        # 返回非空标记而不是 None：调用方用「有没有镜像」判断要不要跑测试，
        # 返回 None 会让宿主机模式下的测试全部被跳过。
        return "host", ""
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
    if os.name == "nt" and not shutil.which("docker"):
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


def runner_available(command):
    """检查执行这个命令需要的程序是否装了。

    生成的界面测试常用 node --test，但机器上未必有 Node.js。缺解释器时
    应该如实记为「未执行」，而不是让整条主理流程因为环境缺失直接失败。
    """
    executable = command[0]
    if executable == "python":
        return True
    if executable == "node":
        return shutil.which("node") is not None
    return shutil.which(executable) is not None


def run_check(workspace, image, kind, path, command):
    if test_runner() == "host":
        return _run_check_on_host(workspace, kind, path, command)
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





def _run_check_on_host(workspace, kind, path, command):
    """在宿主机当前解释器里执行检查，供没有 Docker 的机器使用。

    判据与容器方式保持一致：非零退出即失败，单元测试还要求真的跑了至少一条用例，
    避免「什么都没跑但退出码为 0」被当成通过。
    """
    executable = sys.executable if command[0] == "python" else command[0]
    args = [executable, *command[1:]]
    display = command if kind != "web_health" else ["python", "-m", "app.main", "(GET /health)"]
    metadata = {"image": None, "runner": "host", "command": display}
    # 与 start-local.cmd 一致：让子进程用 UTF-8 读写，否则模型生成的脚本
    # 在 GBK 控制台下打印中文会抛 UnicodeEncodeError 或写出乱码，
    # 失败的日志到这里就变成一串问号，看不出真正原因。
    # PYTHONPATH 指向工作区根目录：模型写的测试常用 subprocess 跑
    # `python app/cli.py`，子进程的 sys.path[0] 是 app/ 而不是仓库根，
    # 脚本里 `from app.xxx import ...` 就会 ModuleNotFoundError。
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
           "PYTHONPATH": os.pathsep.join(
               item for item in (str(workspace), os.environ.get("PYTHONPATH", "")) if item)}
    try:
        result = subprocess.run(args, cwd=str(workspace), capture_output=True,
                                encoding="utf-8", errors="replace", timeout=60, env=env)
    except subprocess.TimeoutExpired:
        return evidence(kind, path, "failed", "测试执行超过 60 秒", **metadata)
    except OSError as exc:
        return evidence(kind, path, "blocked", f"无法在本机执行测试：{exc}", **metadata)
    log = (result.stdout + "\n" + result.stderr).strip()
    detail = log[-1400:]
    # unittest 在「一条用例都没收集到」时退出码是 5，不是 0。原来的兜底
    # 只在退出码为 0 时才考虑「Ran 0 tests」，于是模型写的平铺测试函数
    # （`def test_xxx()`）永远走不到兜底，一律被判失败重试到上限。
    observed = (re.search(r"\bRan [1-9]\d* tests?\b", log) if command[0] == "python"
                else re.search(r"(?m)^\s*#?\s*(?:\u2139\s*)?(?:tests|pass) [1-9]\d*\s*$", log))
    if kind == "unit_tests" and result.returncode in (0, 5) and not observed:
        # unittest 只收集 TestCase 子类。小模型很爱直接写 `def test_xxx()`
        # 形式的普通函数，discover 会报「Ran 0 tests」——代码其实没坏，
        # 只是没被收集。这种文件按函数调用再跑一次，跑通就算真正执行过。
        retry = _call_plain_test_functions(workspace, path) if command[0] == "python" else None
        if retry is not None:
            return retry
    status = "passed" if not result.returncode else "failed"
    if status == "passed" and kind == "cli_help" and not result.stdout.strip():
        status, detail = "failed", "--help 成功退出但没有输出帮助正文。"
    if status == "passed" and kind == "unit_tests" and not observed:
        status, detail = "failed", "没有观测到实际执行的测试用例。" + detail
    if status == "passed" and not detail:
        detail = "命令正常退出"
    return evidence(kind, path, status, detail, exit_code=result.returncode, **metadata)


def test_command(path):
    target = PurePosixPath(path)
    if target.suffix == ".py":
        return ["python", "-B", "-m", "unittest", "discover", "-s", str(target.parent), "-p", target.name]
    return ["node", "--test", path]


PLAIN_TEST_RUNNER = """
import importlib.util, inspect, sys, traceback, unittest
from pathlib import Path

path = Path(sys.argv[1]).resolve()
spec = importlib.util.spec_from_file_location("se_agent_plain_tests", path)
module = importlib.util.module_from_spec(spec)
sys.path.insert(0, str(path.parent.parent))
sys.path.insert(0, str(path.parent))
spec.loader.exec_module(module)


def check(fn, label, owner=None):
    try:
        result = fn()
        if inspect.isawaitable(result):
            import asyncio
            asyncio.run(result)
        print("ok", label)
        return True
    except Exception:
        print("FAIL", label)
        traceback.print_exc()
        return False


cases = []
for name in dir(module):
    item = getattr(module, name)
    # 平铺的 def test_xxx()
    if inspect.isfunction(item) and name.startswith("test_"):
        cases.append((name, item, None))
        continue
    # class TestX:（没有继承 unittest.TestCase）——unittest 完全不会收集，
    # discover 只会报 Ran 0 tests；构造函数不需要参数就直接实例化逐个调用。
    if not inspect.isclass(item) or issubclass(item, unittest.TestCase):
        continue
    methods = [method for method in dir(item)
               if method.startswith("test_") and callable(getattr(item, method, None))]
    if not methods:
        continue
    try:
        signature = inspect.signature(item)
    except (TypeError, ValueError):
        continue
    if any(parameter.default is parameter.empty
           and parameter.kind in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD)
           for parameter in signature.parameters.values()):
        continue
    for method in methods:
        cases.append((f"{name}.{method}", getattr(item, method), item))

if not cases:
    print("没有可调用的 test_ 函数或测试类")
    raise SystemExit(3)
failed = 0
for label, fn, owner in cases:
    if owner is None:
        failed += 0 if check(fn, label) else 1
        continue
    try:
        instance = owner()
    except Exception:
        failed += 1
        print("FAIL", label, "(构造函数失败)")
        traceback.print_exc()
        continue
    setup = getattr(instance, "setUp", None)
    teardown = getattr(instance, "tearDown", None)
    if callable(setup):
        check(setup, label + ".setUp")
    failed += 0 if check(getattr(instance, fn.__name__), label) else 1
    if callable(teardown):
        check(teardown, label + ".tearDown")
print(f"ran {len(cases)} tests, {failed} failed")
raise SystemExit(1 if failed else 0)
"""


def _call_plain_test_functions(workspace, path):
    """把 `def test_xxx()` 形式的普通函数逐个调用一遍。

    unittest discover 只收 TestCase 子类，模型写的平铺测试函数会被判
    「Ran 0 tests」。这类文件其实可以直接当脚本跑，所以补一次调用，
    跑通就当作真实执行过；仍然失败则沿用原来的判据。
    """
    try:
        result = subprocess.run([sys.executable, "-B", "-c", PLAIN_TEST_RUNNER, path],
                                cwd=str(workspace), capture_output=True, encoding="utf-8",
                                errors="replace", timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    log = (result.stdout + "\n" + result.stderr).strip()
    ran = re.search(r"ran (\d+) tests?, (\d+) failed", log)
    if ran is None or int(ran.group(1)) == 0:
        return None
    metadata = {"image": None, "runner": "host", "command": ["python", "-c", "(直接调用测试函数)", path]}
    if result.returncode:
        return evidence("unit_tests", path, "failed", log[-1400:], exit_code=result.returncode, **metadata)
    return evidence("unit_tests", path, "passed", log[-1400:], exit_code=0, **metadata)
