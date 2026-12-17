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
