"""Exercise project previews with real SQLite receipts and ZIPs. Never run a user executable."""

import json
import shutil
import socket
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import ZipFile, ZipInfo

from se_agent.contracts import InvalidReference, InvalidState
from se_agent.outcome.protocol import file_sha256
from se_agent.studio import preview_runtime
from se_agent.studio.libraries import Catalog, identity
from se_agent.studio.preview_cache import Package, member_list, prepare
from se_agent.studio.project_preview import ProjectPreviews


class ProjectPreviewTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name).resolve()
        self.db = self.root / "workbench.sqlite3"
        self.catalog = Catalog(self.root, self.db)
        self.project, self.first, self.second = "a" * 32, "b" * 32, "c" * 32
        self.archive = self.root / "releases" / ("1" * 16)
        self.archive.mkdir(parents=True)
        self.service = ProjectPreviews(self.root, self.db, self.catalog, self.root / "Cache")
        self.addCleanup(self.service.close)
        self.add_project(self.db)
        self.args = dict(job=self.first)

    def add_project(self, db):
        conn = sqlite3.connect(db)
        with conn:
            conn.executescript(
                "CREATE TABLE steward_jobs(id TEXT, payload TEXT);"
                "CREATE TABLE release_receipts(project_id TEXT,release_id TEXT,run_id TEXT,payload TEXT);"
            )
            for phase, key, state in [(1, self.first, "completed"), (2, self.second, "failed")]:
                data = dict(
                    id=key,
                    project_id=self.project,
                    run_id=f"R{phase}",
                    phase=phase,
                    status=state,
                    title="演示",
                )
                conn.execute("INSERT INTO steward_jobs VALUES(?,?)", (key, json.dumps(data)))
        conn.close()

    def publish(
        self, contents, key="result-1-1-app.zip", label="dist/app.zip", *, role="product", rid="1" * 16
    ):
        folder = self.archive.parent / rid
        folder.mkdir(exist_ok=True)
        file = folder / key
        if isinstance(contents, dict):
            with ZipFile(file, "w") as z:
                for n, data in contents.items():
                    z.writestr(n, data)
        else:
            file.write_bytes(contents)
        data = dict(
            project_id=self.project,
            release_id=rid,
            run_id="R1",
            release_directory=str(folder),
            release_files=[key],
            hashes={key: file_sha256(file)},
            products={},
            result_meta={},
        )
        if key != "source.zip":
            data["products"][key] = label
            data["result_meta"][key] = dict(kind=role, check=1)
        conn = sqlite3.connect(self.db)
        with conn:
            conn.execute(
                "INSERT INTO release_receipts VALUES(?,?,?,?)", (self.project, rid, "R1", json.dumps(data))
            )
        conn.close()
        return file

    def handle(self, op, **values):
        return self.service.handle({**self.args, **values, "op": op})

    def choice(self, **values):
        return self.handle("inspect", **values)["choices"][0]

    def test_list_is_read_only_scope_and_selects_exact_version(self):
        self.publish({"dist/index.html": "first"})
        self.publish({"next/index.html": "rebuild"}, rid="2" * 16)
        before = file_sha256(self.db)
        with patch.object(preview_runtime, "launch") as call:
            versions = self.handle("versions", job=self.second)["versions"]
            self.assertEqual(
                [(v["phase"], v["release"]) for v in versions], [(2, ""), (1, "2" * 16), (1, "1" * 16)]
            )
            self.assertEqual(self.handle("inspect", job=self.second)["choices"], [])
            self.assertEqual(self.choice(release="1" * 16)["entry"], "dist/index.html")
            with self.assertRaises(InvalidState):
                self.choice(job=self.second, release="1" * 16)
            with self.assertRaises(InvalidReference):
                self.handle("versions", job="d" * 32)
            call.assert_not_called()
        self.assertFalse(self.service.cache.exists())
        self.assertEqual(file_sha256(self.db), before)

    def test_page_is_served_separately_reused_and_stopped(self):
        self.publish({"网页/index.html": "你好", "网页/main.js": "let ok=1", "secret.txt": "outside"})
        with patch.object(preview_runtime, "open_external") as opened:
            key = self.choice()["id"]
            result = self.handle("open", entry=key)
            self.assertFalse(result["reused"])
            url = result["url"]
            with urlopen(url, timeout=4) as r:
                self.assertEqual(r.read().decode(), "你好")
            with urlopen(url.replace("index.html", "main.js"), timeout=4) as r:
                self.assertEqual(r.read(), b"let ok=1")
            for req in [
                url.replace("index.html", "secret.txt"),
                url.replace("index.html", "%2E%2E/secret.txt"),
                Request(url, headers={"Host": "elsewhere.invalid"}),
            ]:
                with self.assertRaises(HTTPError):
                    urlopen(req, timeout=4)
            repeat = self.handle("open", entry=key)
            self.assertEqual(url, repeat["url"])
            self.assertEqual(opened.call_count, 2)
            self.handle("stop", entry=key)
            self.assertFalse(self.choice()["running"])
            self.assertTrue(self.handle("open", entry=key)["reused"])

    def test_static_page_keeps_its_origin_after_restart_and_a_temporary_conflict(self):
        self.publish({"dist/index.html": "page"})
        entry = self.choice()["id"]
        with patch.object(preview_runtime, "open_external"):
            first = self.handle("open", entry=entry)["url"]
            port = next(iter(self.service._active.values())).server.server_port
            self.service.close()
            self.service = ProjectPreviews(self.root, self.db, self.catalog, self.root / "Cache")
            self.addCleanup(self.service.close)
            with socket.socket() as occupied:
                occupied.bind(("127.0.0.1", port))
                occupied.listen()
                fallback = self.handle("open", entry=entry)
                self.assertNotEqual(first, fallback["url"])
                self.assertTrue(fallback["temporary_port"])
                self.handle("stop", entry=entry)
            regular = self.handle("open", entry=entry)
            self.assertEqual(first, regular["url"])
            self.assertFalse(regular["temporary_port"])

    def test_archive_and_recorded_cache_integrity(self):
        original = self.publish({"one/Program.exe": b"not an actual executable", "one/data.txt": "data"})
        first = self.choice()
        self.assertEqual(first["kind"], "app")
        with patch.object(preview_runtime, "launch") as run:
            run.return_value = None
            with self.assertRaises(InvalidState):
                self.handle("open", entry=first["id"])
            self.handle("open", entry=first["id"], confirm=True)
            exe = next(self.service.cache.rglob("Program.exe"))
            self.assertNotEqual(exe.parent, original.parent)
            self.assertEqual((exe.parent / "data.txt").read_text(), "data")
            exe.write_bytes(b"tampered")
            with self.assertRaises(InvalidState):
                self.handle("open", entry=first["id"], confirm=True)
            self.assertEqual(exe.read_bytes(), b"tampered")
            original.write_bytes(b"different")
            self.assertIn("变化", self.handle("inspect")["issue"])
            self.assertEqual(run.call_count, 1)

    def test_local_choice_is_version_specific_no_path_in_open(self):
        self.publish({"index.html": "v1"})
        path = self.root / "独立预览.exe"
        path.write_bytes(b"fixture")
        self.service.bind({"job": self.second}, path, note="本机测试")
        self.assertEqual(self.choice()["kind"], "page")
        item = self.choice(job=self.second)
        self.assertEqual(item["kind"], "app")
        with patch.object(preview_runtime, "launch", return_value=None) as app:
            self.assertFalse(item["preferred"])
            self.handle("open", job=self.second, entry=item["id"], path="C:/wrong.exe", confirm=True)
            self.assertTrue(self.choice(job=self.second)["preferred"])
            self.assertEqual(app.call_args.args[0].package.path, path)
            with self.assertRaises(InvalidState):
                self.handle("open", entry=item["id"])
            path.write_bytes(b"new")
            self.assertIn("issue", self.handle("inspect", job=self.second))
            self.handle("unlink", job=self.second)
            self.assertTrue(path.exists())
            self.assertEqual(self.handle("inspect", job=self.second)["choices"], [])
            self.assertEqual(app.call_count, 1)

    def test_delivery_label_uses_content_and_does_not_imply_a_prior_launch(self):
        product = self.publish({"index.html": "real"})
        other = self.root / product.name
        other.write_bytes(b"different")
        with self.assertRaises(InvalidState):
            self.service.match_delivery(self.args, other)
        self.assertFalse(self.choice()["matched"])
        shutil.copyfile(product, other)
        self.service.match_delivery(self.args, other)
        item = self.choice()
        self.assertTrue(item["matched"])
        self.assertFalse(item["preferred"])

    def test_machine_index_cannot_replace_the_main_database_or_a_user_choice(self):
        from desktop import build

        portable = self.root / "portable"
        index = portable / "PreviewIndex"
        folder = index / identity(self.db)
        old = self.root / "archive.sqlite3"
        self.add_project(old)
        book = Catalog(folder, self.db)
        book.remember(old, "历史成品")
        original = self.root / "original.html"
        original.write_text("preview", "utf8")
        seed = ProjectPreviews(folder, self.db, book)
        self.addCleanup(seed.close)
        seed.bind(self.args, original)
        catalog = Catalog(self.root, self.db, preview_index=index)
        service = ProjectPreviews(self.root, self.db, catalog)
        self.addCleanup(service.close)
        before = file_sha256(self.db)
        self.assertEqual(catalog.current, self.db)
        self.assertEqual(catalog.location(identity(old)), str(old))
        self.assertEqual(len(catalog.listing()["recent"]), 1)
        self.assertFalse(Catalog(self.root / "other", old, preview_index=index).listing()["recent"])
        self.assertTrue(service.handle(dict(self.args, op="inspect"))["local"])
        self.assertFalse((self.root / "ProjectPreviews").exists())
        service.handle(dict(self.args, op="unlink"))
        self.assertFalse(service.handle(dict(self.args, op="inspect"))["local"])
        self.assertTrue(seed.handle(dict(self.args, op="inspect"))["local"])
        catalog.remember(old, "用户名称")
        self.assertEqual([r["name"] for r in catalog.listing()["recent"]], ["用户名称"])
        self.assertEqual(catalog.forget(identity(old))["recent"], [])
        self.assertTrue(old.is_file())
        self.assertEqual(before, file_sha256(self.db))
        (portable / "manual.txt").write_text("public", "utf8")
        archive = self.root / "release.zip"
        build.archive(portable, archive)
        with ZipFile(archive) as z:
            self.assertEqual(z.namelist(), ["SE-Agent/manual.txt"])

    def test_verified_directory_keeps_saves_and_rejects_replaced_receipts(self):
        self.publish({"program.exe": "original"})
        entry = self.choice()["id"]
        with patch.object(preview_runtime, "launch", return_value=None) as launch:
            self.handle("open", entry=entry, confirm=True)
            exe = next(self.service.cache.rglob("program.exe"))
            save = exe.parent / "user.db"
            save.write_bytes(b"keep")
            self.assertTrue(self.handle("open", entry=entry)["reused"])
            exe.write_bytes(b"modified")
            receipt = exe.parent.parent / "verified.json"
            receipt.write_text(json.dumps({exe.name: file_sha256(exe)}), "utf8")
            with self.assertRaises(InvalidState):
                self.handle("open", entry=entry)
            with patch.object(preview_runtime, "open_external") as opened:
                self.handle("folder", entry=entry)
                opened.assert_called_once_with(exe.parent)
            self.assertEqual(launch.call_count, 2)
            self.assertEqual(save.read_bytes(), b"keep")

    def test_catalog_does_not_cross_scopes_or_mount_libraries(self):
        self.publish({"index.html": "default"})
        other = self.root / "history.sqlite3"
        self.add_project(other)
        self.catalog.remember(other, "同名项目")
        uid = identity(other)
        self.assertEqual(self.handle("inspect", library=uid)["choices"], [])
        self.assertTrue(self.choice())
        self.assertFalse((self.root / "Backups").exists())
        with self.assertRaises(InvalidReference):
            self.handle("inspect", library="..")

    def test_reports_and_attachments_are_not_mistaken_for_programs(self):
        self.publish(b"fake", "result-1-2-helper.exe", "fixture.exe", role="evidence")
        self.assertEqual(self.handle("inspect")["choices"], [])
        self.publish(
            {"README.md": "工具用法", "examples/A.csv": "名,值\n甲,3", "helper.exe": b"fake"},
            "source.zip",
            rid="2" * 16,
        )
        item = self.choice()
        self.assertEqual(item["kind"], "guide")
        result = self.handle("open", entry=item["id"])
        self.assertEqual(result["guide"]["examples"][0]["rows"][1], ["甲", "3"])

    def test_no_start_script_or_command_interpretation(self):
        self.publish(
            {
                "package.json": json.dumps({"scripts": {"start": "node server.js && arbitrary"}}),
                "start.cmd": "something",
                "server.js": "something",
                "README.md": "manual",
            },
            "source.zip",
        )
        self.assertEqual(self.choice()["kind"], "guide")
        with self.assertRaises(InvalidReference):
            self.handle("run-command", path="unknown.exe")

    @unittest.skipUnless(shutil.which("node"), "requires Node")
    def test_node_web_app_real_dynamic_port_and_shutdown(self):
        server = """const http=require('node:http');
        http.createServer((req,res)=>res.end('ok')).listen(0,'127.0.0.1');"""
        self.publish(
            {
                "package.json": json.dumps({"scripts": {"start": "node src/server.js"}}),
                "src/server.js": server,
                "public/index.html": "wrong",
            },
            "source.zip",
        )
        item = self.choice()
        self.assertEqual(item["kind"], "server")
        with patch.object(preview_runtime, "open_external"):
            result = self.handle("open", entry=item["id"], confirm=True)
            self.assertTrue(result["url"].startswith("http://127.0.0.1:"))
            with urlopen(result["url"], timeout=5) as r:
                self.assertEqual(r.read(), b"ok")
            self.assertEqual(self.handle("open", entry=item["id"])["url"], result["url"])
            proc = next(iter(self.service._active.values())).process
            self.service.close()
            self.assertIsNotNone(proc.poll())

    def test_reject_unsafe_entries_duplicates_links_and_space(self):
        zpath = self.root / "input.zip"
        for names in [
            ["../escape"],
            ["/abs"],
            ["folder\\name"],
            ["file:stream"],
            ["NUL.txt"],
            ["COM1"],
            ["folder./file"],
            ["one ", "two"],
            ["A/File", "a/file"],
            ["dir/file", "dir"],
        ]:
            with self.subTest(names=names):
                with ZipFile(zpath, "w") as z:
                    for n in names:
                        z.writestr(n, "x")
                if names == ["folder\\name"]:
                    # On Windows the stdlib ZIP writer converts backslashes to slashes.
                    # Exercise a foreign archive with actual backslashes on disk.
                    zpath.write_bytes(zpath.read_bytes().replace(b"folder/name", b"folder\\name"))
                with ZipFile(zpath) as z, self.assertRaises(InvalidState):
                    member_list(z)
        link = ZipInfo("link")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with ZipFile(zpath, "w") as z:
            z.writestr(link, "elsewhere")
        with ZipFile(zpath) as z, self.assertRaises(InvalidState):
            member_list(z)
        with ZipFile(zpath, "w") as z:
            z.writestr("index.html", "hello")
        p = Package(zpath, zpath.name, file_sha256(zpath), "product")
        with patch("se_agent.studio.preview_cache.shutil.disk_usage") as disk:
            disk.return_value.free = 0
            with self.assertRaises(InvalidState):
                prepare(self.service.cache, p)
        self.assertFalse((self.root / "escape").exists())
