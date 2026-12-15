"""Isolated intake control sketch. A lack of a cue never means consent to build."""
import re


_MAX_BLOCKERS = 3

ASK_FIRST = "ask_first"
TEXT_ONLY = "text_only"

# Matches complete stand-alone instructions, never a keyword buried in prose.
_POLITE = r"(?:请|麻烦你?|劳烦)[ \t]*"
_WHEN = r"(?:今天|现在|暂时|暂且|目前|这轮|本轮|这次)[ \t]*"
_LEAD = rf"(?:(?:{_POLITE})?(?:{_WHEN})?|(?:{_WHEN})(?:{_POLITE}))"
_QUESTION = (
    r"(?:问清楚|澄清清楚|问我(?:还|目前)?缺(?:少)?(?:哪些(?:资料|信息|条件|情况|数据|规则|安排)?|"
    r"什么(?:资料|信息|条件|数据|规则)?|哪几项(?:资料|信息|数据|规则)?)|"
    r"向我(?:了解|确认)(?:缺的|缺少的|缺哪些)(?:资料|信息|数据|规则))"
)
_DRAFT = r"(?:(?:一份|一个|一版)[ \t]*)?(?:文字(?:版)?(?:草案|草稿|方案|初稿)|文档草案)"
_DRAFT_ACTION = r"(?:先)?(?:给|给我|提供|写|写出|拟|拟定|整理|输出|出)"
_TONE = r"(?:吧|就好|就行|即可)?"
_IMPERATIVE_ASK_HEAD = _LEAD + r"先(?:" + _QUESTION + r"|问我(?:你(?:拿不准|不确定)的(?:业务规则|问题|地方)?)?|问(?=再))"
# Colloquial direct orders can name the uncertainty before "ask me".
# Keep the qualifier finite and require an explicit first-person target.
_UNCERTAIN = r"(?:有)?(?:你(?:们)?)?(?:拿不准|不清楚|不确定)的(?:业务规则|规则|问题|地方|要求)?"
_QUALIFIED_ASK_HEAD = _LEAD + _UNCERTAIN + r"[ \t]*(?:" + _POLITE + r")?先(?:问我|向我确认)"
_ASK_HEAD = rf"(?:{_IMPERATIVE_ASK_HEAD}|{_QUALIFIED_ASK_HEAD})"
_ASK = re.compile(_ASK_HEAD + r"(?:再(?:开始)?(?:动手|开工|开发|做))?" + _TONE)
_TEXT_AFTER_ASK = re.compile(r"再" + _DRAFT_ACTION + _DRAFT + _TONE)
_ASK_TO_TEXT = re.compile(_ASK_HEAD + r"再" + _DRAFT_ACTION + _DRAFT + _TONE)
_STOP_PREFIX = _LEAD + r"(?:先[ \t]*)?(?:别|不要|不必|暂不|先不)(?:开始|着手|急着|马上|直接)?"
_NO_SOFTWARE = re.compile(_STOP_PREFIX + r"(?:做|开发|实现|编写|生成|制作)(?:任何)?(?:软件|程序|应用(?:程序)?|原型)" + _TONE)
_STOP_WORK = re.compile(_STOP_PREFIX + r"(?:开发|开工|写代码|动手|编排任务)" + _TONE)
_ONLY_TEXT = re.compile(_LEAD + r"(?:先[ \t]*)?(?:只|仅)(?:需要|需|要|想要|" + _DRAFT_ACTION + r")" + _DRAFT + _TONE)
# A hypothetical, report, or expressly negated instruction may carry over a comma,
# colon, semicolon or line break. A new independently punctuated sentence is separate.
_CONTEXT = re.compile(
    r"(?:如果|假如|假设|倘若|若是|若(?=后续|之后|有|没|要|再|是|遇到)|一旦|万一|只要是|听说|据说|"
    r"(?:比如|例如|举例|示例|作为(?:例子|示例)|举个例子)(?:[：:\s]|$)|"
    r"(?:有人|对方|客户|组员|旧方案|原方案|旧稿|文档|原话|引文|引用|转述|参考|测试(?:样例|用例))"
    r"(?:的?(?:话|里|中|说法|原话|写法))?(?:刚才|之前|可能会|可能|曾经|曾|会)?(?:说|写|要求|提到|是|：|:)|"
    r"(?:不是说|并非(?:说|建议)|并不是(?:说|建议)|不要说|别复述|不需要说|不意味着))"
)
_BLOCK = re.compile(r"(?m)^[ \t]*(?:[-*+]\s+)?[ \t]*>[^\r\n]*")
_FENCE = re.compile(r"(?m)^[ \t]*(?P<marker>`{3,}|~{3,})[^\r\n]*$")
_SEPARATOR = re.compile(r"([。！？!?]+|\r?\n[ \t]*\r?\n)")
_CLAUSE = re.compile(r"[，,；;\r\n]+")
_LIST = re.compile(r"^(?:[-*+]\s+|[0-9]{1,3}[.)、]\s*)")
_OPAQUE = "\x00"
_QUOTES = {"“":"”", "「":"」", "『":"』", "《":"》", "‘":"’", '"':'"', "'":"'", "`":"`"}


