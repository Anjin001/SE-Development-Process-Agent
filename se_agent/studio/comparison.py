"""Compare two published snapshots without checking out either working tree."""

from __future__ import annotations

import difflib
from zipfile import BadZipFile, ZipFile

from ..contracts import InvalidReference, InvalidState
from ..outcome.protocol import redact

PREVIEW_LIMIT = 256 * 1024


def _same(left, a, right, b):
    if a.file_size != b.file_size or a.CRC != b.CRC or (a.external_attr ^ b.external_attr) & (0o170111 << 16):
        return False
    with left.open(a) as x, right.open(b) as y:
        while True:
            part = x.read(65536)
            if part != y.read(65536):
                return False
            if not part:
                return True


def _preview(left, a, right, b):
    if max(f.file_size for f in (a, b) if f) > PREVIEW_LIMIT:
        return dict(note="文件较大，下载两版源码可以查看完整差异。")
    try:
        old = left.read(a).decode("utf8") if a else ""
        new = right.read(b).decode("utf8") if b else ""
    except UnicodeDecodeError:
        return dict(note="二进制文件或文本编码不支持预览。")
    if "\0" in old or "\0" in new:
        return dict(note="二进制文件，请下载对应版本查看。")
    if old == new:
        if a is None or b is None:
            return dict(note="空文件")
        return dict(note="文本内容相同，文件类型或执行权限有变化。")
    before, after = redact(old).splitlines(keepends=True), redact(new).splitlines(keepends=True)
    if before == after:
        return dict(note="差异包含已隐藏的敏感信息。")
    if max(len(before), len(after)) > 6000:
        return dict(note="文件行数较多，请下载源码查看完整差异。")
    lines = []
    size = 0
    changes = difflib.unified_diff(before, after, n=3)
    next(changes, None)
    next(changes, None)
    more = False
    for line in changes:
        size += len(line)
        if len(lines) >= 600 or size > 96000:
            more = True
            break
        if line.endswith("\r\n"):
            value = line[:-2]
        elif line.endswith("\n"):
            value = line[:-1]
        else:
            value = line + "  ⟨行尾无换行⟩"
        lines.append(value)
    note = "预览显示部分差异，下载源码可查看全文。" if more else ""
    if old.splitlines() == new.splitlines():
        note = "仅换行方式有变化。"
    return dict(lines=lines, note=note)


def _inspect(left, right, path):
    def inventory(archive):
        return {f.filename: f for f in archive.infolist() if not f.is_dir()}

    first, second = inventory(left), inventory(right)
    paths = first.keys() | second.keys()
    if path is not None:
        if path not in paths:
            raise InvalidReference("文件不在这两个已发布版本中。")
        paths = {path}
    files = []
    for name in sorted(paths):
        a, b = first.get(name), second.get(name)
        if a and b and _same(left, a, right, b):
            continue
        state = "added" if not a else "removed" if not b else "changed"
        item = dict(
            path=name, state=state, before=a.file_size if a else None, after=b.file_size if b else None
        )
        if path is not None:
            item.update(_preview(left, a, right, b))
        files.append(item)
    return dict(files=files, unchanged=len(paths) - len(files))


def compare(pipeline, project, q):
    left, right = q.get("base"), q.get("target")
    if not project or not left or not right or left == right:
        raise InvalidReference("请选择同一项目中的两个不同交付版本。")
    delivery = pipeline.workspace.delivery
    try:
        with pipeline.db._lock:
            first = delivery.release_file(project, left, "source.zip")
            second = delivery.release_file(project, right, "source.zip")
        with ZipFile(first) as old, ZipFile(second) as new:
            return _inspect(old, new, q.get("path"))
    except (OSError, BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise InvalidState("无法读取这两版源码，请检查本机归档是否完整。") from exc
