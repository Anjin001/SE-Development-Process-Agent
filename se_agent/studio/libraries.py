"""Local shortcuts to previously opened libraries. No discovery or database merging."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from uuid import uuid4

from ..outcome.protocol import redact


def identity(database):
    path = os.path.normcase(os.path.abspath(database)).encode("utf8")
    return hashlib.sha256(path).hexdigest()[:24]


def display_name(database, cards):
    names = [str(c["title"]) for c in cards if c.get("title") and not c.get("archived")]
    if len(names) == 1:
        return redact(names[0])[:140]
    return database.parent.name + (f" · {len(names)} 个项目" if names else "")


class Catalog:
    """A small file per reference keeps concurrent windows independent.

    The host registers a library only after validation and backup. Reading this
    index does not open any referenced DB, boot another worker, or run recovery.
    """

    def __init__(self, home, current, *, preview_index=None):
        self.home = Path(home).resolve()
        self.folder = self.home / "RecentLibraries"
        self.current = Path(current).resolve()
        self.default = self.home / "workbench.sqlite3"
        # A portable workstation may ship a separate, machine-local index.
        # It supplements the same main library and never changes its write target.
        self.preview_index = None
        if preview_index:
            folder = Path(preview_index) / identity(self.default)
            if (folder.is_absolute() and not folder.drive.startswith("\\\\")
                    and folder.is_dir() and folder.resolve() == folder):
                self.preview_index = folder

    def _file(self, uid):
        if not isinstance(uid, str) or not re.fullmatch("[0-9a-f]{24}", uid):
            raise ValueError("请从列表选择工作台。")
        return self.folder / (uid + ".json")

    def remember(self, database, label):
        path = Path(database)
        if not path.is_absolute() or path.drive.startswith("\\\\"):
            raise ValueError("请选择本机的工作台文件。")
        path = path.resolve(strict=True)
        if path == self.default:
            return
        if not path.is_file() or path.drive.startswith("\\\\"):
            raise ValueError("请选择本机的工作台文件。")
        self.folder.mkdir(parents=True, exist_ok=True)
        target = self._file(identity(path))
        part = self.folder / (uuid4().hex + ".tmp")
        try:
            part.write_text(
                json.dumps(dict(path=str(path), label=redact(str(label))[:140]), ensure_ascii=False),
                encoding="utf8",
            )
            part.replace(target)
        finally:
            part.unlink(missing_ok=True)

    def _entry(self, uid):
        file = self._file(uid)
        if not file.exists() and self.preview_index and not file.with_suffix(".hidden").exists():
            file = self.preview_index / "RecentLibraries" / file.name
        if file.is_symlink() or file.resolve() != file or file.stat().st_size > 32768:
            raise ValueError("工作台快捷入口无效。")
        raw = json.loads(file.read_text(encoding="utf8"))
        database = Path(raw["path"])
        if (
            not database.is_absolute()
            or database.drive.startswith("\\\\")
            or database == self.default
            or identity(database) != uid
        ):
            raise ValueError("工作台位置已更改，请重新选择文件。")
        name = str(raw.get("label") or database.parent.name)[:140]
        available = database.is_file() and database.resolve() == database
        return dict(id=uid, name=name, path=str(database), available=available, opened=file.stat().st_mtime)

    def listing(self):
        records = []
        seen = {identity(self.current)}
        folders = [self.folder]
        if self.preview_index:
            folders.append(self.preview_index / "RecentLibraries")
        for folder in folders:
            try:
                for file in folder.glob("*.json"):
                    if file.stem in seen:
                        continue
                    seen.add(file.stem)
                    try:
                        records.append(self._entry(file.stem))
                    except (ValueError, KeyError, TypeError, OSError, RuntimeError):
                        continue
            except OSError:
                pass  # An offline index must not hide other libraries.
        records.sort(key=lambda x: x["opened"], reverse=True)
        return dict(path=str(self.current), external=self.default != self.current, recent=records)

    def location(self, uid):
        try:
            entry = self._entry(uid)
            if entry["available"] and Path(entry["path"]) != self.current:
                return entry["path"]
        except (ValueError, KeyError, TypeError, OSError, RuntimeError):
            pass
        raise ValueError("未找到原工作台，请重新选择主数据库。")

    def forget(self, uid):
        file = self._file(uid)
        if self.preview_index and (self.preview_index / "RecentLibraries" / file.name).is_file():
            self.folder.mkdir(parents=True, exist_ok=True)
            try:
                file.with_suffix(".hidden").touch(exist_ok=False)
            except FileExistsError:
                pass
        file.unlink(missing_ok=True)
        return self.listing()
