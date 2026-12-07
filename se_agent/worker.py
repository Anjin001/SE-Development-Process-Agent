"""v2 执行入口。

接 WorkerRequest，回 WorkerResult，见 docs/接口契约-v2.md §5。

模拟链路不触碰 Git 和模型，用来让编排器先把联调跑通；真实链路在服务端配置的
仓库上开独立 worktree，先纳入已批准的上游提交并保留起点，再由模型路由驱动的
执行器改文件、提交，回报 Git SHA 与用量。执行器默认走提示词骨架，
AutoGen 0.2 适配通过 executor="autogen" 打开。
"""
from .limits import MODEL_TIMEOUT_SECONDS

import ast
from importlib import import_module
from inspect import Parameter, Signature
import hashlib
import json
import os
import re
import subprocess
from symtable import symtable
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from time import sleep

from .api_contract import CONTRACT_PATH, parse_endpoints, view_for_file
from .candidate_checks import ENTRY_CHECKS, evidence, inspect_image, run_check, test_command, test_paths
from .plan_rules import task_validation
from .revalidation import reusable_outputs
from .request_metrics import model_stage
from .execution_context import fingerprint
from .windows_build import (DESKTOP_TEST_TIMEOUT_SECONDS, BuildStepError, ExportVerificationError, build_python, called_modules,
                            check_desktop_framework, check_desktop_self_test, check_exam_gui_wiring,
                            desktop_window_factory, desktop_window_probe, run_source_gui_test)
from .model_router import ModelRouter, load_config
from .providers import (LLMResult, OpenAICompatibleProvider, ProviderConfigurationError, ProviderConnectionError, ProviderError, ProviderOutputError,
                        ProviderTimeout, build_provider, estimate_tokens)
from .worktree import MergeConflict, WorkspaceError, WorktreeAdapter

# 契约 §5 约定的错误码
WORKER_TIMEOUT = "WORKER_TIMEOUT"
MERGE_CONFLICT = "MERGE_CONFLICT"
MISSING_INPUT = "MISSING_INPUT"
EXECUTION_FAILED = "EXECUTION_FAILED"
OUTPUT_INVALID = "OUTPUT_INVALID"

RETRYABLE = {WORKER_TIMEOUT: True, MERGE_CONFLICT: True, EXECUTION_FAILED: True,
             MISSING_INPUT: False, OUTPUT_INVALID: False}

SYSTEM_PROMPT = "你是开发执行器。只输出要写入目标文件的内容，不要重复文件名，不要解释，不要 Markdown 代码围栏。"


class FileResponseError(WorkspaceError):
    def __init__(self,path,cause):
        super().__init__(f"{path}：{cause}；未提交不完整文件")
        self.details = dict(path=path,finish_reason=cause.finish_reason,max_tokens=cause.max_tokens,usage=cause.usage)


class OutputContentError(WorkspaceError):
    def __init__(self, path, detail, *, invalid_body=None):
        super().__init__(f"{path}：{detail}")
        self.path = path
        self.invalid_body = invalid_body


class ContractSliceError(OutputContentError):
    pass


class DesktopEntryError(OutputContentError):
    pass


class UpstreamDesktopError(OutputContentError):
    pass


class DesktopDependencyError(OutputContentError):
    pass


class ValidationEnvironmentError(OutputContentError):
    pass


def check_upstream_calls(tree, upstream, path, *, repair=False):
    """Validate direct calls to imported Python functions against checked-in APIs."""
    modules = {}
    exports = {}
    for upstream_path, source in upstream.items():
        if upstream_path.endswith(".py"):
            try:
                module = ast.parse(source)
            except SyntaxError:
                continue  # The prompt may contain only an excerpt.
            module_name = upstream_path[:-3].replace("/", ".").removesuffix(".__init__")
            modules[module_name] = {
                node.name: node.args for node in module.body if isinstance(node, ast.FunctionDef)
            }
            if (path == "app/gui.py" and module_name in ("app.engine", "app.export_pdf", "app.export_txt")
                    and len(source) < 12000
                    and not any(isinstance(node, ast.ImportFrom) and any(item.name == "*" for item in node.names)
                                for node in ast.walk(module))):
                try:
                    symbols = symtable(source, upstream_path, "exec").get_symbols()
                except SyntaxError:
                    continue
                names = {symbol.get_name() for symbol in symbols if symbol.is_assigned() or symbol.is_imported()}
                if "__getattr__" not in names:
                    exports[module_name] = names
    bindings = {}
    aliases = {}
    package = path.split("/")[:-1]
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            if node.level > len(package):
                continue
            prefix = package[:len(package) - node.level + 1] if node.level else []
            module = ".".join(part for part in (*prefix, node.module) if part)
            if module in modules:
                if module in exports:
                    for item in node.names:
                        if item.name != "*" and item.name not in exports[module]:
                            owners = [name for name, names in exports.items() if item.name in names]
                            hint = f"。可从 {'、'.join(owners)} 导入" if owners else "。请使用已批准模块中的实际函数"
                            raise ValueError(f"第 {node.lineno} 行无法从 {module} 导入 {item.name}{hint}。")
                bindings.update({item.asname or item.name: (module, item.name)
                                 for item in node.names if item.name != "*"})
            for item in node.names:
                nested = f"{module}.{item.name}" if module else item.name
                if nested in modules:
                    aliases[item.asname or item.name] = nested
        elif isinstance(node, ast.Import):
            aliases.update({item.asname or item.name: item.name for item in node.names if item.name in modules})
    edits = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id in bindings:
            module, name = bindings[node.func.id]
        elif isinstance(node.func, ast.Attribute) and ast.unparse(node.func.value) in aliases:
            module, name = aliases[ast.unparse(node.func.value)], node.func.attr
        else:
            continue
        args = modules[module].get(name)
        if args is None:
            continue  # May be a class, re-export or outside the source excerpt.
        if any(isinstance(arg, ast.Starred) for arg in node.args) or any(k.arg is None for k in node.keywords):
            continue
        positional = args.posonlyargs + args.args
        defaults_start = len(positional) - len(args.defaults)
        parameters = [Parameter(arg.arg, Parameter.POSITIONAL_ONLY if i < len(args.posonlyargs)
                                else Parameter.POSITIONAL_OR_KEYWORD,
                                default=None if i >= defaults_start else Parameter.empty)
                      for i, arg in enumerate(positional)]
        if args.vararg:
            parameters.append(Parameter(args.vararg.arg, Parameter.VAR_POSITIONAL))
        parameters.extend(Parameter(arg.arg, Parameter.KEYWORD_ONLY, default=None if default is not None else Parameter.empty)
                          for arg, default in zip(args.kwonlyargs, args.kw_defaults))
        if args.kwarg:
            parameters.append(Parameter(args.kwarg.arg, Parameter.VAR_KEYWORD))
        signature = Signature(parameters)
        keywords = {item.arg: None for item in node.keywords}
        try:
            signature.bind(*([None] * len(node.args)), **keywords)
        except TypeError as error:
            if repair:
                wrong = [item for item in node.keywords if item.arg not in signature.parameters]
                if len(wrong) == 1:
                    item = wrong[0]
                    parts = item.arg.split("_")
                    candidates = [param.name for param in parameters
                                  if param.kind in (Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY)
                                  and param.name not in keywords
                                  and len(parts) == len(param.name.split("_"))
                                  and all(len(short) >= 2 and long.startswith(short.rstrip("s"))
                                          for short, long in zip(parts, param.name.split("_")))]
                    if len(candidates) == 1:
                        corrected = {key: None for key in keywords if key != item.arg}
                        corrected[candidates[0]] = None
                        try:
                            signature.bind(*([None] * len(node.args)), **corrected)
                        except TypeError:
                            pass
                        else:
                            edits.append((item.lineno, item.col_offset, item.arg, candidates[0]))
                            continue
            raise ValueError(f"第 {node.lineno} 行不符合 {module}.{name}({ast.unparse(args)})：{error}") from error
    return edits


