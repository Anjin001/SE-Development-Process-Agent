"""Project-local tool adapter shared by self-checks, workers and manual follow-up.

Run trusted projects with argument arrays, a clean environment and a Windows restricted
child for tool commands. Network isolation is opt-in for Windows verification snapshots.
"""

import hashlib
import mimetypes
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname
from uuid import uuid4

from . import launch_evidence, review_files, toolchain
from .branches import is_git_command, read_git
from .protocol import Blocked, cached, file_sha256, project_name, project_path, redact
from .resources import active_window
from .runtime_notes import failure_hint, locator_hint


DEFAULT_CHECK_TIMEOUT = 120
CHECK_KINDS = ("setup", "inspect", "test", "entry", "browser")


class CommandDeclarationError(ValueError):
    """The command was rejected before launch. Ask for a portable declaration."""


def _upload_names(step):
    names = step.get("files")
    if (not isinstance(names, list) or not names or not isinstance(step.get("selector"), str)
            or not step["selector"].strip() or step.get("dialog") not in (None, "accept", "dismiss")):
        raise CommandDeclarationError("upload 需要文件输入框 selector 和非空的 files 相对路径列表。"
                                      "dialog 仅可用于网页确认框，填 accept 或 dismiss。")
    return [project_name(name) for name in names]


def validate_browser_specs(checks):
    """Reject the whole incompatible group before it becomes mandatory history."""
    incompatible = []
    for index, spec in enumerate(checks, 1):
        if spec.get("kind") == "browser" and ("network" in spec or "desktop" in spec):
            incompatible.append(str(index))
        if spec.get("kind") == "browser" and isinstance(spec.get("steps"), list):
            for step in spec["steps"]:
                if isinstance(step, dict) and step.get("action") == "upload":
                    _upload_names(step)
    if incompatible:
        raise CommandDeclarationError(
            "第 " + "、".join(incompatible) + " 项 browser 不支持 network 或 desktop。"
            "保留浏览器原步骤与断言，可用 expect_no_external 核对外部请求。"
            "需断网时另验离线环境，Windows 命令可使用 network=offline。无外部请求不能证明断网。")


def validate_artifacts(spec):
    """Check declared destinations, never infer outputs from command arguments."""
    outputs = spec.get("produces", [])
    if not isinstance(outputs, list):
        raise CommandDeclarationError("produces 应为项目相对文件路径的数组。")
    fields = [("produces", name) for name in outputs]
    if "package" in spec:
        fields.append(("package", spec["package"]))
    for field, name in fields:
        if not isinstance(name, str) or not name.strip():
            raise CommandDeclarationError(f"{field} 需要非空的项目相对文件路径。")
        if cached(name):
            # Only an otherwise valid cache name is a declaration mistake.
            # Traversal and private paths still use the regular isolation guard.
            project_name(name, allow_cache=True)
            raise CommandDeclarationError(
                f"{field} 指向临时缓存 {name}。缓存可作命令输入或临时文件，不能作为交付物。"
                "请让构建将待交付文件写入项目内的普通目录，同步调整命令、produces 和后续读取路径。"
                "保留原来的交付要求和验收断言。"
            )


def browser_dimensions(spec):
    """Bound the rendered pixel area, leaving standard browser settings untouched."""
    if "viewport" not in spec:
        return {}
    view = spec["viewport"]
    if spec.get("kind") != "browser" or not isinstance(view, dict):
        raise ValueError("viewport 仅用于 browser 检查，需要提供 width、height。")
    w, h, scale = view.get("width"), view.get("height"), view.get("device_scale_factor", 1)
    if (set(view) - {"width", "height", "device_scale_factor"}
            or type(w) is not int or type(h) is not int or not 1 <= min(w, h) <= max(w, h) <= 8192
            or type(scale) not in (int, float) or not 0.25 <= scale <= 4
            or w * h * scale * scale > 24_000_000):
        raise ValueError("viewport 需要正整数 width、height，device_scale_factor 可选。请核实尺寸和渲染像素总量。")
    return dict(viewport=dict(width=w, height=h), device_scale_factor=scale)


def version_probe(argv):
    return len(argv) == 2 and argv[1] in ("--version", "-V", "-v")


def executable_check(spec):
    """Map command labels to the existing executor; never mutate an approved receipt."""
    browser_dimensions(spec)
    if spec.get("kind") not in ("build", "command"):
        return spec
    argv = spec.get("argv")
    if (
        not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv)
        or not argv[0].strip() or spec.get("steps") or spec.get("expect_no_external")
    ):
        raise ValueError("构建检查需要可执行的 argv 数组。网页步骤或网络断言请保留在 browser 场景中。")
    return dict(spec, kind="inspect" if is_git_command(argv) else "test")


