"""Machine-readable paired CLI invocation at the plan gate, not an execution command."""
import json
import re

from .cli_delivery_contract import cli_contract, _evidence_text, _NOT_ASSERTED


_INVOCATION = "CLI-INVOCATION"
_HELP = "CLI-HELP"
_RECORD_BODY = re.compile(r"[ \t]+(\{[^\r\n]{1,1000}\})[ \t]*\Z")
_FLAG = re.compile(r"(?:--[a-z][a-z0-9-]{0,39}|-[A-Za-z])\Z")
_FLAG_TOKEN = r"--[a-z][a-z0-9-]{0,39}|-[A-Za-z](?![A-Za-z0-9-])"
_RESERVED = frozenset(("--help", "--version", "-h", "-v"))
_SOURCE = re.compile(r"\bpython(?:3)?[ \t]+-m[ \t]+app\.cli\b")
_HELP_ASSERTION = re.compile(r"(?:断言|核对|检查|验证|测试)[^。；;\r\n]{0,32}--help|"
                             r"--help[^。；;\r\n]{0,32}(?:断言|核对|检查|验证|测试)")
_ENCODING = re.compile(r"编码[^。；;，,]{0,25}(?:由用户|用户可|用户)(?:需|须|可|必须)?(?:显式|自行|手动)?指定|"
                        r"(?:允许|必须|需要|可)由用户(?:显式|自行|手动)?指定[^。；;，,]{0,18}编码|"
                        r"(?:其他|非默认|非\s*utf[- ]?8)编码[^。；;，,]{0,20}(?:显式指定|手动指定|自选)",
                        re.I)
_POS = re.compile(r"位置参数|positional", re.I)
_NAMED = re.compile(r"具名(?:参数|选项)|命名(?:参数|选项)|named (?:option|arg)", re.I)
_DUAL = re.compile(r"两种(?:入口|形式|方式|写法)均可|(?:两种|两套)(?:入口|形式|方式|写法)都支持|"
                   r"(?:同时|同时支持).{0,32}(?:具名|命名).{0,20}位置参数|"
                   r"(?:同时|同时支持).{0,32}位置参数.{0,20}(?:具名|命名)")
_POSITIONAL_ONLY = re.compile(r"(?:只|仅|必须)(?:支持|接受|使用|采用|用)?[ \t]*(?:两个|两项|2个?)?[ \t]*位置参数")
_NAMED_ONLY = re.compile(r"(?:只|仅|必须)(?:支持|接受|使用|采用|用)?[ \t]*(?:两个|两项|2个?)?[ \t]*(?:具名|命名)(?:参数|选项)")
_REPAIR_PREFIX = "两份输入还没有可复现的命令。"


def _choices(specification):
    for decision in specification.get("decisions", ()):
        choice = decision.get("choice")
        if not isinstance(choice, str):
            continue
        for sentence in re.split(r"[。；;\n]", _evidence_text(choice)):
            if sentence.strip() and not _NOT_ASSERTED.match(sentence) and not sentence.endswith(("？", "?")):
                yield sentence.strip()


def _fixed_positions(text, roles):
    first, second = map(re.escape, roles)
    for a, b in ((first, second), (second, first)):
        if any(re.search(pattern, text) for pattern in (
            rf"第[一1]个(?:位置)?参数[^，,；。]{{0,16}}{a}[^。；]{{0,24}}第[二2]个(?:位置)?参数[^，,；。]{{0,16}}{b}",
            rf"{a}(?:文件)?路径在前[^。；]{{0,18}}{b}(?:文件)?路径在后",
            rf"(?:位置参数|按)[^。；]{{0,8}}(?:先|顺序(?:是|为|[:：])?)[ \t]*{a}[^。；]{{0,18}}(?:再|后)[ \t]*{b}",
        )):
            return tuple(next(r for r in roles if re.escape(r)==p) for p in (a,b))
    return ()


