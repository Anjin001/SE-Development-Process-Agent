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
    actions = r"(visible|hidden|contains|value|click|check|uncheck|select|fill|press|download|reload|in_viewport|no_horizontal_scroll)"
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
        if any(k in item and item[k] != entries.get(k)
               for k in ("file", "path", "steps", "kind", "desktop", "network", "viewport")):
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


# Some CLI replies use a list of displayed receipts in place of a list of
# objects. A handle is never an executable name or a statement of success.
_DISPLAY = re.compile(r"^\s*replay\s*[:：]\s*([0-9a-f]{12})(?:\s+([^\r\n]*))?$", re.I)


def displayed(values):
    return (
        isinstance(values, list)
        and bool(values)
        and isinstance(values[0], str)
        and bool(re.match(r"^\s*replay\s*[:：]", values[0], re.I))
    )


def _display_parts(value):
    match = _DISPLAY.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError("复跑编号与命令混在了一起。每条请单独提供 replay 对象或完整的 argv 数组。")
    return match[1].lower(), (match[2] or "").strip()


def _named(text, spec):
    if not text:
        return False
    if _matches(text, spec):
        return True
    # Match a full *submitted* command followed by a result label. Do not
    # split a narrative into tokens or manufacture argv, expectations or flags.
    if spec.get("kind") == "browser" or not spec.get("argv"):
        return False
    for args in (shlex.join(spec["argv"]), list2cmdline(spec["argv"])):
        if text.startswith(args + " ") and re.match(
            r"(?:passed|ok|成功|通过|已通过)(?:\s|[，,（(]|$)",
            text[len(args) + 1:], re.I,
        ):
            return True
    return False


def _receipt_prefix(text, spec):
    # Extra remarks are permitted only when a matching receipt supplies all arguments.
    argv = spec.get("argv")
    if not argv or spec.get("kind") == "browser":
        return False
    for prefix in (shlex.join(argv), list2cmdline(argv)):
        if text.startswith(prefix + " "):
            # Extra options and paths are ambiguous. Ask for an explicit object instead.
            tail = text[len(prefix):].strip()
            if re.match(r"^[^\s\-+./\\;&|<>$%@]+(?:\s|$)", tail):
                return True
    return False


def _same_request(key, spec):
    # A fresh structured submission can exactly identify an old tool request.
    # This establishes scope only. It still needs a new run on the candidate.
    data = {k: spec[k] for k in ("argv", "cwd", "timeout_seconds") if k in spec}
    data["kind"] = "inspect"
    root = {k: v for k, v in data.items() if k != "cwd"}
    return any(digest(row)[:12] == key for row in (root, dict(root, cwd=".")))


def unpack(values, proofs):
    """Expand current handles against the tool's successful receipts only."""
    result = []
    for value in values:
        key, label = _display_parts(value)
        spec = recover({"replay": key}, proofs)
        if label and not _named(label, spec) and not _receipt_prefix(label, spec):
            raise ValueError("复跑编号与命令说明不符，请核对本次工具记录后重新提交。")
        result.append(spec)
    return result


def old_displays(spec):
    """The old normalizer wrapped the entire display list as one test argv."""
    return isinstance(spec, dict) and spec.get("kind") == "test" and set(spec) == {
        "kind", "argv"
    } and displayed(spec["argv"]) and all(
        isinstance(v, str) and _DISPLAY.fullmatch(v) for v in spec["argv"]
    )


def restore_displays(previous, submitted, proofs):
    """Restore all checks or none. Old logs are not proof of execution."""
    replacements = []
    for prior in previous:
        for value in prior["argv"]:
            key, label = _display_parts(value)
            matches = [
                s for s in submitted
                if s.get("kind") in ("test", "entry") and s.get("argv")
                and s.get("cwd", ".") == "."
                and (_named(label, s) or _same_request(key, s) and _receipt_prefix(label, s))
            ]
            if not matches:
                # A label without a command requires a fresh matching receipt.
                try:
                    fresh, = unpack([value], proofs)
                except ValueError as exc:
                    raise ValueError(
                        "旧记录中有无法执行的回执。请补齐本次检查，保留原验证范围，"
                        "每条用一个含 argv 数组的对象，或重新运行并提交新的 replay。待核对 " + key
                    ) from exc
                matches = [fresh]
            replacements.extend(matches)
    return replacements
