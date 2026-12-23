"""Small, optional maps of an immutable Git tree. No checkout, imports or build hooks.

Only files, symbol names, line numbers and matches against known paths are
exported. The maps are discovery hints. The repository remains authoritative.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path, PurePosixPath
from posixpath import normpath
import re
import subprocess
from tempfile import TemporaryFile

from ..outcome.branches import git
from ..outcome.protocol import Blocked, project_name, redact
from .retrieval import terms

KEYS = ("code_map", "asset_map", "dependency_map")
OBJECT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
DECL = re.compile(
    r"\b(?:def|class|function|interface|struct|enum|trait|type|record|fn|func|namespace|module|signal)\s+([^\W\d]\w*)"
    r"|^\s*(?:(?:public|protected|private|internal|static|override|virtual|async|sealed|abstract|export)\s+){1,6}"
    r"(?:[\w.<>,?\[\]]+\s+)?([^\W\d]\w*)\s*\("
    r"|\b(?:const|let|var)\s+([^\W\d]\w*)\s*=\s*(?:async\s+)?(?:function|\([^)]*\)\s*=>)"
)
WORD = re.compile(r"\b[^\W\d]\w*\b")
QUOTED = re.compile(r"""["'\x60]([^"'\x60\r\n]{1,260})["'\x60]""")
MODULE = re.compile(r"^\s*(?:from|import|using|package)\s+([\w.]+)")
# Resource ceilings bound indexing cost only. They never limit files a worker can edit.
MAX_FILES, MAX_CONTENT, MAX_BLOB = 5000, 8 * 1024 * 1024, 384 * 1024
MAX_EDGES = 6000


def _inventory(repo, commit):
    raw = git(repo, "ls-tree", "-rlz", commit, raw=True, timeout=12)
    rows = []
    for record in raw.split(b"\0"):
        if not record:
            continue
        header, name = record.split(b"\t", 1)
        mode, kind, sha, size = header.split()
        if mode not in (b"100644", b"100755") or kind != b"blob":
            continue
        try:
            path = project_name(name.decode("utf-8"))
        except (Blocked, UnicodeError):
            continue
        if any(ord(c) < 32 for c in path) or redact(path) != path:
            continue
        rows.append((path, sha.decode("ascii"), int(size)))
        if len(rows) > MAX_FILES:
            break
    return rows


def _blobs(repo, rows):
    amount = 0
    selected = {}
    for _, sha, size in sorted(rows, key=lambda r: r[2]):
        if size > MAX_BLOB or amount + size > MAX_CONTENT:
            break
        if sha not in selected:
            selected[sha] = size
            amount += size
    if not selected:
        return {}, bool(rows)
    request = "".join(key + "\n" for key in selected).encode("ascii")
    data = BytesIO(git(repo, "cat-file", "--batch", input_bytes=request, raw=True, timeout=15))
    result = {}
    for sha, size in selected.items():
        if data.readline() != f"{sha} blob {size}\n".encode():
            raise ValueError("索引对象不匹配")
        body = data.read(size)
        if len(body) != size or data.read(1) != b"\n":
            raise ValueError("未读完索引对象")
        if b"\0" not in body:
            try:
                result[sha] = body.decode("utf-8-sig")
            except UnicodeError:
                pass
    return result, any(sha not in selected for _, sha, _ in rows)


def _unique(catalog, key, value):
    if key in catalog and catalog[key] != value:
        catalog[key] = None
    else:
        catalog[key] = value


def _dependencies(path, content, paths, names, symbols):
    parent = str(PurePosixPath(path).parent)
    seen = set()
    for number, raw in enumerate(content.splitlines(), 1):
        line = raw[:1400]
        for literal in QUOTED.findall(line):
            short = literal.replace("\\", "/")
            local = normpath(parent + "/" + short)
            target = paths.get(local) or paths.get(short)
            if not target:
                target = names.get(local) or names.get(short)
            if target and target != path and target not in seen:
                seen.add(target)
                yield True, f"{path}:{number} → {target} · 路径"
        module = MODULE.match(line)
        if module:
            key = module[1].replace(".", "/")
            target = names.get(key) or names.get(key.split("/")[-1])
            if target and target != path and target not in seen:
                seen.add(target)
                yield True, f"{path}:{number} → {target} · 模块"
        if len(seen) >= 100:
            continue  # A long directory of symbols shouldn't hide later literal asset paths.
        for word in WORD.findall(line):
            target = symbols.get(word)
            if target and target != path and (target, word) not in seen:
                seen.add((target, word))
                yield False, f"{path}:{number} → {target} · {word}"


def build(repo, commit):
    """Only full commit IDs supplied by the workbench, never a user-selectable path."""
    if not isinstance(commit, str) or not OBJECT.fullmatch(commit):
        raise ValueError("未绑定候选提交")
    files = _inventory(repo, commit)
    rows = files[:MAX_FILES]
    blobs, skipped = _blobs(repo, rows)
    paths, names, symbols = {}, {}, {}
    code, assets, edges = [], [], []
    text = {}
    scanned = 0
    limited = len(files) > MAX_FILES or skipped
    for name, sha, size in rows:
        path = PurePosixPath(name)
        paths[name] = name
        for alias in (path.name, path.stem, str(path.with_suffix(""))):
            _unique(names, alias, name)
        body = blobs.get(sha)
        if body is None or scanned + size > MAX_CONTENT:
            assets.append(f"{name} · {size} B · {sha[:10]} · 仅文件信息")
            limited |= size > MAX_BLOB or body is not None
            continue
        scanned += size
        text[name] = body
        found = []
        for number, line in enumerate(body.splitlines(), 1):
            for match in DECL.finditer(line[:1400]):
                symbol = match[match.lastindex]
                if len(symbol) <= 100 and redact(symbol) == symbol:
                    _unique(symbols, symbol, name)
                    found.append(f"{symbol}@{number}")
            if len(found) >= 110:
                limited = True
                break
        if found:
            code.append(f"## {name}\n" + " · ".join(found))
        else:
            assets.append(f"{name} · {size} B · {sha[:10]}")
    inferred = []
    for name, body in text.items():
        for direct, edge in _dependencies(name, body, paths, names, symbols):
            # A matched path is stronger evidence than a shared identifier.
            # Bound both buffers independently of traversal order.
            if direct:
                edges.append(edge)
            elif len(inferred) < MAX_EDGES:
                inferred.append(edge)
            else:
                limited = True
            if len(edges) >= MAX_EDGES:
                limited = True
                break
        if len(edges) >= MAX_EDGES:
            break
    limited |= len(edges) + len(inferred) > MAX_EDGES
    edges.extend(inferred[:MAX_EDGES - len(edges)])
    info = dict(commit=commit, files=len(rows), scanned=len(text), declarations=len(code),
                references=len(edges), limited=limited)
    header = f"提交 {commit}。按名称和文本匹配，可能漏报或误报，需核对源码和实际打包结果。\n"
    if limited:
        header += "索引覆盖部分内容，未收录不代表不存在。\n"
    maps = {k: redact(header + "\n".join(lines))
            for k, lines in zip(KEYS, (code, assets, edges)) if lines}
    return maps, info


def _symbol_terms(name):
    separated = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
    return terms(name) | terms(separated) if separated != name else terms(name)


def _declared_match(path, line, keys):
    common = keys.intersection(_symbol_terms(path))
    hits = []
    for symbol in line.split(" · "):
        match = keys.intersection(_symbol_terms(symbol.rpartition("@")[0]))
        if match:
            hits.append((sum(map(len, match)), symbol))
            common.update(match)
    # Put the actual matched declarations first, even for files with long symbol lists.
    selected = [s for _, s in sorted(hits, key=lambda pair: -pair[0])[:4]]
    return common, " · ".join([path, *selected]) if hits else path


def matches(maps, topic, budget=520):
    """Surface a few leads for terminals without the lookup capability as well."""
    keys = _symbol_terms(topic)
    if not keys:
        return []
    options = []
    for name, text in maps.items():
        path = ""
        for line in text.splitlines()[1:]:
            if line.startswith("## "):
                path = line[3:]
                continue
            if name == "code_map" and path:
                common, lead = _declared_match(path, line, keys)
            else:
                lead = line
                common = keys.intersection(terms(lead[:1200]))
            if common:
                score = sum(len(word) for word in common) / (len(lead) ** 0.25)
                if name == "dependency_map":
                    score *= 0.75
                options.append((score, lead))
    hints = []
    for _, lead in sorted(options, key=lambda pair: -pair[0]):
        if len(lead) > 170:
            path, _, first = lead.partition(" · ")
            focus = first.split(" · ")[0]
            lead = "…" + path[-(165 - min(len(focus), 100)):] + (" · " + focus[:100] if focus else "")
        if len(lead) <= budget:
            hints.append(lead)
            budget -= len(lead)
    return hints


def changed_lines(repo, base, commit):
    """Line ranges in the candidate, never source text or a substitute for review."""
    if base == commit or not all(isinstance(v, str) and OBJECT.fullmatch(v) for v in (base, commit)):
        return {}
    try:
        with TemporaryFile() as stream:
            # Different indicators distinguish hunk content from Git headers.
            git(repo, "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames",
                "--no-prefix", "--diff-filter=M", "--unified=1", "--output-indicator-new=>",
                "--output-indicator-old=<", base, commit, "--", stdout=stream, timeout=6)
            stream.seek(0)
            data = stream.read(MAX_BLOB + 1)
        lines = {}
        path = None
        for line in data[:MAX_BLOB].decode("utf8", "replace").split("\n"):
            if line.startswith("+++ "):
                path = project_name(line[4:].rstrip("\t"))
                if redact(path) != path or any(ord(c) < 32 for c in path):
                    path = None
            elif path and line.startswith("@@ "):
                hit = re.match(r"@@ -[0-9,]+ \+(\d+)(?:,(\d+))? @@", line)
                if hit:
                    start = max(1, int(hit[1]))
                    end = start + max(1, int(hit[2] or 1)) - 1
                    lines.setdefault(path, []).append([start, end])
                    if len(str(lines)) > 720:
                        break
        return lines
    except (Blocked, OSError, ValueError, subprocess.SubprocessError):
        return {}


def attach(reading, repo, commit, cache=None):
    """Indexing is best effort. Failure cannot stop development or replace a test."""
    try:
        if not repo or not (Path(repo) / ".git").exists() or (Path(repo) / ".git").is_symlink():
            return
        if not commit:
            commit = git(repo, "rev-parse", "--verify", "HEAD^{commit}", timeout=6)
        if cache is not None and commit in cache:
            maps, info = cache[commit]
        else:
            maps, info = build(repo, commit)
            if cache is not None:
                cache.clear()
                cache[commit] = (maps, info)
        reading.catalog.update(maps)
        if reading.enabled:
            reading.sources.update(maps)
        reading.versions.update({k: commit for k in maps})
        reading.code = dict(info, hints=matches(maps, reading.topic))
    except (OSError, ValueError, subprocess.SubprocessError):
        reading.code = dict(unavailable=True)
