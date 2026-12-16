"""CLI planning contract and verification guidance, without changing product I/O."""
import ast
from dataclasses import asdict, dataclass
import re

from .project_profile import requires_windows_exe


CLI_VERIFICATION_PATH = "tests/test_cli.py"
CLI_TEXT_TEST_GUIDE = (
    "CLI 验收仅在确认规格未规定逐字节输出或特定换行时，对已按规格解码的 stdout/stderr 逻辑文本比较做 "
    "CRLF→LF（仅 replace(\"\\r\\n\", \"\\n\")，实际值与期望值同样处理）。"
    "禁止为过测更改产品输出，不要 strip、丢弃空行、改动单独 CR、忽略尾换行或放宽已规定的顺序和完整内容；"
    "退出码、错误通道、原文件字节及 SHA-256 仍分别核对。"
    "如果规格要求 LF/CRLF、逐字节、编码或 BOM，直接捕获原始 bytes 并按要求断言，不能应用文本转换。"
)
_CLI_ASSERT_TEXT = r"""(?:'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")"""
_CLI_ASSERTION = re.compile(rf"^AssertionError: (?P<left>{_CLI_ASSERT_TEXT}) (?P<operator>!=|not found in) "
                            rf"(?P<right>{_CLI_ASSERT_TEXT})(?:$| : )")
_CLI_ABBREVIATED = re.compile(r"\[\d+ chars?\]")


def cli_line_ending_hint(log):
    """Advisory unittest evidence only, with no change to exit code or stream bytes."""
    possible_truncated = False
    lines = log[-24000:].split("\n")
    for index, line in enumerate(lines):
        m = _CLI_ASSERTION.match(line)
        if not m:
            continue
        # Treat candidates as literal repr strings, never eval or execute a test.
        try:
            left, right = (ast.literal_eval(m[name]) for name in ("left", "right"))
        except (ValueError, SyntaxError, RecursionError):
            continue
        if not isinstance(left, str) or not isinstance(right, str) or "\r\n" not in left + right:
            continue
        a, b = (value.replace("\r\n", "\n") for value in (left, right))
        shortened = _CLI_ABBREVIATED.search(left) or _CLI_ABBREVIATED.search(right)
        if (not shortened and ((m["operator"] == "!=" and left != right and a == b)
                or (m["operator"] == "not found in" and left not in right and a in b))):
            return ("CLI 验收提示：至少一条文本断言的显示差异可由 CRLF/LF 解释，"
                    "不表示其他断言通过。若规格未要求精确换行，只修测试的文本比较；原失败和退出码保留。")
        if shortened and m["operator"] == "!=" and "\r\n" in left and "\r\n" not in right:
            # unittest often elides long string operands. A same-visible-line
            # '-' caret is a clue, not proof that the hidden content matches.
            following = lines[index+1:index+5]
            if len(following) == 4 and following[1] == "":
                # A captured text-mode log can render a CRLF diff as an
                # extra empty line after the removed line.
                following.pop(1)
            following = following[:3]
            if (len(following) == 3 and following[0].startswith("- ") and following[2].startswith("+ ")
                    and following[0][2:].removesuffix("\r") == following[2][2:]
                    and re.fullmatch(r"\? +-\r?", following[1])):
                possible_truncated = True
    if possible_truncated:
        return ("CLI 验收提示：截断的文本差异显示 CRLF/LF 迹象，但无法仅凭摘要确认完整文本。"
                "先检查规格及实际内容；仅普通文本断言可在测试中转换换行，原失败和退出码保留。")
    return ""


_STDIN = r"(?:标准输入|(?<![a-z0-9_])stdin(?![a-z0-9_]))"
_HELP = r"(?<![\w-])--help(?![\w-])"
_DENY = r"(?:不(?:再|得)?|无需|无须|不要|禁止|拒绝)"
_FILE = r"(?:报告文件|输出文件|结果(?:数据)?文件|(?:csv|json|txt|pdf)\s*文件|[a-z0-9_-]+\.(?:csv|json|txt|pdf)\b)"
_NO_STDIN = re.compile(rf"{_DENY}\s*(?:(?:从|通过|使用|读取|读入|接受|接收|支持|允许|提供|打开)\s*){{0,4}}{_STDIN}", re.I)
_NO_HELP = re.compile(rf"{_DENY}\s*(?:(?:提供|支持|实现|包含|携带)\s*)?{_HELP}", re.I)
_NO_FILE = re.compile(
    rf"{_DENY}\s*(?:生成|保存|写入|写出|输出|导出|提供|支持)"
    rf"[^，,。；;！？!?\n]{{0,34}}?(?:{_FILE}|任何文件)", re.I)
