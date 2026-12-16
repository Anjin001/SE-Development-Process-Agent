"""The desktop listener accepts only its host's requests and keeps data out of the package."""

import json
import tempfile
import threading
import unittest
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
