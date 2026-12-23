import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from se_agent.agent_client import inspection_snapshot
from se_agent.outcome import desktop_support, regression
from se_agent.outcome.branches import git
from se_agent.outcome.execution import check_tree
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
