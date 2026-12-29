"""Offline execution must be requested, isolated and verifiable."""

import os
import select
import shutil
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from se_agent.outcome.execution import normalize_checks, proposed_checks, regression_checks
from se_agent.outcome.project_tools import call
from se_agent.outcome.replay import operation, remember
from se_agent.outcome.runner import run_check


class OfflineCommands(unittest.TestCase):
    def test_incompatible_browser_checks_are_reported_together_before_dispatch(self):
        scene = dict(kind="browser", steps=[dict(action="visible", selector="main")], expect_no_external=True)
        command = dict(kind="test", network="offline", argv=["node", "test.js"])
        with self.assertRaisesRegex(ValueError, "2、4.*expect_no_external"):
            proposed_checks(dict(checks=[command, dict(scene, network="offline"), scene,
                                         dict(scene, desktop="isolated")]), [])
        _, checks = proposed_checks(dict(checks=[command, scene]), [])
        self.assertEqual(checks, [command, dict(scene, argv=[])])

    def test_normalization_regression_and_replay_preserve_isolation(self):
        standard = dict(kind="entry", argv=["python", "check.py"], desktop="isolated")
        offline = dict(standard, network="offline")
        self.assertEqual(normalize_checks({"checks": [offline]}), [offline])
        self.assertNotEqual(operation(standard), operation(offline))
        self.assertEqual(regression_checks([offline], [standard]), [offline, standard])
        saved = remember(dict(offline, kind="inspect"), {"status": "passed"})
        proof = dict(saved, status="passed")
        item = {"kind": "entry", "replay": saved["replay"]}
        self.assertEqual(normalize_checks({"checks": [item]}, [proof]), [offline])
        with self.assertRaisesRegex(ValueError, "复跑"):
            normalize_checks({"checks": [dict(item, network="host")]}, [proof])

    def test_never_falls_back_to_connected_command(self):
        cases = [
            dict(argv=["python", "check.py"], network="host"),
            dict(argv=["python", "check.py"], network=False),
            dict(argv=["git", "status"], network="offline"),
            dict(kind="browser", steps=[], network="offline"),
            dict(argv=["python", "check.py"], network="offline"),
        ]
        with tempfile.TemporaryDirectory() as temp, patch("subprocess.Popen") as launch:
            root = Path(temp) / "source"
            root.mkdir()
            (root / ".git").mkdir()
            for index, spec in enumerate(cases):
                with self.subTest(spec=spec):
                    result = run_check(root, spec, Path(temp) / str(index))
                    self.assertEqual(result["execution"], "not_started", result["detail"])
                    self.assertNotEqual(result["status"], "passed")
                    self.assertIsNone(result["exit_code"])
                    self.assertNotIn("network", result)
                    if spec.get("kind") == "browser":
                        self.assertIn("expect_no_external", result["detail"])
            with self.assertRaisesRegex(ValueError, "checks"):
                call(root, root.parent, None, {"name": "project_command", "arguments": cases[-1]})
            launch.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_profile_creation_conflict_cannot_remove_someone_elses_profile(self):
        from se_agent.outcome.windows_offline import profile, USER

        with patch.object(USER, "CreateAppContainerProfile", return_value=0x800700B7), \
                patch.object(USER, "DeleteAppContainerProfile") as delete:
            with self.assertRaisesRegex(OSError, "800700B7"), profile():
                self.fail("cannot reuse an existing container")
            delete.assert_not_called()

    @unittest.skipUnless(os.name == "nt" and os.getenv("SE_AGENT_CLI_UI_TEST"), "Windows integration")
    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_appcontainer_can_create_temp_files_inside_the_disposable_copy(self):
        script = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const local = path.resolve(".se-local");
const temp = require("node:os").tmpdir();
const rel = path.relative(local, temp);
assert(!path.isAbsolute(rel) && !rel.startsWith(".."), temp);
const dir = fs.mkdtempSync(path.join(temp, "probe-"));
const file = path.join(dir, "check.txt");
fs.writeFileSync(file, "works", {flag:"wx"});
assert.equal(fs.readFileSync(file, "utf8"), "works");
fs.unlinkSync(file);
fs.rmdirSync(dir);
console.log("private temp ok");
"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "source"
            root.mkdir()
            (root / "temp.cjs").write_text(script, encoding="utf8")
            spec = dict(kind="test", argv=["node", "temp.cjs"], network="offline", expect="private temp ok")
            result = run_check(root, spec, root.parent / "receipt", timeout=30)
            self.assertEqual(result["execution"], "windows-appcontainer")
            self.assertEqual(result["status"], "passed", result["detail"])
            self.assertEqual(result["network"]["capabilities"], 0)

    @unittest.skipUnless(os.name == "nt" and os.getenv("SE_AGENT_CLI_UI_TEST"), "Windows integration")
    def test_appcontainer_child_and_descendant_cannot_reach_private_host_listener(self):
        from se_agent.outcome.windows_child import packaged_runtime

        if not packaged_runtime():
            self.skipTest("needs the bundled Python runtime")
        script = r"""
import ctypes as c
from ctypes import wintypes as w
import socket
import subprocess
import sys
from pathlib import Path

api = c.WinDLL("advapi32", use_last_error=True)
kernel = c.WinDLL("kernel32", use_last_error=True)
token = w.HANDLE()
size = w.DWORD()
kernel.GetCurrentProcess.restype = w.HANDLE
assert api.OpenProcessToken(w.HANDLE(kernel.GetCurrentProcess()), 8, c.byref(token))
try:
    for kind, expected in [(29, 1), (30, 0)]:
        buf = c.create_string_buffer(512)
        assert api.GetTokenInformation(token, kind, buf, c.sizeof(buf), c.byref(size))
        assert w.DWORD.from_buffer(buf).value == expected
finally:
    kernel.CloseHandle(token)
with socket.socket() as client:
    client.settimeout(2)
    try:
        client.connect(("127.0.0.1", int(sys.argv[1])))
    except (PermissionError, TimeoutError):
        pass
    else:
        raise AssertionError("host connection escaped the container")
if len(sys.argv) == 2:
    subprocess.run([sys.executable, "-I", __file__, sys.argv[1], "child"], check=True)
    assert Path("child.txt").read_text() == "checked"
    print("both processes offline")
else:
    Path("child.txt").write_text("checked")
"""
        with tempfile.TemporaryDirectory() as temp, socket.socket() as host:
            host.bind(("127.0.0.1", 0))
            host.listen(1)
            address = host.getsockname()
            root = Path(temp) / "source"
            root.mkdir()
            (root / "check.py").write_text(script, encoding="utf8")
            spec = dict(kind="entry", argv=["python", "check.py", str(address[1])], desktop="isolated",
                        network="offline", expect="both processes offline")
            with socket.create_connection(address, timeout=3):
                host.accept()[0].close()
            result = run_check(root, spec, root.parent / "receipt", timeout=45)
            self.assertFalse(select.select([host], [], [], .2)[0])
            with socket.create_connection(address, timeout=3):
                host.accept()[0].close()
            self.assertEqual(result["status"], "passed", result["detail"])
            self.assertEqual(result["network"], dict(mode="offline", isolation="windows-appcontainer",
                                                     capabilities=0))
            self.assertEqual(result["execution"], "windows-isolated-desktop")
