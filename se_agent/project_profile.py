"""Select the built-in delivery contract from the requested product."""
import re


_SERVICE_INTERFACE = r"后端服务|接口服务|微服务|\b(?:rest(?:ful)?|http|api)\b"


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


def interface_text(text):
    """Ignore standalone exclusions, not phrases such as 不要网页卡顿."""
    return re.sub(r"(^|[，。；,;：:！？!?\n])[ \t]*(?:不要|无需|不需要)[ \t]*网页(?:版)?"
                  r"(?=[ \t]*(?:[，。；,;：:！？!?\r\n]|$))", r"\1", text)


def _python_terminal(text):
    # Weak signal only: explicit product types and packaging take priority.
    python = r"(?<![a-z0-9_])python(?:3(?:\.\d+)?)?(?![a-z0-9_])"
    action = re.search(r"在终端(?:里|中)?[ \t]*(?:输入|(?:用|使用|运行|执行)[ \t]*" + python + ")", text)
    if not action or not re.search(python, text):
        return False
    if re.search(r"(?:不|别|勿|无需|无须|禁止|避免)[^，。；,;！？!?\n]{0,12}$", text[:action.start()]):
        return False
    return not re.search(r"教程|教学|环境配置|虚拟环境|安装|部署|调试|编译|构建|启动服务|--version"
                         r"|-m[ \t]+(?:pytest|pip|venv|unittest)(?![a-z0-9_])"
                         r"|(?<![a-z0-9_])(?:html|web|http|api|gui|sdk)(?![a-z0-9_])", text)


def _requested_python_command(text):
    """Weak routing signal: a requested product with observable one-shot CLI I/O."""
    body = re.sub(r"^(?:[ \t\r\n]*(?:只做隔离测试|仅用于隔离测试)[。！.!\n])+", "", text).strip()
    header = re.match(
        r"(?:请[ \t]*)?(?:(?:帮我|给我)[ \t]*)?(?:做|写|实现|开发|制作|提供)"
        r"(?:一下|一个|一款|一条|个)?[ \t]*(?:离线(?:的)?[ \t]*)?"
        r"python(?:3(?:\.\d+)?)?[ \t]*(?:命令(?:工具)?|终端程序)"
        r"(?=[:：，,。；;\n !！]|$)", body)
    if not header:
        return False
    # Instructions, examples and deployment steps do not identify the delivered UI.
    if re.search(r"示例|教程|教学|演示命令|用法示范|仅说明|现有脚本|启动服务|启动(?:本地|后台)?服务器|"
                 r"\b(?:tutorial|examples?|server)\b|--version|-m[ \t]+(?:pytest|pip|venv|unittest)\b", body):
        return False
    # Quoted protocols must not supply the positive evidence.
    body = re.sub(r'(?s)“.*?”|「.*?」|『.*?』|".*?"|[\x60~]{3}.*?[\x60~]{3}|\x60[^\x60\n]*\x60', "", body)
    body = re.sub(r"(?m)^\s*>[^\n]*", "", body)
    read = re.search(r"(?:从|通过|读取|读入)[ \t]*(?:标准输入|stdin)(?:[ \t]*(?:读取|读入|读|接收))?"
                     r"[ \t]*(?:仅|只)?(?:一|1)[ \t]*行", body)
    if not read or re.search(r"(?:不|勿|别|无需|禁止|不要)\s*$", body[max(0,read.start()-6):read.start()]):
        return False
    submit = re.search(r"(?:按(?:下)?回车|回车后|回车即|按(?:下)?[ \t]*enter)"
                       r"[^。；;！？!?\n]{0,32}(?:立即|立刻|即|直接|马上)?"
                       r"(?:结算|计算|处理|输出|提交)[^。；;！？!?\n]{0,24}(?:退出|结束)", body[read.end():])
    if not submit or re.search(r"\b(?:until|wait(?:s)? for)\s+eof\b|"
                               r"(?:等(?:待)?|直到|直至)[^。；;\n]{0,12}(?:eof|关闭输入流)[ \t]*(?:才|后)", body):
        return False
    return not re.search(r"(?:不会|并不|不能|不|无需|禁止|拒绝)[ \t]*(?:计算|处理|输出|提交|退出|结束)",
                         submit.group())


def _offline_html_product(text):
    """Recognize a requested offline product, not mentions of HTML inputs or examples."""
    body = re.sub(r'(?s)“.*?”|「.*?」|『.*?』|".*?"|[`~]{3}.*?[`~]{3}|`[^`\n]*`', "", text)
    body = re.sub(r"(?m)^[ \t]*>[^\n]*", "", body)
    return bool(re.search(
        r"(?:^|[。！？；;\n])[ \t]*(?:请[ \t]*)?(?:(?:帮我|给我(?:们)?)[ \t]*)?"
        r"(?:做|制作|开发|实现|编写|交付|提供)(?:一下|一个|一款|一份|个)?[ \t]*"
        r"(?:(?:可|浏览器中)直接打开的[ \t]*)?离线(?:的)?[ \t]*(?:单页|单文件)[ \t]*(?:的[ \t]*)?"
        r"html(?:[ \t]*(?:网页|页面|文件))?(?=[ \t]*(?:[:：,，。.;；!?！？\r\n]|$))", body))


