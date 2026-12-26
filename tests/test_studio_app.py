"""The desktop listener accepts only its host's requests and keeps data out of the package."""

import json
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import test_outcome_flow as flow

from se_agent.desktop import busy, desktop_server
from se_agent.worker import Worker


class DesktopHost(unittest.TestCase):
    def test_private_listener_and_profile(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ticket = "a" * 64
            worker = Worker(native_cli=flow.Team())
            with desktop_server(root, ticket, worker=worker) as server:
                address = f"http://127.0.0.1:{server.server_port}"
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()

                def read(path, token=ticket):
                    with urlopen(Request(address + path, headers={"X-SE-Desktop": token}), timeout=4) as r:
                        return r.read()

                try:
                    with self.assertRaises(HTTPError) as missing:
                        read("/workspace/studio?view=projects", "")
                    self.assertEqual(403, missing.exception.code)
                    with self.assertRaises(HTTPError):
                        read("/native/status", "b" * 64)
                    self.assertEqual({"busy": False}, json.loads(read("/native/status")))
                    self.assertFalse(busy(server))
                    self.assertEqual([], json.loads(read("/workspace/studio?view=projects"))["projects"])
                    self.assertIn(b"desktop/start.js", read("/desktop"))
                    self.assertIn(b"projectRoute", read("/desktop/app.js"))
                    with self.assertRaises(HTTPError) as unlisted:
                        read("/native/release/" + ("a" * 32) + "/" + ("b" * 16))
                    self.assertEqual(404, unlisted.exception.code)
                    self.assertEqual(root.resolve() / "Projects", server.steward.output_root)
                    self.assertTrue((root / "workbench.sqlite3").is_file())
                finally:
                    server.shutdown()
                    thread.join(6)

    def test_open_history_backups_are_consistent_and_keep_separate_profiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            original = root / "旧 工作台"
            profile = root / "历史库窗口"
            ticket = "a" * 64
            with desktop_server(original, ticket, worker=Worker()) as server:
                self.assertEqual("", server.backup_path)
                with server.steward.db.tx() as db:
                    db.execute("CREATE TABLE previous_marker(value TEXT)")
                    db.execute("INSERT INTO previous_marker VALUES('原版')")
            source = original / "workbench.sqlite3"
            for label in ("-node-cli", "-codex-cli"):
                with closing(sqlite3.connect(original / f"workbench{label}.sqlite3")) as db:
                    db.execute("CREATE TABLE IF NOT EXISTS fixture_marker(v TEXT)")
                    db.execute("INSERT INTO fixture_marker VALUES(?)", (label,))
                    db.commit()
            with desktop_server(profile, ticket, db=source, protect=True, worker=Worker()) as server:
                self.assertEqual(server.database_title, source.name)
                backup = Path(server.backup_path)
                self.assertEqual(backup.parent, profile / "Backups")
                self.assertEqual(server.steward.output_root, profile / "Projects")
                with server.steward.db.tx() as db:
                    db.execute("UPDATE previous_marker SET value='新版本'")
            for label in ("-node-cli", "-codex-cli", ""):
                with closing(sqlite3.connect(backup / f"workbench{label}.sqlite3")) as db:
                    self.assertEqual("ok", db.execute("PRAGMA quick_check").fetchone()[0])
                    table = "fixture_marker" if label else "previous_marker"
                    self.assertEqual(db.execute("SELECT * FROM " + table).fetchone()[0], label or "原版")
            with closing(sqlite3.connect(source)) as db:
                self.assertEqual("新版本", db.execute("SELECT * FROM previous_marker").fetchone()[0])

    def test_unrelated_database_is_not_initialized_or_migrated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            db = root / "unrelated.db"
            with closing(sqlite3.connect(db)) as other:
                other.execute("CREATE TABLE items(value TEXT)")
            before = db.read_bytes()
            with (
                self.assertRaisesRegex(ValueError, "主数据库"),
                desktop_server(root / "copy", "a" * 64, db=db, protect=True),
            ):
                self.fail("not a workbench")
            self.assertEqual(before, db.read_bytes())
            self.assertFalse((root / "copy" / "Backups").exists())

    @unittest.skipUnless(os.environ.get("SE_AGENT_CLI_UI_TEST"), "local browser")
    def test_local_runtime_check_never_starts_an_agent(self):
        from unittest.mock import patch

        from se_agent.studio.doctor import local_check

        with patch("se_agent.codebuddy_runtime.CodeBuddy.run", side_effect=AssertionError("Unexpected CLI")):
            state = local_check()
        self.assertTrue(state["ready"], state)
        # The Windows distribution probes additional window components.
        # Optional probes can be extended without hiding any mandatory failures.
        by_label = {item["label"]: item for item in state["items"]}
        self.assertEqual(len(by_label), len(state["items"]), "duplicate diagnostics")
        required = {"版本管理", "终端与数据读写", "本地服务与浏览器"}
        if os.name == "nt":
            required.add("相邻目录隔离")
        for label in required:
            with self.subTest(label=label):
                self.assertFalse(by_label[label]["optional"])
                self.assertTrue(by_label[label]["ok"], by_label[label])
        self.assertTrue(by_label["Node.js"]["optional"])
        if os.name == "nt":
            from se_agent.outcome import desktop_support
            from se_agent.outcome.windows_child import packaged_runtime

            runtime = packaged_runtime()
            if runtime and Path(desktop_support.__file__).resolve().is_relative_to(runtime.parent / "app"):
                self.assertTrue(by_label["独立桌面与窗口组件"]["optional"])
        for item in state["items"]:
            self.assertTrue(item["detail"], item)
            if not item["optional"]:
                self.assertTrue(item["ok"], item)

    def test_unknown_session_does_not_initialize_profile(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "new"
            with self.assertRaises(ValueError), desktop_server(root, ""):
                self.fail("unreachable")
            self.assertFalse(root.exists())

    def test_real_git_and_subprocess_input_are_independent_of_desktop_lifetime(self):
        import subprocess
        import sys

        source = """
import subprocess,sys,threading
from pathlib import Path
from se_agent.desktop import take_control_pipe
control=take_control_pipe()
assert control.readline().strip()==b'start'
thread=threading.Thread(target=control.readline,daemon=True)
thread.start()
p=subprocess.run(['git','-C',sys.argv[1],'init','-q'],capture_output=True,timeout=10)
assert p.returncode==0,p.stderr
out=subprocess.check_output([sys.executable,'-c','import sys;print(len(sys.stdin.read()))'],timeout=10)
assert out.strip()==b'0'
print('ready',flush=True)
thread.join(20)
assert not thread.is_alive()
"""
        with (
            tempfile.TemporaryDirectory() as td,
            subprocess.Popen(
                [sys.executable, "-u", "-c", source, td],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ) as proc,
        ):
            try:
                proc.stdin.write(b"start\n")
                proc.stdin.flush()
                ready = []
                reader = threading.Thread(target=lambda: ready.append(proc.stdout.readline()), daemon=True)
                reader.start()
                reader.join(16)
                self.assertFalse(reader.is_alive(), "child process waited for the host shutdown pipe")
                if ready != [b"ready\n"] and ready != [b"ready\r\n"]:
                    self.fail("unable to initialize Git " + str(proc.stderr.read(500)))
                self.assertTrue((Path(td) / ".git").is_dir())
                self.assertIsNone(proc.poll())
            finally:
                if proc.poll() is None:
                    try:
                        proc.stdin.write(b"stop\n")
                        proc.stdin.flush()
                        proc.wait(8)
                    except (OSError, subprocess.TimeoutExpired):
                        proc.kill()
            self.assertEqual(proc.returncode, 0)

    def test_restart_never_adopts_or_removes_an_unbound_git_directory(self):
        from se_agent.outcome.planning import new_project_directory

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "projects"
            project = "001122334455667788"
            claimed = new_project_directory(root, project)
            self.assertEqual(claimed, root / project[:12])
            (claimed / ".git").mkdir()
            (claimed / "kept.txt").write_text("in progress")
            replacement = new_project_directory(root, project)
            self.assertEqual(replacement.parent.resolve(), root.resolve())
            self.assertNotEqual(replacement, claimed)
            self.assertEqual(list(replacement.iterdir()), [])
            self.assertEqual((claimed / "kept.txt").read_text(), "in progress")
