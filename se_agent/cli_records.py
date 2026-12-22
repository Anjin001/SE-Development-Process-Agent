"""Keep large, untrusted terminal listings out of the local conversation.

This affects the workbench copy of CLI events, not instructions, replies,
metering or the runner's independently captured acceptance evidence.
"""

import json


MAX_COMMAND_CHARS = 128 * 1024


def command_record(event):
    """Return a compact view without changing the input or its exit status."""
    item = event.get("item") if isinstance(event, dict) else None
    if not isinstance(item, dict) or item.get("type") != "command_execution":
        return event
    output = item.get("aggregated_output")
    if not isinstance(output, str) or len(output) <= MAX_COMMAND_CHARS:
        return event
    # Don't keep head/tail samples of a potentially out-of-project listing.
    # A blank output must stay blank for the legacy evidence reader.
    notice = f"终端输出过长，已省略 {len(output):,} 个字符。可缩小到相关文件或行号再查。"
    compact = dict(item, aggregated_output=notice if output.strip() else "", output_omitted_chars=len(output))
    return dict(event, item=compact)


def command_line(kind, text):
    """Read the legacy CLI log format without rewriting historical rows."""
    if kind != "cli" or len(text) <= MAX_COMMAND_CHARS:
        return text
    try:
        event = json.loads(text)
    except ValueError:
        return text
    view = command_record(event)
    return text if view is event else json.dumps(view, ensure_ascii=False)
