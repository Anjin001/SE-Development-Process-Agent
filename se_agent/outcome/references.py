"""Read a pinned copy of long project material through the current CLI call only."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

from .protocol import redact

_sources = ContextVar("project_references", default=None)
HINT = (
    "材料中标有 reference 的内容是原文节选。需要精确条款、上下游细节或核实断言时，"
    "先用 project_reference 读取本次调用的原文，可按 source 和 query 搜索，或按 start 续读。"
    "可以用 ToolSearch 搜索 project_reference。预览和索引不代表完整命令或全部断言。"
    "复核有疑问的结果时查阅对应原文。不要把节选以外的内容当作不存在。"
)


def current():
    return _sources.get() or {}


@contextmanager
def attached(sources):
    marker = _sources.set(redact(sources))
    try:
        yield
    finally:
        _sources.reset(marker)


def schema(sources):
    return {
        "name": "project_reference",
        "description": "Read the exact pinned project document, omitted execution record or command list. Omit source for an index. No file paths or shell commands.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "enum": list(sources)},
                "query": {
                    "type": "string",
                    "description": "Optional literal text to locate. Omit for sequential reading.",
                },
                "start": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Character offset, e.g. next_start from a previous call.",
                },
                "length": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 16000,
                    "description": "Number of characters to read (default 3600).",
                },
            },
        },
    }


def read(sources, args):
    key = args.get("source")
    if not key:
        return dict(sources=[dict(source=name, characters=len(value)) for name, value in sources.items()])
    if not isinstance(key, str) or key not in sources:
        raise ValueError("未找到这份项目资料。省略 source 可列出本次调用可查的材料。")
    body = sources[key]
    start = args.get("start", 0)
    length = args.get("length", 3600)
    query = args.get("query") or ""
    if not isinstance(query, str) or len(query) > 512:
        raise ValueError("请提供简短的原文关键词。")
    if type(start) != int or start < 0 or type(length) != int or length < 1:
        raise ValueError("start 为非负整数，length 为正整数。")
    start = min(start, len(body))
    size = min(length, 16000)
    result = dict(source=key, characters=len(body))
    if query:
        match = body.find(query, start)
        if match < 0:
            return dict(result, found=False, query=query, next_start=None)
        start = max(start, match - min(500, size // 4))
        result.update(found=True, query=query, match=match)
    end = min(start + size, len(body))
    return dict(
        result, start=start, end=end, text=body[start:end], next_start=end if end < len(body) else None
    )