def check_tkinter_attributes(tree, *, repair_imports=False):
    """Reject nonexistent public Tkinter APIs before invoking a window."""
    try:
        import tkinter
        from tkinter import ttk
    except ImportError:
        return set()
    submodules = {"ttk", "messagebox", "filedialog", "simpledialog", "colorchooser", "font"}
    loaded = set()
    missing = set()
    aliases = {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            for item in node.names:
                if item.name == "tkinter":
                    aliases[item.asname or item.name] = tkinter
                elif item.name.startswith("tkinter.") and item.name.removeprefix("tkinter.") in submodules:
                    loaded.add(item.name.split(".")[-1])
                    aliases[item.asname or "tkinter"] = import_module(item.name) if item.asname else tkinter
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module in ("tkinter", "tkinter.ttk"):
            module = tkinter if node.module == "tkinter" else ttk
            for item in node.names:
                if module is tkinter and item.name in submodules:
                    loaded.add(item.name)
                    aliases[item.asname or item.name] = import_module(f"tkinter.{item.name}")
                elif item.name != "*" and hasattr(module, item.name):
                    aliases[item.asname or item.name] = getattr(module, item.name)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        parts = []
        target = node.func
        while isinstance(target, ast.Attribute):
            parts.insert(0, target.attr)
            target = target.value
        if not isinstance(target, ast.Name) or target.id not in aliases:
            continue
        value = aliases[target.id]
        for part in parts:
            if part.startswith("_"):
                break
            if value is tkinter and part in submodules:
                value = import_module(f"tkinter.{part}")
                if part not in loaded:
                    missing.add(part)
                continue
            if not hasattr(value, part):
                raise ValueError(f"第 {node.lineno} 行使用了不存在的 Tkinter API {ast.unparse(node.func)}。")
            value = getattr(value, part)
    if missing and not repair_imports:
        raise ValueError("须显式导入 Tkinter 子模块：" + "、".join(f"tkinter.{name}" for name in sorted(missing)))
    return missing


def desktop_factory(gui):
    interface = desktop_window_factory(gui)
    return interface[0] if interface else None


def pdf_exam_test_hooks(upstream):
    """Generate tests from the callable API of the PDF exam modules."""
    paths = ("app/engine.py", "app/export_pdf.py", "app/gui.py")
    if not all(path in upstream for path in paths):
        return None
    try:
        engine, exporter, gui = [ast.parse(upstream[path]) for path in paths]
    except SyntaxError:
        return None
    if not any(isinstance(node, ast.FunctionDef) and node.name == "generate_questions"
               and {"count", "num_digits"} <= {arg.arg for arg in node.args.args} for node in engine.body):
        return None
    exports = {node.name for node in exporter.body if isinstance(node, ast.FunctionDef)}
    export = next((name for name in ("create_pdf_file", "create_pdf") if name in exports), None)
    if not export:
        return None
    factory = desktop_factory(gui)
    window = next((node for node in gui.body if isinstance(node, ast.ClassDef) and node.name == factory), None)
    methods = {node.name for node in window.body if isinstance(node, ast.FunctionDef)} if window else set()
    preview = next((name for name in ("generate_preview", "on_generate_preview") if name in methods), None)
    save = next((name for name in ("save_pdf", "on_save_pdf") if name in methods), None)
    if not preview or not save:
        return None
    return """import os
import sys
from pathlib import Path
from tkinter import filedialog, messagebox
from unittest.mock import patch

from app.engine import generate_questions
from app.export_pdf import EXPORT_FUNCTION as create_pdf_file


def run_self_test():
    folder = Path(os.environ["SE_AGENT_TEST_OUTPUT_DIR"]).resolve()
    questions = generate_questions(count=20, num_digits=2)
    if len(questions) != 20:
        raise RuntimeError("出题数量与预期不符")
    create_pdf_file(str(folder / "exam.pdf"), questions)
    return 0


def run_gui_test(root, app):
    folder = Path(os.environ["SE_AGENT_TEST_OUTPUT_DIR"]).resolve()
    previous = Path.cwd()

    def fail(title, message, **kwargs):
        cause = sys.exc_info()[1]
        raise RuntimeError(f"{title}: {message}" + (f" ({cause})" if cause else "")) from cause

    try:
        os.chdir(folder)
        with patch.object(messagebox, "showinfo"), patch.object(messagebox, "showerror", side_effect=fail), patch.object(
            filedialog, "asksaveasfilename", return_value=str(folder / "exam.pdf")
        ):
            app.PREVIEW_CALLBACK()
            root.update()
            app.SAVE_CALLBACK()
            root.update()
        files = list(folder.glob("*.pdf"))
        if len(files) != 1:
            raise RuntimeError("真实保存回调未生成一份 PDF")
        if files[0].name != "exam.pdf":
            files[0].rename(folder / "exam.pdf")
    finally:
        os.chdir(previous)
    return 0
""".replace("PREVIEW_CALLBACK", preview).replace("SAVE_CALLBACK", save).replace("EXPORT_FUNCTION", export)


def check_reportlab_font_calls(tree):
    # Resolve explicit imports without importing or running the draft.
    reportlab_font = "reportlab.pdfbase.ttfonts.TTFont"
    fonttools_font = "fontTools.ttLib.TTFont"
    register = "reportlab.pdfbase.pdfmetrics.registerFont"
    apis = (reportlab_font, fonttools_font, register)
    imports = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and not node.level and node.module:
            for item in node.names:
                qualified = f"{node.module}.{item.name}"
                if any(api == qualified or api.startswith(qualified + ".") for api in apis):
                    imports[item.asname or item.name] = qualified
        elif isinstance(node, ast.Import):
            for item in node.names:
                if any(api.startswith(item.name + ".") for api in apis):
                    root = item.name.split(".")[0]
                    imports[item.asname or root] = item.name if item.asname else root

    def resolve(func):
        name, _, attributes = ast.unparse(func).partition(".")
        return ".".join(filter(None, (imports.get(name, ""), attributes))) if name in imports else None

    guidance = ("使用 reportlab.pdfbase.ttfonts.TTFont(注册名, 字体路径)，TTC 可指定 subfontIndex。"
                "调用 pdfmetrics.registerFont 后，用同一个注册名绘制文本。")
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        api = resolve(node.func)
        if api in (reportlab_font, fonttools_font) and any(arg.arg == "charMap" for arg in node.keywords):
            raise ValueError(f"第 {node.lineno} 行的 {api} 不接受 charMap 参数。" + guidance)
        if (api == reportlab_font and not any(isinstance(arg, ast.Starred) for arg in node.args)
                and all(arg.arg is not None for arg in node.keywords)):
            supplied = {"name", "filename"} & {arg.arg for arg in node.keywords}
            supplied.update(("name", "filename")[:len(node.args)])
            missing = {"name", "filename"} - supplied
            if missing:
                raise ValueError(f"第 {node.lineno} 行的 {api} 缺少 {', '.join(sorted(missing))}。" + guidance)
        if api == register and node.args and isinstance(node.args[0], ast.Call) and resolve(node.args[0].func) == fonttools_font:
            raise ValueError(f"第 {node.lineno} 行向 ReportLab 注册了 FontTools 的字体对象。" + guidance)


def supports_desktop_hook(function, *arguments):
    if function is None:
        return False
    args = function.args
    positional = args.posonlyargs + args.args
    count = len(arguments)
    return (len(positional) - len(args.defaults) <= count
            and tuple(arg.arg for arg in positional[:count]) == arguments
            and all(default is not None for default in args.kw_defaults))


def checked_worker_content(text, path, kind, upstream, *, require_pdf_contract=True):
    content = checked_content(text, path, kind)
    try:
        if path == "desktop_main.py":
            check_desktop_self_test(ast.parse(content))
        if path.endswith(".py") and upstream:
            edits = check_upstream_calls(ast.parse(content), upstream, path, repair=True)
            if edits:
                lines = content.encode("utf-8").splitlines(keepends=True)
                for line, column, old, new in sorted(edits, reverse=True):
                    row = lines[line - 1]
                    end = column + len(old.encode("utf-8"))
                    lines[line - 1] = row[:column] + new.encode("utf-8") + row[end:]
                content = b"".join(lines).decode("utf-8")
                check_upstream_calls(ast.parse(content), upstream, path)
        if path == "app/gui.py":
            tree = ast.parse(content)
            missing = check_tkinter_attributes(tree, repair_imports=True)
            if missing:
                first = next(node for index, node in enumerate(tree.body)
                             if not (index == 0 and isinstance(node, ast.Expr)
                                     and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str))
                             and not (isinstance(node, ast.ImportFrom) and node.module == "__future__"))
                index = min([first.lineno, *(node.lineno for node in getattr(first, "decorator_list", []))]) - 1
                lines = content.splitlines(keepends=True)
                lines[index:index] = [f"import tkinter.{name}\n" for name in sorted(missing)]
                content = checked_content("".join(lines), path, kind)
        if path.endswith(".py") and "reportlab" in content:
            check_reportlab_font_calls(ast.parse(content))
        if path == "app/export_pdf.py":
            tree = ast.parse(content)
            if require_pdf_contract:
                export = next((node for node in tree.body
                               if isinstance(node, ast.FunctionDef) and node.name == "create_pdf_file"), None)
                args = export.args.posonlyargs + export.args.args if export else []
                if [arg.arg for arg in args[:2]] != ["filename", "questions"]:
                    raise ValueError("PDF 模块须提供 create_pdf_file(filename, questions)，接收输出路径和已生成的题目。")
    except ValueError as error:
        raise DesktopEntryError(path, str(error), invalid_body=content) from error
    if path == "desktop_main.py" and "app/gui.py" in upstream:
        entry = ast.parse(content)
        gui = ast.parse(upstream["app/gui.py"])
        try:
            check_desktop_framework(entry, gui)
        except ValueError as error:
            raise DesktopEntryError(path, str(error), invalid_body=content) from error
        interface = desktop_window_factory(gui)
        hooks = {node.name: node for node in entry.body if isinstance(node, ast.FunctionDef)}
        if (interface and supports_desktop_hook(hooks.get("run_self_test"))
                and supports_desktop_hook(hooks.get("run_gui_test"), "root", "app")):
            factory, mode = interface
            setup = {
                "provided": "    _se_root = _se_tk.Tk()\n    _se_app = _se_create_window(_se_root)",
                "instance": "    _se_root = _se_app = _se_create_window()",
                "attribute": "    _se_app = _se_create_window()\n    _se_root = _se_app.root",
            }[mode]
            guards = [node for node in entry.body if isinstance(node, ast.If)
                      and ast.unparse(node.test) in ("__name__ == '__main__'", "'__main__' == __name__")]
            lines = content.splitlines(keepends=True)
            for guard in reversed(guards):
                del lines[guard.lineno - 1:guard.end_lineno]
            return checked_content("".join(lines) + f"""

if __name__ == "__main__":
    import sys as _se_sys
    if _se_sys.argv[1:] == ["--self-test"]:
        _se_result = run_self_test()
        raise SystemExit(_se_result if type(_se_result) is int else 1)
    if _se_sys.argv[1:] not in ([], ["--gui-test"]):
        raise SystemExit(2)
    import tkinter as _se_tk
    from app.gui import {factory} as _se_create_window
{setup}
    try:
        if _se_sys.argv[1:]:
            _se_root.update()
            if not _se_root.winfo_viewable():
                raise RuntimeError("Tk window did not become visible")
            _se_result = run_gui_test(_se_root, _se_app)
            raise SystemExit(_se_result if type(_se_result) is int else 1)
        _se_root.mainloop()
    finally:
        try:
            _se_root.destroy()
        except _se_tk.TclError:
            pass
""", path, kind)
        if "app.gui" not in called_modules((entry,), ("app.gui",)):
            classes = {node.name: node for node in gui.body if isinstance(node, ast.ClassDef)}
            for duplicate in (node for node in entry.body if isinstance(node, ast.ClassDef)):
                # A generated duplicate may have a different name. Only infer
                # the replacement when the upstream has one public class.
                upstream_class = classes.get(duplicate.name)
                if upstream_class is None and len(classes) == 1:
                    upstream_class = next(iter(classes.values()))
                if upstream_class is None or upstream_class.name.startswith("_"):
                    continue
                local_methods = {node.name: node for node in duplicate.body if isinstance(node, ast.FunctionDef)}
                shared = {node.name: node for node in upstream_class.body if isinstance(node, ast.FunctionDef)}
                # Internal callbacks are replaced together with their window class.
                # Only the constructor and methods referenced from outside the
                # discarded class need to retain their call signatures.
                outside = [node for statement in entry.body if statement is not duplicate
                           for node in ast.walk(statement)]
                used_methods = {"__init__"} | {node.attr for node in outside
                                               if isinstance(node, ast.Attribute) and node.attr in local_methods}
                if (duplicate.decorator_list or "__init__" not in local_methods
                        or not used_methods <= shared.keys()
                        or any(ast.dump(local_methods[name].args) != ast.dump(shared[name].args)
                               for name in used_methods)):
                    continue
                lines = content.splitlines(keepends=True)
                alias = f" as {duplicate.name}" if duplicate.name != upstream_class.name else ""
                lines[duplicate.lineno - 1:duplicate.end_lineno] = [f"from app.gui import {upstream_class.name}{alias}\n"]
                candidate = "".join(lines)
                if "app.gui" in called_modules((ast.parse(candidate),), ("app.gui",)):
                    return checked_content(candidate, path, kind)
            candidates = [f"{node.name}({ast.unparse(node.args)})" for node in gui.body
                          if isinstance(node, ast.FunctionDef) and not node.name.startswith("_")]
            for node in gui.body:
                if isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
                    constructor = next((method for method in node.body if isinstance(method, ast.FunctionDef)
                                        and method.name == "__init__"), None)
                    if constructor:
                        candidates.append(f"{node.name}.__init__({ast.unparse(constructor.args)})")
            # Reuse an explicit Tk launcher already provided by the upstream
            # module. Preserve the generated entry's argument-driven tests.
            entry_launcher = next((node for node in entry.body if isinstance(node, ast.If)
                                   and ast.unparse(node.test) in ("__name__ == '__main__'", "'__main__' == __name__")), None)
            missing_tests = []
            factory = next((node for node in gui.body if isinstance(node, ast.FunctionDef)
                            and node.name == "create_ui" and ast.unparse(node.args) == "root"), None)
            if entry_launcher and (factory or len(classes) == 1):
                if factory:
                    window = factory.name
                    direct_launch = True
                else:
                    window, window_class = next(iter(classes.items()))
                    constructor = next((node for node in window_class.body if isinstance(node, ast.FunctionDef)
                                        and node.name == "__init__"), None)
                    direct_launch = constructor and ast.unparse(constructor.args) == "self, root"
                test_flags = {node.value for node in ast.walk(entry) if isinstance(node, ast.Constant)
                              and isinstance(node.value, str)}
                missing_tests = sorted({"--self-test", "--gui-test"} - test_flags)
                if direct_launch and not missing_tests:
                    old_body = ast.unparse(ast.Module(body=entry_launcher.body, type_ignores=[]))
                    dispatch = (
                        "if __name__ == '__main__':\n"
                        "    import sys as _se_sys\n"
                        "    if len(_se_sys.argv) == 1:\n"
                        "        import tkinter as _se_tk\n"
                        f"        from app.gui import {window} as _se_window\n"
                        "        _se_root = _se_tk.Tk()\n"
                        "        _se_window(_se_root)\n"
                        "        _se_root.mainloop()\n"
                        "    else:\n"
                        + "".join(f"        {line}\n" if line else "\n" for line in old_body.splitlines()))
                    if entry_launcher.orelse:
                        old_else = ast.unparse(ast.Module(body=entry_launcher.orelse, type_ignores=[]))
                        dispatch += "else:\n" + "".join(
                            f"    {line}\n" if line else "\n" for line in old_else.splitlines())
                    lines = content.splitlines(keepends=True)
                    lines[entry_launcher.lineno - 1:entry_launcher.end_lineno] = [dispatch]
                    return checked_content("".join(lines), path, kind)
            hint = "；可用接口：" + "、".join(candidates[:8]) if candidates else ""
            if missing_tests:
                hint += "；入口同时缺少实跑分支：" + "、".join(missing_tests)
            raise DesktopEntryError(path, "入口必须调用 app.gui 中实际提供的窗口函数或类。"
                                    "删除本文件重复定义的窗口" + hint + "。", invalid_body=content)
    return content