def _mask(span):
    # A marker must survive whitespace trimming and prevent joining two words.
    return _OPAQUE + ("\n" * span.count("\n"))


def _outside_quotes(text):
    text = _BLOCK.sub(lambda match: _mask(match.group()), text)
    start = 0
    chunks = []
    while opening := _FENCE.search(text, start):
        marker = opening["marker"]
        closing = re.compile(
            rf"(?m)^[ \t]*{re.escape(marker[0])}{{{len(marker)},}}[ \t]*(?=\r?(?:\n|$))"
        ).search(text, opening.end() + 1)
        end = closing.end() if closing else len(text)
        chunks.extend((text[start:opening.start()], _mask(text[opening.start():end])))
        start = end
    chunks.append(text[start:])
    clean = "".join(chunks)
    parts = []
    start = index = 0
    while index < len(clean):
        end_quote = _QUOTES.get(clean[index])
        if not end_quote:
            index += 1
            continue
        end = index + 1
        while end < len(clean) and clean[end] != end_quote:
            end += 2 if clean[end] == "\\" else 1
        end = min(len(clean), end + 1)
        parts.extend((clean[start:index], _mask(clean[index:end])))
        index = start = end
    parts.append(clean[start:])
    return "".join(parts)


def intake_open_items(requirement, reply, *, from_model):
    """Convert pre-discussion questions into narrowly bound unresolved items."""
    known = {item["id"] for item in requirement["items"]}
    if not from_model:
        return [dict(id="OPEN-01", question="讨论方案前，有哪一条关键业务规则还需要确认？",
                     blocking=True, affected_requirement_ids=sorted(known), resolution=None)]
    questions = reply.get("questions") if isinstance(reply, dict) else None
    if not isinstance(questions, list) or len(questions) > 12:
        raise ValueError("前置澄清须返回 questions 数组。")
    # Only suppress thresholds for a clearly excluded *feature*, not for an
    # otherwise required feature whose alerts happen to be disabled.
    text = _outside_quotes(requirement["markdown"])
    no_overdue = bool(re.search(r"(?:不搞|不要|不用|无需|不做|不设)(?:这个|任何)?(?:逾期|超期)(?:功能)?(?=[、，,；;。！？!?\r\n]|$)",text))
    seen, items = set(), []
    for row in questions:
        if not isinstance(row, dict):
            raise ValueError("单条前置澄清必须是对象。")
        question, refs = row.get("question"), row.get("requirement_ids")
        if (not isinstance(question, str) or not question.strip() or len(question) > 250
                or not isinstance(refs, list) or not refs
                or any(not isinstance(ref, str) or ref not in known for ref in refs)):
            raise ValueError("前置澄清问题或需求来源无效。")
        question = question.strip()
        stamp = re.sub(r"[\s？?。]+", "", question)
        if stamp in seen or (no_overdue and re.search(r"逾期|超期",question)
                              and re.search(r"阈值|天数|多少天|几天|期限|何时",question)):
            continue
        seen.add(stamp)
        items.append(dict(id=f"OPEN-{len(items)+1:02d}", question=question,
                          blocking=True, affected_requirement_ids=list(dict.fromkeys(refs)), resolution=None))
    return items[:_MAX_BLOCKERS]


def classify_process_cue(markdown):
    """Return explicit scope: ask first, text only, or no recognized cue."""
    result = None
    chunks = _SEPARATOR.split(_outside_quotes(markdown))
    for index in range(0, len(chunks), 2):
        if index+1 < len(chunks) and re.search(r"[？?]", chunks[index+1]):
            continue
        for raw in _CLAUSE.split(chunks[index]):
            clause = _LIST.sub("", raw.strip(), count=1)
            if _CONTEXT.match(clause):
                break
            if not clause or _OPAQUE in clause:
                continue
            if (_NO_SOFTWARE.fullmatch(clause) or _ONLY_TEXT.fullmatch(clause) or _ASK_TO_TEXT.fullmatch(clause)
                    or (result == ASK_FIRST and _TEXT_AFTER_ASK.fullmatch(clause))):
                return TEXT_ONLY
            if _ASK.fullmatch(clause) or _STOP_WORK.fullmatch(clause):
                result = ASK_FIRST
    return result