def clean_env(root):
    local = Path(root) / ".se-local"
    if local.is_symlink() or local.resolve() != local:
        raise Blocked("isolation", "运行缓存不能指向工作区外")
    local.mkdir(exist_ok=True)
    keep = {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "SYSTEMDRIVE",
        "WINDIR",
        "COMSPEC",
        "LANG",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMW6432",
        "NUMBER_OF_PROCESSORS",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    for key in (
        "TEMP",
        "TMP",
        "TMPDIR",
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "PIP_CACHE_DIR",
        "NPM_CONFIG_CACHE",
        "CARGO_HOME",
        "DOTNET_CLI_HOME",
    ):
        env[key] = str(local)
    env.update(
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONUNBUFFERED="1",
        PYTHONIOENCODING="utf-8",
        PYTHONNOUSERSITE="1",
        GIT_TERMINAL_PROMPT="0",
        PIP_DISABLE_PIP_VERSION_CHECK="1",
        PIP_TARGET=str(local / "packages"),
        PYTHONPATH=str(local / "packages"),
        NPM_CONFIG_PREFIX=str(local / "npm"),
        CI="true",
    )
    if os.name == "nt":
        # The module resolver should follow our checked project paths, without
        # enumerating private parent folders to resolve directory links.
        env["NODE_OPTIONS"] = "--preserve-symlinks --preserve-symlinks-main"
    env.update(toolchain.environment())
    return env


def remaining_window():
    clock = active_window()
    left = clock() if clock else float("inf")
    if left <= 0:
        raise Blocked("budget", "本轮执行时间预算已用完，保留分支与已完成的检查。")
    return left


def command(root, argv):
    if not isinstance(argv, list) or not argv or any(not isinstance(a, str) or "\0" in a for a in argv):
        raise CommandDeclarationError("命令请传非空参数数组，工作目录默认为当前项目")
    name, *args = argv
    if not name.strip():
        raise CommandDeclarationError("argv 第一项需要可执行的工具名或项目内脚本路径")
    launcher = os.name == "nt" and Path(name).suffix.lower() in (".cmd", ".bat", ".exe", ".com")
    # A drive-qualified Windows tool or a slash option is not a portable
    # command declaration. Reject it without touching the named file. The
    # worker can replace the declaration without changing the isolation policy.
    if launcher and re.match(r"^[a-zA-Z]:[/\\]", name):
        raise CommandDeclarationError(
            "尚未启动。复测副本不接受本机工具的绝对路径。请用已选命令名、PATH 中的工具名或项目内的相对入口，"
            "由项目构建脚本检测可用工具。保留原测试范围，替换旧命令时用 test_change 说明依据。"
        )
    # Identify shell wrappers before looking at their flags. On Windows /c
    # is a switch, not an attempt to read a file outside the project.
    if "/" not in name and "\\" not in name and Path(name).stem.lower() in {
        "cmd", "powershell", "pwsh", "bash", "sh", "zsh",
    }:
        if os.name == "nt" and Path(name).stem.lower() in ("powershell", "pwsh"):
            raise CommandDeclarationError(
                '请直接传项目脚本和参数，例如 argv=["scripts/build.ps1","Debug"]。'
                "工作台从项目内以 -File 启动脚本，遵守本机执行策略，不接收外层 Shell 或策略覆盖参数。"
            )
        raise CommandDeclarationError(
            "项目命令按参数数组直接运行，无需外层 Shell。请将可执行文件和参数分开放入 argv，"
            "多步可拆开执行或写成项目内脚本。"
        )
    for arg in args:
        path = arg.split("=", 1)[-1]
        if os.name == "nt" and re.fullmatch(r"/[A-Za-z][\w.-]*(?::[^/\\]*)?", arg):
            raise CommandDeclarationError(
                "尚未启动。以 / 开头的参数无法和根目录路径区分。请用工具支持的等价选项或项目内的构建脚本，"
                "业务文件仍须使用项目相对路径。"
            )
        if (
            re.match(r"^(?:[a-zA-Z]:|/|\\|~[/\\])", path)
            or ".." in path.replace("\\", "/").split("/")
            or any(part.lower() in (".git", ".ssh", ".env") for part in path.replace("\\", "/").split("/"))
        ):
            raise Blocked("isolation", "命令参数只能使用项目内路径")
    if os.name == "nt" and Path(name).suffix.lower() == ".ps1":
        # Run an existing project file via -File, never an expression or a
        # policy override. Arguments following the script belong to the script.
        script = project_path(root, name.replace("\\", "/").removeprefix("./"), allow_cache=True)
        if not script.is_file():
            raise FileNotFoundError("找不到项目脚本 " + name)
        shell = shutil.which("pwsh.exe") or shutil.which("powershell.exe")
        if not shell:
            raise FileNotFoundError("本机没有可用的 PowerShell")
        return [shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(script), *args]
    if name in ("python", "python3", "pip", "pip3"):
        exe = sys.executable
        if name in ("pip", "pip3"):
            args = ["-m", "pip", *args]
    elif "/" in name or "\\" in name or (launcher and " " in name):
        exe = str(project_path(root, name.replace("\\", "/").removeprefix("./"), allow_cache=True))
    else:
        if not re.fullmatch(r"[\w.+-]+", name) or Path(name).stem.lower() in {
            "wscript",
            "cscript",
            "sudo",
            "runas",
            "reg",
            "git",
        }:
            raise Blocked("isolation", "请直接请求项目工具，Git 和系统管理由工作台负责")
        exe = toolchain.resolve(name) or shutil.which(name)
        # The desktop and the tested project have different working directories.
        # An explicitly named local launcher can also be written without "./".
        if not exe and launcher:
            local = project_path(root, name, allow_cache=True)
            if local.is_file():
                exe = str(local)
        if not exe:
            raise FileNotFoundError("找不到指定工具 " + name)
    if Path(exe).suffix.lower() in (".cmd", ".bat") and any(
        re.search(r'[%!&|<>^"\r\n]', arg) for arg in argv
    ):
        raise Blocked("isolation", "批处理参数含控制符")
    return [exe, *args]


def stop_child(proc):
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/pid", str(proc.pid), "/T", "/F"],
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=10,
        )
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=10)