def _fixed_named(clauses, roles, *, encoding):
    found = {}
    for sentence in clauses:
        for part in re.split(r"[，,、]", sentence):
            flags = re.findall(_FLAG_TOKEN, part)
            named = [role for role in roles if role in part]
            if len(flags)!=1 or len(named)!=1 or bool(re.search("编码|encoding", part, re.I))!=encoding:
                continue
            flag, role = flags[0], named[0]
            if (flag not in _RESERVED and not re.search(r"不(?:要|用|使用|接受|支持|提供)|可选|示例", part)
                    and (encoding or re.search(r"路径|文件|表格", part))):
                if role in found and found[role]!=flag:
                    return {}
                found[role]=flag
    return found if set(found)==set(roles) else {}


def _policy(specification):
    c = cli_contract(specification)
    if len(c.path_roles)!=2 or c.windows_exe:
        return None
    roles = c.path_roles
    choices = list(_choices(specification))
    text = "。".join(choices)
    order = next((order for line in choices if (order:=_fixed_positions(line,roles))), ())
    named = _fixed_named(choices,roles,encoding=False)
    enc = _fixed_named(choices,roles,encoding=True)
    fixed_pos = bool(order or _POSITIONAL_ONLY.search(text))
    fixed_named = bool(named or _NAMED_ONLY.search(text))
    dual = bool(_DUAL.search(text) and _POS.search(text) and _NAMED.search(text))
    shared = bool(re.search(r"(?:两表|两份)(?:输入|文件)?[^。；]{0,20}(?:共用|共享|使用同一)(?:一个)?编码(?:参数|选项)",text))
    return dict(roles=roles, order=order, named=named, encoding_options=enc,
                encoding_required=bool(enc or _ENCODING.search(text)),
                shared_encoding=shared, fixed_pos=fixed_pos, fixed_named=fixed_named,
                dual=dual, deny_help=c.deny_help)


def paired_cli_review_context(specification):
    p = _policy(specification)
    if not p:
        return None
    roles = list(p["roles"])
    return dict(roles=roles, required_role_order=list(p["order"]), required_named_options=p["named"],
        required_encoding_options=p["encoding_options"], encoding_selection_required=p["encoding_required"],
        shared_encoding_if_explicit=p["shared_encoding"], both_forms_confirmed=p["dual"],
        help_check_required=not p["deny_help"],
        guidance=("在 app/cli.py 的集成任务及 tests/test_cli.py 的独立验收任务完成条件中各加入单独一行，"
                  "CLI-INVOCATION 后紧跟 JSON 对象，键恰为 positions、options、encoding。"
                  "positions 是两个角色按实际参数顺序排列的数组，options 是角色到确切输入路径标志的对象；"
                  "按确认规格选一种，未选的用 [] 或 {}，仅在明确支持两种形式时可以同时填写。"
                  "encoding 是角色到实际编码标志的对象；已确认用户可指定编码时填足两个角色，"
                  "未确认不新增编码通道；标志名称没有被用户规定时由本计划选定，不得记为用户原话。"
                  "两处 JSON 必须完全一致；两处正文均给出 python -m app.cli 的实际入口。"
                  "除非规格明确排除帮助，独立验收的完成条件还须另起一行写 CLI-HELP 再紧跟同一 JSON；"
                  "它是正例的实际帮助期待，不写入产品。独立单元测试须确实启动 "
                  "python -m app.cli --help，断言实际 stdout 中两文件角色的顺序或对应的确切标志，"
                  "以及登记的逐角色编码选项；不以静态文本、虚构输出或只测退出码代替。"
                  "若需编码选项验收，还应使用两份实际输入分别试运行。不要要求写报告，"
                  "保留已确定的模块所有权、依赖、产品路径与业务断言；不要声称计划或测试已实际运行。"))


def _unique_pairs(pairs):
    obj={}
    for name, value in pairs:
        if name in obj:
            raise ValueError("duplicate key")
        obj[name]=value
    return obj


