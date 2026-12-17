"""Recover commands from the current Agent call, never success from its narrative."""

import re
import shlex
from subprocess import list2cmdline

from .assertions import normalized
from .protocol import digest, redact


def operation(spec):
    """Match an interactive run to its exact formal command or browser steps."""
    if not isinstance(spec, dict) or redact(spec) != spec:
        return None
    data = normalized(spec)
    if data.get("kind") in ("inspect", "test", "entry"):
        data["kind"] = "command"
    return digest(data)


def remember(request, result):
    if result.get("status") != "passed" or redact(request) != request:
        return {}
    key = digest(request)[:12]
    return dict(replay=key, request=request)


def _subsequence(text, steps):
    # A summary may omit intermediate assertions. Every named action must
    # still occur in order. The complete recorded steps are replayed.
    def compact(value):
        return value.replace('"', "").replace("'", "")

    todo = iter(steps)
    actions = r"(visible|hidden|contains|value|click|check|uncheck|select|fill|press|download|reload)"
    for match in re.finditer(r"(?:^|\[|,)\s*" + actions + r"\b([^,]*)", text):
        action, details = match.groups()
        selector = details.strip().partition(" ")[0]
        selector = (
            selector[:-1]
            if selector.endswith("]") and selector.count("]") > selector.count("[")
            else selector
        )
        for step in todo:
            if step.get("action") != action:
                continue
            if selector.startswith(("#", ".", "[")) and compact(selector) != compact(
                step.get("selector", "")
            ):
                continue
            break
        else:
            return False
    return True


def _matches(text, spec):
    if spec["kind"] == "browser":
        if not re.search(r"(?:^|\b|__)project_browser\b", text):
            return False
        # A narrative can name a recorded local scene; only an unambiguous scene
        # is reusable. Do not synthesize selectors, expected values or a server.
        path = spec.get("file") or spec.get("path")
        if not path or not re.search(
            r"""\b(?:file|path)\s*=\s*["']?""" + re.escape(path) + r"""["']?(?=[\s,;]|$)""", text
        ):
            return False
        flag = re.search(r"\bexpect_no_external\s*=\s*(true|false)\b", text, re.I)
        if flag and (flag.group(1).lower() == "true") != bool(spec.get("expect_no_external")):
            return False
        for value in re.findall(r"""\b(?:contains|value)\s+[^,\n]*?\s+["']([^"']+)["']""", text):
            if not any(step.get("value") == value for step in spec.get("steps", [])):
                return False
        return _subsequence(text.partition("steps=")[2], spec.get("steps", []))
    argv = spec.get("argv") or []
    return bool(argv) and text in (shlex.join(argv), list2cmdline(argv))


def recover(item, proofs):
    key = item.get("replay")
    cmd = item.get("argv") or item.get("command")
    if key is None and not isinstance(cmd, str):
        return item
    possible = {}
    seen = set()
    for p in proofs:
        recipe = p.get("request")
        if not recipe or p.get("status") != "passed" or not p.get("replay"):
            continue
        if key is not None and p["replay"] != key:
            continue
        # A CLI can return both a replay ID and a human-readable command.
        # They must identify the same measured operation. Never run the string.
        if isinstance(cmd, str) and (cmd or key is None):
            if not _matches(cmd.strip(), recipe):
                continue
        elif cmd and cmd != recipe.get("argv"):
            continue
        entries = dict(recipe)
        if recipe["kind"] != "browser":
            entries["kind"] = item.get("kind") or "test"
        if item.get("cwd", entries.get("cwd", ".")) != entries.get("cwd", "."):
            continue
        if any(k in item and item[k] != entries.get(k) for k in ("file", "path", "steps", "kind")):
            continue
        if entries.get("expect_no_external") and not item.get("expect_no_external", True):
            continue
        if not entries.get("cwd") or entries.get("cwd") == ".":
            entries.pop("cwd", None)
        # Distinct tool IDs can encode the same default directory or timeout.
        # Keep the original requests for explicit lookup and fresh execution.
        canonical = digest(normalized(entries))
        if canonical not in seen:
            possible[p["replay"]] = entries
            seen.add(canonical)
    if not possible:
        if key is not None:
            raise ValueError("本次工具调用找不到匹配的复跑编号，请直接提供完整命令或场景。")
        raise ValueError("命令摘要无法匹配本次工具记录，请使用工具返回的 replay 或 argv 数组和原有断言。")
    if len(possible) > 1:
        raise ValueError("多个不同的实测场景与摘要相符，需明确 replay 或完整检查：" + "、".join(possible))
    # Preserve any additional output assertions and declared deliverables. The
    # normal runner must now execute everything in a clean snapshot.
    return {
        **{k: v for k, v in item.items() if k not in ("argv", "command", "replay")},
        **next(iter(possible.values())),
    }
