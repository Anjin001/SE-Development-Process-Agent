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