_PATH = re.compile(r"(?:(?:传入|接收|接受|提供|指定|传递)\s*(?:一份|一个|该|输入的)?\s*"
                   r"(?:csv\s*)?(?:输入)?文件路径|(?:以|将)\s*(?:一个|一份|输入的)?\s*"
                   r"(?:csv\s*)?文件路径\s*(?:作为|作)\s*(?:唯一)?(?:命令行|位置)?参数"
                   r"|(?:以|用)\s*(?:唯一的?|一个|单个)?\s*(?:csv\s*)?(?:输入)?文件路径\s*"
                   r"(?:命令行|位置)?参数\s*(?:传入|提供|输入))", re.I)
_ARGV = re.compile(r"命令行(?:位置)?参数|位置参数|(?<![a-z0-9_])argv(?![a-z0-9_])", re.I)
_STDIN_USE = re.compile(rf"(?:从|通过|用|使用|读(?:取|入)|接受|接收)\s*{_STDIN}|"
                        rf"{_STDIN}[^，,。；;\n]{{0,20}}?(?:读入|输入|接收|传入|读取|一行|一直到)", re.I)
_STDOUT = re.compile(r"标准输出|(?<![a-z0-9_])stdout(?![a-z0-9_])|"
                     r"(?:终端|控制台)(?:中|上|里)?(?:直接|显示|打印|输出|展示){1,4}", re.I)
_TERMINAL_RESULT = re.compile(
    r"(?:^|(?<=[。；;，,\n]))[ \t]*(?:结果|报告|汇总)(?:仅|只)?(?:直接)?"
    r"(?:显示|打印|输出|展示)(?:在|于)(?:终端|控制台)(?:中|上|里)?")
_NO_PARTIAL = re.compile(
    r"(?:不|不得)(?:输出|显示|打印)(?:(?:任何)?部分|不完整(?:的)?)(?:汇总|统计|结果)")
_FILE_OUT = re.compile(rf"(?:写入|写出|保存为|保存|生成|导出|输出|提供下载)"
                       rf"[^，,。；;！？!?\n]{{0,24}}?{_FILE}", re.I)
_NOT_ASSERTED = re.compile(r"^[ \t]*(?:示例|例如|比如|建议|考虑|备选|待确认|待决定|可选提议)[：:]?")
_GAP = r"[^。；;！？!?\n]{0,80}"


_NAMED_PAIR = re.compile(
    r"(?:^|(?:用户)?在命令行|命令行)(?:同时|分别|依次)?(?:提供|传入|指定|接收|接受)[ \t]*"
    r"(?P<first>[\u3400-\u9fffA-Za-z][\u3400-\u9fffA-Za-z0-9_-]{1,14}?)(?:的)?(?:文件)?路径"
    r"[ \t]*(?:和|与|及|、)[ \t]*"
    r"(?P<second>[\u3400-\u9fffA-Za-z][\u3400-\u9fffA-Za-z0-9_-]{1,14}?)(?:的)?(?:文件)?路径"
    r"(?=[，,。；;\n]|\s*$|运行|作为(?:两|位置|命令行))"
)
_CSV_ROLE = r"[\u3400-\u9fffA-Za-z][\u3400-\u9fffA-Za-z0-9_-]{0,19}?"
_CSV_NOUN = r"[ \t]*CSV(?:[ \t]*文件)?(?:[ \t]*路径)?"
_TYPED_CSV_PAIR = re.compile(
    r"(?:^|(?<=[：:，,]))[ \t]*(?:用户[ \t]*)?(?:在|于)(?:终端|控制台|命令行)(?:中|里)?[ \t]*"
    r"(?:(?:运行|执行|调用)(?:命令行工具|命令|程序)[ \t]*(?:并|后)[ \t]*)?"
    r"(?:同时|分别)?(?:传入|提供|指定|接收|接受)[ \t]*"
    rf"(?P<first>{_CSV_ROLE}){_CSV_NOUN}[ \t]*(?:和|与|及|、)[ \t]*"
    rf"(?P<second>{_CSV_ROLE}){_CSV_NOUN}(?=$|[ \t，,。；;！？!?]|运行)",
    re.I)
