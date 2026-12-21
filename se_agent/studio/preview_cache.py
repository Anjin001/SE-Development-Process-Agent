"""Immutable inputs for the desktop preview. A delivery directory is never a working directory."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from ..contracts import InvalidState
from ..outcome.protocol import file_sha256

MAX_FILES = 30000
MAX_BYTES = 3 * 1024**3
RESERVE = 128 * 1024**2
_DEVICE = re.compile(r"^(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$)(?:\.|$)", re.IGNORECASE)


def safe_name(name):
    """Reject names with ambiguous meanings across ZIP, NTFS, Win32 and URLs."""
    if not isinstance(name, str) or not name or len(name) > 1024:
        raise InvalidState("包内文件名为空或过长。")
    for part in name.split("/"):
        if (
            not part
            or part.endswith((".", " "))
            or len(part) > 255
            or _DEVICE.match(part)
            or re.search(r'[\\:*?"<>|\x00-\x1f]', part)
        ):
            raise InvalidState("交付包中含有无效路径，已停止解压。请重新打包后再试。")
    return name


def linked(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def local_path(path):
    path = Path(path)
    if (
        not path.is_absolute()
        or path.drive.startswith("\\\\")
        or str(path).startswith("//")
        or ".." in path.parts
        or path.resolve() != path
        or linked(path)
    ):
        raise InvalidState("预览位置必须是本机的普通目录或文件。请检查路径和链接。")
    return path


def member_list(archive):
    """Preflight *all* names and sizes before creating a single file."""
    if len(archive.infolist()) > MAX_FILES:
        raise InvalidState("包内文件过多。请改用已展开的本机入口。")
    names, files, dirs = set(), {}, set()
    total = 0
    for item in archive.infolist():
        name = item.filename.removesuffix("/")
        if item.orig_filename != item.filename or item.flag_bits & 1:
            raise InvalidState("无法预览加密或名称异常的压缩包。")
        typ = stat.S_IFMT(item.external_attr >> 16)
        if typ not in (0, stat.S_IFREG, stat.S_IFDIR) or item.external_attr & 0x400:
            raise InvalidState("交付包包含链接或特殊文件，已停止解压。")
        key = safe_name(name).casefold()
        parts = key.split("/")
        parents = {"/".join(parts[:i]) for i in range(1, len(parts))}
        if key in names or any(k in files for k in parents) or (not item.is_dir() and key in dirs):
            raise InvalidState("包内存在重名文件或路径冲突，无法可靠展开。")
        names.add(key)
        dirs.update(parents)
        if item.is_dir():
            dirs.add(key)
            continue
        total += item.file_size
        if total > MAX_BYTES:
            raise InvalidState("展开后超过 3 GiB。请改用已展开的本机入口。")
        files[key] = item
    return {v.filename: v for v in files.values()}


@dataclass(frozen=True)
class Package:
    path: Path
    name: str
    sha: str
    origin: str
    check: int = 0

    @property
    def zipped(self):
        return self.name.lower().endswith(".zip")

    @property
    def direct(self):
        return self.origin == "local" and not self.zipped

    def verify(self):
        file = local_path(self.path)
        if not file.is_file():
            raise InvalidState("找不到预览文件。它可能已移动，请重新选择本机成品。")
        if not re.fullmatch("[a-f0-9]{64}", self.sha) or file_sha256(file) != self.sha:
            raise InvalidState("成品内容已变化，已停止打开。请重新选择本机成品或检查归档。")


def _copy(stream, target, size):
    target.parent.mkdir(parents=True, exist_ok=True)
    actual = 0
    sha = hashlib.sha256()
    with target.open("xb") as out:
        while chunk := stream.read(512 * 1024):
            actual += len(chunk)
            if actual > size:
                raise InvalidState("展开的文件大小超出归档记录。")
            sha.update(chunk)
            out.write(chunk)
    if size != actual:
        raise InvalidState("交付包不完整，请重新生成。")
    return sha.hexdigest()


def _check(directory, members, package):
    root = local_path(directory / "files")
    receipt = local_path(directory / "verified.json")
    if not root.is_dir() or not receipt.is_file():
        return False
    try:
        hashes = json.loads(receipt.read_text("utf8"))
        if not isinstance(hashes, dict) or hashes.keys() != members.keys():
            return False
        # An app can change both its own files and the cache receipt. Anchor
        # executable content in the original verified package, not in the sidecar.
        with ZipFile(package.path) if package.zipped else nullcontext() as archive:
            for name, size in members.items():
                file = local_path(root / safe_name(name))
                if not file.is_file() or file.stat().st_size != size or file_sha256(file) != hashes[name]:
                    return False
                expected = package.sha
                if archive:
                    with archive.open(name) as source:
                        expected = hashlib.file_digest(source, "sha256").hexdigest()
                if expected != hashes[name]:
                    return False
        # Applications may store saves and databases alongside the product.
        # Never remove them, or load additional native/Node modules on reuse.
        for parent, dirs, files in os.walk(root):
            for leaf in dirs + files:
                child = Path(parent) / leaf
                if linked(child):
                    return False
                if leaf in dirs or child.relative_to(root).as_posix() in members:
                    continue
                if leaf.lower() == "package.json" or child.suffix.lower() in {
                    ".exe",
                    ".dll",
                    ".pyd",
                    ".node",
                    ".js",
                    ".cjs",
                    ".mjs",
                }:
                    return False
        return True
    except (OSError, ValueError, TypeError):
        return False


def cache_folder(root, package):
    key = hashlib.sha256((package.sha + "\n" + package.name).encode()).hexdigest()[:24]
    return local_path(local_path(root) / key)


def prepare(root, package, *, inspect_folder=False):
    """Use one validated copy per content hash. Keep new files (e.g. user saves) untouched."""
    package.verify()
    if package.direct:
        return package.path.parent, [package.name], False
    root = local_path(root)
    root.mkdir(parents=True, exist_ok=True)
    dest = cache_folder(root, package)
    if inspect_folder and local_path(dest / "files").is_dir():
        # Opening Explorer is allowed when files have changed. It never launches them.
        return dest / "files", [], True
    if package.zipped:
        with ZipFile(package.path) as archive:
            members = {name: item.file_size for name, item in member_list(archive).items()}
    else:
        members = {safe_name(package.name): package.path.stat().st_size}
    if not members:
        raise InvalidState("压缩包里没有可打开的文件。")
    if dest.exists():
        if not _check(dest, members, package):
            raise InvalidState("本轮预览副本已改动，保留了现有文件。可打开目录检查，或另选本机成品。")
        return dest / "files", list(members), True
    size = sum(members.values())
    if size > MAX_BYTES or shutil.disk_usage(root).free < size + RESERVE:
        raise InvalidState(f"预览空间不足。需要约 {size // 1048576 + 129} MB 可用空间，可选择已展开的入口。")
    with TemporaryDirectory(dir=root, prefix=".preparing-") as temp:
        stage = local_path(Path(temp))
        output = stage / "files"
        hashes = {}
        if package.zipped:
            with ZipFile(package.path) as archive:
                for name, info in member_list(archive).items():
                    with archive.open(info) as source:
                        hashes[name] = _copy(source, output / name, members[name])
        else:
            with package.path.open("rb") as source:
                hashes[package.name] = _copy(source, output / package.name, size)
            if hashes[package.name] != package.sha:
                raise InvalidState("成品已发生变化，请刷新预览。")
        package.verify()
        (stage / "verified.json").write_text(json.dumps(hashes), "utf8")
        stage.rename(dest)
    return dest / "files", list(members), False