@contextmanager
def process(root, argv, env, output, *, desktop=False, offline=False, observation=None,
            offline_desktop_compat=False):
    if offline_desktop_compat and not (desktop and offline):
        raise CommandDeclarationError("兼容读取仅适用于断网的独立桌面。")
    if (desktop or offline) and os.name != "nt":
        raise CommandDeclarationError("此环境不支持请求的 Windows 隔离方式，未运行该命令。")
    args = command(root, argv)
    if offline:
        from .windows_offline import prepare
        with prepare(Path(env["HOME"]).parent, args) as (sid, launch):
            with _process(root, launch, env, output, desktop, sid, observation,
                          offline_desktop_compat=offline_desktop_compat) as proc:
                yield proc
        return
    with _process(root, args, env, output, desktop, observation=observation) as proc:
        yield proc


@contextmanager
def _process(root, args, env, output, desktop, sid=None, observation=None, *, offline_desktop_compat=False):
    receipt = None
    if os.name == "nt":
        package = Path(__file__).resolve().with_name("windows_child.py")
        base = Path(env["HOME"]).parent
        if Path(args[0]).suffix.lower() in (".cmd", ".bat"):
            # command() validates batch metacharacters before selecting cmd.
            system = Path(os.environ["SYSTEMROOT"]) / "System32" / "cmd.exe"
            # Keep the temporary project's absolute path (which can contain
            # cmd metacharacters) out of the command string.
            entry = Path(args[0])
            if entry.is_relative_to(root):
                args[0] = ".\\" + str(entry.relative_to(root))
            args = [str(system), "/d", "/c", *args]
        flags = ["--isolated-desktop"] if desktop else []
        if sid:
            flags.extend(["--offline", sid])
        if offline_desktop_compat:
            flags.append("--offline-desktop-compat")
        if observation:
            receipt = observation.directory / (uuid4().hex + ".span")
            flags.extend(["--measure", str(receipt)])
        args = [sys.executable, "-I", "-S", "-B", str(package), *flags, str(base), *args]
    if observation:
        observation.prepared(remaining_window())
        remaining_window()
    proc = subprocess.Popen(
        args,
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=output,
        stderr=subprocess.STDOUT,
        shell=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        start_new_session=os.name != "nt",
    )
    try:
        if observation:
            observation.started(proc, receipt)
        yield proc
    finally:
        stop_child(proc)


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def observed_steps(steps):
    return isinstance(steps, list) and any(
        isinstance(s, dict) and s.get("action") in (
            "contains", "visible", "download", "value", "in_viewport", "no_horizontal_scroll"
        ) for s in steps
    )