_TYPED_SIDE = re.compile(
    r"^[ \t，,]*(?:并(?:且)?(?:要)?(?:再)?(?:传入|提供|指定)|以及|和|与|及|、|或|"
    r"另(?:外|加|须|需|要|需再)|还(?:须|需|要)|再(?:传入|提供|指定)|第三)")
_EXTRA_TYPED_INPUT = re.compile(
    r"(?:^|(?<=[：:，,]))[ \t]*(?:用户[ \t]*)?"
    r"(?:另(?:外|需|须|要)|还(?:需|须|要)|必须再|需要再|再)[ \t]*(?:再)?"
    r"(?:传入|提供|指定|接收|接受)[^。；;\n]{0,24}(?:CSV|文件路径)", re.I)
_EXE_HOOK = re.compile(r"\bSE_AGENT_TEST_EXE\b|\bpyinstaller\b|独立安装包验收|安装器验收", re.I)
_EXPLICIT_WINDOWS_EXE = re.compile(r"(?:打包|交付|构建|生成)(?:为|成)?[ \t]*(?:可运行的[ \t]*)?windows[ \t]+\.?exe\b", re.I)
_EXE_DENIAL = re.compile(r"(?:不(?:得|应|需要|要求)?|无须|无需|禁止)(?:再|使用|引入|运行|添加|新增|要求|执行|指定|支持|打包|验收){0,3}[ \t]*$")


def _named_pairs(text):
    result=[]
    for clause in re.split(r"[；;。\n]",text):
        clause=clause.strip()
        if _NOT_ASSERTED.match(clause) or clause.endswith(("？","?")):
            continue
        for pair in _NAMED_PAIR.finditer(clause):
            prefix=clause[:pair.start()].strip()
            if (prefix and re.search(r"不|无需|无须|备选|可选|可通过|例如|示例|如果",prefix)
                    or re.search(r"(?:^[，,][ \t]*)?(?:以及|另加|或另|第三)|(?:、|或)[^。]{1,18}路径",
                                 clause[pair.end():])):
                continue
            labels=(pair["first"],pair["second"])
            if labels[0].casefold()!=labels[1].casefold():
                result.append(labels)
    return result


def _typed_csv_pairs(text):
    """File-type nouns in an affirmative input clause, not scope labels or examples."""
    pairs = []
    for clause in re.split(r"[；;。\n]", text):
        clause = clause.strip()
        if _NOT_ASSERTED.match(clause) or clause.endswith(("？", "?")):
            continue
        for match in _TYPED_CSV_PAIR.finditer(clause):
            prefix, tail = clause[:match.start()], clause[match.end():]
            if (re.search(r"不|无需|无须|禁止|备选|可选|示例|例如|假如|如果|或(?:者)?",prefix)
                    or _TYPED_SIDE.search(tail)):
                continue
            left, right = match.group("first", "second")
            if left.casefold() != right.casefold():
                pairs.append((left,right))
    return pairs


def _unsolicited_exe(task):
    if any(str(p).lower().endswith((".exe",".msi")) for p in task.get("write_paths",())):
        return True
    for clause in re.split(r"[，,。；;\n]",task.get("completion_condition","")):
        if any(not _EXE_DENIAL.search(clause[:m.start()]) for m in _EXE_HOOK.finditer(clause)):
            return True
    return False


@dataclass(frozen=True)
class CliContract:
    inputs: tuple = ()
    outputs: tuple = ()
    forbid_stdin: bool = False
    forbid_output_files: bool = False
    readonly_source: bool = False
    hash_source: bool = False
    size_source: bool = False
    unchanged_directory: bool = False
    bad_row_warning: bool = False
    no_partial_on_failure: bool = False
    deny_help: bool = False
    references: tuple = ()
    path_roles: tuple = ()
    windows_exe: bool = False

    def context(self):
        return asdict(self) if self.references else {}


def _evidence_text(value):
    text = re.sub(r"(?ms)^[ \t]*[~\x60]{3}.*?^[ \t]*[~\x60]{3}[^\n]*", " ", value)
    text = re.sub(r"(?m)^[ \t]*>[^\n]*", " ", text)
    # Strip quotation marks without dropping technical names.  Example-only
    # clauses and reasons/drafts are not decisions in force.
    return text.translate(str.maketrans("", "", "“”「」『』\x60"))


