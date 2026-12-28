"""Read a pinned copy of long project material through the current CLI call only."""

from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar

from .protocol import redact

_sources = ContextVar("project_references", default=None)
_audit = ContextVar("project_reads", default=None)
_authored = ContextVar("authored_message", default=False)
MAX_READ = 16000
HINT = (
    "材料中标有 reference 的内容是原文节选。需要精确条款、上下游细节或核实断言时，"
    "用 project_reference 查本次原文。先按需定位相关段落，续读只传 source 和上页 next_start 作为 start。"
    "工具输出有截断时，按缺失位置分段补读。"
    "可以用 ToolSearch 搜索 project_reference。预览和索引不代表完整命令或全部断言。"
    "空参数列目录。位置不确定时只传 query 跨文档检索。指定 source 和 mode=outline 查看章节。"
    "复核有疑问的结果时查阅对应原文。记录是历史证据，不能覆盖已确认的要求。"
)


def current():
    return _sources.get() or {}


def authored():
    return _authored.get()


@contextmanager
def attached(sources, audit=None, *, authored=False):
    marker = _sources.set(redact(sources))
    before = _audit.set(audit)
    previous = _authored.set(authored)
    try:
        yield
    finally:
        _authored.reset(previous)
        _sources.reset(marker)
        _audit.reset(before)


def collect(rows):
    sink = _audit.get()
    if sink and rows:
        sink(rows)


def schema(sources):
    from ..studio.knowledge import LABELS

    names = "、".join(k + " " + LABELS[k] for k in sources if k in LABELS)
    return {
        "name": "project_reference",
        # Only this tool reads the redacted snapshot for the current call.
        # Do not apply these hints to commands or browser actions.
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "description": "Read the exact pinned project document, omitted execution record or command list. Omit source for an index. No file paths or shell commands.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "enum": list(sources),
                           "description": "Optional. Omit to search all available sources. " + names},
                "query": {
                    "type": "string",
                    "description": "Text to find. Without source, searches across this snapshot.",
                },
                "mode": {
                    "type": "string",
                    "enum": ["read", "outline", "hybrid", "literal", "terms"],
                    "description": "Optional. Use read for exact text, outline for sections, hybrid to search by related words.",
                },
                "skip": {"type": "integer", "minimum": 0, "description": "Use next_skip to continue ranked results or the index."},
                "start": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Character offset, e.g. next_start from a previous call.",
                },
                "length": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_READ,
                    "description": "Requested maximum characters (default 3600). Pages may be shorter. Continue with source and start=next_start, without query.",
                },
            },
        },
    }


def _bytes(value):
    return len(json.dumps(value, ensure_ascii=False).encode("utf8"))


def page(data, budget, *, skip=0):
    """Bound a serialized tool response without holes in the pinned text.

    Offsets count characters. The transport budget counts UTF-8 bytes after
    JSON escaping. Keep at least one complete item so a small budget cannot
    make a cursor loop or quietly turn a search hit into a miss.
    """
    if budget <= 0:
        return data
    size = _bytes(data)
    if size <= budget:
        return data
    if "text" in data:
        start, text = data["start"], data["text"]
        meta = {k: v for k, v in data.items() if k != "text"}

        def prefix(n):
            end = start + n
            return dict(meta, start=start, end=end, next_start=end if end < data["characters"] else None,
                        text=text[:n])

        # If the preamble would displace a requested match, start on the match.
        if "match" in data:
            left = data["match"] - start
            if _bytes(prefix(left + len(data["query"]))) > budget:
                start, text = data["match"], text[left:]
                if len(text) <= 1 or _bytes(prefix(len(text))) <= budget:
                    return prefix(len(text))
        length = len(text)
    else:
        key = next((name for name in ("sections", "hits", "sources") if data.get(name)), None)
        if key is None:
            return data
        rows = data[key]
        length = len(rows)

        def prefix(n):
            cursor = (dict(next_start=rows[n]["start"]) if key == "sections"
                      else dict(next_skip=skip + n))
            return {**data, key: rows[:n], **cursor}

    if length < 2:
        return data
    lo, hi = 1, length - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _bytes(prefix(mid)) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return prefix(lo)


def read(sources, args):
    key = args.get("source")
    if key is not None and (not isinstance(key, str) or key not in sources):
        raise ValueError("未找到这份项目资料。省略 source 可列出本次调用可查的材料。")
    start = args.get("start", 0)
    length = args.get("length", 3600)
    query = args.get("query", "")
    if not isinstance(query, str) or len(query) > 512:
        raise ValueError("请提供简短的原文关键词。")
    if type(start) != int or start < 0 or type(length) != int or length < 1:
        raise ValueError("start 为非负整数，length 为正整数。")
    mode = args.get("mode", "read" if key or not query else "hybrid")
    skip = args.get("skip", 0)
    if type(skip) != int or skip < 0 or mode not in ("outline", "read", "literal", "hybrid", "terms"):
        raise ValueError("请检查检索方式和翻页位置。")
    if query and (not key or mode in ("literal", "hybrid", "terms")):
        from ..studio.retrieval import search

        result = search({key: sources[key]} if key else sources, query, mode=mode, skip=skip,
                        vocabulary=sources.get("concepts"))
        if not result["total"] and key and len(sources) > 1:
            result["suggestion"] = "仅在所选资料中查找。可只传 query 跨文档搜索，或用空参数查看资料目录。"
        return result
    if not key:
        from ..studio.knowledge import LABELS

        return dict(sources=[dict(source=name, title=LABELS.get(name, name), characters=len(value))
                             for name, value in list(sources.items())[skip:]])
    body = sources[key]
    if mode == "outline":
        from ..studio.retrieval import outline

        return outline(key, body, start)
    start = min(start, len(body))
    size = min(length, MAX_READ)
    result = dict(source=key, characters=len(body))
    if query:
        match = body.find(query, start)
        if match < 0:
            return dict(result, found=False, query=query, next_start=None,
                        suggestion="本次按连续原文查找。可以用 mode=hybrid 检索相关段落，省略 source 可跨文档查找。")
        start = max(start, match - min(500, size // 4))
        result.update(found=True, query=query, match=match)
    end = min(start + size, len(body))
    return dict(
        result, start=start, end=end, text=body[start:end], next_start=end if end < len(body) else None
    )
