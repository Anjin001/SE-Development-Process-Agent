"""Select the built-in delivery contract from the requested product."""
import re


def desktop_toolkit_conflict(decisions):
    """Locate a specification opting into Qt on the built-in Tkinter path."""
    qt = r"(?:PyQt[56]?|PySide[26]?)(?![A-Za-z0-9_])"
    choice = re.compile(r"(?:^\s*[`*]*|(?<!不)(?<!不再)(?:采用|使用|选用|选择|基于)\s*[`*]*)(" + qt + ")", re.I)
    for decision in decisions:
        match = choice.search(decision.get("choice") or "")
        if match:
            return (f"{decision['id']} 选择了 {match[1]}，当前内置桌面计划使用 Tkinter。"
                    "请修订规格使其与 Tkinter 一致，或使用具备 Qt 构建与验收能力的自定义计划。")
    return ""


def _text(requirement):
    return (requirement.get("markdown") or "\n".join(
        item.get("text", "") for item in requirement.get("items", [])
    )).casefold()


def _exe_requested(text):
    # A filename used as an input to a tool does not make the tool a GUI app.
    positive = re.sub(r"(?:无需|不需要|不要求|不要|不必|禁止)[^。，；;\n]{0,20}?exe(?![a-z0-9_])", "", text)
    return bool(re.search(
        r"(?:封装|打包|构建|生成|交付|输出|点开|打开|双击|deliver|build|package)"
        r"(?:成|为|一个|文件|可运行的|可执行的|[\s:：`*])*(?:[a-z0-9_-]+\.)?\.?exe(?![a-z0-9_])"
        r"|(?:^|[\s`])(?:[\w-]+\.exe)(?:\s*(?:程序|可执行文件)|\s*$)"
        r"|(?:desktop|桌面|tkinter)[^。，；;\n]{0,40}\.exe\b", positive))


def project_profile(requirement):
    text = _text(requirement)
    # Prefer the interface requested by the user over its packaging format.
    if re.search(r"命令行|终端工具|command[- ]line|\bcli\b", text):
        return "cli"
    if re.search(r"桌面|图形界面|\btkinter\b|\bdesktop app\b", text):
        return "desktop"
    if re.search(r"函数库|类库|程序库|软件包|可导入的?库|python\s*(?:库|包)|\b(?:sdk|library)\b", text):
        return "library"
    if re.search(r"网站|网页|浏览器|纯前端|前后端|\bweb\b", text):
        return "web"
    if re.search(r"后端服务|接口服务|微服务|\b(?:rest(?:ful)?|http|api)\b", text):
        return "service"
    return "desktop" if _exe_requested(text) else "generic"


def requires_windows_exe(requirement):
    text = _text(requirement)
    return _exe_requested(text)


def is_windows_desktop(requirement):
    return project_profile(requirement) == "desktop" and requires_windows_exe(requirement)


def exam_export_format(requirement, decisions=()):
    text = _text(requirement)
    if not is_windows_desktop(requirement) or not re.search(r"计算题|试卷", text):
        return None
    if "pdf" in text:
        return "pdf"
    if re.search(r"\btxt\b|纯文本", text):
        return "txt"
    return "pdf" if any("pdf" in (decision.get("choice") or "").casefold() for decision in decisions) else "txt"


def static_site(requirement):
    text = _text(requirement)
    return project_profile(requirement) == "web" and bool(re.search(
        r"纯静态|静态[^。；\n]{0,16}(?:网页|页面|网站|站点)|纯前端|单文件|单个?\s*index\.html|"
        r"file://|无服务端|不需要服务端|static (?:site|website|page)", text))


def profile_support_issue(requirement):
    """Identify explicit required stacks that the built-in generators cannot deliver."""
    text = _text(requirement)
    stack = (r"(?:c\+\+|c#|\.net|java(?!script)|golang|go|rust|node(?:\.js)?|typescript|"
             r"kotlin|swift|flutter|electron|pyqt[56]?|pyside[26]?|react(?:\.js)?|vue(?:\.js)?)")
    match = re.search(r"(?:使用|采用|必须用|用|based on|written in|using|built with)\s*(" + stack
                      + r")(?![a-z0-9_])", text)
    if not match:
        match = re.search(r"(?<![a-z0-9_])(" + stack
                          + r")\s*(?:编写|实现|开发|语言|桌面|项目|命令行|库|服务|\b(?:cli|library|app)\b)", text)
    if match:
        return f"需求指定 {match.group(1)}，当前内置自动计划缺少相应的入口、构建与验证适配。请使用匹配该技术栈的自定义计划。"
    return ""
