"""Compare published source files using the project's original, verified release records."""

import hashlib
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from types import SimpleNamespace
from zipfile import ZipFile

from se_agent.contracts import InvalidReference, InvalidState, NotFound
from se_agent.studio.comparison import compare
from se_agent.workspace_experience import ProjectDelivery


class ArchiveCompare(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "releases"
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        store = SimpleNamespace(db=db, _lock=RLock(), tx=lambda: db)
        self.delivery = ProjectDelivery(store)
        self.pipeline = SimpleNamespace(db=store, workspace=SimpleNamespace(delivery=self.delivery))
        self.release("first", {"保留": "固定", "标题.py": "hello\n1\n", "remove": b""})
        self.release("second", {"保留": "固定", "标题.py": "hello\n2\n", "add.bin": b"a\x00b"})
        self.ids = dict(base="first", target="second")

    def release(self, key, files, project="a"):
        folder = self.root / key
        folder.mkdir(parents=True)
        src = folder / "source.zip"
        with ZipFile(src, "w") as out:
            for name, raw in files.items():
                out.writestr(name, raw)
        digest = hashlib.sha256(src.read_bytes()).hexdigest()
        record = dict(
            release_id=key,
            release_directory=str(folder),
            release_files=["source.zip"],
            hashes={"source.zip": digest},
        )
        self.delivery.remember_release(project, key, record)

    def test_compare_archives_without_the_development_folders(self):
        summary = compare(self.pipeline, "a", self.ids)
        self.assertEqual(1, summary["unchanged"])
        self.assertEqual(
            {f["path"]: f["state"] for f in summary["files"]},
            {"add.bin": "added", "remove": "removed", "标题.py": "changed"},
        )

        def preview(path):
            return compare(self.pipeline, "a", dict(path=path, **self.ids))["files"][0]

        self.assertIn("-1", preview("标题.py")["lines"])
        self.assertIn("+2", preview("标题.py")["lines"])
        self.assertIn("二进制", preview("add.bin")["note"])
        self.assertEqual("空文件", preview("remove")["note"])
        with self.assertRaises(InvalidReference):
            preview("../outside")

    def test_only_known_releases_of_the_project_are_accepted_and_hashed(self):
        self.release("private", {"保留": "其他"}, project="b")
        with self.assertRaises(NotFound):
            compare(self.pipeline, "a", dict(base="private", target="second"))
        with self.assertRaises(InvalidReference):
            compare(self.pipeline, "a", dict(base="first", target="first"))
        with (self.root / "first" / "source.zip").open("ab") as stream:
            stream.write(b"changed")
        with self.assertRaisesRegex(InvalidState, "摘要"):
            compare(self.pipeline, "a", self.ids)

    def test_large_previews_are_bounded_and_secret_fields_hidden(self):
        self.release("last", {"settings": "api_key=demo_value\n", "big": b"x" * 300000, "many": "a\n" * 1000})

        def preview(path):
            return compare(self.pipeline, "a", dict(base="second", target="last", path=path))["files"][0]

        self.assertIn("较大", preview("big")["note"])
        self.assertIn("部分", preview("many")["note"])
        self.assertNotIn("demo_value", str(preview("settings")))
        self.assertIn("已隐藏", str(preview("settings")))
