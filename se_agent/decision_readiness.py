"""Narrow fail-closed checks for procedure text recorded as a product decision.

Not an entailment checker: real user-visible approval flows may refer to
confirmation, and one concrete policy can apply to multiple scopes.
"""
from collections import defaultdict
import re
import unicodedata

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
_FUZZY_REPEAT = frozenset(("以实际情况为准", "视情况而定", "按实际情况决定"))
_SEPARATORS = " \t\r\n.；;。！!？?：:、"


def unresolved_rule(choice):
    """True only when choice declares an unmade decision or a development hold."""
    if not isinstance(choice,str):
        return False
    text = unicodedata.normalize("NFKC",choice).strip(_SEPARATORS)
    if _BARE.fullmatch(text):
        return True
    if _HOLD_ON_BUILD.search(text) and (_ASK_OWNER.search(text) or _BEFORE_BUILD.search(text)):
        return True
    # A bare instruction to go ask before building is not a product rule.
    # Require it to lead the choice, use a single clause, and have no default.
    return (len(re.split(r"[；;。\n]",text)) == 1
            and bool(_BEFORE_BUILD.match(text) and _ASK_OWNER.search(text))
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