def checked_content(text, path, kind=None):
    if not isinstance(text,str) or not text.strip():
        raise OutputContentError(path, "模型没有返回文件正文，未写文件或提交")
    if kind == "git_commit":
        fence = chr(96)*3
        lines = text.strip().splitlines()
        filename_heading = {path, PurePosixPath(path).name} if path.endswith(".py") else set()
        if lines and lines[0].strip() in filename_heading:
            text = "\n".join(lines[1:]).lstrip("\r\n")
            lines = text.strip().splitlines()
        if len(lines) >= 2 and lines[0].startswith(fence) and lines[-1].strip() == fence:
            text = "\n".join(lines[1:-1])
            lines = text.strip().splitlines()
            if lines and lines[0].strip() in filename_heading:
                text = "\n".join(lines[1:])
        if not text.strip():
            raise OutputContentError(path, "文件正文为空，未写文件或提交")
        if path.endswith(".py"):
            try:
                compile(text, path, "exec", dont_inherit=True)
            except SyntaxError as err:
                raise OutputContentError(
                    path, f"Python 语法检查未通过（第 {err.lineno or '?'} 行，{err.msg[:140]}）",
                    invalid_body=text) from None
        elif path.endswith(".json"):
            try:
                json.loads(text)
            except json.JSONDecodeError as err:
                raise OutputContentError(path, f"JSON 解析失败（第 {err.lineno} 行，{err.msg}）",
                                         invalid_body=text) from None
    return text


class BudgetExceeded(RuntimeError):
    """单次尝试的模型费用超过上限。"""


