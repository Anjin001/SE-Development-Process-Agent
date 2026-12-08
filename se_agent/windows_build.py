"""Build an approved desktop source tree and record the actual self-test."""
import argparse
import ast
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

DESKTOP_TEST_TIMEOUT_SECONDS = 180


class BuildStepError(ValueError):
    def __init__(self, log_name, exit_code, tail, source, *, timeout=None):
        self.log_name = log_name
        self.exit_code = exit_code
        lines = [line.strip() for line in tail.splitlines()
                 if line.strip() and not line.startswith(("exit_code=", "timeout_seconds="))]
        self.frames = []
        for filename, line, function in re.findall(r'File "([^"]+)", line (\d+)(?:, in ([^\r\n]+))?', tail):
            path = Path(filename)
            try:
                relative = path.relative_to(source).as_posix() if path.is_absolute() else path.as_posix()
            except ValueError:
                continue
            if not relative.startswith(("../", "<")):
                self.frames.append((relative, line, function))
        stack = " → ".join(f"{path}:{line}" + (f" ({function})" if function else "")
                           for path, line, function in self.frames[-4:])
        usage_errors = [line for line in lines if re.match(
            r"^(?:unknown|unrecognized|invalid) (?:option|argument)s?(?=[:\s])", line, re.I)]
        errors = [line for line in lines if re.match(r"^(?:error\b|fail(?:ed)?\b|(?:\w+\.)*\w*(?:Error|Exception):)", line, re.I)]
        errors += usage_errors
        missing_detail = "超时前没有输出" if timeout is not None else "命令未返回错误详情"
        explanation = (errors or lines or [missing_detail])[-1][:350]
        self.diagnostic = next((line[:350] for line in reversed(errors)
                                if re.match(r"^(?:\w+\.)*\w*(?:Error|Exception):", line)), explanation)
        # Applications may catch several real exceptions before reporting a generic FAIL.
        # Keep distinct underlying messages even when each fallback logs the same error.
        causes = {}
        for line in lines:
            if line.startswith("Warning:"):
                _, _, message = line.removeprefix("Warning:").strip().partition(": ")
                causes.setdefault(message or line, line[:230])
            elif line in errors and line[:350] != explanation:
                causes.setdefault(line, line[:230])
        self.repair_paths = []
        if timeout is None:
            self.repair_paths = [frame[0] for frame in reversed(self.frames)]
            if self.frames and "'NoneType' object has no attribute" in tail:
                caller = _explicit_none_caller(source, self.frames)
                if caller:
                    self.repair_paths.insert(0, caller)
            if not self.repair_paths and errors:
                self.repair_paths = _diagnostic_sources(source, errors)
        detail = "；".join(list(causes.values())[-3:])
        status = f"运行超过 {timeout} 秒" if timeout is not None else f"退出码 {exit_code}"
        super().__init__(f"{log_name} {status}：{explanation}"
                         + (f"。底层错误：{detail}" if detail else "")
                         + (f"。源码位置：{stack}" if stack else ""))


def _explicit_none_caller(source, frames):
    """Prefer the call site only when the failing attribute's receiver was passed literal None."""
    if len(frames) < 2:
        return None
    caller, at, _ = frames[-2]
    callee, line, method = frames[-1]
    try:
        target = ast.parse((source / callee).read_text(encoding="utf-8-sig"))
        origin = ast.parse((source / caller).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, SyntaxError):
        return None
    for fn in ast.walk(target):
        if not isinstance(fn, ast.FunctionDef) or fn.name != method or not fn.lineno <= int(line) <= fn.end_lineno:
            continue
        args = [a.arg for a in fn.args.posonlyargs + fn.args.args]
        names = {fn.name}
        if method == "__init__":
            names = {cls.name for cls in ast.walk(target) if isinstance(cls, ast.ClassDef) and fn in cls.body}
            args = args[1:]
        receivers = {attr.value.id for attr in ast.walk(fn) if isinstance(attr, ast.Attribute)
                     and attr.lineno == int(line) and isinstance(attr.value, ast.Name)}
        for call in ast.walk(origin):
            if not isinstance(call, ast.Call) or not call.lineno <= int(at) <= call.end_lineno:
                continue
            name = getattr(call.func, "id", getattr(call.func, "attr", ""))
            if name not in names:
                continue
            actual = [*zip(args, call.args), *((kw.arg, kw.value) for kw in call.keywords)]
            if any(arg in receivers and isinstance(value, ast.Constant) and value.value is None
                   for arg, value in actual):
                return caller
    return None


