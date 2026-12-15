"""Workbench-owned probes. Generated code runs in the configured test container."""
import ast
from hashlib import sha256
import os
from pathlib import Path, PurePosixPath
import re
from shutil import which
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock
from time import sleep
from uuid import uuid4


# The service and its client share the container loopback; no ports are published.
WEB_PROBE = """
import os, subprocess, sys, time
from http.client import HTTPConnection, HTTPException

import socket
with socket.socket() as sock:
    sock.bind(('127.0.0.1',0))
    port = str(sock.getsockname()[1])
server = subprocess.Popen([sys.executable, '-B', '-m', 'app.main'],
                          env={**os.environ, 'HOST':'127.0.0.1', 'PORT': port})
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

DEFAULT_RUNTIME_IMAGES = {"python":"docker.io/library/python:3.12-slim",
                          "node":"docker.io/library/node:22-alpine"}

def entry_check(kind, outputs):
    path, command = ENTRY_CHECKS[kind]
    if kind == "web_health":
        entry = next((o["path"] for o in outputs if kind in o.get("validation", {}).get("checks", [])), path)
        if entry.endswith((".js", ".mjs", ".cjs")):
            probe = """const {spawn}=require('node:child_process');
const server=spawn(process.execPath,[process.argv[1]],{env:{...process.env,PORT:'18081'},stdio:'inherit'});
(async()=>{try{for(let i=0;i<80 && server.exitCode===null;i++){
 for(const path of ['/api/health','/health']){
  try{const r=await fetch('http://127.0.0.1:18081'+path,{signal:AbortSignal.timeout(750)});
   if(r.ok){console.log(path,r.status);return}}catch{}
 }await new Promise(r=>setTimeout(r,200))
}throw Error('Node health endpoint unavailable')}finally{server.kill()}})().catch(e=>{console.error(e);process.exitCode=1})"""
            return entry, ["node", "-e", probe, "./" + entry]
    return path, command


def evidence(kind, path, status, detail, *, exit_code=None, **metadata):
    return dict(check_id=f"{kind}:{path}", kind=kind, path=path, status=status,
                detail=detail, exit_code=exit_code, commit_sha=None, **metadata)


def test_paths(outputs):
    return [output["path"] for output in outputs if is_test_path(output.get("path") or "")]


def is_test_path(path):
    parts = PurePosixPath(path).parts
    if not parts:
        return False
    if any(part.startswith(".") or part in {"node_modules", "vendor", "fixtures", "__pycache__"}
           for part in parts[:-1]):
        return False
    return (path.endswith((".test.mjs", ".test.cjs", ".test.js", ".spec.mjs", ".spec.cjs", ".spec.js"))
            or bool(re.fullmatch(r"(test_.*|.*_test)\.py", parts[-1])))


def pending_python_test_input(source, owners, workspace):
    modules = {path.removesuffix(".py").replace("/", ".").removesuffix(".__init__"): path
               for path in owners if path.endswith(".py")}
    for node in ast.walk(ast.parse(source)):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            names = [node.module, *(node.module + "." + alias.name for alias in node.names)]
        elif isinstance(node, (ast.List, ast.Tuple)):
            names = [following.value for previous, following in zip(node.elts, node.elts[1:])
                     if isinstance(previous, ast.Constant) and previous.value == "-m"
                     and isinstance(following, ast.Constant) and isinstance(following.value, str)]
        for name in names:
            path = modules.get(name)
            if not path:
                continue
            target = workspace / path
            if not target.is_file() and not (target.name == "__init__.py" and target.parent.is_dir()):
                return path, owners[path]
    return None


def _container_tests_offline():
    return os.environ.get("SE_AGENT_TEST_OFFLINE", "").strip() == "1"


def _offline_image_problem(description, stderr=""):
    return _docker_image_error(
        stderr, f"容器验收仅使用本地镜像（SE_AGENT_TEST_OFFLINE=1）：{description}。"
                "请预先准备或配置可核验的本地镜像，再重试。未自动下载或构建。")


def _explicit_test_backend():
    return os.environ.get("SE_AGENT_TEST_BACKEND", "").strip()


def inspect_image(runtimes=("python",), *, project_id=None, progress=None):
    backend = _explicit_test_backend()
    if backend:
        from .linux_bwrap_integration import inspect_backend
        return inspect_backend(backend, runtimes)
    offline = _container_tests_offline()
    runtime = "-".join(sorted(set(runtimes)))
    runtime_key = runtime.upper().replace("-", "_")
    override = os.environ.get(f"SE_AGENT_TEST_IMAGE_{runtime_key}", "").strip()
    fallback = os.environ.get("SE_AGENT_TEST_IMAGE", "").strip()
    image = override or fallback
    if image.startswith("-"):
        return None, "测试镜像覆盖值无效。"
    try:
        # Project tags are created by the local operator, never taken from
        # generated code or the project's dependency declarations.
        project_tag = (f"se-agent-test-{project_id}-{runtime}:local"
                       if isinstance(project_id, str) and re.fullmatch(r"[a-f0-9]{32}", project_id) else None)
        if not override and (not fallback or project_tag):
            local = _docker_images("ls", "--format", "{{.Repository}}:{{.Tag}}")
            if local.returncode:
                return None, _docker_image_error(local.stderr)
            available = set(local.stdout.splitlines())
            preferred = [f"se-agent-test-{runtime}:local"]
            if runtime == "python":
                preferred.extend(f"python:{version}{variant}" for version in ("3.12", "3.13", "3.11", "3.14")
                                 for variant in ("", "-slim"))
            elif runtime == "node":
                preferred.extend(f"node:{version}{variant}" for version in ("24", "22")
                                 for variant in ("", "-slim", "-alpine"))
            image = (project_tag if project_tag in available else fallback
                     or next((name for name in preferred if name in available), ""))
            if not image:
                image = DEFAULT_RUNTIME_IMAGES.get(runtime)
                if not image:
                    if offline:
                        return None, _offline_image_problem(f"没有可核验的 {runtime} 本地测试镜像")
                    return None, f"工作台找不到适用于 {runtime} 的本地测试镜像，测试尚未运行。"
                if not offline:
                    if progress:
                        progress(f"正在准备 {runtime} 测试容器", 180)
                    try:
                        pulled = _docker_call([_docker_cli(), "image", "pull", image], timeout=180)
                    except subprocess.TimeoutExpired:
                        return None, f"下载基础测试镜像 {image} 超时，请检查镜像仓库连接后从本任务继续。"
                    if pulled.returncode:
                        return None, _docker_image_error(pulled.stderr, f"下载基础测试镜像 {image} 失败。")
        result = _docker_images("inspect", "--format", "{{.Id}}", "--", image)
    except FileNotFoundError:
        return None, "工作台找不到 Docker 命令，集成测试尚未运行。"
    except subprocess.TimeoutExpired:
        return None, "Docker 引擎在 15 秒内没有回应，测试尚未运行。"
    except OSError as exc:
        return None, f"工作台无法调用 Docker：{exc}"
    image_id = result.stdout.strip()
    if result.returncode or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        if offline:
            return None, _offline_image_problem(f"缺少或无法核验本地测试镜像 {image}", result.stderr)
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
    if _engine_unavailable(detail):
        return "Docker 命令可用，但 Docker 引擎未连接，测试尚未运行。请检查 Docker Desktop 的启动状态。"
    return f"{fallback} {detail}".strip()


def _engine_unavailable(stderr):
    return (not re.search(r"permission denied|access is denied|拒绝访问", stderr, re.I)
            and re.search(r"failed to connect to the docker API|cannot connect to the docker daemon|error during connect",
                          stderr, re.I))


def _docker_call(args, *, timeout):
    options = dict(capture_output=True, encoding="utf-8", errors="replace", timeout=timeout)
    result = subprocess.run(args, **options)
    for delay in (2, 4, 8):
        if not result.returncode or not _engine_unavailable(result.stderr):
            break
        sleep(delay)
        result = subprocess.run(args, **options)
    return result


def _docker_images(*args):
    return _docker_call([_docker_cli(), "image", *args], timeout=15)


_font_setup_lock = Lock()


def prepare_cjk_image(image, progress):
    """Add verified CJK font coverage to an isolated test image."""
    if _explicit_test_backend() or image == "linux-bubblewrap-local":
        return None, "专用 Linux 验收桥不安装字体，也不调用 Docker。"
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image or ""):
        return None, "缺少已验证的基础测试镜像。"
    digest = image.split(":")[1]
    base = f"se-agent-test-base:{digest}"
    target = f"se-agent-test-cjk-v3:{digest}"
    try:
        with _font_setup_lock:
            existing = _docker_images("inspect", "--format", "{{.Id}}", "--", target)
            if existing.returncode == 0 and re.fullmatch(r"sha256:[0-9a-f]{64}", existing.stdout.strip()):
                return existing.stdout.strip(), ""
            if _container_tests_offline():
                return None, _offline_image_problem("缺少或无法核验已准备的中文字体测试镜像", existing.stderr)
            progress("正在为测试容器配置中文字体并验证字形", 240)
            tag = _docker_images("tag", image, base)
            if tag.returncode:
                return None, _docker_image_error(tag.stderr, "无法准备测试容器基线。")
            with TemporaryDirectory(prefix="se-agent-font-") as build:
                Path(build, "Dockerfile").write_text(f"FROM {base}\n"+CJK_FONT_CHECK, encoding="utf-8")
                result = _docker_call([_docker_cli(), "build", "--pull=false", "-t", target, build], timeout=240)
            if result.returncode:
                return None, _docker_image_error(result.stderr, "测试容器字体配置失败。")
            prepared = _docker_images("inspect", "--format", "{{.Id}}", "--", target)
            resolved = prepared.stdout.strip()
            if prepared.returncode or not re.fullmatch(r"sha256:[0-9a-f]{64}", resolved):
                return None, "无法确认带中文字体的测试镜像。"
            return resolved, ""
    except subprocess.TimeoutExpired:
        return None, "测试容器字体配置超时。"
    except OSError as exc:
        return None, f"测试容器字体配置失败：{exc}"


CJK_FONT_CHECK = """USER root
RUN if command -v apt-get >/dev/null; then apt-get update && apt-get install -y --no-install-recommends fontconfig fonts-noto-cjk fonts-wqy-zenhei && rm -rf /var/lib/apt/lists/*; elif command -v apk >/dev/null; then apk add --no-cache fontconfig font-noto-cjk; else echo '基础镜像缺少受支持的字体包管理器' >&2; exit 1; fi
RUN fc-list :lang=zh | grep -q Noto
"""


_MISSING_PYTHON_IMPORT = re.compile(r"No module named ['\x22]([\w.]+)['\x22]")
_PACKAGE_SPEC = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*(?:\[[A-Za-z0-9_,.-]+\])?"
                           r"(?:(?:==|!=|~=|>=|<=|>|<)[A-Za-z0-9.*+!-]+"
                           r"(?:,(?:==|!=|~=|>=|<=|>|<)[A-Za-z0-9.*+!-]+)*)?")


def prepare_python_dependency_image(workspace, image, progress):
    """Build from a package list only. The project and test code stay out of the build context."""
    if _explicit_test_backend() or image == "linux-bubblewrap-local":
        return None, "专用 Linux 验收桥仅限已支持的标准库模块，不下载依赖或调用 Docker。"
    manifest = workspace / "requirements.txt"
    if not manifest.is_file() or manifest.is_symlink() or not manifest.resolve().is_relative_to(workspace.resolve()):
        return None, "当前候选产物没有可用的 requirements.txt。"
    if manifest.stat().st_size > 65536:
        return None, "requirements.txt 超出自动配置大小限制。"
    specs = [line.partition("#")[0].strip() for line in manifest.read_text(encoding="utf-8-sig").splitlines()]
    specs = [line for line in specs if line]
    if not specs or not all(_PACKAGE_SPEC.fullmatch(line) for line in specs):
        return None, "依赖清单需要可解析的包名和版本约束。源地址、安装选项及本地路径不由自动安装器执行。"
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image or ""):
        return None, "缺少已验证的 Python 基础测试镜像。"
    dependencies = "\n".join(specs)+"\n"
    identity = sha256((image+"\n"+dependencies).encode()).hexdigest()
    base = "se-agent-test-base:"+image.split(":")[1]
    target = "se-agent-test-python-deps-v1:"+identity
    try:
        with _font_setup_lock:
            existing = _docker_images("inspect", "--format", "{{.Id}}", "--", target)
            if existing.returncode == 0 and re.fullmatch(r"sha256:[0-9a-f]{64}", existing.stdout.strip()):
                return existing.stdout.strip(), ""
            if _container_tests_offline():
                return None, _offline_image_problem("缺少或无法核验已准备的 Python 依赖测试镜像", existing.stderr)
            progress("正在为本次验证配置项目声明的 Python 依赖", 240)
            tag = _docker_images("tag", image, base)
            if tag.returncode:
                return None, _docker_image_error(tag.stderr, "无法准备 Python 测试基线。")
            with TemporaryDirectory(prefix="se-agent-python-deps-") as build:
                Path(build,"requirements.txt").write_text(dependencies,encoding="utf-8")
                recipe = (f"FROM {base}\nUSER root\nCOPY requirements.txt /tmp/se-agent-requirements.txt\n"
                          "RUN python -m pip --isolated install --disable-pip-version-check --no-cache-dir "
                          "--only-binary=:all: --index-url https://pypi.org/simple -r /tmp/se-agent-requirements.txt\n")
                Path(build,"Dockerfile").write_text(recipe,encoding="utf-8")
                result = _docker_call([_docker_cli(),"build","--pull=false","-t",target,build],timeout=240)
            if result.returncode:
                return None, _docker_image_error(result.stderr, "无法安装项目声明的 Python 依赖。")
            resolved = _docker_images("inspect","--format","{{.Id}}","--",target)
            digest = resolved.stdout.strip()
            if resolved.returncode or not re.fullmatch(r"sha256:[0-9a-f]{64}",digest):
                return None, "无法读取配置完成的测试镜像。"
            return digest, ""
    except subprocess.TimeoutExpired:
        return None, "依赖准备超时。"
    except (OSError, UnicodeError) as exc:
        return None, f"依赖准备失败：{exc}"


def check_with_environment_repair(workspace, image, kind, path, command, progress, checks, *, check):
    result = check(workspace, image, kind, path, command)
    if result["status"] != "failed":
        return result
    detail = result["detail"]
    if command[0] == "python" and _MISSING_PYTHON_IMPORT.search(detail):
        prepared, problem = prepare_python_dependency_image(workspace,image,progress)
        success = "已配置项目声明的 Python 依赖。"
    elif re.search(r"未找到[^\n]{0,10}中文(?:系统)?字体|中文(?:系统)?字体.{0,14}(?:缺失|缺字|未找到)|"
                   r"(?:missing|no) (?:system )?CJK fonts?", detail, re.I):
        prepared, problem = prepare_cjk_image(image,progress)
        success = "已为测试容器配置中文系统字体，将用实际渲染器重新验证。"
    else:
        return result
    checks.append(evidence("test_environment_before_repair",path,"blocked",detail,image=image))
    setup = evidence("test_environment",path,"blocked" if problem else "passed",problem or success,image=prepared)
    if problem:
        return setup
    checks.append(setup)
    return check(workspace,prepared,kind,path,command)


def run_check(workspace, image, kind, path, command):
    backend = _explicit_test_backend()
    if backend or image == "linux-bubblewrap-local":
        from .linux_bwrap_integration import run_backend
        return run_backend(backend, workspace, image, kind, path, command,
                           evidence=evidence, observed_passed_tests=_observed_passed_tests)
    display = command if kind != "web_health" else [command[0], path, "HTTP health check"]
    metadata = {"image": image, "command": display}
    offline = _container_tests_offline()
    if offline:
        # A direct caller can supply a tag rather than the ID from inspect_image.
        if not isinstance(image, str) or not image or image.startswith("-"):
            return evidence(kind, path, "blocked", _offline_image_problem("未指定有效的本地测试镜像"), **metadata)
        try:
            cached = _docker_images("inspect", "--format", "{{.Id}}", "--", image)
        except FileNotFoundError:
            return evidence(kind, path, "blocked", "工作台找不到 Docker 命令，集成测试尚未运行。", **metadata)
        except subprocess.TimeoutExpired:
            return evidence(kind, path, "blocked", "Docker 引擎在 15 秒内没有回应，测试尚未运行。", **metadata)
        except OSError as exc:
            return evidence(kind, path, "blocked", f"工作台无法调用 Docker：{exc}", **metadata)
        local_id = cached.stdout.strip()
        if cached.returncode or not re.fullmatch(r"sha256:[0-9a-f]{64}", local_id):
            problem = _offline_image_problem(f"缺少或无法核验本地测试镜像 {image}", cached.stderr)
            return evidence(kind, path, "blocked", problem, **metadata)
        image = metadata["image"] = local_id

    name = "se-agent-test-" + uuid4().hex
    docker = _docker_cli()
    args = [docker, "run", "--rm", "--name", name, "--pull", "never", "--network", "none",
            "--read-only", "--tmpfs", "/tmp:rw,size=128m", "--cap-drop", "ALL", "--security-opt",
            "no-new-privileges", "--pids-limit", "64", "--memory", "512m", "--cpus", "1",
            "--mount", f"type=bind,source={workspace.resolve()},target=/work,readonly",
            "-w", "/work", "--entrypoint", command[0], image, *command[1:]]
    try:
        result = _docker_call(args, timeout=60)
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
    missing = list(dict.fromkeys(_MISSING_PYTHON_IMPORT.findall(log)))
    if result.returncode and missing:
        detail += "\n" + "\n".join(f"No module named '{name}'" for name in missing[:8])
    if result.returncode in (125, 126, 127):
        status = "blocked"
        if offline and result.returncode == 125 and re.search(
                r"no such image|unable to find image", result.stderr, re.I):
            detail = _offline_image_problem(f"本地测试镜像 {image} 在验证前已不可用", detail)
        else:
            detail = f"请确认测试容器可以运行 {command[0]}。{detail}"
    elif result.returncode:
        status = "failed"
    elif kind == "cli_help" and not result.stdout.strip():
        status, detail = "failed", "--help 成功退出但没有输出帮助正文。"
    elif kind == "unit_tests" and not _observed_passed_tests(command[0], log, path):
        hint = "请用 node:test 注册 test(...) 并执行断言；只加载文件不算用例。" if command[0] == "node" else ""
        status, detail = "failed", "没有观测到实际通过的测试用例。" + hint + detail
    else:
        status, detail = "passed", detail or "命令正常退出"
    return evidence(kind, path, status, detail, exit_code=result.returncode, **metadata)


def _observed_passed_tests(runtime, log, path=None):
    if runtime != "python":
        summary = re.search(r"(?m)^\s*#?\s*(?:ℹ\s*)?pass ([1-9]\d*)\s*$", log)
        if not summary:
            return False
        # Node 22 emits one passing TAP row for a test file that registers
        # no tests. A successful import is not evidence of a passing case.
        titles = re.findall(r"(?m)^# Subtest: ([^\r\n]+)\r?\nok \d+ - \1\r?$", log)
        suffix = "/" + str(path).replace("\\", "/").removeprefix("./")
        # Compare only paired TAP titles. Node escapes literal backslashes and
        # hashes in those titles (including Windows file paths), not in path.
        def file_title(name):
            return re.sub(r"\\([\\#])", r"\1", name).replace("\\", "/")

        file_loads = sum(("/" + file_title(name)).endswith(suffix)
                         for name in titles) if path else 0
        return int(summary[1]) > file_loads
    if re.search(r"(?m)^\s*(?:=+ )?[1-9]\d* passed(?:[, ]|$)", log):
        return True
    run = re.search(r"\bRan ([1-9]\d*) tests?\b", log)
    summary = re.search(r"(?m)^OK\s*\(([^\n]+)\)", log)
    ignored = sum(int(count) for count in re.findall(r"(?:skipped|expected failures)=(\d+)", summary[1])) if summary else 0
    return bool(run and int(run[1]) > ignored)


def test_command(path, workspace=None):
    target = PurePosixPath(path)
    if target.suffix == ".py":
        if workspace is not None:
            syntax = ast.parse((workspace / path).read_text(encoding="utf-8-sig"))
            if (any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
                    for node in syntax.body)
                    or any((isinstance(node, ast.ImportFrom) and node.module == "pytest")
                           or (isinstance(node, ast.Import) and any(alias.name == "pytest" for alias in node.names))
                           for node in ast.walk(syntax))):
                return ["python", "-B", "-m", "pytest", "-q", path]
        return ["python", "-B", "-m", "unittest", "discover", "-s", str(target.parent), "-p", target.name]
    return ["node", "--test", path]
