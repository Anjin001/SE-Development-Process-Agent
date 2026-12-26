"""Run the real Windows UI boundary where an interactive test machine is available."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from se_agent.outcome.execution import normalize_checks, regression_checks
from se_agent.outcome.project_tools import TOOLS
from se_agent.outcome.replay import operation, remember
from se_agent.outcome.runner import run_check


class DesktopCommands(unittest.TestCase):
    def test_requested_desktop_survives_normalization_and_replay(self):
        ordinary = dict(kind="entry", argv=["python", "check.py"])
        gui = dict(ordinary, desktop="isolated")
        self.assertEqual(normalize_checks({"checks": [gui]}), [gui])
        self.assertNotEqual(operation(ordinary), operation(gui))
        self.assertEqual(regression_checks([gui], [ordinary]), [gui, ordinary])
        saved = remember(dict(gui, kind="inspect"), {"status": "passed"})
        proof = dict(saved, status="passed")
        item = {"kind": "entry", "replay": saved["replay"]}
        self.assertEqual(normalize_checks({"checks": [item]}, [proof]), [gui])
        with self.assertRaisesRegex(ValueError, "复跑"):
            normalize_checks({"checks": [dict(item, desktop="host")]}, [proof])
        tool = next(t for t in TOOLS if t["name"] == "project_command")
        self.assertEqual(tool["inputSchema"]["properties"]["desktop"]["enum"], ["isolated"])

    def test_no_silent_fallback_to_default_or_user_supplied_desktop(self):
        cases = [
            dict(argv=["python", "probe.py"], desktop="Default"),
            dict(argv=["python", "probe.py"], desktop=True),
            dict(argv=["git", "status"], desktop="isolated"),
            dict(kind="browser", steps=[], desktop="isolated"),
        ]
        if os.name != "nt":
            cases.append(dict(argv=["python", "probe.py"], desktop="isolated"))
        with tempfile.TemporaryDirectory() as folder, patch("subprocess.Popen") as launch:
            root = Path(folder) / "source"
            root.mkdir()
            for i, check in enumerate(cases):
                with self.subTest(spec=check):
                    result = run_check(root, check, Path(folder) / str(i))
                    self.assertEqual(result["execution"], "not_started", result["detail"])
                    self.assertEqual(result["status"], "failed")
                    self.assertIsNone(result["exit_code"])
            launch.assert_not_called()

    def test_host_refusal_is_not_a_product_failure(self):
        from contextlib import contextmanager
        from se_agent.studio.history import explain

        @contextmanager
        def denied(root, argv, env, output, *, desktop):
            self.assertTrue(desktop)
            output.write("无法启动独立测试桌面。Access denied\n".encode())
            yield Mock(returncode=126, poll=lambda: 126)

        with tempfile.TemporaryDirectory() as folder, patch("se_agent.outcome.runner.process", denied):
            root = Path(folder) / "source"
            root.mkdir()
            spec = dict(kind="entry", argv=["python", "probe.py"], desktop="isolated")
            result = run_check(root, spec, root.parent / "receipt")
            self.assertEqual((result["execution"], result["failure_stage"]), ("not_started", "environment"))
            self.assertIsNone(result["exit_code"])
            self.assertEqual(explain(result, result["detail"])["title"], "独立测试桌面未能启动")

    @unittest.skipUnless(sys.platform == "win32", "Windows process error modes")
    def test_unattended_native_error_is_captured_without_changing_the_host(self):
        import ctypes

        kernel = ctypes.WinDLL("kernel32")
        before = kernel.GetErrorMode()
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = base / "work"
            root.mkdir()
            (root / "probe.py").write_text(
                "import ctypes\n"
                "k = ctypes.WinDLL('kernel32')\n"
                "print('child-mode', k.GetErrorMode() & 0x8003, flush=True)\n"
                # Exercise the same exit code deterministically without crashing a program.
                "k.ExitProcess(0x40000015)\n"
            )
            check = dict(kind="test", argv=["python", "probe.py"])
            result = run_check(root, check, base / "receipt", timeout=15)
            self.assertEqual(kernel.GetErrorMode(), before)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["exit_code"], 0x40000015, result["detail"])
            self.assertIn("child-mode 32771", result["detail"])
            self.assertIn("0x40000015", result["detail"])

    @unittest.skipUnless(sys.platform == "win32", "Windows job objects")
    def test_incomplete_job_limits_are_fatal_before_launch(self):
        from se_agent.outcome import windows_child as win

        with patch.object(win.K, "SetInformationJobObject", return_value=1), \
                patch.object(win.K, "QueryInformationJobObject", return_value=1):
            with self.assertRaisesRegex(OSError, "作业限制"):
                win.guard_desktop(None)

    @unittest.skipUnless(sys.platform == "win32", "Windows shell profile")
    def test_dialog_desktop_is_private_persistent_and_never_replaces_a_file(self):
        from contextlib import contextmanager

        entries = []

        @contextmanager
        def inspect(cwd, argv, env, output, *, desktop, offline=False):
            target = Path(env["USERPROFILE"]) / "Desktop"
            entries.append((cwd, desktop, offline, target, target.is_dir()))
            yield Mock(returncode=0, poll=lambda: 0)

        with tempfile.TemporaryDirectory() as folder, patch("se_agent.outcome.runner.process", inspect):
            base = Path(folder).resolve()
            root = base / "source"
            work = root / "app"
            work.mkdir(parents=True)
            spec = dict(kind="entry", argv=["python", "probe.py"], desktop="isolated", cwd="app")
            target = root / ".se-local" / "Desktop"
            run_check(root, spec, base / "first")
            self.assertEqual(entries, [(work, True, False, target, True)])
            marker = target / "saved.txt"
            marker.write_text("retained", encoding="utf8")
            run_check(root, dict(spec, network="offline"), base / "offline")
            self.assertEqual(entries[-1], (work, True, True, target, True))
            self.assertEqual(marker.read_text(encoding="utf8"), "retained")
            conflict = base / "other"
            (conflict / "app").mkdir(parents=True)
            occupied = conflict / ".se-local" / "Desktop"
            occupied.parent.mkdir()
            occupied.write_text("do not replace", encoding="utf8")
            result = run_check(conflict, spec, base / "conflict")
            self.assertEqual((result["execution"], result["failure_stage"]), ("not_started", "environment"))
            self.assertEqual(occupied.read_text(encoding="utf8"), "do not replace")
            self.assertEqual(len(entries), 2)

    @unittest.skipUnless(sys.platform == "win32" and os.getenv("SE_AGENT_CLI_UI_TEST"), "Windows GUI session")
    def test_window_controls_in_grandchild_keep_all_limits_and_project_boundary(self):
        code = r"""
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
import os
import sys
import subprocess
desktop = Path(os.environ["USERPROFILE"]) / "Desktop"
assert desktop == Path.cwd() / ".se-local" / "Desktop" and desktop.is_dir()
k=c.WinDLL('kernel32', use_last_error=True)
u=c.WinDLL('user32', use_last_error=True)
mask=w.DWORD()
assert k.QueryInformationJobObject(None,4,c.byref(mask),c.sizeof(mask),None)
assert mask.value == 255
u.GetThreadDesktop.restype=w.HANDLE
desk=u.GetThreadDesktop(k.GetCurrentThreadId())
name=c.create_unicode_buffer(160)
assert u.GetUserObjectInformationW(w.HANDLE(desk),2,name,c.sizeof(name),None)
assert name.value.startswith('SE') and name.value != 'Default'
try:
    (Path.cwd().parent / "unrelated.txt").read_text()