def _positive_text(text):
    return _NO_HELP.sub(" ", _NO_STDIN.sub(" ", _NO_FILE.sub(" ", text)))


def cli_contract(specification):
    """Extract only supported evidence, leaving unspecified channels unspecified."""
    if not specification or specification.get("status") != "confirmed":
        return CliContract()
    seen = {}
    refs = []
    pairs = set()
    typed_pairs = {}
    extra_typed_input = False
    for d in specification.get("decisions") or ():
        choice = d.get("choice")
        if not isinstance(choice, str):
            continue
        text = "；".join(piece for piece in re.split(r"[。；;\n]", _evidence_text(choice))
                       if not _NOT_ASSERTED.match(piece) and not piece.rstrip().endswith(("？", "?")))
        pos = _positive_text(text)
        hits = _named_pairs(pos)
        typed_hits = _typed_csv_pairs(pos)
        pairs.update(hits)
        for pair in typed_hits:
            typed_pairs.setdefault(frozenset(pair), pair)
        extra_typed_input |= any(
            _EXTRA_TYPED_INPUT.search(piece) for piece in re.split(r"[。；;\n]",pos))
        signals = {
            "paired_paths": bool(hits or typed_hits),
            "source_comparison": bool(re.search(r"运行前后[^。；;]{0,34}(?:原文件|原表|内容|字节)",text)),
            "windows_exe": (requires_windows_exe({"markdown":pos}) or any(
                not _EXE_DENIAL.search(pos[:hit.start()]) for hit in _EXPLICIT_WINDOWS_EXE.finditer(pos))),
            "path": bool(_PATH.search(pos)),
            "csv_path": any("csv" in hit.group().casefold() for hit in _PATH.finditer(pos)),
            "named_path": bool(_PATH.search(pos) and re.search(r"(?<![-\w])--[a-z][a-z0-9-]*", _NO_HELP.sub(" ", pos), re.I)),
            "argv": bool(_ARGV.search(pos)),
            "stdin": bool(_STDIN_USE.search(pos)),
            "stdout": bool(_STDOUT.search(pos) or _TERMINAL_RESULT.search(pos)),
            "file": bool(_FILE_OUT.search(pos)),
            "forbid_stdin": bool(_NO_STDIN.search(text)),
            "forbid_output_files": bool(_NO_FILE.search(text)),
            "readonly_source": bool(re.search(r"只读|不写回|不修改(?:原表|原文件|输入文件)", text)),
            "hash_source": bool(re.search(r"(?:逐字节|sha[- ]?256)", text, re.I)),
            "size_source": bool(re.search(r"(?:文件|原表)(?:的)?大小(?:不变|一致|不得变化)", text)),
            "unchanged_directory": bool(re.search(
                rf"(?:不在|不会在|不得在)(?:原表|输入文件|原文件)(?:旁|所在目录){_GAP}(?:生成|创建|写入)"
                rf"|(?:输入|原文件)目录{_GAP}(?:无新增|不得新增|不新增|不得产生)", text)),
            "bad_row_warning": bool(re.search(r"行号", text) and re.search(r"跳过|排除|不计入", text)),
            "no_partial_on_failure": bool(_NO_PARTIAL.search(text)),
            "deny_help": bool(_NO_HELP.search(text)),
        }
        if any(signals.values()) and d.get("id"):
            refs.append(d["id"])
        for key, value in signals.items():
            if value:
                seen[key] = True
    enabled = seen.get
    # Existing explicit path wording keeps its preferred labels. The new
    # noun-form fallback supplies role labels only when all evidence agrees on
    # the same two sources. Appearance order is not invocation order.
    if not extra_typed_input and len(typed_pairs)==1:
        key, alternative = next(iter(typed_pairs.items()))
        if not pairs:
            pairs.add(alternative)
        elif len(pairs)==1 and frozenset(next(iter(pairs)))!=key:
            pairs.clear()
    elif typed_pairs:
        pairs.clear()
    roles = next(iter(pairs)) if len(pairs)==1 and not (enabled("stdin") and not enabled("forbid_stdin")) else ()
    modes = []
    if roles:
        modes.append("paired_file_paths")
    elif enabled("path") and not enabled("named_path"):
        modes.append("csv_path" if enabled("csv_path") else "file_path")
    elif enabled("argv") or enabled("named_path"):
        modes.append("argv")
    if not roles and enabled("stdin") and not enabled("forbid_stdin"):
        modes.append("stdin")
    output = tuple(k for k in ("stdout", "file") if enabled(k) and not (k == "file" and enabled("forbid_output_files")))
    readonly = bool(enabled("readonly_source"))
    return CliContract(tuple(modes), output, bool(enabled("forbid_stdin")),
                       bool(enabled("forbid_output_files")), readonly,
                       bool(readonly and (enabled("hash_source") or
                                          (roles and enabled("source_comparison")))),
                       bool(readonly and enabled("size_source")),
                       bool(readonly and (enabled("unchanged_directory") or enabled("forbid_output_files"))),
                       bool(enabled("bad_row_warning")), bool(enabled("no_partial_on_failure")),
                       bool(enabled("deny_help")), tuple(dict.fromkeys(refs)),
                       roles, bool(enabled("windows_exe")))


