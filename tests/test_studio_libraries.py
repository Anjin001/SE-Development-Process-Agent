"""Recent desktop libraries are local bookmarks, never invitations to start a job."""

import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from se_agent.desktop import desktop_server
from se_agent.studio import portal
from se_agent.studio.libraries import Catalog, display_name, identity
from se_agent.worker import Worker


class LibraryBookmarks(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home = self.root / "本机 工作台"
        self.file = self.home / "workbench.sqlite3"
        self.catalog = Catalog(self.home, self.file)
        self.token = "d" * 64

    def test_local_storage_preference_keeps_catalog_and_existing_bindings(self):
        storage = self.root / "数据盘"
        storage.mkdir()
        existing = self.root / "外部项目库"
        source = existing / self.file.name
        with desktop_server(existing, self.token, worker=Worker()) as server:
            self.assertEqual(existing / "Projects", server.steward.output_root)
        self.home.mkdir(exist_ok=True)
        (self.home / "workbench-storage.json").write_text(
            json.dumps({"directory": str(storage)}), encoding="utf8"
        )
        options = dict(worker=Worker(), library_home=self.home)
        with desktop_server(self.home, self.token, **options) as server:
            self.assertEqual(self.file, server.catalog.default)
            self.assertEqual(storage / identity(self.file) / "Projects", server.steward.output_root)
            self.assertEqual(self.file, Path(server.steward.db.db.execute("PRAGMA database_list").fetchone()[2]))
        with desktop_server(existing, self.token, db=source, protect=True, **options) as server:
            group = storage / identity(source)
            self.assertEqual(group / "Projects", server.steward.output_root)
            self.assertEqual(group / "Backups", Path(server.backup_path).parent)
            self.assertTrue((Path(server.backup_path) / source.name).is_file())
            self.assertEqual(source, Path(server.steward.db.db.execute("PRAGMA database_list").fetchone()[2]))
        self.assertFalse((existing / "Backups").exists())

    def test_storage_preference_handles_unavailable_disk_and_scopes_temp(self):
        import os
        from se_agent.desktop import _desktop_temp, _storage_root

        self.home.mkdir(exist_ok=True)
        config = self.home / "workbench-storage.json"
        for value in (None, "relative", str(self.root / "missing"), self.root.anchor, "//remote/path"):
            with self.subTest(directory=value):
                config.write_text(json.dumps({"directory": value}), encoding="utf8")
                self.assertIsNone(_storage_root(self.home))
        storage = self.root / "临时盘"
        storage.mkdir()
        config.write_text(json.dumps({"directory": str(storage)}), encoding="utf8")
        with patch.dict(os.environ), patch.object(tempfile, "tempdir", tempfile.tempdir):
            _desktop_temp(self.home)
            for name in ("TEMP", "TMP", "TMPDIR"):
                self.assertEqual(storage / "Temp", Path(os.environ[name]))
            with tempfile.TemporaryDirectory() as temp:
                self.assertEqual(storage / "Temp", Path(temp).parent)

    def test_single_local_backup_is_scoped_to_the_selected_library(self):
        import os
        from se_agent.desktop import protect_library

        library = self.root / "原库" / "workbench.sqlite3"
        other = self.root / "other.sqlite3"
        library.parent.mkdir()
        for file in (library, other):
            db = sqlite3.connect(file)
            with db:
                db.execute("CREATE TABLE steward_jobs (id TEXT PRIMARY KEY, payload TEXT)")
                db.execute("INSERT INTO steward_jobs VALUES ('A', '正文')")
            db.close()
        with patch.dict(os.environ, {"SE_AGENT_LOCAL_BACKUP_ONCE": identity(library)}):
            self.assertEqual(self.home / "Backups", protect_library(other, self.home).parent)
            saved = protect_library(library, self.home)
            self.assertEqual(library.parent / ".se-agent-recovery" / "Backups", saved.parent)
            self.assertNotIn("SE_AGENT_LOCAL_BACKUP_ONCE", os.environ)
            self.assertEqual(self.home / "Backups", protect_library(library, self.home).parent)
        copy = sqlite3.connect((saved / library.name).as_uri() + "?mode=ro", uri=True)
        try:
            self.assertEqual(copy.execute("SELECT payload FROM steward_jobs").fetchone(), ("正文",))
        finally:
            copy.close()

    def test_one_reference_per_path_independent_windows_and_missing_files(self):
        paths = [self.root / f"项目 {n}" / "workbench.sqlite3" for n in range(5)]
        for f in paths:
            f.parent.mkdir()
            f.write_text("fixture")
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(self.catalog.remember, paths, ["A", "B", "C", "D", "E"]))
        self.catalog.remember(paths[1], "新名字")
        other = Catalog(self.home, paths[0])
        self.assertEqual(4, len(other.listing()["recent"]))
        with self.assertRaises(ValueError):
            other.location(identity(paths[0]))
        # Entries are display-only. Listing must not open another library to
        # look at its status, take a lock, or resume an interrupted job.
        with patch.object(sqlite3, "connect", side_effect=AssertionError("unexpected database access")):
            items = {x["path"]: x for x in self.catalog.listing()["recent"]}
            self.assertEqual(5, len(items))
            self.assertEqual("新名字", items[str(paths[1])]["name"])
            self.assertEqual(str(paths[2]), self.catalog.location(identity(paths[2])))
            moved = paths[2].rename(paths[2].with_suffix(".moved"))
            self.assertFalse(
                next(x["available"] for x in self.catalog.listing()["recent"] if x["path"] == str(paths[2]))
            )
            with self.assertRaises(ValueError):
                self.catalog.location(identity(paths[2]))
            self.assertTrue(moved.exists())
            self.catalog.forget(identity(paths[1]))
            self.assertEqual("fixture", paths[1].read_text())

    def test_index_does_not_turn_ui_input_into_arbitrary_paths(self):
        self.home.mkdir(parents=True)
        self.file.write_text("unchanged")
        self.catalog.remember(self.file, "current")
        self.assertFalse(self.catalog.folder.exists())
        self.catalog.folder.mkdir()
        (self.catalog.folder / ("1" * 24 + ".json")).write_text(json.dumps(dict(path=str(self.file))))
        (self.catalog.folder / ("2" * 24 + ".json")).write_text("invalid json")
        other = self.root / "another.db"
        other.write_text("protected")
        (self.catalog.folder / ("3" * 24 + ".json")).write_text(json.dumps(dict(path=str(other))))
        self.assertEqual([], self.catalog.listing()["recent"])
        for invalid in (None, 3, "../workbench", "b" * 32, str(self.file)):
            with self.subTest(uid=invalid), self.assertRaises(ValueError):
                self.catalog.forget(invalid)
            with self.subTest(uid=invalid), self.assertRaises(ValueError):
                self.catalog.location(invalid)
        self.assertEqual("unchanged", self.file.read_text())
        self.assertEqual("protected", other.read_text())
        self.assertEqual(
            "我的项目", display_name(self.file, [dict(title="我的项目"), dict(title="归档", archived=True)])
        )
        self.assertNotIn("value42", display_name(self.file, [dict(title="api_key=value42")]))
        self.assertIn("2 个项目", display_name(self.file, [dict(title="a"), dict(title="b")]))

    def test_only_successful_protected_opens_registered_and_native_endpoint_session_bound(self):
        existing = self.root / "已有项目"
        source = existing / self.file.name
        with desktop_server(existing, self.token, worker=Worker()) as server:
            self.assertFalse(portal.read(server, {"view": "projects"})["has_catalog"])
        options = dict(worker=Worker(), library_home=self.home)
        with desktop_server(self.root / "old", self.token, db=source, **options):
            self.assertEqual([], self.catalog.listing()["recent"])
        invalid = self.root / "not-workbench.db"
        invalid.write_bytes(b"not a database")
        with (
            self.assertRaises(ValueError),
            desktop_server(self.root / "bad", self.token, db=invalid, protect=True, **options),
        ):
            self.fail("not a library")
        self.assertEqual([], self.catalog.listing()["recent"])
        with desktop_server(self.root / "view", self.token, db=source, protect=True, **options) as server:
            self.assertTrue((Path(server.backup_path) / source.name).exists())
            self.assertEqual([], portal.read(server, {"view": "libraries"})["recent"])
        with desktop_server(self.home, self.token, **options) as server:
            address = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:

                def read(path, token=self.token):
                    with urlopen(Request(address + path, headers={"X-SE-Desktop": token}), timeout=5) as conn:
                        return json.loads(conn.read())

                rows = read("/workspace/studio?view=libraries")
                self.assertEqual(str(self.file), rows["path"])
                self.assertEqual(1, len(rows["recent"]))
                self.assertFalse(rows["external"])
                path = "/native/library/" + rows["recent"][0]["id"]
                self.assertEqual(dict(database=str(source)), read(path))
                with self.assertRaises(HTTPError) as refused:
                    read(path, "")
                self.assertEqual(403, refused.exception.code)
                action = dict(action="forget_library", id=identity(source))
                self.assertEqual([], portal.write(server, action)["recent"])
                self.assertTrue(source.exists())
                with self.assertRaises(HTTPError) as missing:
                    read(path)
                self.assertEqual(404, missing.exception.code)
            finally:
                server.shutdown()
                thread.join(4)
