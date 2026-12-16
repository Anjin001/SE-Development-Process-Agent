"""Human-readable tool events for the live workbench. Keep source events intact."""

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
}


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
    title = _NAMES.get(name, ("调用工具 " + name).strip())
    path = data.get("file_path") or data.get("file")
    argv = data.get("argv")
    if isinstance(path, str) and path:
        title += " · " + PurePosixPath(path.replace("\\", "/")).name
    elif isinstance(argv, list) and argv and isinstance(argv[0], str):
        title += " · " + PurePosixPath(argv[0].replace("\\", "/")).name
    elif isinstance(data.get("description"), str):
        title += " · " + data["description"]
    return redact(" ".join(title.split()))[:100]


def completion(item, request=None):
    failed = item.get("is_error")
    title = "工具执行出错" if failed else "工具已返回"
    if failed and "permission denied" in str(item.get("content", "")).casefold():
        title = "工具未获授权"
    return title + (" · " + request if request else "")
