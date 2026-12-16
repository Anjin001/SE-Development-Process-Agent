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
    if re.search(r"命令行|终端工具|无参数(?:的)?(?:本地)?命令|command[- ]line|\bcli\b", text):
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


# Apply this inference only to an explicitly chosen delivery form in the
# confirmed specification.  Do not treat the raw brief, reviewer feedback,
# rationales, or quoted examples as a confirmed offline contract.
_LOCAL_HTML_SCOPES = {"交付形态", "交付形式", "交付方式", "产品入口"}
_SINGLE_HTML_PRODUCT = re.compile(
    r"(?:双击(?:打开)?\s*(?:交付的|最终的|本地的)?|"
    r"(?:交付|输出|提供)\s*(?:成|为)?|(?:产物|交付物|入口)(?:仅|只)?(?:是|为|[:：]))\s*"
    r"(?:(?:单个|一个|单一|唯一|单文件)\s*(?:(?:本地|离线|静态)\s*)*"
    r"(?:html(?:\s*(?:文件|网页|页面))?|网页文件|网页|index\.html\b)"
    r"|index\.html\b)", re.I)
_SERVER_DEP = (
    r"(?:服务器|服务端|后端(?:服务|接口)?|微服务|"
    r"https?\s*(?:服务(?:器)?|接口)|(?:rest(?:ful)?\s*)?(?<![a-z0-9_])api(?![a-z0-9_])|"
    r"(?:启动|运行|部署|搭建|提供)\s*(?:本机|本地|远程)?\s*服务|监听\s*(?:端口|port\b))")
_SHARED_DEP = (
    r"(?:云(?:端|服务|数据库)|远程(?:数据库|存储)|"
    r"(?:多台(?:电脑|设备)|不同(?:电脑|设备)|跨(?:设备|浏览器)|多人)"
    r"[^。；;，,\n]{0,18}?(?:共享|同步|(?:看|访问)到(?:同一份|相同的?)))")
_DEP = rf"(?:{_SERVER_DEP}|{_SHARED_DEP})"
_DEP_ITEM = (rf"(?:(?:本机|本地|远程|外部|额外|任何)\s*)*"
             rf"(?:{_DEP}|服务|端口|port\b|安装(?:依赖)?|联网|网络|外链|账号(?:注册|登录)?|用户登录|身份认证|登录)")
_DENIAL_HEAD = (
    r"(?:无需|无须|不必|不要|禁止|没有|无|不(?:再)?(?:需要|用|使用|依赖|启动|"
    r"运行|部署|连接|访问|调用|提供|监听|联网|引入|增加|新增|接入))")
_EXCLUDED_DEP = re.compile(
    rf"{_DENIAL_HEAD}\s*{_DEP_ITEM}(?:\s*(?:、|或|和|以及|及)\s*{_DEP_ITEM})*", re.I)
_ASSERTED_DEP = re.compile(_DEP, re.I)
_COORDINATE = re.compile(r"、|或者|或|以及|和|与|及")
_LIST_DENIAL = re.compile(
    r"(?:无需|无须|不必|不要|禁止|不(?:再)?(?:引入|增加|新增|接入|需要|用|使用|依赖|提供))\s*")
_POSITIVE_COMPLEMENT = re.compile(r"(?:是|为|仍是)(?:本轮|首版|此次)?(?:的)?(?:必需|必做|必备|明确要求)")
_SCOPE_STOP = re.compile(
    rf"[\r\n。！？!?；;，,：:]|但(?:是)?|不过|然而|而是|否则|{_POSITIVE_COMPLEMENT.pattern}|"
    r"(?:(?:并(?:且)?|且|同时|另外|也|仍|还|另)?(?:必须|务必|需要|应当)|"
    r"(?:仍|还|另)(?:需|须|要)|(?:并(?:且)?|且|同时|另外|也|还|仍)(?:提供|支持|接入|启用|使用|实现)|"
    r"(?<!不)要(?:提供|支持|接入|启用|使用|实现))")


def _excluded_dependency_spans(value):
    # Keep specific exclusions.  Do not erase a last listed item immediately
    # restated as mandatory or a match that crosses an affirmative restart.
    for match in _EXCLUDED_DEP.finditer(value):
        head = re.match(_DENIAL_HEAD, match.group(), re.I)
        start, end = match.span()
        if _SCOPE_STOP.search(value, start + head.end(), end):
            continue
        if _POSITIVE_COMPLEMENT.match(value, end):
            joints = list(_COORDINATE.finditer(value, start, end))
            end = joints[-1].start() if joints else start
        if end > start:
            yield start, end
    # A single negation can govern a short coordinated clause that also
    # contains neutral items (for example a manual import/export step).
    for marker in _LIST_DENIAL.finditer(value):
        start = marker.end()
        stop = _SCOPE_STOP.search(value, start)
        end = stop.start() if stop else len(value)
        parts = _COORDINATE.split(value[start:end])
        if not (2 <= len(parts) <= 12 and all(0 < len(part.strip()) <= 40 for part in parts)):
            continue
        if _POSITIVE_COMPLEMENT.match(value, end):
            end -= len(parts[-1])
        yield start, end