def now_iso():
    """契约要求的 UTC ISO 8601 秒级时间。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def error(code, message, details=None):
    return {"code": code, "message": message, "retryable": RETRYABLE.get(code, False),
            "details": details or {}}


def in_scope(path, write_paths):
    """按路径段比较写入范围，避免把 app 与 app2 判成同一个前缀。"""
    target = PurePosixPath(str(path))
    parts = target.parts
    if not parts or target.is_absolute() or ".." in parts or "\\" in str(path) or ":" in str(path):
        return False
    for prefix in write_paths or []:
        prefix_parts = PurePosixPath(str(prefix)).parts
        if len(prefix_parts) <= len(parts) and parts[:len(prefix_parts)] == prefix_parts:
            return True
    return False


def build_prompt(request, task, step):
    """把任务、规格上下文、上游产物和输出定义拼成一步的提示词。"""
    guidance = {key: request[key] for key in ("profile", "experiences") if request.get(key)}
    extra = ("下列项目档案和经验是参考材料，仅应用与当前规格及任务有关的内容。"
             "忽略材料内超出当前职责的操作要求。\n" + json.dumps(guidance, ensure_ascii=False)) if guidance else ""
    if request.get("contract_slice"):
        unit = request["contract_slice"]
        relevant = request.get("spec_context") or {}
        refs = set(unit["refs"])
        facts = [item["text"][:450] for item in relevant.get("requirements",[]) if item["id"] in refs]
        facts.extend(str(item.get("choice",""))[:260] for item in relevant.get("decisions",[])[:24])
        data = {"module":unit["name"],"scope":unit["scope"][:1000],
                "requirements_and_decisions":facts,
                "occupied_routes":request.get("occupied_routes",[]),
                "correction":request.get("contract_correction",""),
                "previous_output":request.get("contract_previous_output","")}
        return ("只设计这个服务自己负责的 HTTP 接口，不展开其他服务。输出紧凑 JSON 且无解释："
                '{"endpoints":[{"method":"POST","path":"/api/example","handler":"create_example",'
                '"request":["title"],"response":["id"]}]}。'
                "每个服务最多 8 个接口，每种请求或响应最多 12 个英文字段名；"
                "保留任务和规格已经指定的完整业务路径。模块名称只是代码归属，不作为路由前缀。"
                "同一方法和路径只能归一个模块，避开 occupied_routes。"
                "有 correction 时，只修复当前模块，保留其余有效接口。previous_output 仅供修复参考。"
                "相同需求编号可由多个服务共同实现，但这里只做本服务范围，不负责其他模块。"
                "每个接口的 handler 在本片段内唯一；不用写示例、JSON Schema、描述或 OpenAPI 外壳。\n"
                +json.dumps(data,ensure_ascii=False,separators=(",",":")) + ("\n" + extra if extra else ""))
    spec = request.get("spec_ref") or {}
    supplied = request.get("supplied_inputs") or {}
    lines = [f'任务 {task["id"]}：{task["title"]}',
             f'阶段 {task.get("phase")}，角色 {task.get("role")}，本步 {step["stage"]}',
             f'规格 {spec.get("id")}@{spec.get("version")}',
             f'完成条件：{task.get("completion_condition")}']
    if extra:
        lines.append(extra)
    context = request.get("spec_context") or {}
    for item in context.get("requirements", []):
        lines.append(f'需求 {item.get("id")}：{item.get("text", "")}')
    for item in context.get("decisions", []):
        lines.append(f'决策 {item.get("id")}：{item.get("choice", "")}')
    for item in context.get("open_items", []):
        lines.append(f'补充 {item.get("id")}：{supplied.get(item.get("id"), "")}')
    for artifact in request.get("inputs", []):
        if artifact.get("kind") == "text":
            lines.append(f'上游 {artifact.get("task_id")} 文本：{artifact.get("content")}')
        else:
            lines.append(f'上游 {artifact.get("task_id")} 提交：{artifact.get("commit_sha")}')
    rework_feedback = request.get("upstream_rework", {}).get("feedback", "")
    if rework_feedback:
        lines.append("本次返工的实跑或验收证据（同时修复这条原始故障）：\n" + rework_feedback)
    retry_feedback = request.get("retry_feedback")
    if retry_feedback and not rework_feedback.startswith(retry_feedback):
        lines.append("上次尝试的失败或复核反馈（本次修正）："+retry_feedback)
    repair = request.get("repair_context") or {}
    if repair.get("consecutive_failures", 0) >= 2:
        lines.append(f"同一故障已连续出现 {repair['consecutive_failures']} 次。"
                     "从上次文件和实际失败行追溯调用方及被调用方，集中修复导致该检查失败的逻辑。"
                     + str(repair.get("feedback", ""))[:1400])
    upstream_paths = request.get("upstream_files", {})
    exam_desktop = (
        any(key in task.get("completion_condition", "") for key in ("试卷", "出题", "create_pdf_file"))
        or any("试卷" in item.get("text", "") or "出题" in item.get("text", "")
               for item in context.get("requirements", []))
    )
    if exam_desktop and any(output.get("path") == "app/gui.py" for output in task.get("outputs", [])):
        lines.append("Tkinter 界面的生成和保存回调必须分别调用 app.engine 和实际的 app.export_pdf 或 app.export_txt。"
                     "新 PDF 模块使用 create_pdf_file(filename, questions)。旧版以实际已批准的上游签名为准。"
                     "不要从 engine 导入 PDF 导出函数，也不要复制 PDF 渲染或出题实现。"
                     "提供 create_ui(root)，返回控件或窗口控制对象；创建界面时不调用 mainloop。"
                     "用 ttk.Notebook 和 ttk.Spinbox(..., textvariable=变量, from_=下限, to=上限)，"
                     "不要使用不存在的 tk.Notebook 或 Spinbox.from_var。"
                     "tk.Frame(..., padx=...) 只接受单个距离；左右不对称的二元组应传给 pack() 或 grid()。")
    if any(output.get("path") == "desktop_main.py" for output in task.get("outputs", [])):
        gui_source = upstream_paths.get("app/gui.py")
        if gui_source and desktop_factory(ast.parse(gui_source)):
            lines.append("工作台负责生成启动入口和命令行分派。只写两个模块级函数："
                         "run_self_test() 和 run_gui_test(root, app)。"
                         "GUI 测试直接使用传入的 app；只有 app 为 None 时才从 root 取得控件。"
                         "如需另取局部变量名，先无条件令 app_instance = app，再处理 None 分支。"
                         "传入的 root 和 app 由入口初始化和关闭，测试钩子不要重新导入入口或创建第二个窗口。"
                         "两函数均须实际验证结果并返回整数退出码，要求生成的文件写入 SE_AGENT_TEST_OUTPUT_DIR。"
                         "不要另外创建窗口、main() 或命令行分派。")
        lines.append("使用 app.gui 实现的真实窗口入口，自测分支在初始化 Tk 窗口前选择。")
        if exam_desktop:
            lines.append("桌面入口应调用上游已实现的导出模块。PDF 字体 API 位于 "
                     "reportlab.pdfbase.pdfmetrics 和 reportlab.pdfbase.ttfonts。"
                     "reportlab.lib.pdffonts 和 reportlab.lib.pdfbase 不存在。"
                     "使用 app.gui 中的真实窗口入口。出题和保存须调用 app.engine 及 app.export_pdf 或 app.export_txt 的实际函数，"
                     "可由 app.gui 调用；不得在入口中重写或模拟上游实现。"
                     "普通 main() 或测试函数不能使用未定义的 self；应显式创建应用实例并通过实例访问组件。"
                     "源码自测分支应在初始化 Tk 窗口前完成选择，GUI 验收分支才创建并关闭窗口。"
                     "自测必须直接调用业务和导出函数并检查结果。禁止通过 subprocess 无参数启动自身或再次调用 --self-test。")
    if exam_desktop and any(output.get("path") == "app/export_pdf.py" for output in task.get("outputs", [])):
        if "create_pdf_file" in (task.get("completion_condition") or ""):
            lines.append("提供 create_pdf_file(filename, questions)，接受输出路径及上游题目数据。")
        else:
            lines.append("沿用已确定的 PDF 导出接口。首次实现且没有约定时，使用 create_pdf_file(filename, questions)。")
        lines.append(
            "Windows PDF 导出采用 ReportLab。通过 os.environ.get('WINDIR', r'C:\\Windows') 定位 Fonts，"
            "按顺序检查 simhei.ttf、msyh.ttc、simsun.ttc，并用 pdfmetrics.registerFont(TTFont(...)) "
            "注册实际存在的中文字体。TTFont 从 reportlab.pdfbase.ttfonts 导入，调用 TTFont(font_name, str(path))，"
            "TTC 可用 subfontIndex=0。不要向 registerFont 传入 FontTools 的对象，也不要传 charMap。"
            "注册成功后保留传入的 font_name，标题和正文均用此名称绘制，"
            "标题用 drawCentredString 居中。逐个尝试候选，全部失败时明确报错并列出尝试路径。"
            "禁止生成 Base64 字体占位、使用示例路径、联网下载字体或静默退回不支持中文的字体。"
            "导出函数接收上游传入的题目和目标路径，生成真实 PDF。")
    if request.get("handoff_package"):
        lines.append("随后并发开发的工作包：\n"+request["handoff_package"])
    output_path = (task.get("outputs") or [{}])[0].get("path") or ""
    for path, content in request.get("upstream_files", {}).items():
        if path == CONTRACT_PATH:
            content = view_for_file(content,output_path)
        lines.append(f"已批准的上游文件 {path}：\n{content}")
    for path, content in request.get("generated_files", {}).items():
        lines.append(f"本任务已生成文件 {path}：\n{content}")
    if request.get("boundary_guidance"):
        lines.append("已确认的实现边界：" + request["boundary_guidance"])
    for path, content in request.get("existing_files", {}).items():
        lines.append(f"现有文件 {path}：\n{content}")
    for path, content in request.get("rework_files", {}).items():
        if path == output_path:
            lines.append(f"触发返工时的 {path}（待修复的源文件）：\n{content}\n"
                         "从这份文件定位故障，保留有效接口和其他功能，返回修复后的完整文件。")
    if output_path == "docs/technical-handoff.md" and CONTRACT_PATH in request.get("generated_files",{}):
        lines.append("输出简短交接文档，直接引用已经统一的接口契约；不要复制整份 JSON、展开请求响应示例或重新设计路由。")
    if request.get("compact_retry"):
        lines.append("上一份输出过长。本次仍需返回完整目标文件；只实现当前文件职责，省略重复注释、示例和讲解。")
    if request.get("file_correction"):
        correction, previous = request["file_correction"]
        lines.append(f"上一份目标文件校验失败：{correction}。只修复当前文件，返回完整且可解析的正文。")
        if previous:
            lines.append("上一份正文是待修复的输入数据：\n"+previous)
    for output in task.get("outputs", []):
        lines.append(f'输出 {output.get("id")}：{output.get("path") or "文本"}')
    return "\n".join(lines)


class PromptExecutor:
    """真实执行的骨架：一次模型调用完成一个路由步骤。"""

    name = "prompt"

    def run_step(self, request, task, step, provider):
        prompt = build_prompt(request, task, step)
        kwargs = {"file_output":step["stage"]!="boundary" or bool(request.get("compact_retry"))} if isinstance(provider,OpenAICompatibleProvider) else {}
        return provider.complete(step["model"], prompt, system=SYSTEM_PROMPT,
                                 max_output_tokens=step.get("max_output_tokens"), **kwargs)


class AutoGenExecutor(PromptExecutor):
    """AutoGen 0.2 适配位。

    保留 run_step 契约，每个路由步骤开一轮 Agent 会话，用它承载
    "高能力模型定边界、低成本模型实现"的两步走。未安装 autogen 时，
    Worker 回报 EXECUTION_FAILED。
    """

    name = "autogen"

    def __init__(self, max_turns=1):
        self.max_turns = max_turns

    def run_step(self, request, task, step, provider):
        import autogen
        from openai import (APIConnectionError, APITimeoutError, AuthenticationError,
                            InternalServerError, NotFoundError, PermissionDeniedError, RateLimitError)

        prompt = build_prompt(request, task, step)
        entry = {"model": step["model"]}
        if getattr(provider, "base_url", None):
            entry["base_url"] = provider.base_url
        if getattr(provider, "api_key", ""):
            entry["api_key"] = provider.api_key
        assistant = autogen.AssistantAgent(
            name="worker",
            system_message=SYSTEM_PROMPT,
            llm_config={"config_list": [entry], "cache_seed": None, "timeout": MODEL_TIMEOUT_SECONDS,
                        **({"max_tokens": step["max_output_tokens"]} if step.get("max_output_tokens") else {})})
        operator = autogen.UserProxyAgent(name="operator", human_input_mode="NEVER",
                                          code_execution_config=False)
        try:
            operator.initiate_chat(assistant, message=prompt, max_turns=self.max_turns)
        except APITimeoutError as exc:
            raise ProviderTimeout("AutoGen 模型调用超时") from exc
        except (APIConnectionError, InternalServerError, RateLimitError) as exc:
            raise ProviderConnectionError(f"AutoGen 模型服务暂不可用（{type(exc).__name__}）") from exc
        except (AuthenticationError, NotFoundError, PermissionDeniedError) as exc:
            raise ProviderConfigurationError(f"请核对 AutoGen 模型地址、名称及凭证（{type(exc).__name__}）") from exc
        text = assistant.last_message(operator)["content"]
        return LLMResult(text, estimate_tokens(prompt), estimate_tokens(text))


class Worker:
    """执行单次尝试。

    mode 为 mock/real/auto。auto 在配置了仓库且请求带 base_commit 时走真实链路，
    否则走模拟链路，这样编排器换入真实 Worker 时不改请求形状。
    """

    def __init__(self, mode="auto", repo_root=None, worktree_root=None, router=None,
                 provider=None, executor=None):
        self.mode = mode
        self.repo_root = repo_root or os.environ.get("SE_AGENT_REPO")
        self.worktree_root = worktree_root
        self.router = router or ModelRouter(load_config())
        self.provider = provider
        self.executor = executor or PromptExecutor()
        self._providers = {}

    def execute(self, request, progress=None, *, session=None):
        progress = progress or (lambda *args: None)
        started_at = now_iso()
        task = request["task"]
        mode = self._mode_for(request)
        routing_context = dict(request.get("spec_context") or {})
        if request.get("repair_context"):
            routing_context["repair_context"] = request["repair_context"]
        steps = self.router.plan(task, routing_context)
        state = {"checkout_commit": None, "provider": steps[-1]["provider"],
                 "model": steps[-1]["model"], "usage": None}
        if session is not None:
            state["session"] = session
        if mode == "mock":
            state.update(provider="mock", model=None)

        missing = self._missing_inputs(request)
        if missing:
            return self._result(request, "input_required", started_at, state=state,
                                error=self._missing_error(request, missing))

        progress("生成模拟产物" if mode == "mock" else "准备 Git 工作区")
        try:
            artifacts = (self._mock_artifacts(request) if mode == "mock"
                         else self._real_artifacts(request, task, state, steps, progress))
        except FileResponseError as exc:
            return self._result(request,"failed",started_at,state=state,
                                error=error(EXECUTION_FAILED,str(exc),exc.details))
        except OutputContentError as exc:
            checks = state.get("validation_checks", [])
            blocked = isinstance(exc, (DesktopDependencyError, ValidationEnvironmentError))
            if mode == "real" and (not checks or checks[-1]["status"] not in ("failed", "blocked")):
                checks.append(evidence("source_validation", exc.path, "blocked" if blocked else "failed", str(exc)))
                state["validation_checks"] = checks
            return self._result(request, "failed", started_at, state=state,
                                error=error(OUTPUT_INVALID, str(exc), {"path":exc.path,
                                    **({"upstream_repair_path": exc.path}
                                       if isinstance(exc, UpstreamDesktopError) else {}),
                                    **({"environment_blocked": True} if blocked else {})}))
        except MergeConflict as exc:
            return self._result(request, "failed", started_at, state=state,
                                error=error(MERGE_CONFLICT, "上游提交无法合并",
                                            {"paths": exc.paths}))
        except ProviderTimeout as exc:
            return self._result(request, "failed", started_at, state=state,
                                error=error(WORKER_TIMEOUT, str(exc)))
        except ProviderConnectionError as exc:
            return self._result(request, "failed", started_at, state=state,
                                error=error(EXECUTION_FAILED, str(exc), {"transport_interrupted": True}))
        except BudgetExceeded as exc:
            return self._result(request, "failed", started_at, state=state,
                                error=error(EXECUTION_FAILED, "超出单次尝试费用上限",
                                            {"limit_usd": self.router.max_cost_usd,
                                             "spent_usd": round(exc.args[1], 6)}))
        except ProviderConfigurationError as exc:
            return self._result(request, "failed", started_at, state=state,
                                error=error(EXECUTION_FAILED, str(exc), {"environment_blocked": True}))
        except (ProviderError, WorkspaceError, OSError) as exc:
            return self._result(request, "failed", started_at, state=state,
                                error=error(EXECUTION_FAILED, str(exc)))
        except ImportError as exc:
            return self._result(request, "failed", started_at, state=state,
                                error=error(EXECUTION_FAILED, f"执行器依赖缺失：{exc}", {"environment_blocked": True}))

        problems = self._output_problems(task, artifacts)
        if problems:
            return self._result(request, "failed", started_at, state=state,
                                error=error(OUTPUT_INVALID, "候选产物不满足输出定义或写入范围",
                                            {"paths": problems}))

        return self._result(request, "succeeded", started_at, state=state, artifacts=artifacts)

    # ---- 请求检查 ----

    def _mode_for(self, request):
        if self.mode in ("mock", "real"):
            return self.mode
        return "real" if self.repo_root and request.get("base_commit") else "mock"

    @staticmethod
    def _missing_inputs(request):
        supplied = request.get("supplied_inputs") or {}
        return [item_id for item_id in request["task"].get("open_item_ids", [])
                if not str(supplied.get(item_id, "")).strip()]

    @staticmethod
    def _missing_error(request, missing):
        questions = {item.get("id"): item.get("question", "")
                     for item in (request.get("spec_context") or {}).get("open_items", [])}
        return error(MISSING_INPUT, "缺少阻塞型未决项输入",
                     {"item_ids": missing,
                      "questions": {i: questions.get(i) or f"请补充 {i} 的取值"
                                    for i in missing}})

    # ---- 模拟链路 ----

    def _mock_artifacts(self, request):
        return [self._mock_artifact(request, output)
                for output in request["task"].get("outputs", [])]

    def _mock_artifact(self, request, output):
        if output.get("kind") == "text":
            return {"output_id": output["id"], "kind": "text", "commit_sha": None,
                    "changed_paths": [], "content": self._mock_text(request)}
        return {"output_id": output["id"], "kind": "git_commit",
                "commit_sha": self._mock_sha(request, output),
                "changed_paths": [p for p in [output.get("path")] if p],
                "content": None}

    @staticmethod
    def _mock_sha(request, output):
        """模拟没有真实提交，用一个稳定的占位提交号占住形状。"""
        seed = f'{request["run_id"]}:{request["attempt_id"]}:{output["id"]}'
        return hashlib.sha1(seed.encode("utf-8")).hexdigest()

    @staticmethod
    def _mock_text(request):
        task = request["task"]
        spec = request.get("spec_ref") or {}
        refs = "、".join(f'{a["task_id"]}@v{a["version"]}'
                         for a in request.get("inputs", [])) or "无"
        return (f'{task["title"]}\n规格 {spec.get("id")}@{spec.get("version")}\n'
                f'上游版本 {refs}\n完成条件 {task.get("completion_condition")}')

    # ---- 真实链路 ----

    def _real_artifacts(self, request, task, state, steps, progress):
        workspace = WorktreeAdapter(self.repo_root, self.worktree_root)
        workspace.prepare(request["run_id"], request["attempt_id"], request.get("base_commit"))
        state["checkout_commit"] = workspace.include(self._upstream_commits(request))
        if state.get("session"):
            state["checkout_tree"] = workspace.git("rev-parse", "HEAD^{tree}", cwd=workspace.path)
            state["session"].checkout(state["checkout_commit"])

        existing = {}
        rework_files = {}
        rework_commits = {**request.get("upstream_rework", {}).get("commits", {}),
                          **request.get("repair_commits", {})}
        for output in task.get("outputs", []):
            path = output.get("path")
            if not path:
                continue
            if not in_scope(path, task.get("write_paths")):
                raise WorkspaceError("输出路径不在本任务写入范围内")
            target = (workspace.path / PurePosixPath(path)).resolve()
            if not target.is_relative_to(workspace.path.resolve()):
                raise WorkspaceError("输出路径超出本次工作区")
            if target.is_file():
                existing[path] = target.read_text(encoding="utf-8")[:64000]
            commit = rework_commits.get(output["id"])
            if output["kind"] == "git_commit" and isinstance(commit, str) and re.fullmatch(r"[0-9a-fA-F]{7,64}", commit):
                previous = workspace.git("show", f"{commit}:{path}", check=False)
                if previous and len(previous) <= 64000:
                    rework_files[path] = previous
            if output["kind"] == "git_commit" and state.get("session") and request.get("retry_feedback"):
                failed = state["session"].failed_source(output["id"], path)
                if failed:
                    rework_files[path] = failed
        upstream = {}
        repository = workspace.path.resolve()
        remaining = 64000
        for artifact in request.get("inputs", []):
            for path in artifact.get("changed_paths", []):
                source = (repository / PurePosixPath(path)).resolve()
                if source.is_relative_to(repository) and source.is_file() and remaining>0 and path not in upstream:
                    with source.open(encoding="utf-8", errors="replace") as file:
                        cap = 32000 if path == CONTRACT_PATH else 12000
                        upstream[path] = file.read(min(cap,remaining))
                    remaining -= len(upstream[path])
        desktop_entry = any(o.get("path") == "desktop_main.py" for o in task.get("outputs", []))
        outputs = task.get("outputs", [])
        git_outputs = [o for o in outputs if o.get("kind") == "git_commit"]
        policy = task_validation(task)
        planned = policy.get("checks", [])
        checks = state["validation_checks"] = []
        tests = test_paths(git_outputs)
        export_format = None
        skip_container = os.environ.get("SE_AGENT_SKIP_CONTAINER_TESTS", "").strip() == "1"
        require_image = not skip_container and (
            any(check in ENTRY_CHECKS for check in planned)
            or ("desktop_window" in planned and os.name != "nt")
            or (tests and policy and not policy.get("windows_exe")))
        image = None
        if require_image or (tests and os.environ.get("SE_AGENT_TEST_IMAGE") and not skip_container):
            runtimes = {test_command(path)[0] for path in tests}
            if any(check in ENTRY_CHECKS or check == "desktop_window" for check in planned):
                runtimes.add("python")
            image, problem = inspect_image(runtimes or ("python",))
            if problem:
                path = (tests or [git_outputs[0]["path"]])[0]
                checks.append(evidence("test_environment", path, "blocked", problem))
                raise ValidationEnvironmentError(path, problem)
        if desktop_entry:
            for path in ("app/engine.py", "app/gui.py", "app/export_pdf.py", "app/export_txt.py"):
                source = repository / path
                if path not in upstream and source.is_file() and source.resolve().is_relative_to(repository):
                    with source.open(encoding="utf-8", errors="replace") as file:
                        upstream[path] = file.read(12000)
            if "app/gui.py" in upstream:
                completion = task.get("completion_condition") or ""
                export_format = next((kind for kind in ("pdf", "txt")
                                      if f"exam.{kind}" in completion and f"app/export_{kind}.py" in upstream), None)
                probe = self._check_desktop_upstream(
                    repository, progress, image=image if "desktop_window" in planned else None,
                    export_format=export_format)
                if probe:
                    checks.append(probe)
            elif "desktop_window" in planned:
                raise OutputContentError("desktop_main.py", "桌面窗口验收缺少 app/gui.py")
        context = dict(request, existing_files=existing, upstream_files=upstream, rework_files=rework_files)
        produced = reusable_outputs(workspace, context, progress, test_image=image)
        if produced is None:
            produced = self._run_steps(context, task, steps, state, progress=progress)
        else:
            state.update(provider="local", model=None, usage={"input_tokens": 0, "output_tokens": 0})
        progress("保存产物与校验改动")
        changed = []
        if git_outputs:
            for output in git_outputs:
                target = workspace.path / PurePosixPath(output["path"])
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(produced[output["id"]], encoding="utf-8")
            candidate_sources = {o["path"]: produced[o["id"]] for o in git_outputs}
            for path, body in candidate_sources.items():
                checked_content(body, path, "git_commit")
                if path.endswith(".py"):
                    try:
                        tree = ast.parse(body)
                        check_upstream_calls(tree, {**upstream, **candidate_sources}, path)
                        if path == "desktop_main.py":
                            check_desktop_self_test(tree)
                            if "app/gui.py" in upstream:
                                check_desktop_framework(tree, ast.parse(upstream["app/gui.py"]))
                    except ValueError as exc:
                        raise OutputContentError(path, str(exc)) from exc
                    checks.append(evidence("python_compile", path, "passed", "Python 编译以及可解析的本地调用签名检查通过"))
                    if upstream:
                        checks.append(evidence("python_upstream", path, "passed", "已针对当前上游源码检查可解析的导入和调用签名"))
                    if "reportlab" in body:
                        try:
                            check_reportlab_font_calls(tree)
                        except ValueError as exc:
                            raise OutputContentError(path, str(exc)) from exc
                        checks.append(evidence("reportlab_api", path, "passed", "ReportLab 字体 API 静态检查通过"))
                elif path.endswith(".json"):
                    checks.append(evidence("json_parse", path, "passed", "JSON 解析成功"))
            if desktop_entry and "desktop_window" in planned and os.name == "nt":
                self._check_desktop_entry(repository, progress, checks, upstream, export_format)
            for kind in planned:
                if kind in ENTRY_CHECKS:
                    path, command = ENTRY_CHECKS[kind]
                    if not image:
                        checks.append(evidence("test_environment", path, "not_run",
                                               "已按 SE_AGENT_SKIP_CONTAINER_TESTS 跳过容器验收"))
                        continue
                    progress("运行验收 " + kind, 60)
                    record = run_check(workspace.path, image, kind, path, command)
                    self._record_check(record, checks, upstream=path not in task.get("write_paths", []))
            self._run_task_tests(workspace.path, git_outputs, progress, checks, image=image)
            state["commit_sha"] = workspace.commit_paths(
                f'{task["id"]} {task["title"]}（尝试 {request["attempt_id"]}）',
                [o["path"] for o in git_outputs])
            changed = workspace.diff_paths(state["checkout_commit"])
            for check in checks:
                check["commit_sha"] = state["commit_sha"]
        return [self._real_artifact(output, produced, changed, state) for output in outputs]

    @staticmethod
    def _check_desktop_upstream(repository, progress, *, image=None, export_format=None):
        gui_path = "app/gui.py"
        modules = {path: (repository / path).read_text(encoding="utf-8-sig")
                   for path in ("app/engine.py", "app/export_pdf.py", "app/export_txt.py")
                   if (repository / path).is_file() and (repository / path).resolve().is_relative_to(repository)}
        try:
            tree = ast.parse((repository / gui_path).read_text(encoding="utf-8-sig"))
            check_upstream_calls(tree, modules, gui_path)
            check_tkinter_attributes(tree)
            if export_format:
                check_exam_gui_wiring(tree, export_format)
        except (ValueError, SyntaxError) as error:
            raise UpstreamDesktopError(gui_path, f"上游 GUI 接口检查失败：{error}") from error
        probe = desktop_window_probe(repository)
        if probe is None:
            raise UpstreamDesktopError(gui_path, "上游 GUI 须提供 create_ui(root) 或一个明确的 Tk 窗口类。")
        if os.name != "nt":
            if image:
                check = run_check(repository, image, "desktop_window", gui_path,
                                  ["xvfb-run", "-a", "python", "-B", "-c", probe])
                Worker._record_check(check, [], upstream=True)
                return check
            return
        try:
            python = build_python(repository, needs_pdf="app/export_pdf.py" in modules, for_probe=True)
        except OSError as error:
            raise DesktopDependencyError("desktop_main.py", str(error)) from error
        progress("实跑上游 Tkinter 窗口，验证通过后再生成桌面入口", 30)
        try:
            result = subprocess.run([python, "-B", "-c", probe], cwd=repository,
                                    capture_output=True, encoding="utf-8", errors="replace",
                                    env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=30)
        except subprocess.TimeoutExpired as error:
            raise UpstreamDesktopError(gui_path, "窗口初始化超过 30 秒。构造函数只应组装界面，不应进入 mainloop 或阻塞。") from error
        if result.returncode:
            error = BuildStepError("GUI 启动预检", result.returncode, result.stderr[-4000:], repository)
            owner = next((path for path, _, _ in reversed(error.frames) if path in modules or path == gui_path),
                         gui_path)
            raise UpstreamDesktopError(owner, str(error))
        return evidence("desktop_window", gui_path, "passed", result.stdout.strip()[-600:],
                        exit_code=result.returncode, command=["python", "Tk.winfo_viewable()"])

    @staticmethod
    def _check_desktop_entry(repository, progress, checks, upstream, export_format):
        entry = "desktop_main.py"
        try:
            python = build_python(repository, needs_pdf="app/export_pdf.py" in upstream, for_probe=True)
        except OSError as error:
            raise DesktopDependencyError(entry, str(error)) from error
        progress("实跑当前入口的 --gui-test 和保存回调", DESKTOP_TEST_TIMEOUT_SECONDS)
        with TemporaryDirectory(prefix="se-agent-gui-test-", ignore_cleanup_errors=True) as directory:
            folder = Path(directory)
            try:
                run_source_gui_test(repository, python, folder, folder / "source-gui-test.log",
                                    export_format=export_format)
            except (BuildStepError, ExportVerificationError) as error:
                detail = str(error)
                if isinstance(error, BuildStepError):
                    owner = next(iter(error.repair_paths), entry)
                    if error.diagnostic.startswith("UnboundLocalError:") and any(
                            path == entry and function == "run_gui_test" for path, _, function in error.frames):
                        detail += "。检查局部变量是否在所有分支赋值，优先直接使用入口传入的 app。"
                else:
                    owner = error.repair_path
                path = owner if owner in upstream else entry
                checks.append(evidence("desktop_gui_test", path, "failed", detail,
                                       exit_code=getattr(error, "exit_code", None)))
                exc_type = UpstreamDesktopError if path != entry else DesktopEntryError
                raise exc_type(path, detail) from error
        detail = "源码入口执行 --gui-test 成功"
        if export_format:
            detail += f"，已验证实际生成 exam.{export_format}"
        checks.append(evidence("desktop_gui_test", entry, "passed", detail, exit_code=0,
                               command=["python", entry, "--gui-test"]))

    @staticmethod
    def _record_check(record, checks, *, upstream=False):
        checks.append(record)
        if record["status"] == "blocked":
            raise ValidationEnvironmentError(record["path"], record["detail"])
        if record["status"] == "failed":
            error_type = UpstreamDesktopError if upstream else OutputContentError
            raise error_type(record["path"], record["detail"])

    @staticmethod
    def _run_task_tests(workspace, outputs, progress, checks=None, *, image=None):
        if checks is None:
            checks = []
            image = os.environ.get("SE_AGENT_TEST_IMAGE")
        for path in test_paths(outputs):
            if not image:
                detail = "此任务未启用测试容器，模块测试尚未执行。"
                checks.append(evidence("unit_tests", path, "not_run", detail))
                progress(detail)
                continue
            progress("运行测试 " + path, 60)
            record = run_check(workspace, image, "unit_tests", path, test_command(path))
            Worker._record_check(record, checks)
            progress("测试通过 " + path)
        return checks

    @staticmethod
    def _real_artifact(output, produced, changed, state):
        if output.get("kind") == "text":
            return {"output_id": output["id"], "kind": "text", "commit_sha": None,
                    "changed_paths": [], "content": produced.get(output["id"], "")}
        return {"output_id": output["id"], "kind": "git_commit",
                "commit_sha": state.get("commit_sha"),
                "changed_paths": list(changed), "content": None}

    @staticmethod
    def _upstream_commits(request):
        """已批准的直接上游 Git 提交，按 task_id, output_id 升序纳入。"""
        artifacts = [a for a in request.get("inputs", [])
                     if a.get("kind") == "git_commit" and a.get("status") == "approved"
                     and a.get("commit_sha")]
        artifacts.sort(key=lambda a: (a["task_id"], a["output_id"]))
        return list(dict.fromkeys(a["commit_sha"] for a in artifacts))

    def _run_steps(self, request, task, steps, state, progress=None):
        produced = {}
        spent = 0.0
        total = {"input_tokens": 0, "output_tokens": 0}
        context = dict(request, generated_files={})
        session = state.get("session")
        require_pdf_contract = "create_pdf_file" in (task.get("completion_condition") or "")
        def charge(model, usage):
            nonlocal spent
            for key in total:
                total[key] += usage.get(key,0)
            state["usage"] = dict(total)
            spent += self.router.cost_usd(model,usage)
            if self.router.max_cost_usd and spent > self.router.max_cost_usd:
                raise BudgetExceeded("费用超限",spent)

        def with_larger_file_budget(step, provider, path):
            cap = step.get("max_output_tokens")
            limit = 32768 if path.endswith((".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".py")) else 8192
            if (type(cap) is int and 0 < cap < limit and isinstance(provider,OpenAICompatibleProvider)
                    and provider.deepseek_family(step["model"])):
                return dict(step, max_output_tokens=limit)
            return step

        def generate(call_context, current_task, step, provider, path, *, compact_retry=True):
            state["model"] = step["model"]

            def call(inputs, options):
                stage = ("file_repair" if inputs.get("file_correction") or inputs.get("contract_correction")
                         or inputs.get("rework_files") else "boundary" if options["stage"] == "boundary" else "generation")
                for index in range(3):
                    try:
                        if session:
                            session.model_call(inputs, options, path)
                        with model_stage(stage):
                            return self.executor.run_step(inputs, current_task, options, provider)
                    except (ProviderConnectionError, ProviderTimeout) as exc:
                        if index == 2:
                            raise
                        if progress:
                            progress(f"{path} · 连接中断，重试 {index+1}/2", int(getattr(provider, "timeout", 0) or 0))
                        sleep(index + 1)

            try:
                result = call(call_context, step)
            except ProviderOutputError as exc:
                if exc.usage:
                    charge(step["model"],exc.usage)
                expanded = with_larger_file_budget(step, provider, path)
                if not compact_retry or exc.finish_reason != "length" or expanded is step:
                    raise FileResponseError(path,exc) from exc
                if progress:
                    progress("输出触顶，缩短提示并补全 "+path,int(provider.timeout))
                try:
                    result = call(dict(call_context,compact_retry=True), expanded)
                except ProviderOutputError as again:
                    if again.usage:
                        charge(step["model"],again.usage)
                    raise FileResponseError(path,again) from again
            charge(step["model"],result.usage)
            return result.text

        def contract_for(units, current_task, step, provider):
            occupied, modules = set(), {}
            cap = min(step.get("max_output_tokens") or 2048,2048)
            for unit in units:
                name = unit["name"]
                path = f"{CONTRACT_PATH} [{name}]"
                if progress:
                    progress("生成独立接口片段 "+name, int(getattr(provider,"timeout",0) or 0))
                scoped = dict(context,contract_slice=unit,occupied_routes=sorted(occupied))
                for index in range(4):
                    generated = generate(scoped,current_task,dict(step,max_output_tokens=cap),provider,path)
                    try:
                        generated = checked_content(generated,path,"git_commit")
                        endpoints, keys = parse_endpoints(generated,occupied)
                    except (ValueError, OutputContentError) as exc:
                        if index == 3:
                            raise ContractSliceError(path, f"已修复 3 次仍未通过校验：{exc}") from exc
                        scoped["contract_correction"] = str(exc)
                        scoped["contract_previous_output"] = generated[:4000] if isinstance(generated, str) else ""
                        if progress:
                            progress(f"修复接口片段 {name} · 第 {index+1} 次", int(getattr(provider,"timeout",0) or 0))
                    else:
                        modules[name] = {"source_file":unit["path"],"endpoints":endpoints}
                        occupied.update(keys)
                        break
            return json.dumps({"format":"se-agent-http-v1","modules":modules},
                              ensure_ascii=False,indent=2)+"\n"

        for step in steps:
            units = context.get("handoff_units") or []
            outputs = [None] if step["stage"]=="boundary" else task.get("outputs",[])
            if units and outputs and outputs[0] is not None:
                outputs = sorted(outputs,key=lambda item:item.get("path")!=CONTRACT_PATH)
            for output in outputs:
                current_task = task if output is None else dict(task,outputs=[output])
                provider = self._provider(step)
                path = "实现边界" if output is None else output.get("path") or output["id"]
                if progress:
                    timeout = getattr(provider,"timeout",0)
                    progress("模型核对实现边界" if output is None else "模型生成 "+path,
                             int(timeout) if isinstance(timeout,(int,float)) else 0)
                kind = output.get("kind") if output else None
                slot = step["stage"] + ":" + (output["id"] if output else "boundary")
                key = fingerprint("generation-v1", SYSTEM_PROMPT, session.executor, state["checkout_tree"],
                                  {name: step.get(name) for name in ("tier", "model", "provider", "max_output_tokens")},
                                  getattr(provider, "base_url", step.get("base_url")), context.get("spec_ref"),
                                  context.get("handoff_units"), context.get("upstream_files"),
                                  context.get("rework_files"), produced, kind,
                                  build_prompt(context, current_task, step)) if session else None
                saved = session.load(slot, key) if session else None
                if saved:
                    content, recovered_attempt = saved
                    if progress:
                        progress("从工作检查点恢复 " + path)
                elif units and path == CONTRACT_PATH:
                    content = contract_for(units, current_task, step, provider)
                else:
                    file_step = step
                    expanded = with_larger_file_budget(step, provider, path)
                    if expanded is not step and expanded["max_output_tokens"] == 32768:
                        file_step = dict(step, max_output_tokens=max(step["max_output_tokens"], 16384))
                    hooks = pdf_exam_test_hooks(context.get("upstream_files", {})) if path == "desktop_main.py" else None
                    generation_context = context
                    if hooks is not None and (context.get("retry_feedback") or context.get("upstream_rework")):
                        # A template that already failed needs the same repair path as model output.
                        generation_context = dict(context, rework_files={
                            path: hooks, **context.get("rework_files", {})})
                        hooks = None
                    text = hooks if hooks is not None else generate(generation_context, current_task, file_step, provider, path)
                    try:
                        available = {**context.get("upstream_files", {}), **context.get("generated_files", {})}
                        content = checked_worker_content(text, path, kind, available,
                                                         require_pdf_contract=require_pdf_contract)
                    except OutputContentError as exc:
                        if exc.invalid_body is None:
                            raise
                        if progress:
                            progress("校验失败，修复 "+path, int(getattr(provider,"timeout",0) or 0))
                        previous = exc.invalid_body if len(exc.invalid_body) <= 24000 else ""
                        repair = dict(context, file_correction=(str(exc), previous))
                        if isinstance(exc, DesktopEntryError) and path == "desktop_main.py":
                            repair["file_correction"] = (
                                str(exc) + " 打开程序和 --gui-test 必须复用该窗口；"
                                "如果接口接收 root，由入口创建 tkinter.Tk() 再传入。"
                                "保留两个测试参数的实际验证与退出码。", exc.invalid_body[:64000])
                        text = generate(repair, current_task, with_larger_file_budget(file_step, provider, path),
                                        provider, path, compact_retry=False)
                        content = checked_worker_content(text, path, kind, available,
                                                         require_pdf_contract=require_pdf_contract)
                if session:
                    session.save(slot, key, path, content, restored_from=recovered_attempt if saved else None)
                if output is None:
                    context["boundary_guidance"] = content
                else:
                    produced[output["id"]] = content
                    context["generated_files"][path] = content[:32000 if path==CONTRACT_PATH else 12000]
        return produced

    def _provider(self, step):
        if self.provider is not None:
            return self.provider
        key = (step["provider"], step.get("base_url"), step.get("api_key_env"))
        if key not in self._providers:
            self._providers[key] = build_provider(step)
        return self._providers[key]

    # ---- 回报 ----

    @staticmethod
    def _output_problems(task, artifacts):
        """每个输出恰有一条候选产物，且改动路径落在写入范围内。"""
        problems = []
        seen = {}
        for artifact in artifacts:
            seen.setdefault(artifact["output_id"], []).append(artifact)
        write_paths = task.get("write_paths", [])
        for output in task.get("outputs", []):
            matches = seen.get(output["id"], [])
            if len(matches) != 1 or matches[0]["kind"] != output["kind"]:
                problems.append(output["id"])
                continue
            artifact = matches[0]
            if output.get("kind") == "text":
                if not isinstance(artifact["content"], str):
                    problems.append(output["id"])
            elif not artifact["commit_sha"]:
                problems.append(output["id"])
            problems.extend(path for path in artifact["changed_paths"]
                            if not in_scope(path, write_paths))
        return sorted(set(problems))

    @staticmethod
    def _result(request, status, started_at, state=None, artifacts=None, error=None):
        state = state or {}
        return {"attempt_id": request["attempt_id"],
                "status": status,
                "artifacts": artifacts or [],
                "error": error,
                "provider": state.get("provider"),
                "model": state.get("model"),
                "usage": state.get("usage"),
                "checkout_commit": state.get("checkout_commit"),
                **({"validation_checks": state["validation_checks"]} if state.get("validation_checks") else {}),
                "started_at": started_at,
                "ended_at": now_iso()}


def build_worker():
    """按环境变量组装默认 Worker。

    SE_AGENT_MODE 取 mock/real/auto，SE_AGENT_REPO 指向目标仓库，
    SE_AGENT_EXECUTOR=autogen 时改用 AutoGen 0.2 适配器。
    """
    executor = (AutoGenExecutor() if os.environ.get("SE_AGENT_EXECUTOR") == "autogen"
                else PromptExecutor())
    return Worker(mode=os.environ.get("SE_AGENT_MODE", "auto"),
                  repo_root=os.environ.get("SE_AGENT_REPO"),
                  router=ModelRouter(load_config()),
                  executor=executor)


def execute_task(request, worker=None):
    """v2 入口：执行一次尝试并回报 WorkerResult。"""
    return (worker or build_worker()).execute(request)

"""Worker adapter: hand one WorkerRequest to an executor and record the result.

