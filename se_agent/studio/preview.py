"""Read a verified release without expanding its ZIP or executing any of its content."""

from base64 import b64encode
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile

from ..contracts import InvalidReference, InvalidState
from ..outcome.protocol import redact

TEXT = 384 * 1024
PICTURE = 4 * 1024 * 1024


def display(name, stream, size):
    result = dict(name=name, size=size, truncated=False)
    raw = stream.read(min(size, PICTURE) + 1)
    for prefix, kind in [(b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpeg"), (b"GIF8", "gif")]:
        if raw.startswith(prefix):
            if size <= PICTURE:
                result["image"] = "data:image/" + kind + ";base64," + b64encode(raw).decode("ascii")
            return result
    if b"\0" in raw[:4096]:
        return result
    try:
        text = raw[:TEXT].decode("utf-8-sig", "replace" if size > TEXT else "strict")
    except UnicodeDecodeError:
        return result
    return dict(result, content=redact(text), truncated=size > TEXT)


def preview(pipeline, project, q):
    rid, name, path = q.get("release"), q.get("file"), q.get("member")
    if not rid or not project or not name:
        raise InvalidReference("请选择当前项目的交付文件。")
    delivery = pipeline.workspace.delivery
    with pipeline.db._lock:
        source, label = delivery.release_download(project, rid, name)
    try:
        if name != "source.zip":
            if path is not None:
                raise InvalidReference("请选择该版本源码中的文件。")
            with source.open("rb") as stream:
                return display(label, stream, source.stat().st_size)
        with ZipFile(source) as archive:
            files = {}
            for entry in archive.infolist():
                if entry.is_dir():
                    continue
                part = PurePosixPath(entry.filename)
                if part.is_absolute() or ".." in part.parts or entry.filename in files:
                    raise InvalidState("归档中存在重名或无效路径，无法定位文件。")
                files[entry.filename] = entry
            if path is None:
                return dict(files=[dict(name=k, size=files[k].file_size) for k in sorted(files)])
            if path not in files:
                raise InvalidReference("本次归档中找不到选中的文件。")
            with archive.open(files[path]) as stream:
                return display(path, stream, files[path].file_size)
    except (OSError, BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise InvalidState("无法读取这份归档，请核对交付目录。") from exc