except PermissionError:
    pass
else:
    raise AssertionError('project boundary lost')
if len(sys.argv)==1:
    subprocess.run([sys.executable,'-I',__file__,name.value],check=True)
else:
    assert name.value==sys.argv[1]
    u.CreateWindowExW.restype=w.HWND
    u.CreateWindowExW.argtypes=[w.DWORD,w.LPCWSTR,w.LPCWSTR,w.DWORD,c.c_int,c.c_int,
                                c.c_int,c.c_int,w.HWND,w.HANDLE,w.HANDLE,c.c_void_p]
    hwnd=w.HWND(u.CreateWindowExW(0,'BUTTON','verify',0x90000003,0,0,200,100,None,None,None,None))
    assert hwnd and u.IsWindowVisible(hwnd)
    assert not u.SendMessageW(hwnd,0xf0,0,0) # BM_GETCHECK
    u.SendMessageW(hwnd,0xf5,0,0) # BM_CLICK on our own autocheckbox
    assert u.SendMessageW(hwnd,0xf0,0,0)==1
    assert u.DestroyWindow(hwnd)
    print('isolated-control-confirmed')
"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            (root.parent / "unrelated.txt").write_text("test fixture", encoding="utf8")
            (root / "probe.py").write_text(code, encoding="utf8")
            spec = dict(kind="entry", argv=["python", "probe.py"], desktop="isolated",
                        expect="isolated-control-confirmed")
            result = run_check(root, spec, root.parent / "receipt", timeout=30)
            self.assertEqual(result["status"], "passed", result["detail"])
            self.assertEqual(result["execution"], "windows-isolated-desktop")
