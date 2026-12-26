"""Project-owned resource files. The transport never installs or executes downloads."""

from __future__ import annotations

import base64
import hashlib
import mimetypes
import re
from pathlib import Path

from . import public_web
from .protocol import file_sha256, project_path, redact

# Only the network importer restricts types. Local tools can produce any project format.
_RASTER = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
_DATA = {".csv", ".tsv", ".txt", ".json", ".geojson", ".jsonl", ".ndjson", ".topojson", ".parquet"}
_EXTRA = {".woff", ".woff2", ".ttf", ".otf", ".glb", ".gltf", ".obj", ".ply", ".stl", ".avif", ".hdr", ".exr"}
THUMB_LIMIT = 512 * 1024


def _note(value, limit=400):
    return " ".join(redact(value).split())[:limit] if isinstance(value, str) else ""


def _raster(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


def _safe_target(name):
    suffix = Path(name).suffix.lower()
    expected = mimetypes.guess_type(name, strict=True)[0] or ""
    if (
        any(bit.startswith(".") for bit in Path(name).parts)
        or suffix in (".svg", ".svgz", ".xpm", ".xbm")
        or not (
            suffix in _DATA | _EXTRA | _RASTER.keys() or expected.startswith(("image/", "font/", "model/"))
        )
    ):
        raise ValueError(
            "只可引入普通图片、字体、模型或数据文件。可在项目内自行制作其他格式，请勿将程序、脚本或安装包作为素材。"
        )


def _check_download(page, path):
    data = page.data
    initial = data[:2048].lstrip(b"\xef\xbb\xbf \t\n\r").lower()
    if (
        page.mime
        in (
            "text/html",
            "application/xhtml+xml",
            "image/svg+xml",
            "application/javascript",
            "application/zip",
            "application/x-msdownload",
            "application/x-executable",
        )
        or page.mime.startswith(("audio/", "video/"))
        or data.startswith((b"MZ", b"\x7fELF", b"PK\x03\x04", b"#!", b"\xfe\xed\xfa", b"\xcf\xfa\xed\xfe"))
        or initial.startswith((b"<!doctype html", b"<html", b"<script", b"<svg", b"<?xml"))
    ):
        raise ValueError("下载内容是网页、程序或不支持的格式。请核对公开文件直链。")
    suffix = path.suffix.lower()
    if suffix in _RASTER and _raster(data) != _RASTER[suffix]:
        raise ValueError("实际图片类型与目标扩展名不符。")


def _preview(root, name):
    path = project_path(root, name)
    if not path.is_file() or path.stat().st_size > THUMB_LIMIT:
        return None
    with path.open("rb") as stream:
        data = stream.read(THUMB_LIMIT + 1)
    mime = _raster(data)
    if not mime or len(data) > THUMB_LIMIT:
        return None
    return dict(
        path=name,
        sha256=hashlib.sha256(data).hexdigest(),
        mime=mime,
        image=base64.b64encode(data).decode("ascii"),
    )


def _acquire(root, name, path, url, expected, deadline):
    _safe_target(name)
    if path.exists():
        if expected and path.is_file() and file_sha256(path) == expected:
            return url, True
        raise ValueError("已有同名文件。可核对已有文件的 SHA-256 后复用，或使用新文件名。")
    page = public_web.fetch(url, deadline=deadline, limit=public_web.MAX_FILE)
    _check_download(page, path)
    digest = hashlib.sha256(page.data).hexdigest()
    if expected and digest != expected:
        raise ValueError("下载结果与预期的 SHA-256 不一致，未保存。")
    path = project_path(root, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path = project_path(root, name)
    with path.open("xb") as stream:
        stream.write(page.data)
    if file_sha256(project_path(root, name)) != digest:
        raise ValueError("保存后内容发生变化，请核对分支。")
    return page.url, False


def register(root, args, *, mode, deadline=0):
    """Return facts about bytes plus the author-supplied provenance, never a test verdict."""
    name = args.get("path")
    path = project_path(root, name)
    expected = args.get("sha256") or ""
    if not isinstance(expected, str) or (expected and not re.fullmatch("[0-9a-fA-F]{64}", expected)):
        raise ValueError("预期摘要需为完整的 SHA-256。")
    expected = expected.lower()
    entry = dict(
        path=name,
        method=_note(args.get("method")),
        license=_note(args.get("license")),
        credit=_note(args.get("credit")),
        kind="file",
    )
    url = args.get("url")
    if url:
        if mode != "acquire":
            raise ValueError("本轮未启用公网获取。可复用已有资源或在本地制作。")
        url = public_web.public_url(url)
        if not entry["license"]:
            raise ValueError("先核对原始来源和使用条件，说明可用依据。授权不明时请换来源或自行制作。")
    if args.get("source"):
        entry["source"] = public_web.public_url(args["source"])
    if url:
        target, reused = _acquire(root, name, path, url, expected, deadline)
        entry.update(url=url, resolved=target, reused=reused)
    if not path.is_file() or not path.stat().st_size:
        raise ValueError("找不到非空资源文件。请先在当前项目分支中制作，再登记实际产物。")
    digest = file_sha256(project_path(root, name))
    if expected and digest != expected:
        raise ValueError("项目文件与预期的 SHA-256 不同，未登记。")
    entry.update(sha256=digest, bytes=path.stat().st_size)
    # A missing optional thumbnail never invalidates a successful import.
    try:
        preview = _preview(root, args.get("preview") or name)
    except (OSError, ValueError, RuntimeError):
        preview = None
    if preview:
        entry["image"] = preview.pop("image")
        entry["preview"] = preview
    elif args.get("preview"):
        entry["preview_note"] = "文件已登记。可补一张不超过 512 KiB 的 PNG、JPEG 或 WebP 预览。"
    return {k: v for k, v in entry.items() if v not in ("", None)}
