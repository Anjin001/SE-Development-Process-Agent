"""Narrow fail-closed checks for procedure text recorded as a product decision.

Not an entailment checker: real user-visible approval flows may refer to
confirmation, and one concrete policy can apply to multiple scopes.
"""
from collections import defaultdict
import re
import unicodedata

from .clarification_intake import _outside_quotes
from .contracts import InvalidState


_BARE = re.compile(
    r"(?:待(?:定|进一步确认|(?:用户|人工|负责人)?确认)|(?:仍|尚|仍然)?(?:需|须)(?:用户|人工|负责人)?(?:确认|澄清)|"
    r"未定|未决|暂无决定|留待(?:用户|后续)?确认|另行确认|后续再(?:决定|确认)|tbd|to be determined)",re.I)
_BEFORE_BUILD = re.compile(r"(?:编码|开发|开工|实施|开始实现|正式实现|动手)(?:之)?前")
_ASK_OWNER = re.compile(
    r"(?:向|请|询问|找)(?:用户|需求方|项目负责人|主理人|产品负责人|业务方)(?:再次|明确|先)?(?:确认|决定|澄清|提供|核对)|"
    r"(?:由|等|等待)(?:用户|需求方|项目负责人|主理人|产品负责人|业务方)(?:明确|先)?(?:确认|决定|澄清)")
_HOLD_ON_BUILD = re.compile(
    r"(?:未(?:经|得到|获得|完成)?(?:用户|人工|需求方|负责人)?确认(?:之)?前|在[^；;。]{0,35}确认之前)"
    r"[^；;。]{0,12}不(?:得|能|可|会|应|允许)?(?:开始|继续|进行)?(?:编码|开发|开工|实施|实现|动手)")
# Headings record pending issues, not decisions, when their own qualifier
# explicitly withholds an implementation commitment. Ignore quoted headings.
_PENDING_HEADING = re.compile(
    r"^(?:待(?:用户|人工)?确认(?:的)?(?:问题|事项|规则|口径|选项)|(?:未决|待定)(?:问题|事项|规则))"
    r"[ \t]*\((?P<qualification>[^)\n]{1,80})\)[ \t]*:")
_DEFER_BUILD = re.compile(
    r"(?:未(?:经|获(?:得)?)?(?:用户|人工|需求方)?确认(?:之)?前|确认(?:之)?前)"
    r"[^,;。\n]{0,10}不(?:会|得|能|再|予)?(?:开始|继续|作出)?"
    r"(?:实现|开发|编码|实施|动手|确定|推断)")
# A proposed behavior followed by a scheduled approval by the requirement
# owner is not yet a binding behavior. Match a clause about *implementing* it,
# not a user's separate runtime confirmation, button wording, or quoted text.
_PROJECT_RULE_SUBJECT = (
    r"(?:(?:该|上述|这一|这项|本(?:项|条|轮)?)[^,:;。\n]{0,36}?"
    r"(?:规则|归属|方式|口径|条件|范围|字段|选项|设置|取舍|决定|选择|结论|方案|结果))?")
_PROJECT_APPROVAL = re.compile(
    _PROJECT_RULE_SUBJECT
    + r"(?:仍(?:需|须)|还(?:需|须)|需(?:要)?|须|必须|应|待|将(?:会)?|要)?(?:先|再)?(?:在)?"
    r"(?:实现|开发|编码|开工|实施|动手)(?:之)?前(?:先|再|最终)?[ \t]*"
    r"(?:请|向|由|找|等待?)(?:用户|需求方|项目负责人|主理人|产品负责人|业务方)"
    r"(?:最终|再次|进一步|明确|再|先)?(?:确认|决定|澄清)")
_LIVE_FALLBACK = re.compile(
    r"(?:未|没(?:有)?)(?:收到(?:用户(?:的)?)?)?(?:回复|答复|回答|确认|明确选择)"
    r"(?:时|之前|前)?[ \t]*[,;]?[ \t]*(?:则|仍|一律)?(?:则|仍)?"
    r"默认(?:为|用|采用|使用|选用|关闭|启用)\S")
_FUZZY_REPEAT = frozenset(("以实际情况为准", "视情况而定", "按实际情况决定"))
_SEPARATORS = " \t\r\n.；;。！!？?：:、"


def unresolved_rule(choice):
    """True only when choice declares an unmade decision or a development hold."""
    if not isinstance(choice,str):
        return False
    text = unicodedata.normalize("NFKC",choice).strip(_SEPARATORS)
    if _BARE.fullmatch(text):
        return True
    direct = _outside_quotes(text)
    if _HOLD_ON_BUILD.search(direct) and (_ASK_OWNER.search(direct) or _BEFORE_BUILD.search(direct)):
        return True
    heading = _PENDING_HEADING.match(direct)
    if heading and _DEFER_BUILD.search(heading["qualification"]):
        return True
    if not _LIVE_FALLBACK.search(direct) and any(
        _PROJECT_APPROVAL.match(clause.strip()) for clause in re.split(r"[,;。\n]",direct)
    ):
        return True
    # A bare instruction to go ask before building is not a product rule.
    # Require it to lead the choice, use a single clause, and have no default.
    return (len(re.split(r"[；;。\n]",text)) == 1
            and bool(_BEFORE_BUILD.match(direct) and _ASK_OWNER.search(direct))
            and not bool(re.search(r"默认(?:为|用|采用|使用|选用)|本(?:期|轮)(?:不|只|先按)",text)))


def unresolved_decisions(spec):
    decisions = (spec or {}).get("decisions", ())
    items = (spec or {}).get("open_items", ())
    duplicates = defaultdict(list)
    for row in decisions:
        text = row.get("choice")
        if isinstance(text,str):
            key = re.sub(r"\s+", "",unicodedata.normalize("NFKC",text)).strip(_SEPARATORS).casefold()
            duplicates[key].append(row)
    findings = []
    for text, rows in duplicates.items():
        distinct_scopes = len({r.get("scope") for r in rows}) > 1
        if not unresolved_rule(rows[0]["choice"]) and not (distinct_scopes and text in _FUZZY_REPEAT):
            continue
        for row in rows:
            id_ = row["id"]
            refs = [item["id"] for item in items if item.get("decision_id") == id_]
            findings.append(dict(decision_id=id_, scope=row.get("scope",id_), open_item_ids=refs,
                                 duplicate=distinct_scopes))
    return findings


def readiness_message(findings):
    rows = "；".join(f"{v['decision_id']} {v['scope'][:50]}" for v in findings[:6])
    extra = f"等 {len(findings)} 条" if len(findings)>6 else ""
    return f"这些决定仍是待确认的占位，不可确认或开工：{rows}{extra}。请逐项填入具体业务规则；缺少信息就退回原议题请用户答复。"


def require_ready_decisions(spec):
    findings = unresolved_decisions(spec)
    if findings:
        raise InvalidState(readiness_message(findings), failure_code="SPEC_UNRESOLVED_DECISIONS",
                           decisions=findings, version=spec.get("version"))