def _record(text, marker=_INVOCATION):
    records = []
    for line in text.splitlines():
        head = line.lstrip(" \t")
        if head == marker or head.startswith((marker + " ", marker + "\t")):
            records.append(head[len(marker):])
    if len(records) != 1 or not (match := _RECORD_BODY.fullmatch(records[0])):
        return None
    try:
        data=json.loads(match[1],object_pairs_hook=_unique_pairs)
    except (ValueError,TypeError):
        return None
    return data if isinstance(data,dict) and set(data)=={"positions","options","encoding"} else None


def _options(data, roles, *, shared=False):
    return (isinstance(data,dict) and (not data or set(data)==set(roles))
            and all(isinstance(flag,str) and flag not in _RESERVED and _FLAG.fullmatch(flag)
                    for flag in data.values())
            and (shared or len(set(data.values()))==len(data)))


def paired_cli_invocation_issue(specification,tasks):
    """Block an underspecified real invocation, not a spec with unchosen flags."""
    p=_policy(specification)
    if not p:
        return ""
    roles=p["roles"]
    entry=[t for t in tasks if t.get("phase")=="integration" and "app/cli.py" in t.get("write_paths",())]
    verify=[t for t in tasks if t.get("phase")=="verification" and "tests/test_cli.py" in t.get("write_paths",())]
    if len(entry)!=1 or len(verify)!=1 or entry[0].get("id") not in verify[0].get("depends_on",()):
        return _REPAIR_PREFIX+" 保留唯一集成入口和直接依赖它的独立验证任务。"
    it,vt=(t[0].get("completion_condition","") for t in (entry,verify))
    declared,tested=_record(it),_record(vt)
    if declared is None or declared!=tested or not (_SOURCE.search(it) and _SOURCE.search(vt)):
        return _REPAIR_PREFIX+" 请让集成与验收登记同一条 CLI-INVOCATION，确定两个位置及顺序，或确切的角色标志。"
    pos,opt,enc=(declared[k] for k in ("positions","options","encoding"))
    if (not isinstance(pos,list) or (pos and (not all(isinstance(r,str) for r in pos) or
            len(pos)!=2 or set(pos)!=set(roles))) or not _options(opt,roles) or not (pos or opt)):
        return _REPAIR_PREFIX+" 每种调用必须覆盖两个不同文件角色，且不得复用同一标志。"
    if (pos and opt and not p["dual"]) or (p["fixed_pos"] and not pos) or (p["fixed_named"] and not opt):
        return _REPAIR_PREFIX+" 保留已确认调用形式；未指定形式时由本计划只选一种。"
    if (p["order"] and pos!=list(p["order"])) or (p["named"] and opt!=p["named"]):
        return _REPAIR_PREFIX+" 不能改动确认的文件顺序或具名选项。"
    if (not _options(enc,roles,shared=p["shared_encoding"]) or
            (p["encoding_required"] and not enc) or (not p["encoding_required"] and enc) or
            (p["encoding_options"] and enc!=p["encoding_options"]) or set(enc.values())&set(opt.values())):
        return _REPAIR_PREFIX+" 为已确认的编码选择逐角色登记不冲突的确切标志；没有该需求则不新增选项。"
    if p["encoding_required"] and not re.search(r"编码|encoding",vt,re.I):
        return _REPAIR_PREFIX+" 独立验收须实际覆盖角色编码选择。"
    if not p["deny_help"]:
        checks={k for o in entry[0].get("outputs",()) for k in (o.get("validation") or {}).get("checks",())}
        if _record(vt, _HELP) != declared:
            return _REPAIR_PREFIX+" 独立验收的 CLI-HELP 期待必须精确等于正式调用的角色、顺序、参数和编码标志。"
        if "cli_help" not in checks or not any(
            _SOURCE.search(line) and _HELP_ASSERTION.search(line) and re.search(r"stdout|标准输出", line, re.I)
            for line in re.split(r"[。；;\r\n]", vt)
        ):
            return _REPAIR_PREFIX+" 保留帮助探针，并用独立测试断言实际 python -m app.cli --help 的 stdout。"
    elif _record(vt, _HELP):
        return _REPAIR_PREFIX+" 规格明确排除帮助，不登记 CLI-HELP 正例。 "
    return ""