def _upload_samples(root, steps):
    """Read approved project files before starting the server. Never give the browser host paths."""
    # Playwright's in-memory file transfer limit. Do not fall back to reading
    # from a mutable path while the program under test is running.
    remaining = 50 * 1024 * 1024
    samples = {}
    for step in steps if isinstance(steps, list) else ():
        if not isinstance(step, dict) or step.get("action") != "upload":
            continue
        for name in _upload_names(step):
            path = project_path(root, name)
            if not path.is_file():
                raise ValueError("未找到上传样本，请在本批准备步骤中生成普通文件：" + name)
            size = path.stat().st_size
            if size >= remaining:
                raise ValueError("本场景的上传样本合计须小于 50 MiB。")
            remaining -= size
            if name in samples:
                continue
            with path.open("rb") as f:
                opened = os.fstat(f.fileno())
                if opened.st_nlink != 1 or not os.path.samestat(opened, project_path(root, name).stat()):
                    raise Blocked("isolation", "上传样本已变化，停止读取。")
                data = f.read(size + 1)
            if len(data) != size:
                raise ValueError("上传样本在读取时发生变化：" + name)
            mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            samples[name] = dict(name=path.name, mimeType=mime, buffer=data)
    return samples


def _upload(page, loc, step, samples):
    payload = [samples[name] for name in step["files"]]
    if not step.get("dialog"):
        loc.set_input_files(payload)
        return

    def confirm(dialog):
        if dialog.type == "confirm" and step["dialog"] == "accept":
            dialog.accept()
        else:
            dialog.dismiss()

    page.once("dialog", confirm)
    with page.expect_event("dialog") as event:
        loc.set_input_files(payload)
    if event.value.type != "confirm":
        raise ValueError("上传时未出现预期的网页确认框。")


