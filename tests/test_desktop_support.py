import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from se_agent.agent_client import inspection_snapshot
from se_agent.outcome import desktop_support, recovery, regression
from se_agent.outcome.branches import git
from se_agent.outcome.execution import Attempt, check_tree
from se_agent.outcome.protocol import Blocked
from se_agent.outcome.runner import run_check


class ProjectScratch(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.repo = self.base / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        (self.repo / "snapshot.zip").write_bytes(b"user file")
        (self.repo / "proof.py").write_text(
            "from pathlib import Path\n"
            "assert Path('snapshot.zip').read_bytes()==b'user file'\n"
            "assert not Path('.git').exists()\n"
            "print('read-the-export')\n", "utf8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "initial")
        self.head = git(self.repo, "rev-parse", "HEAD")
        (self.repo / "snapshot.zip").write_bytes(b"unsaved")

    def test_scratch_root_is_checkout_not_a_child_with_a_private_intermediate_directory(self):
        with inspection_snapshot(self.repo, self.head) as root:
            self.assertEqual(root.parent.resolve(), Path(tempfile.gettempdir()).resolve())
            check = run_check(root, dict(argv=["python", "proof.py"], expect="read-the-export"), self.base / "log")
            self.assertEqual(check["status"], "passed", check["detail"])
            (root / "snapshot.zip").write_bytes(b"derived")
            with check_tree(root, {"workspace":"clean"}, repo=self.repo, commit=self.head) as clean:
                self.assertEqual(clean.parent, root.parent)
                self.assertNotEqual(clean, root)
                self.assertEqual((clean/"snapshot.zip").read_bytes(), b"user file")
            with check_tree(root, {"workspace":"isolated"}) as copied:
                self.assertEqual(copied.parent, root.parent)
                self.assertEqual((copied/"snapshot.zip").read_bytes(), b"derived")
                (copied/"extra").touch()
            scene = {"kind":"browser","workspace":"linked:0123456789abcdef"}
            with regression.schedule(root,[scene,scene]) as actions:
                (_, left), (_, right) = list(actions)
                self.assertEqual(left, right)
                self.assertEqual(left.parent, root.parent)
                self.assertNotEqual(left, root)
            self.assertFalse((root/"extra").exists())
        for p in (root, clean, copied, left):
            self.assertFalse(p.exists())
        self.assertEqual((self.repo/"snapshot.zip").read_bytes(), b"unsaved")
        with inspection_snapshot(self.repo, "does-not-exist") as invalid:
            self.assertIsNone(invalid)

    @unittest.skipUnless(os.name == "nt" and os.environ.get("SE_AGENT_CLI_UI_TEST"), "Windows GUI session")
    def test_two_concurrent_snapshots_cannot_read_or_change_each_other(self):
        with inspection_snapshot(self.repo, self.head) as one, inspection_snapshot(self.repo, self.head) as other:
            (one / "check.py").write_text(
                "from pathlib import Path\n"
                "import sys\n"
                "for mode in ('r','a'):\n"
                " try: (Path.cwd().parent/sys.argv[1]/'snapshot.zip').open(mode).close()\n"
                " except PermissionError:continue\n"
                " raise AssertionError('sibling accessible')\n"
                "print('independent')\n","utf8")
            spec = dict(argv=["python", "check.py", other.name], desktop="isolated", expect="independent")
            item = run_check(one, spec, self.base/"isolated", timeout=20)
            self.assertEqual(item["status"], "passed", item["detail"])
            self.assertEqual((other/"snapshot.zip").read_bytes(), b"user file")


class NativeSupport(unittest.TestCase):
    def test_only_current_correlated_component_failure_can_stop_repair(self):
        probe = dict(ok=False, detail="same host", results=dict(
            controls="ok", view="0x800700AA", path="ok", mutex="0x80070005"))
        failed = dict(status="failed", execution="windows-isolated-desktop", failure_stage="command",
                      spec={"kind": "entry", "desktop": "isolated"}, exit_code=1, check_id="check",
                      tool="workbench", detail="HRESULT:0x800700aa\nAssertionError: Missing WebView2 window")
        cached = dict(desktop_runtime=probe)
        with patch.object(desktop_support.sys, "platform", "win32"), \
                patch.object(desktop_support, "_probe", return_value=probe) as measure:
            item = failed.copy()
            desktop_support.explain(item, cached)
            measure.assert_not_called()
            self.assertNotIn("desktop_conflict", item)
            for change in (
                dict(exit_code=None), dict(tool="agent"), dict(status="passed"), dict(failure_stage="expectation"),
                dict(detail="WebView2 error 0x800700AAB"), dict(detail="unknown error 0x800700AA"),
                dict(detail="WebView2 loaded\nFile error 0x800700AA"), dict(detail="WebView2 error 0x80070005"),
                dict(spec=dict(failed["spec"], kind="inspect")), dict(spec=dict(failed["spec"], alongside=[{}])),
                dict(desktop_compat="offline-shared-read"), dict(detail="WebView2 timeout"),
            ):
                item = dict(failed, **change)
                desktop_support.explain(item, cached, probe=True)
                self.assertNotIn("desktop_conflict", item, change)
            measure.return_value = None
            item = failed.copy()
            desktop_support.explain(item, cached, probe=True)
            self.assertNotIn("desktop_conflict", item)
            measure.return_value = probe
            item = failed.copy()
            desktop_support.explain(item, {}, probe=True)
            self.assertEqual(item["desktop_conflict"], dict(component="WebView2 页面", code="0x800700AA"))
            self.assertEqual((item["status"], item["exit_code"], item["detail"]), ("failed", 1, failed["detail"]))
            measure.return_value = dict(ok=False, detail="blank", results=dict(
                forms="0x8007000E", resources="0x8007000E"))
            offline = dict(failed, spec=dict(failed["spec"], network="offline"),
                           detail="System.Windows.Forms.Control.Dispose: HRESULT 0x8007000E")
            desktop_support.explain(offline, {}, probe=True)
            measure.assert_called_with(True)
            self.assertEqual(offline["desktop_conflict"]["code"], "0x8007000E")
            self.assertIn("手动", offline["environment_note"])

    def test_desktop_conflict_saves_checkpoint_and_blocks_only_this_automatic_retry(self):
        note = "WebView2 页面 0x800700AA"
        receipt = dict(status="failed", check_id="bad", environment_probed=True, environment_note=note,
                       desktop_conflict=dict(component="WebView2 页面", code="0x800700AA"))
        attempt = Mock(scope=[], history=[])
        attempt.remember_failure.return_value = ("original", "fault", None, None)
        with self.assertRaises(Blocked) as stop:
            Attempt.fail(attempt, "original", sha="version", records=[receipt])
        self.assertEqual(stop.exception.category, "desktop_runtime")
        attempt.remember_failure.assert_called_once()
        self.assertEqual(attempt.history[0]["checks"], [receipt])
        attempt.board.repeated.assert_not_called()
        pipeline = Mock()
        pipeline.db.board.info.return_value = dict(provider="test", stop_reason="")
        pipeline.db.board.ready.return_value = True
        pipeline._current_status.return_value = "running"
        error = dict(details={"category": "desktop_runtime"}, message=note)
        task = dict(task_id="A", state="failed", attempts=[dict(id="A.1", error=error)])
        run = dict(state="active", id="run", mode="auto", dispatch="ready", tasks={"A": task})
        with patch("se_agent.outcome.executors.for_run", return_value=Mock(execution_backend="test")), \
                patch.object(recovery, "_diagnose") as diagnose, \
                patch.object(recovery.decisions, "pause_if_waiting"):
            run["tasks"]["B"] = dict(task_id="B", state="running")
            self.assertFalse(recovery.advance(pipeline, {"id": "job"}, None, run, {}))
            run["tasks"]["B"]["state"] = "done"
            with self.assertRaisesRegex(Blocked, "A .*WebView2") as stop:
                recovery.advance(pipeline, {"id": "job"}, None, run, {})
            self.assertEqual(stop.exception.category, "desktop_runtime")
            pipeline.db.retry.assert_not_called()
            diagnose.assert_not_called()

    def test_receipt_binds_marker_and_does_not_substitute_for_a_verdict(self):
        raw = dict(marker="a", controls="ok", view="0x800700AA", path="ok", mutex="0x80070005")
        report = desktop_support.describe(json.dumps(raw), "a")
        self.assertTrue(report["limited"])
        self.assertFalse(report["ok"])
        with self.assertRaises(ValueError):
            desktop_support.describe(json.dumps(raw), "b")
        with self.assertRaises(ValueError):
            desktop_support.describe(json.dumps(dict(raw, view="arbitrary output")), "a")
        failed = dict(status="failed", execution="windows-isolated-desktop", failure_stage="command",
                      spec={"kind":"entry", "desktop":"isolated"})
        env = {"desktop_runtime": report}
        for change in (dict(status="passed"), dict(execution="not_started"), dict(failure_stage="expectation"),
                       dict(spec={"network":"offline"}), dict(execution="windows-restricted")):
            item = dict(failed, **change)
            desktop_support.explain(item, env)
            self.assertNotIn("hint", item)
            self.assertNotIn("environment_note", item)
        item = dict(failed, hint="original")
        desktop_support.explain(item, env)
        self.assertEqual(item["hint"], "original")
        self.assertIn("0x800700AA", item["environment_note"])
        desktop_support.explain(failed, env)
        self.assertEqual(failed["status"], "failed")
        self.assertIn("独立桌面", failed["hint"])

    def test_optional_diagnostic_keeps_normal_work_available(self):
        from se_agent.studio import doctor
        info = dict(label="独立桌面与窗口组件", ok=False, optional=True, limited=True, detail="sample")
        with patch.object(doctor.desktop_support, "measure", return_value=info), \
                patch.object(doctor, "node_info", return_value=dict(ok=True)), \
                patch.object(doctor, "check_boundary", return_value=True), \
                patch.object(doctor, "run_check", return_value=dict(status="passed", browser={"engine":"edge"})):
            report = doctor.local_check()
        self.assertTrue(report["ready"], report)
        self.assertEqual(report["items"][-1], info)