def _without_excluded_dependencies(value):
    visible = list(value)
    for start, end in _excluded_dependency_spans(value):
        visible[start:end] = " " * (end - start)
    return "".join(visible)


def _contract_text(value):
    text = re.sub(r'(?ms)^[ \t]*[~\x60]{3}.*?^[ \t]*[~\x60]{3}[^\n]*', ' ', value or '')
    text = re.sub(r'(?m)^[ \t]*>[^\n]*', ' ', text)
    text = re.sub(r'“[^”\n]*”|「[^」\n]*」|『[^』\n]*』|"[^"\n]*"', ' ', text)
    text = re.sub(r'\x60(index\.html|file://|localstorage|indexeddb)\x60', r'\1', text, flags=re.I)
    text = re.sub(r'\x60[^\x60\n]*\x60', ' ', text)
    return re.sub(r'\b(?:web storage|localstorage|indexeddb|dom|file)\s+api\b', '浏览器内置接口', text,
                  flags=re.I)


def planning_profile_requirement(requirement, specification, *, interface=None):
    """Choose a planning-only single-file contract from accepted delivery evidence."""
    if interface:
        return {"markdown": interface}
    if specification.get("status") != "confirmed" or project_profile(requirement) not in ("web", "generic"):
        return requirement
    decisions = specification.get("decisions", ())
    raw = _contract_text(_text(requirement))
    choices = [_contract_text(d.get("choice")) for d in decisions]
    if any(_ASSERTED_DEP.search(_without_excluded_dependencies(value)) for value in (raw, *choices)):
        return requirement
    for decision, choice in zip(decisions, choices):
        if (decision.get("scope") or "").strip() not in _LOCAL_HTML_SCOPES:
            continue
        for match in _SINGLE_HTML_PRODUCT.finditer(choice):
            prefix = re.split(r"[。；;！？!?\n]", choice[:match.start()])[-1]
            if re.search(r"例如|比如|示例|备选|假设|待确认|仅供参考|(?:不|禁止|不要|而非)\s*$", prefix):
                continue
            if any(re.search(_SERVER_DEP, choice[start:end], re.I)
                   for start, end in _excluded_dependency_spans(choice)):
                return {"markdown": "交付离线单文件 HTML 网页 index.html。"
                                    "在浏览器中直接双击通过 file:// 打开，不启动服务、不联网。"}
    return requirement


def static_plan_conflict(profile_requirement, tasks, *, assets=(), require_file_browser=False):
    """Validate the persisted task shape, not just the reviewer's prose."""
    if not static_site(profile_requirement):
        return ""
    entry = assets[0].casefold() if assets else None
    writes = set()
    owners, verifiers = [], []
    file_scenario, node_test = "tests/file-browser.json", "tests/site.test.mjs"

    def normalized(path):
        return path.replace("\\", "/").casefold()

    for task in tasks:
        declared = {normalized(p) for p in task.get("write_paths") or ()}
        outputs = set()
        for output in task.get("outputs") or ():
            if output.get("path"):
                outputs.add(normalized(output["path"]))
            if "web_health" in (output.get("validation") or {}).get("checks", ()):
                return "任务登记了 HTTP 服务健康检查，与离线网页交付不一致。"
        paths = declared | outputs
        writes.update(paths)
        if entry in paths:
            owners.append((task, entry in declared & outputs))
        if file_scenario in paths:
            verifiers.append((task, {file_scenario, node_test} <= declared & outputs))
        condition = task.get("completion_condition") or ""
        positive = _without_excluded_dependencies(condition)
        if re.search(r"\bpython(?:3)?\s+-m\s+app\.main\b|以?启动服务(?:器)?[，,。；;\s]|"
                     r"监听(?:环境变量\s*)?port\b|\bget\s+/health\b", positive, re.I):
            return "任务仍以 HTTP 服务作为产品入口，与离线网页交付不一致。"
    backend = next((p for p in sorted(writes) if p.startswith(("app/", "server/", "backend/"))
                    or p.endswith((".py", ".sql")) or p in ("docs/api-contract.json", "tests/browser.json")), None)
    if backend:
        return f"任务含离线网页不应生成的服务端产物：{backend}。"
    if entry == "index.html" and any(p.startswith("web/") or (
            p != entry and not p.startswith("tests/") and p.endswith((".html", ".css", ".js", ".mjs")))
            for p in writes):
        return "任务仍包含额外页面、样式或脚本，与单文件入口 index.html 不一致。"
    if entry and (len(owners) != 1 or not owners[0][1]):
        return f"离线入口 {entry} 必须由唯一任务同时登记到写入路径与产物。"
    if require_file_browser and (len(owners) != 1 or owners[0][0].get("phase") != "development" or
            len(verifiers) != 1 or not verifiers[0][1] or verifiers[0][0].get("phase") != "verification" or
            owners[0][0].get("id") not in (verifiers[0][0].get("depends_on") or ())):
        return "缺少同版 file:// 浏览器验收：唯一验收任务必须直接依赖页面开发，并登记场景与 Node 测试。"
    return ""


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