def _browse(spec, url, folder, progress, trace, file_root=None, *, samples=None):
    from playwright.sync_api import sync_playwright

    steps = spec.get("steps")
    if not observed_steps(steps):
        raise ValueError("浏览器场景需要能核对的可见结果或下载")
    files, messages = [], []
    expected = output_literals(spec.get("expect"))
    observed = set()
    origin = urlsplit(url)
    trace.update(
        requested_protocol=origin.scheme,
        entry=spec.get("file") or origin.path,
        blocked_requests=0,
        blocked_origins=[],
        steps_done=0,
        steps_total=len(steps),
        page_errors=[],
    )

    def denied(target):
        trace["blocked_requests"] += 1
        dest = target.scheme + "://" + (target.hostname or "")
        if dest not in trace["blocked_origins"] and len(trace["blocked_origins"]) < 12:
            trace["blocked_origins"].append(dest)

    def socket_route(ws):
        target = urlsplit(ws.url)
        if origin.scheme in ("http", "https") and target.netloc == origin.netloc:
            ws.connect_to_server()
        else:
            denied(target)
            ws.close()

    def allowed(route):
        target = urlsplit(route.request.url)
        if (target.scheme, target.netloc) != (origin.scheme, origin.netloc):
            denied(target)
            return route.abort()
        if file_root is not None:
            try:
                path = Path(url2pathname(target.path))
                relative = path.relative_to(file_root).as_posix()
                project_path(file_root, relative, allow_cache=True)
            except (Blocked, OSError, ValueError):
                denied(target)
                return route.abort()
        return route.continue_()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel=os.getenv("SE_AGENT_BROWSER", "msedge" if os.name == "nt" else None), headless=True
        )
        active_locator = None
        try:
            trace["engine"] = browser.version
            options = browser_dimensions(spec)
            context = browser.new_context(accept_downloads=True, service_workers="block", **options)
            context.route("**/*", allowed)
            if hasattr(context, "route_web_socket"):
                context.route_web_socket("**/*", socket_route)
            page = context.new_page()
            if options:
                # Measure the blank page before any project script runs.
                actual = dict(page.viewport_size, device_scale_factor=page.evaluate("window.devicePixelRatio"))
                trace["viewport"] = actual
                if (page.viewport_size != options["viewport"] or
                        abs(actual["device_scale_factor"] - options["device_scale_factor"]) > 0.001):
                    raise ValueError("实际浏览器视口与要求不符。")

            def report_error(error):
                if len(trace["page_errors"]) < 10:
                    trace["page_errors"].append(redact(str(error))[:400])

            page.on("pageerror", report_error)
            response = page.goto(
                url, wait_until="domcontentloaded", timeout=max(1, min(15000, remaining_window() * 1000))
            )
            trace["protocol"] = urlsplit(page.url).scheme
            trace["http_status"] = (
                response.status if response and origin.scheme in ("http", "https") else None
            )
            for step in steps:
                page.set_default_timeout(max(1, min(8000, remaining_window() * 1000)))
                action = step.get("action")
                selector = step.get("selector", "")
                value = str(step.get("value", ""))
                progress("浏览器实测 " + str(action) + " " + selector)
                loc = page.locator(selector) if selector else None
                active_locator = loc
                if action == "reload":
                    page.reload()
                elif action in ("click", "check", "uncheck"):
                    getattr(loc, action)()
                elif action in ("visible", "hidden"):
                    loc.wait_for(state=action)
                elif action in ("in_viewport", "no_horizontal_scroll"):
                    from playwright.sync_api import expect

                    if not loc:
                        raise ValueError("布局检查需要指定要观察的元素。")
                    expect(loc).to_be_visible()
                    if action == "in_viewport":
                        expect(loc).to_be_in_viewport(ratio=1)
                    else:
                        width, content = loc.evaluate("el => [el.clientWidth, el.scrollWidth]")
                        trace.setdefault("layout", []).append(dict(
                            step=trace["steps_done"] + 1, client_width=width, scroll_width=content
                        ))
                        if not width or content > width:
                            raise ValueError(f"元素可用宽度 {width}，实际内容宽度 {content}。")
                elif action == "press":
                    (loc or page.keyboard).press(value)
                elif action == "fill":
                    loc.fill(value)
                elif action == "upload":
                    _upload(page, loc, step, samples)
                    trace.setdefault("uploads", []).append(dict(
                        step=trace["steps_done"] + 1,
                        files=[dict(name=name, size=len(samples[name]["buffer"]),
                                    sha256=hashlib.sha256(samples[name]["buffer"]).hexdigest())
                               for name in step["files"]],
                    ))
                elif action == "select":
                    loc.select_option(value)
                elif action in ("contains", "value"):
                    from playwright.sync_api import expect

                    expect(loc).to_be_visible()
                    if action == "value":
                        expect(loc).to_have_value(value)
                    elif value:
                        expect(loc).to_contain_text(value)
                    else:
                        raise ValueError("缺少要核对的文本")
                    # Only count literals confirmed by a visible Playwright
                    # assertion. A click, selector or fill value proves nothing.
                    observed.update(fragment for fragment in expected if fragment in value)
                elif action == "download":
                    with page.expect_download() as info:
                        loc.click()
                    name = step.get("save_as") or info.value.suggested_filename
                    dest = project_path(folder, name)
                    if dest.exists():
                        raise ValueError("下载名重复，请指定 save_as")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    info.value.save_as(str(dest))
                    if not dest.stat().st_size:
                        raise ValueError("下载文件为空")
                    files.append(name)
                else:
                    raise ValueError("未知浏览器操作 " + str(action))
                active_locator = None
                trace["steps_done"] += 1
                messages.append(
                    str(action) + " " + selector + " " + ("[已填写]" if action == "fill" else value)
                )
            if spec.get("expect_no_external") and trace["blocked_requests"]:
                raise ValueError("浏览器观察到外部或越界请求 " + str(trace["blocked_requests"]) + " 次")
            if expected:
                if not set(expected).issubset(observed):
                    visible = page.locator("body").inner_text()
                    observed.update(fragment for fragment in expected if fragment in visible)
                trace["matched_text"] = [fragment for fragment in expected if fragment in observed]
            return "\n".join(messages), files
        except Exception:
            # Measure the live page before closing it. Never click a fallback
            # target or replace the original error if the page has gone away.
            if active_locator is not None:
                with suppress(Exception):
                    trace["matches_on_failure"] = active_locator.count()
                    if (trace["matches_on_failure"] == 1 and action in ("visible", "contains", "value", "in_viewport")
                            and active_locator.evaluate_all(
                                "els => els.length === 1 && els[0].matches('input[type=hidden i]')"
                            ) is True):
                        trace["hidden_input_on_failure"] = True
            raise
        finally:
            try:
                if "page" in locals() and not page.is_closed():
                    trace["final_protocol"] = urlsplit(page.url).scheme
                    name = (
                        "screen.png" if "screen.png" not in files else "browser-" + uuid4().hex[:10] + ".png"
                    )
                    page.screenshot(path=str(folder / name), full_page=True, timeout=5000)
                    trace["screenshot"] = name
            finally:
                browser.close()


def _browser_port(spec, port, trace):
    """Bind expected loopback URLs to the server we started, never to page text."""
    def bind(value):
        if not isinstance(value, str):
            return value
        return re.sub(r"\A(http://(?:127\.0\.0\.1|localhost):)\{port\}(?=[/?#]|\Z)",
                      lambda match: match[1] + str(port), value)

    # Retain the original declaration for replay. Do not rewrite form inputs,
    # selectors, paths or an arbitrary string containing a literal "{port}".
    steps = spec.get("steps")
    if isinstance(steps, list):
        steps = [dict(step, value=bind(step["value"]))
                 if isinstance(step, dict) and step.get("action") in ("value", "contains") and "value" in step
                 else step for step in steps]
    expected = output_literals(spec.get("expect"))
    resolved = [bind(text) for text in expected]
    if expected != resolved:
        trace["resolved_expect"] = resolved
        return dict(spec, steps=steps, expect=resolved)
    return dict(spec, steps=steps)