_NEGATED_OFFLINE_SERVICE = re.compile(
    r"(?:不(?:启动|运行|部署|调用|访问|连接|使用|依赖|提供|需要|要求|用)|不要启动|不用开|无需启动|不要|无需|无须|不必)[ \t]*"
    r"(?:https?[ \t]*(?:服务(?:器)?|接口)|(?:后端|服务端)(?:服务|接口)?|微服务|"
    r"(?:(?:rest(?:ful)?|外部|远程|后端|服务端)[ \t]*)?api(?:[ \t]*接口)?)"
    r"(?:[ \t]*(?:只要双击即可|保存后双击(?:即可)?))?"
)
_EXPLICIT_STATIC_HTML = re.compile(
    r"(?:^|[。；;！？!?\n])[ \t]*(?:[-*][ \t]*)?(?:请[ \t]*)?"
    r"(?:做|制作|开发|实现|交付|提供)(?:一个|一份|一款)?[ \t]*(?:离线(?:的)?[ \t]*)?"
    r"(?:单文件[ \t]*)?(?:纯)?静态[ \t]*(?:网页|页面|站点|网站)[ \t]*(?:文件[ \t]*)?index\.html\b"
)
# Accept a standalone negative list only when every element is a known
# excluded dependency. Do not consume real positive statements.
_NO_WEB_DEPENDENCIES = re.compile(
    r"(?:不(?:用|使用|依赖|需要|连接|调用)|不要|禁止|无需|无须)[ \t]*"
    r"(?:api|服务器|后端|服务端|网络|安装依赖|外链|第三方库|框架|外部资源)"
    r"(?:[ \t]*(?:、|或|和|以及|及)[ \t]*(?:api|服务器|后端|服务端|网络|安装依赖|外链|第三方库|框架|外部资源))*"
)
_EXPLICIT_SERVER = re.compile(r"(?:启动|运行|部署|提供|实现)[ \t]*(?:一个)?(?:服务器|服务端|后端|rest(?:ful)?[ \t]*api)")
_NON_ASSERTED_CONTEXT = re.compile(r"[\"'“”‘’「」『』`~>]|教程|示例|用法示范|举例")


def _service_requested(text, *, offline_html):
    # Preserve the prior route if the language may be quoted/example text, or
    # the brief does not independently request an offline HTML product.
    if not offline_html or _NON_ASSERTED_CONTEXT.search(text):
        return bool(re.search(_SERVICE_INTERFACE, text))
    # Only a whole, standalone negation can be discounted. Keep mixed and
    # qualified clauses such as "不要 API 卡顿" as possible service evidence.
    clauses = re.split(r"[，,。；;！？!?\n\r]+", text)
    return any(re.search(_SERVICE_INTERFACE, clause) and not _NEGATED_OFFLINE_SERVICE.fullmatch(clause.strip())
               for clause in clauses)


def project_profile(requirement):
    text = interface_text(_text(requirement))
    # Prefer the interface requested by the user over its packaging format.
    if re.search(r"命令行|终端工具|command[- ]line|\bcli\b", text):
        return "cli"
    if re.search(r"桌面|图形界面|\btkinter\b|\bdesktop app\b", text):
        return "desktop"
    if re.search(r"函数库|类库|程序库|软件包|可导入的?库|python\s*(?:库|包)|\b(?:sdk|library)\b", text):
        return "library"
    if re.search(r"网站|网页|浏览器|纯前端|前后端|\bweb\b", text):
        return "web"
    if _EXPLICIT_STATIC_HTML.search(text):
        pieces = re.split(r"[，,。；;！？!?\n\r]+", text)
        # Narrow explicit-static recognition to compatible delivery. Otherwise
        # keep the existing service route instead of hiding a requested API.
        positive = [piece for piece in pieces if not (
            _NO_WEB_DEPENDENCIES.fullmatch(piece.strip()) or
            _NEGATED_OFFLINE_SERVICE.fullmatch(piece.strip()))]
        if not any(re.search(_SERVICE_INTERFACE, piece) or _EXPLICIT_SERVER.search(piece) for piece in positive):
            return "web"
    offline = _offline_html_product(text)
    if _service_requested(text, offline_html=offline):
        return "service"
    if _exe_requested(text):
        return "desktop"
    if offline:
        return "web"
    return "cli" if _python_terminal(text) or _requested_python_command(text) else "generic"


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
    offline = (_offline_html_product(interface_text(text)) and
               not _service_requested(text, offline_html=True) and not _exe_requested(text))
    return project_profile(requirement) == "web" and (offline or bool(re.search(
        r"纯静态|静态[^。；\n]{0,16}(?:网页|页面|网站|站点)|纯前端|单文件|单个?\s*index\.html|"
        r"file://|无服务端|不需要服务端|static (?:site|website|page)", text)))


def profile_support_issue(requirement):
    """Identify explicit required stacks that the built-in generators cannot deliver."""
    text = _text(requirement)
    if static_site(requirement):
        # node:test is the built-in static-site verifier, not a Node application.
        # Mask only that tool name; keep any actual stack constraints in the same sentence.
        text = re.sub(r"(?<![a-z0-9_])(?:node(?:\.js)?\s*(?:的\s*)?(?:内置|自带)的?\s*)?"
                      r"node:test(?![a-z0-9_:-])", "测试工具", text)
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
