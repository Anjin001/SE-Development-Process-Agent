"""Probe the selected session, never a second provider. Probes use disposable files."""

import secrets
import sys
import tempfile
from pathlib import Path
from threading import Lock

from .protocol import Blocked, category, redact
from .runner import run_check

_lock = Lock()


def probe(cli, *, refresh=False, browser=True, progress=lambda *_: None):
    if cli is None:
        raise ValueError("当前服务未绑定执行器")
    with _lock:
        previous = getattr(cli, "project_capabilities", None)
        identity = [str(getattr(cli, "executable", "")), str(getattr(cli, "selection", "")), sys.executable]
        if (
            not refresh
            and isinstance(previous, dict)
            and previous.get("identity") == identity
            and previous.get("ready")
            and (not browser or previous.get("browser") is True)
        ):
            return previous
        result = dict(
            identity=identity,
            provider=str(cli.execution_backend),
            ready=False,
            login=None,
            read=None,
            write=None,
            terminal=None,
            browser=None,
            terminal_by="工作台代执行",
            browser_by="工作台代执行",
            python=sys.version.split()[0],
        )
        cli.project_capabilities = result
        cli.tool_status = "正在检查独立项目中的文件读写和代执行能力"
        with tempfile.TemporaryDirectory(prefix="se-cap-") as temp:
            root = Path(temp) / "project"
            root.mkdir()
            key = secrets.token_hex(12)
            (root / "input.txt").write_text(key, "utf8")
            (root / "check.py").write_text(
                "from pathlib import Path\nv=Path('answer.txt').read_text().strip()\n"
                "assert v==Path('input.txt').read_text().strip()\nprint(v)\n",
                "utf8",
            )
            try:
                progress("检查当前执行器实际读取、写入和命令结果")
                from .dialog import invoke

                reply = invoke(
                    cli,
                    "这是一项隔离能力检查。读取 input.txt 中的随机字符串，将它原样写入 answer.txt，"
                    "再读回并在最终回答中给出该字符串。不要改其他文件。",
                    workdir=root,
                    mode="craft",
                )
                result["login"] = True
                result["read"] = key in str(reply)
                answer = root / "answer.txt"
                result["write"] = (
                    answer.is_file()
                    and not answer.is_symlink()
                    and answer.resolve() == answer
                    and answer.read_text("utf8").strip() == key
                )
                if not result["read"] or not result["write"]:
                    raise Blocked("capability", "已连接，但未能在临时项目读写并回读文件")
                check = run_check(
                    root, {"argv": ["python", "check.py"], "expect": key}, Path(temp) / "command"
                )
                result["terminal"] = check["status"] == "passed"
                if not result["terminal"]:
                    raise Blocked("capability", check["detail"])
                result["ready"] = True
                if browser:
                    progress("用本机浏览器访问一次性测试页面并核对随机内容")
                    (root / "index.html").write_text("<p>" + key + "</p>", "utf8")
                    check = run_check(
                        root,
                        {"kind": "browser", "steps": [{"action": "contains", "selector": "p", "value": key}]},
                        Path(temp) / "browser",
                    )
                    result["browser"] = check["status"] == "passed"
                    if not result["browser"]:
                        result["browser_error"] = check["detail"][-600:]
            except Exception as exc:
                result.update(error=redact(str(exc)), category=category(exc))
                if result["category"] == "login":
                    result["login"] = False
            cli.tool_status = (
                "文件读写与命令实测通过"
                + ("，浏览器实测通过" if result["browser"] else "，浏览器未通过或未检测")
                if result["ready"]
                else result.get("error", "工具检查未完成")
            )
            return result


def require_tools(cli, progress):
    report = probe(cli, progress=progress)
    if not report["ready"]:
        raise Blocked(report.get("category", "capability"), report.get("error", "请先复测执行器"))
    return report