def browser_check(root, spec, env, folder, output, progress, trace):
    argv = spec.get("argv")
    samples = _upload_samples(root, spec.get("steps"))
    if spec.get("file"):
        entry = project_path(root, spec["file"])
        if argv or not entry.is_file():
            raise ValueError("离线浏览器检查需要项目内已有文件，不能同时启动服务。")
        return _browse(spec, entry.as_uri(), folder, progress, trace, file_root=root, samples=samples)
    if not argv:
        # A static site also gets an isolated loopback origin.
        argv = ["python", "-m", "http.server", "{port}", "--bind", "127.0.0.1"]
    port = _free_port()
    path = spec.get("path") or "/"
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        raise ValueError("浏览器路径应从本机站点的 / 开始")
    argv = [s.replace("{port}", str(port)) for s in argv]
    spec = _browser_port(spec, port, trace)
    with process(root, argv, dict(env, PORT=str(port), HOST="127.0.0.1"), output) as proc:
        until = time.monotonic() + 20
        while time.monotonic() < until:
            remaining_window()
            if proc.poll() is not None:
                raise ValueError("本次服务未启动，请检查启动参数")
            try:
                with socket.create_connection(("127.0.0.1", port), 0.3):
                    break
            except OSError:
                time.sleep(0.12)
        else:
            raise TimeoutError("本次服务启动超时")
        result = _browse(spec, f"http://127.0.0.1:{port}" + path, folder, progress, trace, samples=samples)
        if proc.poll() is not None:
            raise ValueError("本次服务提前退出")
        return result


def output_literals(expected):
    if expected is None or expected == "" or expected == []:
        return []
    literals = [expected] if isinstance(expected, str) else expected
    if not isinstance(literals, list) or not all(isinstance(value, str) and value for value in literals):
        raise ValueError("expect 需要一段文字或多段非空文字组成的数组，每一项都必须出现在命令输出里。")
    return literals


def verify_output(log, expected, observed=()):
    """Every literal needs actual terminal or rendered browser evidence."""
    literals = output_literals(expected)
    if not literals:
        return
    output = log.read_text("utf-8", errors="replace")
    missing = [value for value in literals if value not in output and value not in observed]
    if missing:
        raise ValueError("输出未包含预期内容 " + "、".join(repr(value) for value in missing))


@contextmanager
def _command_clock(result, preparing, timeout):
    """Separate process preparation from the deadline and the time waiting for exit."""
    started = time.monotonic()
    timing = dict(prepare_seconds=round(started - preparing, 3), limit_seconds=timeout)
    try:
        yield started + timeout
    finally:
        timing["command_seconds"] = round(time.monotonic() - started, 3)
        result["timing"] = timing