def cli_conditions(contract):
    """Generate integration and black-box acceptance obligations without inventing I/O."""
    modes = []
    for mode in contract.inputs:
        modes.append({"csv_path": "一个位置参数：CSV 文件路径", "file_path": "一个位置参数：输入文件路径",
                      "argv": "确认规格指定的命令行参数", "stdin": "标准输入（按确认规格的读取顺序及结束条件）",
                      "paired_file_paths": "两个分别对应" + "与".join(f"「{name}」" for name in contract.path_roles)
                                           + "的命令行文件路径"}[mode])
    out = {"stdout": "标准输出（stdout）", "file": "确认规格规定的输出文件"}
    entry = "用 python -m app.cli 运行。"
    if not contract.deny_help:
        entry += "--help 成功退出并显示帮助。"
    entry += "输入只使用" + "、".join(modes) + "。" if modes else "输入遵循已确认入口，不新增替代通道。"
    if contract.path_roles:
        entry += "帮助和测试必须标出两个参数各自的数据角色、参数名称或顺序；按确认规格保留独立输入设置，不合并或替换任一文件。"
    if contract.forbid_stdin or (modes and "stdin" not in contract.inputs):
        entry += "不读取标准输入。"
    if contract.outputs:
        entry += "结果写到" + "、".join(out[k] for k in contract.outputs) + "。"
    else:
        entry += "按确认规格交付结果，不新增输出通道。"
    if contract.forbid_output_files:
        entry += "不生成、保存或下载报告文件。"
    if contract.readonly_source:
        entry += "只读打开输入文件，禁止写回、覆盖或重命名原文件。"
    entry += "失败按已确认的错误语义报告，错误输入返回非零退出码。"
    verify = "用 unittest 以子进程运行 python -m app.cli，核对确认规格的正常、边界与错误场景及退出码。"
    if modes:
        verify += "用" + "、".join(modes) + "启动正式入口。"
    if modes and "stdin" not in contract.inputs:
        verify += "不提供 stdin 数据并在有界时间内验收，避免期待额外输入。"
    if "stdout" in contract.outputs:
        verify += "断言实际 stdout 报告内容，不以程序退出成功或静态文本代替。"
    if "file" in contract.outputs:
        verify += "断言规格明确规定的实际输出文件及其内容。"
    if contract.forbid_output_files:
        verify += "验收程序未生成报告或其他未获准的结果文件。"
    if contract.readonly_source:
        if contract.path_roles:
            verify += "分别对比" + "与".join(f"「{name}」" for name in contract.path_roles) + "两个实际输入文件的运行前后字节"
        else:
            verify += "对比实际输入文件的运行前后字节"
        verify += "与 SHA-256" if contract.hash_source else ""
        verify += "及文件大小" if contract.size_source else ""
        verify += "，必须一致。"
    if contract.unchanged_directory:
        verify += ("分别核对两个输入所在目录及运行目录的前后清单，程序不应新增或替换文件。"
                   if contract.path_roles else "核对临时测试的输入和运行目录清单，程序不应新增或替换文件。")
    if contract.bad_row_warning:
        verify += "断言可定位的坏行被跳过、有原表行号且不计入统计，后续合法记录仍被处理。"
    if contract.no_partial_on_failure:
        verify += "对整体解码或解析失败断言不输出部分统计。"
    return entry, verify


