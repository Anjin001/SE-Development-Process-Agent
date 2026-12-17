"""Build small per-call reading lists. Full originals remain versioned and addressable."""

from __future__ import annotations

import re
from collections import Counter

from ..outcome.protocol import dump, redact
from ..outcome.references import HINT


def _terms(text):
    """Score sections in Chinese or Latin text without a domain-specific dictionary."""
    result = set()
    for word in re.findall(r"[\u3400-\u9FFF]{2,}|[a-z0-9_./-]{2,}", text.lower()):
        if word.isascii():
            result.add(word)
        else:
            for width in (2, 3, 4):
                result.update(word[i : i + width] for i in range(len(word) - width + 1))
    return result


def _blocks(raw):
    last = 0
    heading = ""
    current = []
    size = 0
    for line in raw.splitlines(keepends=True):
        header = re.match(r"^#{1,6}\s+(.+)", line)
        if current and (header or size + len(line) > 780):
            yield last, heading, "".join(current)
            last += size
            current = []
            size = 0
        if header:
            heading = header[1].strip()[:90]
        # Handle minified files, prose with no paragraph breaks and wide tables.
        while len(line) > 1050:
            yield last, heading, line[:780]
            last += 780
            line = line[780:]
        current.append(line)
        size += len(line)
    if current:
        yield last, heading, "".join(current)


