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
    def test_shared_reads_need_a_host_decision_for_one_offline_desktop(self):
        spec = dict(kind="entry", argv=["python", "check.py"], desktop="isolated", network="offline")
        with tempfile.TemporaryDirectory() as temp, patch("subprocess.Popen") as launch:
            root = Path(temp) / "root"
            root.mkdir()
            with self.assertRaisesRegex(ValueError, "检查声明"):
                run_check(root, dict(spec, offline_desktop_compat=True), root.parent / "untrusted")
            for change in (dict(network=None), dict(desktop=None), dict(kind="browser"), dict(alongside=[])):
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, "单条"):
                    run_check(root, dict(spec, **change), root.parent / "wrong", offline_desktop_compat=True)
            launch.assert_not_called()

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
        from se_agent.outcome.windows_child import grant, packaged_runtime
        from se_agent.outcome.windows_offline import profile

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
mask = w.DWORD()
assert kernel.QueryInformationJobObject(None, 4, c.byref(mask), 4, None) and mask.value == 255
assert api.OpenProcessToken(w.HANDLE(kernel.GetCurrentProcess()), 8, c.byref(token))
try:
    for kind, expected in [(29, 1), (30, 0)]:
        buf = c.create_string_buffer(512)
        assert api.GetTokenInformation(token, kind, buf, c.sizeof(buf), c.byref(size))
        assert w.DWORD.from_buffer(buf).value == expected
finally:
    kernel.CloseHandle(token)
for folder in ("private", "other-project", "shared"):
    target = Path.cwd().parent / folder / "fixture"
    for mode in ("rb", "ab"):
        try:
            with target.open(mode):
                allowed = True
        except PermissionError:
            allowed = False
        assert allowed == (folder == "shared" and mode == "rb" and sys.argv[2] == "compat"), (folder, mode)
with socket.socket() as client:
    client.settimeout(2)
    try:
        client.connect(("127.0.0.1", int(sys.argv[1])))
    except (PermissionError, TimeoutError):
        pass
    else:
        raise AssertionError("host connection escaped the container")
if len(sys.argv) == 3:
    subprocess.run([sys.executable, "-I", __file__, *sys.argv[1:], "child"], check=True)
    assert Path("child.txt").read_text() == "checked"
    print("both processes offline")
else:
    Path("child.txt").write_text("checked")
"""
        with tempfile.TemporaryDirectory() as temp, socket.socket() as host, profile() as (other, _):
            host.bind(("127.0.0.1", 0))
            host.listen(1)
            address = host.getsockname()
            for name in ("private", "other-project", "shared"):
                folder = Path(temp) / name
                folder.mkdir()
                (folder / "fixture").write_bytes(b"untouched")
            grant(Path(temp) / "other-project", "M")
            grant(Path(temp) / "other-project", "M", sid=other)
            grant(Path(temp) / "shared", "RX", sid="S-1-15-2-1")  # ALL APPLICATION PACKAGES
            with socket.create_connection(address, timeout=3):
                host.accept()[0].close()
            for mode in ("compat", "strict"):
                with self.subTest(mode=mode), patch.dict(os.environ, SE_AGENT_OFFLINE_DESKTOP_COMPAT="1"):
                    root = Path(temp) / mode
                    root.mkdir()
                    (root / "check.py").write_text(script, encoding="utf8")
                    spec = dict(kind="entry", argv=["python", "check.py", str(address[1]), mode],
                                desktop="isolated", network="offline", expect="both processes offline")
                    options = {"offline_desktop_compat": True} if mode == "compat" else {}
                    result = run_check(root, spec, root.parent / ("receipt-" + mode), timeout=45, **options)
                    self.assertFalse(select.select([host], [], [], .2)[0])
                    self.assertEqual(result["status"], "passed", result["detail"])
                    self.assertEqual(result["network"], dict(mode="offline", isolation="windows-appcontainer",
                                                             capabilities=0))
                    self.assertEqual(result["execution"], "windows-isolated-desktop")
                    self.assertEqual(result.get("desktop_compat"), "offline-shared-read" if options else None)
                    self.assertNotIn("offline_desktop_compat", result["spec"])
            with socket.create_connection(address, timeout=3):
                host.accept()[0].close()
