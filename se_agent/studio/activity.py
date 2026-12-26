"""Human-readable tool events for the live workbench. Keep source events intact."""

import json
from pathlib import PurePosixPath

from ..outcome.protocol import redact

_NAMES = {
    "Read": "读取文件",
    "Write": "写入文件",
    "Edit": "修改文件",
    "MultiEdit": "批量修改文件",
    "Glob": "查找项目文件",
    "Grep": "搜索代码",
    "Task": "分配任务",
    "TodoWrite": "更新待办",
    "ToolSearch": "查找可用工具",
    "Bash": "执行终端命令",
    "PowerShell": "执行终端命令",
    "file_change": "修改项目文件",
    "command_execution": "运行命令",
    "mcp_tool_call": "使用项目工具",
    "mcp__se_project__project_command": "在项目中运行命令",
    "mcp__se_project__project_browser": "用浏览器实测页面",
    "mcp__se_project__project_reference": "查阅项目原文",
    "mcp__se_project__project_research": "查阅公开资料",
    "mcp__se_project__project_resource": "登记项目资源",
    "mcp__se_project__project_discover": "查找本机工具",
}


def command_name(argv):
    """Summarize the invoked executable or entry point, never display inline code."""
    if not isinstance(argv, list) or not argv or not all(isinstance(x, str) for x in argv):
        return "项目命令"
    tool = PurePosixPath(argv[0].replace(chr(92), "/")).name
    args = argv[1:]
    if args[:1] == ["-m"] and len(args) > 1:
        tool, args = args[1], args[2:]
    if tool in ("pip", "pip3", "npm", "pnpm", "yarn", "uv") and args[:1] in (
        ["install"],
        ["ci"],
        ["add"],
        ["sync"],
    ):
        return "安装项目依赖 · " + tool
    if (
        tool in ("python", "python3", "node", "python.exe", "node.exe")
        and args
        and not args[0].startswith("-")
    ):
        tool = PurePosixPath(args[0].replace(chr(92), "/")).name
    elif args[:1] == ["run"] and len(args) > 1:
        tool = tool + " run " + args[1]
    elif args[:1] == ["--test"]:
        tool += " --test"
    return redact(tool)[:54]


def describe(item):
    """Report action and target without spraying full paths, commands or values into headlines."""
    name = item.get("name", "")
    data = item.get("input")
    if not isinstance(data, dict):
        data = {}
    if name == "DeferExecuteTool" and isinstance(data.get("toolName"), str):
        name = data["toolName"]
        data = data.get("params") if isinstance(data.get("params"), dict) else {}
    if not isinstance(name, str):
        name = ""
    if name == "mcp_tool_call" and data.get("server") == "se_project" and isinstance(data.get("tool"), str):
        name = "mcp__se_project__" + data["tool"]
        data = data.get("arguments") if isinstance(data.get("arguments"), dict) else {}
    title = _NAMES.get(name, ("调用工具 " + name).strip())
    if name == "mcp__se_project__project_research":
        return "检索公开资料" if data.get("query") else title
    if name == "mcp__se_project__project_resource":
        title = "获取公开资源" if data.get("url") else title
    if name == "mcp__se_project__project_discover":
        return title
    path = data.get("file_path") or data.get("file")
    argv = data.get("argv")
    if name == "mcp__se_project__project_reference":
        source = data.get("source")
        label = (
            {
                "product": "产品企划",
                "technology": "技术规划",
                "interface": "界面试用稿",
                "previous_product": "上轮企划",
                "previous_technology": "上轮规划",
                "checks": "实测原文",
                "regression": "回归步骤",
            }.get(source)
            if isinstance(source, str)
            else ""
        )
        if label:
            title = "查阅" + label
        elif not source:
            title = "查看本轮资料目录"
        if data.get("query"):
            title += " · 定位相关段落"
    elif isinstance(path, str) and path:
        title += " · " + PurePosixPath(path.replace("\\", "/")).name
    elif isinstance(argv, list) and argv and isinstance(argv[0], str):
        command = command_name(argv)
        if command.startswith("安装项目依赖") and name == "mcp__se_project__project_command":
            title = command
        else:
            title += " · " + command
    elif isinstance(data.get("description"), str):
        title += " · " + data["description"]
    return redact(" ".join(title.split()))[:100]


def result_data(item):
    content = item.get("content")
    if isinstance(content, str) and content.lstrip().startswith("{"):
        try:
            content = json.loads(content)
        except (ValueError, RecursionError):
            return {}
    if isinstance(content, dict) and "status" in content and ("exit_code" in content or "browser" in content):
        return content
    return {}


def failed(item):
    data = result_data(item)
    return bool(
        item.get("is_error")
        or data.get("status") in ("failed", "blocked", "error")
        or data.get("exit_code") not in (None, 0)
    )


def completion(item, request=None):
    data = result_data(item)
    problem = failed(item)
    title, _, target = (request or "").partition(" · ")
    suffix = (" · " + target) if target else ""
    if problem:
        if str(item.get("content", "")).strip().strip("`").strip().casefold() == "permission denied":
            return "工具未获授权" + (" · " + request if request else "")
        code = data.get("exit_code")
        return (
            (title + "未成功" if title else "工具执行出错")
            + suffix
            + (" · 退出码 " + str(code) if code else "")
        )
    if data.get("status") == "passed":
        browser = data.get("browser") or {}
        if isinstance(browser, dict) and browser.get("steps_total"):
            return f"已完成浏览器操作 · {browser.get('steps_done', 0)}/{browser['steps_total']} 步"
        if title == "安装项目依赖":
            return "已安装项目依赖" + suffix
        return "命令执行成功" + suffix
    past = {
        "读取文件": "已读取",
        "写入文件": "已写入",
        "修改文件": "已修改",
        "批量修改文件": "已批量修改",
        "查找项目文件": "已查找项目文件",
        "更新待办": "已更新待办",
        "搜索代码": "已搜索代码",
        "使用项目工具": "项目工具已返回",
        "修改项目文件": "已修改项目文件",
        "查找可用工具": "已查找可用工具",
    }
    return past[title] + suffix if title in past else "工具已返回" + (" · " + request if request else "")