def extract(text, topic, budget):
    blocks = list(_blocks(text))
    terms = _terms(topic)
    scores = []
    outline = []
    for index, (start, title, body) in enumerate(blocks):
        if body.startswith(("# ", "## ")):
            outline.append(f"{start} {title[:50]}")
        shared = terms.intersection(_terms(body))
        heading = terms.intersection(_terms(title))
        score = sum(min(6, len(word)) for word in shared) + sum(min(10, len(word) * 2) for word in heading)
        # Prefer one opening passage to explain the project and its terminology.
        scores.append((0 if index == 0 else 1, -score, index))
    outline = "\n".join(outline)[: min(1250, budget // 4)]
    used = len(outline)
    selected = []
    counts = Counter()
    while scores and used + 50 < budget:
        scores = [x for x in scores if len(blocks[x[2]][2]) + used + 50 <= budget]
        if not scores:
            break
        _, _, idx = min(scores, key=lambda x: (x[0], x[1] / (1 + counts[blocks[x[2]][1]] * 0.42), x[2]))
        scores = [x for x in scores if x[2] != idx]
        start, heading, body = blocks[idx]
        if used + len(body) + 50 > budget and selected:
            continue
        selected.append((start, body))
        counts[heading] += 1
        used += len(body) + 50
    return dict(
        characters=len(text), index=outline, excerpts=[dict(start=k, text=v) for k, v in sorted(selected)]
    )


def _clip(text, size):
    if len(text) <= size:
        return text
    return text[: size // 3] + " …（中间略，见原记录）… " + text[-(size - size // 3) :]


def _index(item):
    """Index successful replays without restating hundreds of UI assertions."""
    if item.get("status") not in (None, "passed"):
        return _check(item)
    spec = item.get("spec") or item
    if not isinstance(spec, dict):
        return _check(item)
    index = {
        k: spec[k]
        for k in ("kind", "file", "path", "cwd", "workspace", "expect_no_external", "produces")
        if k in spec
    }
    index.update({k: item[k] for k in ("status", "exit_code") if k in item})
    if spec.get("steps"):
        index["steps_total"] = len(spec["steps"])
    if spec.get("argv"):
        index["command_preview"] = _clip(dump(spec["argv"]), 155)
    if spec.get("expect"):
        index["expected_preview"] = _clip(dump(spec["expect"]), 155)
    return index


def _check(item):
    """Leave each decision and failure visible. Collapse repeated execution metadata."""
    spec = item.get("spec") or item
    if not isinstance(spec, dict):
        return {"record": _clip(dump(item), 900)}
    summary = {
        k: spec[k]
        for k in ("kind", "file", "path", "cwd", "workspace", "expect", "produces", "expect_no_external")
        if k in spec
    }
    if spec.get("argv") or item.get("command"):
        cmd = spec.get("argv") or item.get("command")
        summary["argv"] = cmd if len(dump(cmd)) < 580 else _clip(dump(cmd), 540)
    if spec.get("steps"):
        steps = spec["steps"]
        summary["steps_total"] = len(steps)
        assertions = [
            s
            for s in steps
            if isinstance(s, dict)
            and s.get("action") in ("contains", "value", "visible", "hidden", "download")
        ]
        summary["assertions"] = assertions if len(dump(assertions)) < 630 else _clip(dump(assertions), 580)
    for k in ("kind", "status", "exit_code", "commit_sha", "downloads", "check_id", "tool", "hint", "batch", "carried_from"):
        if k in item:
            summary[k] = item[k]
    if isinstance(item.get("browser"), dict):
        browser = item["browser"]
        summary["browser"] = {
            k: browser[k]
            for k in (
                "steps_done",
                "steps_total",
                "protocol",
                "page_errors",
                "external_requests",
                "blocked_requests",
            )
            if k in browser
        }
    if item.get("files"):
        summary["outputs"] = [
            f.get("name") for f in item["files"] if isinstance(f, dict) and f.get("name") != "output.log"
        ]
    if item.get("detail"):
        summary["detail"] = _clip(str(item["detail"]), 360 if item.get("status") == "passed" else 1450)
    return summary


class Reading:
    """One ephemeral set of references, never shared across parallel tasks or users."""

    def __init__(self, cli, topic="", *, compact=False):
        self.enabled = getattr(cli, "supports_references", False) is True
        self.topic = topic
        self.compact = compact
        self.sources = {}

    def document(self, name, value, limit=5100):
        if self.compact:
            limit = max(1600, limit // 2)
        if not self.enabled or not isinstance(value, str) or len(value) <= limit:
            return value
        raw = redact(value)
        self.sources[name] = raw
        return dict(reference=name, **extract(raw, self.topic, limit))

    def chapters(self, material):
        refs = {
            "product": "product",
            "prior_product": "previous_product",
            "prior_technical_plan": "previous_technology",
        }
        return {
            key: self.document(refs[key], v, 6400 if key == "product" else 3200) if key in refs else v
            for key, v in material.items()
        }

    def checks(self, name, values):
        if not self.enabled or not isinstance(values, list) or not all(isinstance(v, dict) for v in values):
            return values
        if len(dump(values)) < (2600 if self.compact else 6000):
            return values
        start = 0
        summary = []
        lines = []
        for i, record in enumerate(values, 1):
            raw = f"#{i}\n" + dump(redact(record)) + "\n"
            lines.append(raw)
            summary.append(dict(reference=name, start=start, **_check(record)))
            start += len(raw)
        original = "".join(lines)
        limit = 6000 if self.compact or name.startswith(("recent_", "previous_")) else 14500
        if len(dump(summary)) > limit:
            summary = [
                dict(reference=name, start=row["start"], **_index(record))
                for row, record in zip(summary, values)
            ]
        if len(dump(summary)) > len(original) * 0.9:
            return values
        self.sources[name] = original
        return summary

    def task(self, details, documents, *, include_product=False):
        result = dict(details)
        if documents:
            result["implementation_plan"] = self.document("technology", documents.get("technology"), 5400)
            if include_product or self.sources:
                result["product_proposal"] = self.document(
                    "product", documents.get("product"), 5000 if include_product else 2700
                )
        for name in ("checks", "regression"):
            if name in result:
                result[name] = self.checks(name, result[name])
        revisions = result.get("test_revisions")
        if self.enabled and isinstance(revisions, list) and all(isinstance(v, dict) for v in revisions):
            result["test_revisions"] = [
                {
                    k: (
                        self.checks(f"revision_{i}_{k}", v)
                        if k in ("previous", "replacement")
                        else self.document(f"patch_{i}", v, 2400)
                        if k == "patch"
                        else v
                    )
                    for k, v in record.items()
                }
                for i, record in enumerate(revisions, 1)
            ]
        for name in ("recent", "previous"):
            if isinstance(result.get(name), list):
                result[name] = [
                    {**v, "checks": self.checks(f"{name}_{i}", v["checks"])}
                    if isinstance(v, dict) and v.get("checks")
                    else v
                    for i, v in enumerate(result[name], 1)
                ]
        return result

    def task_prompt(self, guide, common, details, documents, *, include_product=False):
        material = self.task(details, documents, include_product=include_product)
        if common.get("action") == "question" and "recent" in details:
            # A node question has a flat list of check receipts. Keep the established
            # field name for small prompts and the same key for on-demand references.
            material["recent"] = self.checks("recent", details["recent"])
        prompt = self.guide(guide) + "\n" + dump(redact({**common, **material}))
        if not self.sources:
            return prompt, {}
        full = {**common, **details}
        if documents:
            full["implementation_plan"] = documents.get("technology")
            if include_product:
                full["product_proposal"] = documents.get("product")
        before = len(guide) + 1 + len(dump(redact(full)))
        # Keep even very short, complete checklists inline if excerpting would
        # cost more than the original. Do not expand a development prompt just
        # to attach a second long proposal.
        if before <= len(prompt):
            self.sources.clear()
            return guide + "\n" + dump(redact(full)), {}
        return prompt, self.metadata(before, len(prompt))

    def guide(self, original):
        return original + "\n" + HINT if self.sources else original

    def metadata(self, original, actual):
        if not self.sources:
            return {}
        return dict(
            references={k: len(v) for k, v in self.sources.items()}, full_chars=original, inline_chars=actual
        )