def _diagnostic_sources(source, errors):
    """Resolve a caught error only if its diagnostic has one identifiable source."""
    owners = set()
    for path in source.rglob("*.py"):
        if not path.is_file() or not path.resolve().is_relative_to(source.resolve()) or path.stat().st_size > 1024 * 1024:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        except (OSError, SyntaxError, UnicodeError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            first = node.args[0]
            if isinstance(first, ast.JoinedStr) and first.values:
                first = first.values[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                prefix = first.value.split("%", 1)[0].strip()
                if len(prefix) >= 12 and any(line.startswith(prefix) for line in errors):
                    owners.add(path.relative_to(source).as_posix())
    return list(owners) if len(owners) == 1 else []


def build_python(source, *, needs_pdf=False, for_probe=False):
    override = os.environ.get("SE_AGENT_BUILD_PYTHON")
    current = Path(sys.executable)
    candidates = [Path(override)] if override else [
        current, *(Path(drive) / "Anaconda" / "python.exe" for drive in (current.anchor, source.anchor) if drive),
    ]
    dependencies = ["tkinter" if for_probe else "PyInstaller"]
    if needs_pdf:
        dependencies.append("reportlab")
    imports = "import " + ", ".join(dependencies)
    for candidate in dict.fromkeys(candidates):
        if not candidate.is_file():
            continue
        try:
            check = subprocess.run([str(candidate), "-c", imports], capture_output=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if check.returncode == 0:
            return str(candidate)
    required = " 和 ".join(dependencies)
    raise OSError(f"找不到已安装 {required} 的打包 Python。"
                  "请将 SE_AGENT_BUILD_PYTHON 设置为该解释器的完整路径。")


class ExportVerificationError(ValueError):
    def __init__(self, message, repair_path):
        self.repair_path = repair_path
        super().__init__(message)


def check_desktop_self_test(tree, filename="desktop_main.py"):
    """Keep desktop self-tests independent of the GUI entry and Python CLI."""
    self_test = next((node for node in tree.body if isinstance(node, ast.FunctionDef)
                      and node.name in ("run_self_test", "self_test")), None)
    if not self_test:
        return
    launchers = {"run", "call", "check_call", "check_output", "Popen"}
    modules, functions = set(), set()
    sys_modules, python_names = set(), set()
    assignments = {}
    for node in [*tree.body, *ast.walk(self_test)]:
        if isinstance(node, ast.Import):
            modules.update(alias.asname or alias.name for alias in node.names if alias.name == "subprocess")
            sys_modules.update(alias.asname or alias.name for alias in node.names if alias.name == "sys")
        elif isinstance(node, ast.ImportFrom) and node.module == "subprocess" and not node.level:
            functions.update(alias.asname or alias.name for alias in node.names if alias.name in launchers)
        elif isinstance(node, ast.ImportFrom) and node.module == "sys" and not node.level:
            python_names.update(alias.asname or alias.name for alias in node.names if alias.name == "executable")
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    assignments[target.id] = node.value if target.id not in assignments else None

    def resolve(node):
        seen = set()
        while isinstance(node, ast.Name) and node.id in assignments and node.id not in seen:
            seen.add(node.id)
            node = assignments[node.id]
        return node

    def is_self_script(node):
        node = resolve(node)
        if isinstance(node, ast.Name):
            return node.id == "__file__"
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value.replace("\\", "/") in (filename, "./" + filename)
        if isinstance(node, ast.Call) and not node.keywords:
            if isinstance(node.func, ast.Name) and node.func.id in ("str", "Path") and len(node.args) == 1:
                return is_self_script(node.args[0])
            if isinstance(node.func, ast.Attribute) and node.func.attr in ("absolute", "resolve") and not node.args:
                return is_self_script(node.func.value)
        return False

    def is_python(node):
        node = resolve(node)
        if isinstance(node, ast.Attribute):
            return node.attr == "executable" and isinstance(node.value, ast.Name) and node.value.id in sys_modules
        if isinstance(node, ast.Name):
            return node.id in python_names
        return (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and re.fullmatch(r"(?:py|pythonw?(?:\d+(?:\.\d+)*)?)(?:\.exe)?",
                                 node.value.replace("\\", "/").rsplit("/", 1)[-1], re.I))

    for call in ast.walk(self_test):
        if not isinstance(call, ast.Call):
            continue
        func = call.func
        if not ((isinstance(func, ast.Name) and func.id in functions)
                or (isinstance(func, ast.Attribute) and func.attr in launchers
                    and isinstance(func.value, ast.Name) and func.value.id in modules)):
            continue
        command = resolve(call.args[0] if call.args else next((kw.value for kw in call.keywords if kw.arg == "args"), None))
        if not isinstance(command, (ast.List, ast.Tuple)) or len(command.elts) < 2:
            continue
        launcher, *arguments = [resolve(arg) for arg in command.elts]
        while (arguments and isinstance(arguments[0], ast.Constant)
               and arguments[0].value in ("-B", "-u", "-E", "-I", "-s", "-S")):
            arguments.pop(0)
        if not arguments:
            continue
        target, *flags = arguments
        app_flags = ("--self-test", "--gui-test")
        if (is_python(launcher) and isinstance(target, ast.Constant) and target.value in app_flags):
            raise ExportVerificationError(
                f"{filename} 第 {call.lineno} 行把 {target.value} 直接传给了 Python 解释器。"
                "该参数属于应用入口。源码自测应直接调用业务和导出函数，窗口由独立的 --gui-test 验证。",
                filename)
        if is_self_script(target) and (not flags or any(
                isinstance(arg, ast.Constant) and arg.value in app_flags for arg in flags)):
            raise ExportVerificationError(
                f"{filename} 第 {call.lineno} 行的自测启动了自身入口。"
                "无参数启动会等待窗口关闭，--self-test 会递归调用，--gui-test 会打开窗口。"
                "自测应直接调用核心业务与导出函数，"
                "检查实际结果后退出。窗口由 --gui-test 验证。", filename)


def check_desktop_framework(entry, gui):
    """Validate the Tk entry against the approved GUI before executing it."""
    def imported_roots(tree):
        return {name.partition(".")[0] for node in ast.walk(tree)
                for name in ([node.module] if isinstance(node, ast.ImportFrom) and node.module and not node.level
                             else [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])}

    if "tkinter" not in imported_roots(gui):
        return
    for path, tree in (("app/gui.py", gui), ("desktop_main.py", entry)):
        qt = sorted(imported_roots(tree) & {"PyQt5", "PyQt6", "PySide2", "PySide6"})
        if qt:
            raise ExportVerificationError(
                f"{path} 导入 {'、'.join(qt)}，与已批准的 Tkinter 窗口契约冲突。"
                "入口和自测应沿用 app.gui 的 Tkinter 接口。", path)


def verify_exam_export(folder, export_format):
    path = folder / ("exam." + export_format)
    if not path.is_file() or path.is_symlink():
        raise ExportVerificationError(f"功能测试没有实际保存 {path.name}。", "desktop_main.py")
    exporter = f"app/export_{export_format}.py"
    if path.stat().st_size > 16 * 1024 * 1024:
        raise ExportVerificationError(f"{path.name} 超过测试文件大小上限。", exporter)
    raw = path.read_bytes()
    if export_format == "pdf":
        if not raw.startswith(b"%PDF-") or b"%%EOF" not in raw[-1024:] or len(raw) < 100:
            raise ExportVerificationError("导出的 exam.pdf 不是完整的 PDF 文件。", exporter)
        if b"/FontFile2" not in raw and b"/FontFile3" not in raw:
            raise ExportVerificationError("导出的 exam.pdf 没有可核对的嵌入字体，请用实际注册的中文字体绘制试卷。", exporter)
    else:
        try:
            if not raw.decode("utf-8-sig").strip():
                raise ExportVerificationError("试卷为空。", exporter)
        except UnicodeDecodeError as error:
            raise ExportVerificationError("导出的 exam.txt 无法按 UTF-8 读取。", exporter) from error
    return hashlib.sha256(raw).hexdigest()


class DesktopWiringError(ValueError):
    def __init__(self, missing):
        self.repair_path = "app/gui.py" if any(module.startswith("app.export_") for module in missing) else "desktop_main.py"
        super().__init__("桌面联通检查失败，未调用上游模块：" + "、".join(missing)
                         + f"。优先修复 {self.repair_path}，移除替代上游模块的模拟实现。")


def check_exam_gui_wiring(gui, export_format):
    exporter = f"app.export_{export_format}"
    if exporter not in called_modules((gui,), (exporter,)):
        raise DesktopWiringError([exporter])


def check_desktop_wiring(source, export_format):
    entry = source / "desktop_main.py"
    tree = ast.parse(entry.read_text(encoding="utf-8-sig"), filename=str(entry))
    required = ("app.engine", "app.gui", f"app.export_{export_format}")
    for module in required:
        if not (source / (module.replace(".", "/") + ".py")).is_file():
            raise ValueError(f"桌面入口缺少上游模块 {module}。")
    # The entry can delegate to the GUI; verify the calls across the two modules.
    gui = ast.parse((source / "app/gui.py").read_text(encoding="utf-8-sig"), filename="app/gui.py")
    missing = [module for module in required if module not in called_modules((tree, gui), required)]
    if missing:
        raise DesktopWiringError(missing)
    check_exam_gui_wiring(gui, export_format)


def called_modules(trees, required):
    called = set()
    for syntax in trees:
        nodes = list(ast.walk(syntax))
        bindings = {}
        for node in nodes:
            if isinstance(node, ast.Import):
                for item in node.names:
                    bindings[item.asname or item.name] = item.name
            elif isinstance(node, ast.ImportFrom) and node.module:
                prefix = "app." if node.level == 1 else ""
                for item in node.names:
                    bindings[item.asname or item.name] = f"{prefix}{node.module}.{item.name}"
            elif isinstance(node, ast.ImportFrom) and node.level == 1:
                for item in node.names:
                    bindings[item.asname or item.name] = f"app.{item.name}"
        for node in nodes:
            if not isinstance(node, ast.Call):
                continue
            parts = []
            target = node.func
            while isinstance(target, ast.Attribute):
                parts.insert(0, target.attr)
                target = target.value
            if isinstance(target, ast.Name):
                parts.insert(0, target.id)
                name = ".".join(parts)
                for alias, imported in bindings.items():
                    if name == alias or name.startswith(alias + "."):
                        qualified = imported + name[len(alias):]
                        called.update(module for module in required if qualified.startswith(module + "."))
    return called


def desktop_window_factory(tree):
    """Resolve the public Tk window constructor without importing generated code."""
    if any(isinstance(node, ast.FunctionDef) and node.name == "create_ui"
           and ast.unparse(node.args) == "root" for node in tree.body):
        return "create_ui", "provided"
    candidates = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name.startswith("_"):
            continue
        constructor = next((method for method in node.body if isinstance(method, ast.FunctionDef)
                            and method.name == "__init__"), None)
        if not constructor:
            continue
        signature = ast.unparse(constructor.args)
        if signature == "self, root":
            candidates.append((node.name, "provided"))
        elif signature == "self":
            if any(ast.unparse(base) in ("tk.Tk", "tkinter.Tk", "Tk") for base in node.bases):
                candidates.append((node.name, "instance"))
            elif any(isinstance(statement, ast.Assign)
                     and any(ast.unparse(target) == "self.root" for target in statement.targets)
                     and isinstance(statement.value, ast.Call)
                     and ast.unparse(statement.value.func) in ("tk.Tk", "tkinter.Tk", "Tk")
                     for statement in constructor.body):
                candidates.append((node.name, "attribute"))
    return candidates[0] if len(candidates) == 1 else None


def desktop_window_probe(source):
    interface = desktop_window_factory(ast.parse((source / "app/gui.py").read_text(encoding="utf-8-sig")))
    if interface is None:
        return None
    factory, mode = interface
    setup = {
        "provided": "root = tk.Tk()\n",
        "instance": f"root = {factory}()\n",
        "attribute": f"window = {factory}()\nroot = window.root\n",
    }[mode]
    create = f"    window = {factory}(root)\n" if mode == "provided" else ""
    return (
        "import tkinter as tk\n"
        f"from app.gui import {factory}\n"
        + setup +
        "try:\n"
        + create +
        "    root.update()\n"
        "    if not root.winfo_viewable():\n"
        "        raise RuntimeError('Tk window is not visible')\n"
        "    print('Tk window opened successfully')\n"
        "finally:\n"
        "    root.destroy()\n"
    )


def run_build_step(command, cwd, log_file, timeout, *, source, evidence_dir=None):
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1",
               PYTHONUTF8="1")
    if evidence_dir is not None:
        env["SE_AGENT_TEST_OUTPUT_DIR"] = str(evidence_dir)
    header = (subprocess.list2cmdline(command) + "\n").encode("utf-8")
    with log_file.open("wb") as log:
        log.write(header)
        log.flush()
        try:
            # stdin 必须显式接空：生成的程序若调用 input()，会抢走服务进程的终端
            # 输入并一直卡住，直到超时。
            result = subprocess.run(command, cwd=cwd, stdout=log, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, timeout=timeout, env=env)
            log.write(f"\nexit_code={result.returncode}\n".encode("ascii"))
        except subprocess.TimeoutExpired:
            result = None
            log.write(f"\ntimeout_seconds={timeout}\n".encode("ascii"))
    if result is None or result.returncode:
        with log_file.open("rb") as log:
            # log.seek(...) 本身有返回值，套在 log.seek(len(header), ...) 里算的是
            # 「先定位到 header 长度处再求偏移」，短日志会得到空 tail。
            log.seek(0, os.SEEK_END)
            size = log.tell()
            log.seek(max(len(header), size - 4096) if size > 4096 else 0)
            tail = log.read().decode("utf-8", errors="replace").strip()
        raise BuildStepError(log_file.name, result.returncode if result else None, tail, source,
                             timeout=timeout if result is None else None)


def run_source_gui_test(source, python, folder, log_file, *, export_format=None):
    outputs = folder / "outputs"
    outputs.mkdir()
    run_build_step([python, "-B", str(source / "desktop_main.py"), "--gui-test"], folder, log_file,
                   DESKTOP_TEST_TIMEOUT_SECONDS,
                   source=source, evidence_dir=outputs)
    if export_format:
        verify_exam_export(outputs, export_format)


def build(source, delivery, name, *, gui_test=False, export_format=None, cli=False, commit=None):
    if os.name != "nt":
        raise ValueError("Windows EXE 必须在 Windows 上构建。")
    if not name or not name.isascii() or not name.replace("-", "").replace("_", "").isalnum():
        raise ValueError("请提供不带扩展名的 EXE 名称。")
    source, delivery = Path(source).resolve(), Path(delivery).resolve()
    entry = source / ("app/cli.py" if cli else "desktop_main.py")
    if not entry.is_file():
        raise ValueError(f"缺少程序入口 {entry.relative_to(source)}。")
    gui = source / "app/gui.py"
    if not cli:
        tree = ast.parse(entry.read_text(encoding="utf-8-sig"))
        if export_format:
            check_desktop_wiring(source, export_format)
        check_desktop_self_test(tree)
        if gui.is_file():
            check_desktop_framework(tree, ast.parse(gui.read_text(encoding="utf-8-sig")))
    python = build_python(source, needs_pdf=export_format == "pdf" or (source / "app" / "export_pdf.py").is_file())
    delivery.mkdir(parents=True, exist_ok=True)
    (delivery / "acceptance.json").unlink(missing_ok=True)
    filename = name + ".exe"

    def run(command, cwd, log_path, timeout, *, evidence_dir=None):
        run_build_step(command, cwd, delivery / log_path, timeout, source=source, evidence_dir=evidence_dir)

    with TemporaryDirectory(prefix="se-agent-build-", ignore_cleanup_errors=True) as directory:
        scratch = Path(directory)
        preflight = scratch / "preflight"
        preflight.mkdir()
        if export_format:
            probe = desktop_window_probe(source) if (source / "app/gui.py").is_file() else None
            if probe:
                run([python, "-c", probe], source, "source-window.log", 30)
        if cli:
            run([python, "-m", "app.cli", "--help"], source, "source-self-test.log", 60)
        else:
            run([python, str(entry), "--self-test"], source, "source-self-test.log", 60,
                evidence_dir=preflight)
        if export_format:
            verify_exam_export(preflight, export_format)
        if gui_test and not cli:
            gui_preflight = scratch / "source-gui-test"
            gui_preflight.mkdir()
            run_source_gui_test(source, python, gui_preflight, delivery / "source-gui-test.log",
                                export_format=export_format)
        command = [python, "-m", "PyInstaller", "--onefile", "--name", name,
                   "--distpath", str(scratch), "--workpath", str(scratch / "work"),
                   "--specpath", str(scratch)]
        if export_format in ("pdf", "txt"):
            # These Tkinter exam builds do not use ML or Qt. Optional imports
            # from the shared Anaconda environment can otherwise activate hooks.
            for module in ("torch", "PyQt5", "PyQt6", "PySide2", "PySide6"):
                command.extend(["--exclude-module", module])
        if cli:
            # Match python -m app.cli, including package-relative imports.
            launcher = scratch / "cli_entry.py"
            launcher.write_text("from app.cli import main\nif __name__ == '__main__':\n    raise SystemExit(main())\n",
                                encoding="utf-8")
            command.extend(["--paths", str(source), str(launcher)])
        else:
            command.append(str(entry))
        run(command, source, "build.log", 900)
        binary = scratch / filename
        if not binary.is_file() or binary.stat().st_size == 0:
            raise ValueError(f"构建命令未产出 {filename}。")
        exports = {}
        def run_exam_test(flag, label):
            folder = scratch / label
            folder.mkdir()
            run([str(binary), flag], scratch, label + ".log", DESKTOP_TEST_TIMEOUT_SECONDS,
                evidence_dir=folder if export_format else None)
            if export_format:
                exports[label] = verify_exam_export(folder, export_format)
                shutil.copyfile(folder / ("exam." + export_format), delivery / (label + "-exam." + export_format))

        run_exam_test("--help" if cli else "--self-test", "self-test")
        if gui_test:
            run_exam_test("--gui-test", "gui-test")
        digest = hashlib.sha256()
        with binary.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        sha = digest.hexdigest()
        shutil.copyfile(binary, delivery / filename)
    evidence = dict(build_command=subprocess.list2cmdline(command), build_exit_code=0,
                    self_test_exit_code=0, gui_verified=gui_test, sha256={filename: sha})
    if commit:
        evidence["source_commit"] = commit
    evidence["binary_probe"] = "--help" if cli else "--self-test"
    if exports:
        evidence["tested_exports"] = {label + "-exam." + export_format: digest for label, digest in exports.items()}
    if gui_test:
        evidence["gui_test_exit_code"] = 0
        (delivery / "gui-verification.md").write_text(
            f"# 自动图形测试\n\nSHA-256: {sha}\n\n"
            f"`{filename} --gui-test` 实际执行并返回 0，输出见 gui-test.log。\n", encoding="utf-8")
    (delivery / "acceptance.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(f"{delivery / filename}\nSHA-256 {sha}")
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    parser.add_argument("delivery")
    parser.add_argument("name")
    parser.add_argument("--gui-test", action="store_true")
    args = parser.parse_args()
    try:
        build(args.source, args.delivery, args.name, gui_test=args.gui_test)
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"{error}\n")


def build_commit(repo, commit, delivery, name, *, export_format=None, cli=False):
    """Export the reviewed Git tree so dirty worktree files are excluded."""
    with TemporaryDirectory(prefix="se-agent-source-", ignore_cleanup_errors=True) as directory:
        root = Path(directory)
        archive = root / "source.zip"
        # text=True 会用系统默认代码页（中文 Windows 是 cp936）解码 git 的 UTF-8
        # 输出，遇到中文路径直接抛 UnicodeDecodeError，result.stderr 变成 None，
        # 紧接着的 .strip() 抛 AttributeError，外层 except 接不住。
        result = subprocess.run(["git", "archive", "--format=zip", "-o", str(archive), commit],
                                cwd=repo, capture_output=True, encoding="utf-8",
                                errors="replace", timeout=60)
        if result.returncode:
            raise ValueError(f"无法导出已审查的提交 {commit}：{(result.stderr or '').strip()}")
        source = root / "source"
        with ZipFile(archive) as snapshot:
            snapshot.extractall(source)
        return build(source, delivery, name, gui_test=not cli, export_format=export_format, cli=cli, commit=commit)


if __name__ == "__main__":
    main()
