"""Local retrieval over this project snapshot only, with Unicode character offsets.

The second pass diffuses query weights through the corpus' term/paragraph
matrix. A matching paragraph can connect two expressions used for the same
concept. No cloud index, fixed taxonomy, or cross-project training data.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from heapq import nlargest


def terms(text):
    result = set()
    for word in re.findall(r"[\u3400-\u9FFF]{2,}|[a-z0-9_./-]{2,}", text.casefold()):
        if word.isascii():
            result.add(word[:100])
            result.update(x for x in re.split(r"[_./-]+", word) if 1 < len(x) <= 80)
        else:
            for w in (2, 3, 4):
                result.update(word[i : i + w] for i in range(len(word) - w + 1))
    return result


def blocks(raw):
    """A lossless partition. Offsets always address the redacted original."""
    start, heading, current, size = 0, "", [], 0
    fence = None
    for line in raw.splitlines(keepends=True):
        stripped = line.lstrip()
        header = None if fence else re.match(r"^#{1,6}\s+(.+)", line)
        if stripped.startswith(("\x60\x60\x60", "~~~")):
            mark = stripped[:3]
            if not fence or fence == mark:
                fence = None if fence else mark
        if current and (header or size + len(line) > 780):
            yield start, heading, "".join(current)
            start += size
            current, size = [], 0
        if header:
            heading = header[1].strip()[:90]
        pos = 0
        while len(line) - pos > 1050:
            yield start, heading, line[pos : pos + 780]
            start += 780
            pos += 780
        line = line[pos:]
        current.append(line)
        size += len(line)
    if current:
        yield start, heading, "".join(current)


def outline(source, text, offset=0, limit=60):
    rows, total = [], 0
    for start, heading, body in blocks(text):
        if start < offset:
            continue
        if total == limit:
            return dict(source=source, sections=rows, next_start=start)
        rows.append(dict(start=start, length=len(body), title=heading or body.strip()[:60]))
        total += 1
    return dict(source=source, sections=rows, next_start=None)


def scores(query, texts, *, expand=True):
    """Return direct similarity, local contextual similarity and bridge terms."""
    words = [terms(item) for item in texts]
    q = terms(query)
    counts = Counter(t for row in words for t in row)
    weights = {t: math.log1p((len(words) + 1) / (n + 0.5)) for t, n in counts.items()}
    query_norm = math.sqrt(sum(weights[t] ** 2 for t in q if t in weights)) or 1
    norms = [math.sqrt(sum(weights[t] ** 2 for t in row)) or 1 for row in words]
    direct = [
        sum(weights[t] ** 2 for t in row & q) / norm / query_norm for row, norm in zip(words, norms)
    ]
    expanded = Counter()
    if expand and len(words) > 1:
        for idx in nlargest(6, range(len(direct)), key=direct.__getitem__):
            if direct[idx] <= 0:
                break
            for t in sorted(words[idx] - q):
                if 1 < counts[t] < max(3, len(words) * 0.6) and not t.isdecimal():
                    expanded[t] += direct[idx] * weights[t] / norms[idx]
    expanded = dict(expanded.most_common(96))
    mass = math.sqrt(sum(v * v for v in expanded.values())) or 1
    result = []
    for row, norm, match in zip(words, norms, direct):
        bridge = row & expanded.keys()
        related = sum(expanded[t] * weights[t] for t in bridge) / norm / mass
        clues = sorted(bridge, key=lambda t: (-expanded[t], -len(t), t))[:3]
        result.append((match, related, clues))
    return result


def search(sources, query, *, limit=8, skip=0, mode="hybrid", preview=220):
    """Rank sections, never auto-select text from a different snapshot."""
    rows = [(name, *block) for name, raw in sources.items() for block in blocks(raw)]
    needle = query.strip().casefold()
    if not needle:
        return dict(hits=[], total=0, next_skip=None)
    if mode == "literal":
        ranked = [(0, 0, [])] * len(rows)
    else:
        ranked = scores(needle, [title + "\n" + body for _, _, title, body in rows], expand=mode == "hybrid")
    found = []
    for (name, start, title, body), (direct, related, clues) in zip(rows, ranked):
        pos = body.casefold().find(needle)
        exact = pos >= 0
        if not exact and not direct and (not clues or related < 0.075):
            continue
        strength = int(exact) * 2 + direct + related * 0.26 + 0.25 * (needle in title.casefold())
        offset = max(0, min(pos - preview // 4, len(body) - preview))
        found.append(
            dict(
                source=name,
                title=title,
                start=start,
                length=len(body),
                excerpt_start=start + offset,
                text=body[offset : offset + preview],
                reason="literal" if exact else "terms" if direct else "related",
                via=clues if not exact and not direct else [],
                score=round(strength, 6),
            )
        )
    found.sort(key=lambda x: -x["score"])
    end = skip + limit
    return dict(hits=found[skip:end], total=len(found), next_skip=end if end < len(found) else None)
