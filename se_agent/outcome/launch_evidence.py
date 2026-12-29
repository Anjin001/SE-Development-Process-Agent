"""Bind a measured entry point to the bytes actually archived for this candidate.

The worker can name a ZIP to exercise. Only the runner observes its hashes.
A regular source check is still valid, but never certifies an untested package.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from .protocol import file_sha256, project_path


def _entry(cwd, kind, spec, resolve):
    if kind == "browser" and spec.get("file") and not spec.get("argv"):
        return project_path(cwd, spec["file"]), "page"
    if kind == "entry":
        argv = spec.get("argv")
        # Use the same resolver as the actual launch. No inference from a
        # wrapper's text, arguments, Playwright trace or a similar filename.
        resolved = resolve(cwd, argv)
        path = Path(resolved[0])
        if path.is_absolute() and path.is_relative_to(cwd) and path.is_file():
            return path, "app"
        if ("package" in spec and argv[0] in ("python", "python3", "node") and len(argv) > 1
                and not argv[1].startswith("-")):
            script = project_path(cwd, argv[1].replace("\\", "/").removeprefix("./"))
            if script.is_file():
                return script, "script"
    return None, None


@contextmanager
def observe(root, spec, cwd, result, resolve):
    kind = result["kind"]
    if "package" not in spec:
        # Ordinary checks keep their original semantics. Attaching provenance
        # is optional here and must not turn a wrapper into a new obligation.
        if kind in ("entry", "browser"):
            try:
                path, mode = _entry(cwd, kind, spec, resolve)
                if path and mode in ("app", "page") and path.resolve() == path:
                    name = path.relative_to(root).as_posix()
                    sha = file_sha256(path)
                    result["launch"] = dict(product=name, sha256=sha, entry=path.name, entry_sha256=sha,
                                            kind=mode, archive=False)
            except (OSError, TypeError, ValueError, IndexError):
                pass
        yield cwd
        return

    from ..studio.preview_cache import Package, prepare

    if kind not in ("entry", "browser"):
        raise ValueError("package 用于从成品启动 entry 或打开 browser 本地网页。")
    archive = project_path(root, spec["package"])
    if archive.suffix.lower() != ".zip" or not archive.is_file():
        raise ValueError("请先生成声明的 ZIP 成品，再从包内验证入口。")
    sha = file_sha256(archive)
    source = Package(archive, archive.name, sha, "verification")
    # Use the same preflight and hash checks as the desktop, with a fresh
    # disposable directory in the restricted command's own project.
    with TemporaryDirectory(dir=root / ".se-local", prefix="check-", ignore_cleanup_errors=True) as temp:
        base, members, _ = prepare(Path(temp), source)
        relative = spec.get("cwd") or "."
        folder = base if relative == "." else project_path(base, relative)
        path, mode = _entry(folder, kind, spec, resolve)
        if not path or path.relative_to(base).as_posix() not in members:
            if path and mode == "page":
                # A nested site is common. Report the archive entry as data,
                # without guessing, opening it or falling back to the worktree.
                matches = [name for name in members if Path(name).name == path.name]
                if len(matches) == 1:
                    raise ValueError(f"未找到包内实际入口。压缩包根目录下同名网页的相对路径为 {matches[0]!r}。"
                                     "请核对 cwd 和 file，沿用原包验证即可。")
            raise ValueError("未找到包内实际入口。请用 ./ 指定程序、脚本相对路径，或用 file 指定本地网页。")
        observed = dict(product=archive.relative_to(root).as_posix(), sha256=sha,
                        entry=path.relative_to(base).as_posix(), entry_sha256=file_sha256(path),
                        kind=mode, archive=True)
        result["cwd"] = str(folder)
        result["launch"] = observed
        yield folder
        source.verify()
        if path.resolve() != path or not path.is_file() or file_sha256(path) != observed["entry_sha256"]:
            raise ValueError("本次运行改变了包内入口，无法确认受测文件，请使用独立的输出目录。")


def index(records, sha):
    """Return observations by product path, and any mismatched explicit delivery.

    A generated product must be unambiguous. This deliberately does not match
    a same-named basename, a different archive containing similar files or
    a download from another attempt.
    """
    products, matched = {}, {}
    for result in records:
        if result.get("commit_sha") != sha or result.get("status") != "passed":
            continue
        declared = (result.get("spec") or {}).get("produces", ())
        for item in result.get("files", ()):
            if item.get("name") in declared and item.get("sha256"):
                products.setdefault(item["name"].replace("\\", "/"), set()).add(item["sha256"])
    for check in records:
        if check.get("commit_sha") != sha or check.get("tool") != "workbench" or not check.get("check_id"):
            continue
        if check.get("exit_code") != 0 or check.get("status") != "passed":
            continue
        action = check.get("launch") or {}
        spec = check.get("spec") or {}
        if "package" in spec and not action.get("archive"):
            return {}, "缺少成品包内实际启动的记录，需从本次成品复验。"
        if not action:
            continue
        name = action["product"]
        if not action.get("archive") and name not in products:
            continue
        if products.get(name) != {action["sha256"]}:
            return {}, f"实测入口与本次交付物不一致或未归档。请保留构建输出 {name} 并用同一份文件复验。"
        matched.setdefault(name, []).append(dict(action, check_id=check["check_id"], commit=sha))
    return matched, ""
