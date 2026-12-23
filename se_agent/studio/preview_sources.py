"""Find user-facing entries in one verified release, without running builds or agents."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from zipfile import ZipFile

from ..contracts import InvalidState
from ..outcome.delivery import result_info
from .preview_cache import Package, local_path, member_list, safe_name

KINDS = {".html": "page", ".htm": "page", ".pdf": "pdf", ".exe": "app"}
LOCAL_TYPES = {*KINDS, ".zip"}
START = re.compile(r'node\s+(?:"([^"]+)"|([^\s"\x27]+))')
_SKIP = {"__macosx", "_internal", "node_modules", "vendor", "tests", "test", ".git", "__pycache__"}


@dataclass(frozen=True)
class Entry:
    package: Package
    file: str
    kind: str
    observed: dict | None = None

    @property
    def id(self):
        value = json.dumps([self.package.origin, self.package.sha, self.file, self.kind], ensure_ascii=False)
        return hashlib.sha256(value.encode()).hexdigest()[:32]

    def summary(self):
        p = self.package
        return dict(
            id=self.id,
            entry=self.file,
            kind=self.kind,
            origin=p.origin,
            check=p.check,
            package=p.name,
            digest=p.sha[:10],
            size=p.path.stat().st_size,
            zipped=p.zipped,
            observed=self.observed,
        )


def released(conn, row, release_id):
    """Read current & legacy indexes. A requested release must belong to this exact run."""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if row.get("project_id") and row.get("run_id"):
        for table in ("release_receipts", "workspace_releases"):
            if table not in tables:
                continue
            for obj in conn.execute(
                f"SELECT payload FROM {table} WHERE project_id=? AND run_id=? ORDER BY rowid DESC",
                (row["project_id"], row["run_id"]),
            ):
                item = json.loads(obj[0])
                if release_id and item.get("release_id") != release_id:
                    continue
                if (
                    not item.get("release_directory")
                    or item.get("project_id", row["project_id"]) != row["project_id"]
                    or item.get("run_id") != row["run_id"]
                ):
                    continue
                if "result_meta" not in item and "outcome_attempts" in tables:
                    item["result_meta"] = result_info(SimpleNamespace(db=conn), item)
                return item
    if release_id:
        raise InvalidState("这个版本不属于所选项目和轮次，请重新选择。")
    return None


def _from_receipt(release, key, origin):
    folder = local_path(release["release_directory"])
    if (
        folder.name != release["release_id"]
        or folder.parent.name != "releases"
        or key not in release["release_files"]
        or "/" in safe_name(key)
    ):
        raise InvalidState("交付记录与归档位置不符。")
    sha = release.get("hashes", {}).get(key)
    if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha):
        raise InvalidState("缺少成品校验值，请选择可信的本机文件。")
    name = (release.get("products") or {}).get(key) or key
    label = safe_name(name.replace("\\", "/").rsplit("/", 1)[-1])
    meta = (release.get("result_meta") or {}).get(key) or {}
    return Package(folder / key, label, sha, origin, int(meta.get("check") or 0))


def _node_entry(archive, members):
    # Never interpret a shell command, install dependencies or run lifecycle scripts.
    if "package.json" not in members or members["package.json"].file_size > 256 * 1024:
        return None
    try:
        data = json.loads(archive.read("package.json").decode("utf-8-sig"))
        command = data.get("scripts", {}).get("start", "")
        match = START.fullmatch(command.strip())
        if match:
            name = (match[1] or match[2]).removeprefix("./")
            if (
                not name.startswith("-")
                and name in members
                and PurePosixPath(name).suffix.lower() in (".js", ".mjs", ".cjs")
            ):
                return name
    except (AttributeError, ValueError, TypeError, UnicodeError):
        pass
    return None


def _primary(names, kind):
    if not names:
        return []
    if kind == "page":
        # A built entry beats development templates and documentation.
        for match in (
            r"(?:^|/)(?:dist|build|out)/index\.html?$",
            r"(?:^|/)(?:dist|build|out)/[^/]+\.html?$",
            r"(?:^|/)index\.html?$",
        ):
            found = [name for name in names if re.search(match, name, re.IGNORECASE)]
            if found:
                names = found
                break
    depth = min(n.count("/") for n in names)
    return sorted((n for n in names if n.count("/") == depth), key=str.casefold)


def _measured(package, launches, files, archive=None):
    """Match exact eligible paths and bytes only. A guessed entry never gets a check badge."""
    entries = {}
    for row in launches:
        name = row["entry"]
        kind = KINDS.get(PurePosixPath(name).suffix.lower())
        if name in entries or name not in files or kind not in ("page", "app") or row.get("kind") != kind:
            continue
        if archive:
            sha = hashlib.sha256()
            with archive.open(name) as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    sha.update(chunk)
            actual = sha.hexdigest()
        else:
            actual = package.sha
        if actual != row.get("entry_sha256"):
            continue
        evidence = dict(check_id=row["check_id"], commit=row["commit"], entry_sha256=actual,
                        archive=row.get("archive") is True)
        entries[name] = Entry(package, name, kind, evidence)
    return list(entries.values())


def _observations(release, key, *, bundle=False):
    item = (release.get("result_meta") or {}).get(key) or {}
    path = (release.get("products") or {}).get(key)
    sha = release["hashes"].get(key)
    if (not path or not sha or item.get("kind") != "product" or item.get("sha256") != sha
            or not release.get("git_commit") or not release.get("verification_attempt")):
        return []
    observed = []
    for row in item.get("launches") or ():
        if (not isinstance(row, dict) or row.get("product") != path or not row.get("check_id")
                or row.get("commit") != release["git_commit"] or row.get("sha256") != sha
                or not isinstance(row.get("entry"), str)):
            continue
        if bundle:
            entry = (release.get("bundle_entries") or {}).get(key)
            if entry and row.get("archive") is False and row["entry"] == PurePosixPath(path).name:
                observed.append(dict(row, entry=entry))
        elif bool(row.get("archive")) == path.lower().endswith(".zip"):
            observed.append(row)
    return observed


def find_entries(package, launches=()):
    package.verify()
    if not package.zipped:
        kind = KINDS.get(PurePosixPath(package.name).suffix.lower())
        return _measured(package, launches, [package.name]) or ([Entry(package, package.name, kind)] if kind else [])
    with ZipFile(package.path) as z:
        members = member_list(z)
        files = [
            name
            for name in members
            if not _SKIP.intersection(p.casefold() for p in PurePosixPath(name).parts[:-1])
        ]

        def of_type(kind):
            return [f for f in files if KINDS.get(PurePosixPath(f).suffix.lower()) == kind]

        # Only look for programs in an actual delivery, never among helper EXEs in source.
        apps = [
            f
            for f in of_type("app")
            if not re.search(
                r"^(?:unins\d*|uninstall|setup|update|crashpad_handler|pythonw?|node|cmd|powershell)\.exe$",
                PurePosixPath(f).name,
                re.IGNORECASE,
            )
        ]
        observed = _measured(package, launches, [*apps, *of_type("page")], z) if launches else []

        def choices(options):
            known = {e.id for e in observed}
            return observed + [e for e in options if e.id not in known]

        if apps and package.origin != "source":
            return choices(Entry(package, f, "app") for f in _primary(apps, "app"))
        node = _node_entry(z, members)
        if node:
            return choices([Entry(package, node, "server")])
        for kind in ("page", "pdf"):
            names = of_type(kind)
            if package.origin == "source":
                names = [
                    n
                    for n in names
                    if not set(n.lower().split("/")[:-1]) & {"docs", "doc", "examples", "src"}
                ]
            if names:
                return choices(Entry(package, name, kind) for name in _primary(names, kind))
        readme = next((s for s in files if s.casefold() in {"readme.md", "readme.txt", "使用说明.md"}), None)
        return [Entry(package, readme or "", "guide")]


def candidates(release):
    if not release:
        return []
    products = release.get("products") or {}
    meta = release.get("result_meta") or {}
    bundle = release.get("product_archive")
    package_options = []
    if bundle and bundle in release.get("release_files", ()):
        # A ZIP tested as a whole takes precedence over an aggregate of loose files.
        for key, name in products.items():
            observations = _observations(release, key)
            if observations and name.lower().endswith(".zip"):
                package_options.extend(find_entries(_from_receipt(release, key, "product"), observations))
        shared = [row for key in products for row in _observations(release, key, bundle=True)]
        packed = find_entries(_from_receipt(release, bundle, "bundle"), shared)
        if packed and packed[0].kind != "guide":
            return sorted(package_options + packed, key=lambda entry: not entry.observed)
    items, seen = [], set()
    for key, name in products.items():
        kind = (meta.get(key) or {}).get("kind")
        if kind in ("download", "evidence") or Path(name).suffix.lower() not in LOCAL_TYPES:
            continue
        package = _from_receipt(release, key, "product")
        ident = (package.name, package.sha)
        if ident in seen:
            continue
        seen.add(ident)
        items.extend(find_entries(package, _observations(release, key)))
    primary = [v for v in items if v.kind != "guide"]
    if primary:
        return sorted(primary, key=lambda entry: not entry.observed)
    if "source.zip" in release.get("release_files", ()):
        return find_entries(_from_receipt(release, "source.zip", "source"))
    return items