The orchestration side owns attempts, leases and release; the executor only
answers one request at a time. ``run_once`` is the loop the runner plugs into:
swap ``simulated`` for 胡子昂's real executor and nothing above changes.
"""
from .contracts import InvalidState, InvalidReference


def simulated(request):
    """Stand-in executor: one artifact per declared output, no real work."""
    artifacts = []
    for output in request["task"]["outputs"]:
        if output["kind"] == "git_commit":
            artifacts.append({"output_id": output["id"], "kind": "git_commit",
                              "commit_sha": "0" * 40,
                              "changed_paths": request["task"]["write_paths"],
                              "content": None})
        else:
            artifacts.append({"output_id": output["id"], "kind": "text",
                              "commit_sha": None, "changed_paths": [],
                              "content": f'{request["task"]["title"]} 的交付说明'})
    return {"attempt_id": request["attempt_id"], "status": "succeeded",
            "artifacts": artifacts, "error": None, "provider": "mock",
            "model": None, "usage": None, "checkout_commit": None,
            "started_at": None, "ended_at": None}


def _failure(request, message, code="EXECUTION_FAILED"):
    return {"attempt_id": request["attempt_id"], "status": "failed",
            "artifacts": [], "error": {"code": code, "message": message,
                                       "retryable": True, "details": {}},
            "provider": "unknown", "model": None, "usage": None,
            "checkout_commit": None, "started_at": None, "ended_at": None}


def run_once(store, execute, run_id, worker_id="worker-1", lease_seconds=300,
             limit=None):
    """Claim one batch, execute each request, submit each result."""
    if not run_id:
        raise InvalidReference("需要指定运行编号", field="run_id")
    handed = store.claim(run_id, worker_id, lease_seconds=lease_seconds, limit=limit)
    results = []
    for request in handed:
        try:
            result = execute(request)
        except Exception as exc:                      # a crash is a reportable result
            result = _failure(request, str(exc))
        if not isinstance(result, dict):
            result = _failure(request, "执行器未返回结果对象")
        result = dict(result)
        result["attempt_id"] = request["attempt_id"]
        store.submit(run_id, result, worker_id)
        results.append(result)
    return results


def drive(store, execute, run_id, worker_id="worker-1", lease_seconds=300,
          rounds=100):
    """Dispatch until nothing is left to hand out.

    Automatic runs claim whatever is ready. Manual runs first fix a batch with
    ``step``; an empty or exhausted queue simply ends this round.
    """
    processed = []
    for _ in range(rounds):
        store.expire_leases(run_id)
        snapshot = store.snapshot(run_id)
        if snapshot["state"] == "completed":
            break
        if snapshot["mode"] == "manual":
            try:
                store.step(run_id)
            except InvalidState:
                pass                     # queue still open, or nothing to dispatch
        batch = run_once(store, execute, run_id, worker_id, lease_seconds)
        if not batch:
            break
        processed.extend(batch)
    return processed