def run_check(root, spec, folder, progress=lambda *_: None, timeout=DEFAULT_CHECK_TIMEOUT, *,
              git_repo=None, baseline=None, observation=None, accounting=None, later_screenshots=(),
              offline_desktop_compat=False):
    """Run only a supplied action. Keep full redacted output outside the source tree."""
    # A one-command host decision. It must never come from a project, a
    # stored check, a replay, a process-wide environment variable or a retry.
    if isinstance(spec, dict) and "offline_desktop_compat" in spec:
        raise CommandDeclarationError("检查声明不能更改桌面隔离权限。")
    if offline_desktop_compat is not False and not (
        offline_desktop_compat is True and isinstance(spec, dict) and "alongside" not in spec
        and spec.get("desktop") == "isolated" and spec.get("network") == "offline"
        and spec.get("kind") != "browser"
    ):
        raise CommandDeclarationError("兼容读取只支持单条断网的独立桌面命令。")
    if isinstance(spec, dict) and "alongside" in spec:
        from .concurrent_check import run

        return run(root, spec, folder, progress, timeout, run_check, accounting=accounting)
    root = Path(root).resolve()
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=False)
    spec = {"argv": spec} if isinstance(spec, list) else spec
    if not isinstance(spec, dict):
        raise ValueError("检查需要命令或浏览器场景")
    spec = executable_check(spec)
    kind = spec.get("kind", "test")
    if kind not in CHECK_KINDS:
        raise ValueError("未知检查种类 " + str(kind))
    argv = spec.get("argv") or []
    if is_git_command(argv) and kind != "browser":
        spec = {**spec, "kind": "inspect"}
        kind = "inspect"
    subdir = spec.get("cwd") or "."
    cwd = root if subdir == "." or "package" in spec else project_path(root, subdir)
    if not cwd.is_dir():
        raise ValueError("指定的项目子目录不存在。")
    requested = spec.get("timeout_seconds", timeout)
    if isinstance(requested, (int, float)) and 0 < requested <= 3600:
        timeout = requested
    images_before = review_files.before(root, spec)
    result = dict(
        check_id=uuid4().hex,
        kind=kind,
        path=spec.get("path") or ".",
        command=redact(argv),
        platform=sys.platform,
        execution="windows-restricted" if os.name == "nt" else "native",
        spec=redact(spec),
        status="failed",
        exit_code=None,
        cwd=str(cwd),
        started=time.time(),
        files=[],
    )
    from ..studio.activity import command_name

    heading = {"setup": "配置环境", "inspect": "检查项目", "test": "执行测试", "entry": "验证入口"}
    progress("打开浏览器验证操作" if kind == "browser" else heading[kind] + " · " + command_name(argv))
    detail = ""
    env = clean_env(root)
    if argv and isinstance(argv[0], str):
        alias = toolchain.key(argv[0])
        if alias in toolchain.active() and toolchain.env_name(alias) in env:
            result["project_tool"] = dict(command=alias, sha=toolchain.active()[alias]["sha"])
    log = folder / "output.log"
    phase = "browser" if kind == "browser" else "command"
    try:
        # Recovered batches and direct tools may predate plan validation.
        log.touch()
        validate_artifacts(spec)
        outputs = {name: project_path(root, name) for name in spec.get("produces", [])}
        original = {
            name: (file.stat().st_mtime_ns, file.stat().st_size)
            for name, file in outputs.items()
            if file.is_file()
        }
        with log.open("wb") as output, launch_evidence.observe(root, spec, cwd, result, command) as cwd:
            remaining_window()
            validate_browser_specs([spec])
            desktop = "desktop" in spec
            if desktop and (spec["desktop"] != "isolated" or is_git_command(argv)):
                raise CommandDeclarationError('desktop 仅支持普通命令使用 "isolated" 独立测试桌面。')
            offline = "network" in spec
            if offline and (spec["network"] != "offline" or is_git_command(argv)):
                raise CommandDeclarationError('network 仅支持 Windows 命令复测使用 "offline" 离线容器。')
            if kind == "inspect" and is_git_command(argv):
                result["execution"] = "branch"
                if subdir != "." or outputs:
                    raise ValueError("版本查询从项目根目录执行，不会生成交付物。")
                result["exit_code"], text = read_git(git_repo or root, argv, base=baseline)
                output.write(text.encode("utf8"))
            elif kind == "browser":
                result["browser"] = {}
                detail, names = browser_check(cwd, spec, env, folder, output, progress, result["browser"])
                result.update(exit_code=0, downloads=names)
            else:
                options = {"offline": True} if offline else {}
                if offline_desktop_compat:
                    options["offline_desktop_compat"] = True
                    result["desktop_compat"] = "offline-shared-read"
                    progress("本次手动启用离线兼容读取 · 可读 Windows 明确共享给所有应用的文件")
                if observation:
                    options["observation"] = observation
                if offline or (desktop and os.name == "nt"):
                    phase = "environment"
                    result["execution"] = "not_started"
                if desktop and os.name == "nt":
                    # The Windows shell opens %USERPROFILE%/Desktop even when a
                    # file dialog has an initial directory. Keep it project-local.
                    private_desktop = project_path(root, ".se-local/Desktop", allow_cache=True)
                    private_desktop.mkdir(exist_ok=True)
                if offline:
                    progress("准备离线容器 · 仅限制本次命令及其子进程")
                preparing = time.monotonic()
                with process(cwd, argv, env, output, desktop=desktop, **options) as proc, _command_clock(
                    result, preparing, timeout
                ) as deadline:
                    phase = "command"
                    if offline:
                        result["execution"] = "windows-appcontainer"
                    if desktop:
                        result["execution"] = "windows-isolated-desktop"
                    if offline:
                        progress("离线验证器已启动，等待命令结果 · " + command_name(argv))
                    with log.open("rb") as stream:
                        while proc.poll() is None:
                            if observation and observation.failed.is_set():
                                raise ValueError("同组另一命令未通过，已停止等待并发检查。")
                            remaining = min(deadline - time.monotonic(), remaining_window())
                            if remaining <= 0:
                                raise subprocess.TimeoutExpired(argv, timeout)
                            try:
                                result["exit_code"] = proc.wait(timeout=min(1.2, remaining))
                            except subprocess.TimeoutExpired:
                                # Keep workers responsive without storing large streams in SQLite.
                                part = stream.read(8192)
                                if part:
                                    progress("终端 · " + redact(part.decode("utf8", "replace"))[-1000:])
                                if log.stat().st_size > 32 * 1024 * 1024:
                                    raise ValueError("控制台输出已超过 32 MB，请改用精简日志后复验。")
                        result["exit_code"] = proc.returncode
        if (desktop or offline) and result["exit_code"] == 126:
            with log.open("rb") as stream:
                if stream.read(128).startswith(("无法启动独立测试桌面。".encode(), "无法启动离线测试容器。".encode())):
                    phase = "environment"
                    result.update(execution="not_started", exit_code=None)
                    raise OSError("项目命令未启动。请核实 Windows 会话、容器和作业限制。")
        if result["exit_code"] != 0:
            raise ValueError("命令退出码 " + str(result["exit_code"]))
        if offline:
            result["network"] = dict(mode="offline", isolation="windows-appcontainer", capabilities=0)
        phase = "expectation"
        browser = result.get("browser", {})
        verify_output(log, browser.get("resolved_expect", spec.get("expect")), browser.get("matched_text", []))
        phase = "artifact"
        for name in outputs:
            if kind == "browser" and name in result.get("downloads", []):
                # Playwright saved the observed download directly in evidence.
                # An extra source-tree copy would turn generated data into source.
                if not project_path(folder, name).is_file():
                    raise ValueError("浏览器下载文件未保存 " + name)
                continue
            source = project_path(root, name)
            if not source.is_file() or not source.stat().st_size:
                raise ValueError("未生成预期文件 " + name)
            if original.get(name) == (source.stat().st_mtime_ns, source.stat().st_size):
                result["unchanged_output"] = name
                raise ValueError(
                    "命令未更新已有产物，不能作为本次生成的证据 "
                    + name
                    + "。若是源码或已有资源，Git 会自动归档，请纠正声明，不要改动源码来满足打包检查。"
                )
            dest = project_path(folder, name)
            if dest.exists():
                raise ValueError("产物名重复")
            dest.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(source, dest)
        result["status"] = "passed"
    except CommandDeclarationError as exc:
        result.update(failure_stage="declaration", execution="not_started")
        detail = str(exc)
    except Blocked:
        raise
    except Exception as exc:
        result["failure_stage"] = phase
        detail = ("执行超时" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)) + "\n" + detail
        if isinstance(exc, (FileNotFoundError, ImportError)):
            result["status"] = "blocked"
            result["failure_stage"] = "environment"
    if log.stat().st_size > 32 * 1024 * 1024:
        result["status"] = "failed"
        with log.open("rb+") as fp:
            fp.truncate(32 * 1024 * 1024)
        result["failure_stage"] = "log"
        detail += "\n输出超限，已截断，请精简日志。"
    output = redact(log.read_text("utf-8", errors="replace") + "\n" + detail).strip()
    if kind == "test" and re.search(
        r"(?im)^\s*(?:Ran 0 tests?\b|# tests 0\b|collected 0 items|no tests (?:ran|found)|# pass 0\b)", output
    ):
        result["status"] = "failed"
        result["failure_stage"] = "evidence"
        output += "\n没有执行有效测试。"
    if (
        kind in ("entry", "test")
        and argv
        and (
            Path(str(argv[0])).stem.lower() in ("echo", "true", "pwd", "ls", "whoami")
            or len(argv) == 1
            and argv[0] in ("python", "node")
            or version_probe(argv)
        )
    ):
        result["status"] = "failed"
        result["failure_stage"] = "evidence"
        output += "\n环境探测不能作为功能验证。"
    if result["status"] != "passed":
        hint = locator_hint(result.get("browser")) or failure_hint(output, argv if result["exit_code"] else None)
        if hint:
            result["hint"] = hint
    log.write_text(output, "utf-8")
    review_files.collect(root, folder, spec, images_before, result, later=later_screenshots)
    result.update(detail=output[-6000:] or "命令正常退出，无控制台输出", finished=time.time())
    if len(output) > len(result["detail"]):
        result["output_truncated"] = True
    for file in folder.rglob("*"):
        if file.is_file():
            result["files"].append(
                dict(
                    name=file.relative_to(folder).as_posix(),
                    size=file.stat().st_size,
                    sha256=file_sha256(file),
                )
            )
    return result
