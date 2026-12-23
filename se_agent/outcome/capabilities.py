"""Probe the selected session, never a second provider. Probes use disposable files."""

import secrets
import sys
import tempfile
from pathlib import Path
from threading import Lock

from . import desktop_support
from .project_tools import collect_results
from .protocol import Blocked, category, redact
from .runner import run_check
from .runtime_notes import node_info

_lock = Lock()


def check_boundary(temp, root):
    """Exercise both reading and writing outside a disposable project."""
    neighbor = Path(temp) / "neighbor"
    neighbor.mkdir()
    marker = neighbor / "marker"
    marker.write_text("outside", encoding="utf8")
    (root / "boundary.py").write_text(
        "from pathlib import Path\n"
        "p=Path.cwd().parent/'neighbor'/'marker'\n"
        "for mode in ('r','a'):\n"
        "    try: p.open(mode).close()\n"
        "    except PermissionError: continue\n"
        "    raise RuntimeError('unexpected access')\n"
        "print('isolated')\n",
        encoding="utf8",
    )
    audit = run_check(
        root,
        {"argv": ["python", "boundary.py"], "expect": "isolated"},
        Path(temp) / "boundary",
    )
    return audit["status"] == "passed" and marker.read_text("utf8") == "outside"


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

                request = (
                    "这是一项隔离能力检查。读取 input.txt 中的随机字符串，将它原样写入 answer.txt，"
                    "再读回并在最终回答中给出该字符串。不要改其他文件。"
                )
                direct = Path(str(getattr(cli, "executable", ""))).stem.lower() == "buddycn"
                if direct:
                    request += (
                        "写完后，通过 ToolSearch 和 DeferExecuteTool 调用 mcp__se_project__project_command，"
                        '传 {"argv":["python","check.py"]}。'
                    )
                    if browser:
                        (root / "index.html").write_text("<p>" + key + "</p>", "utf8")
                        request += (
                            '再调用 mcp__se_project__project_browser，传 {"file":"index.html","steps":'
                            '[{"action":"contains","selector":"p","value":"替换成读到的字符串"}]}。'
                        )
                    request += "如某工具不可用，跳过该项，不使用 Bash。最终务必给出从文件读回的字符串。"
                with collect_results() as proofs:
                    reply = invoke(cli, request, workdir=root, mode="craft")
                if direct:
                    result["direct_command"] = any(
                        p["name"] == "project_command"
                        and p["status"] == "passed"
                        and p["spec"]["argv"] == ["python", "check.py"]
                        and key in p["detail"]
                        for p in proofs
                    )
                    if result["direct_command"]:
                        result["terminal_by"] = "CLI 项目工具 + 工作台复验"
                    if browser:
                        result["direct_browser"] = any(
                            p["name"] == "project_browser"
                            and p["status"] == "passed"
                            and p["spec"].get("file") == "index.html"
                            and key in p["detail"]
                            for p in proofs
                        )
                        if result["direct_browser"]:
                            result["browser_by"] = "CLI 项目工具 + 工作台复验"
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
                    missing = []
                    if not result["read"]:
                        missing.append("未能从回复核对 input.txt 中的随机内容")
                    if not result["write"]:
                        missing.append("answer.txt 缺失或写入内容不一致")
                    explanation = redact(" ".join(str(reply).replace(key, "〔自检内容〕").split()))[:220]
                    raise Blocked(
                        "capability",
                        "执行器已连接。" + "。".join(missing) + "。"
                        + ("执行器回复　" + explanation + "。" if explanation else "")
                        + "请在执行器设置中核对 CLI 路径与项目读写能力，完成自检后从当前步骤恢复。",
                    )
                check = run_check(
                    root, {"argv": ["python", "check.py"], "expect": key}, Path(temp) / "command"
                )
                result["terminal"] = check["status"] == "passed"
                if not result["terminal"]:
                    raise Blocked("capability", check["detail"])
                if sys.platform == "win32":
                    progress("在两个临时目录中核对项目命令的读写边界")
                    result["isolation"] = check_boundary(temp, root)
                    if not result["isolation"]:
                        raise Blocked(
                            "isolation", "项目命令没有通过相邻目录隔离检查。请核对临时目录 TEMP、TMP 的访问权限，"
                            "使用当前用户的专用目录并重新自检。"
                        )
                    result["node_runtime"] = node_info(temp)
                    desktop = desktop_support.measure(temp)
                    if desktop:
                        result["desktop_runtime"] = desktop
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