def cli_plan_conflict(specification, tasks):
    """Reject known legacy contradictions and missing explicit black-box evidence."""
    c = cli_contract(specification)
    if not c.references:
        return ""
    if (c.path_roles and c.outputs == ("stdout",) and c.forbid_output_files and not c.windows_exe
            and any(_unsolicited_exe(t) for t in tasks)):
        return "已确认的双文件命令行规格没有 EXE 或安装器交付；移除未确认的二进制验收挂钩。"
    if c.deny_help and any("cli_help" in (o.get("validation") or {}).get("checks", ())
                           for t in tasks for o in t.get("outputs", ())):
        return "计划要求运行规格明确排除的 --help。"
    # Validate the signed user path; don't force this fixture's exact test files
    # or evidence checks on a CLI that confirms a different interface.
    if c.inputs:
        entries = [t for t in tasks if "app/cli.py" in t.get("write_paths", ())]
        if len(entries) == 1:
            entry = _positive_text(entries[0].get("completion_condition", ""))
            if c.path_roles and (not all(role in entry for role in c.path_roles)
                                 or re.search(r"(?:只|仅|唯一)\s*(?:使用)?\s*一个位置参数",entry)):
                return "正式命令行缺少两个各有明确数据角色且不能互相替代的输入路径。"
            if "stdin" not in c.inputs and (_STDIN_USE.search(entry) or re.search(rf"(?:或|也支持|同时支持|通过)\s*{_STDIN}", entry, re.I)):
                return "计划引入了未确认的标准输入通道。"
    if c.forbid_output_files:
        for t in tasks:
            if t.get("phase") not in ("integration", "verification"):
                continue
            condition = t.get("completion_condition", "")
            if (re.search(r"(?:标准输出|stdout)\s*或(?:约定|输出|报告|结果)文件|"
                          r"(?:检查|验收|核对)[^。；;\n]{0,30}(?:要求的输出文件|输出文件存在)", condition, re.I)
                    or (t.get("phase")=="integration" and _FILE_OUT.search(_positive_text(condition)))):
                return "计划仍要求规格未允许的输出文件。"
    if c.hash_source or c.unchanged_directory or c.bad_row_warning or c.no_partial_on_failure:
        text = "；".join(t.get("completion_condition", "") for t in tasks if t.get("phase") == "verification")
        if c.path_roles and c.readonly_source and not all(role in text for role in c.path_roles):
            return "独立验收必须保留两个输入角色，分别核对其原文件。"
        if c.hash_source and not re.search(r"sha[- ]?256", text, re.I):
            return "独立验收缺少原表运行前后 SHA-256 核对。"
        if c.path_roles and c.hash_source and not any(
                re.search(r"sha[- ]?256",clause,re.I)
                and re.search(r"分别|逐一|逐份|每(?:份|个)|各自|各份",clause)
                for clause in re.split(r"[。；;\n]",text)):
            return "两个不同来源的 SHA-256 必须逐一核对，不能使用合并摘要。"
        if c.hash_source and not re.search(r"字节|原表原样|原表内容不变", text):
            return "独立验收缺少原表内容不变的核对。"
        if c.size_source and not re.search(r"文件大小|原表大小|文件长度", text):
            return "独立验收缺少原表文件大小的核对。"
        if c.unchanged_directory and not re.search(r"目录", text):
            return "独立验收缺少原表目录无新增或替换文件的核对。"
        if c.path_roles and c.unchanged_directory and not re.search(
                r"(?:输入|原文件|原表)[^。；;\n]{0,35}目录[^。；;\n]{0,20}运行目录"
                r"|运行目录[^。；;\n]{0,35}(?:输入|原文件|原表)[^。；;\n]{0,20}目录",text):
            return "两个输入所在目录和运行目录都要核对，不能只核对其中一处。"
        if c.bad_row_warning and not (re.search(r"行号", text) and re.search(r"坏行|异常行|无效行|空白|格式不合规", text)):
            return "独立验收缺少可定位坏行不计入统计及原表行号核对。"
        if c.no_partial_on_failure and not _NO_PARTIAL.search(text):
            return "独立验收缺少文件级失败时不输出不完整汇总的断言。"
    return ""
