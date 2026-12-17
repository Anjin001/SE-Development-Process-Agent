"""Windows launcher resolution and truthful optional tool capabilities."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from se_agent.outcome.protocol import Blocked
from se_agent.outcome.runner import run_check


class RuntimeFeedback(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.project = self.base / "作品 & 演示"
        self.project.mkdir()

    @unittest.skipUnless(os.name == "nt", "Tests native Windows launchers")
    def test_local_batch_runs_from_project_by_name_and_rejects_unsafe_inputs(self):
        (self.project / "launch-local.cmd").write_bytes(b"@echo off\r\n@echo project-ok %1\r\n")
        (self.project / "启动 应用.bat").write_bytes((self.project / "launch-local.cmd").read_bytes())
        for n, relative in enumerate(["launch-local.cmd", "./launch-local.cmd", "启动 应用.bat"]):
            result = run_check(
                self.project, dict(argv=[relative, "done"], expect="project-ok done"), self.base / str(n)
            )
            self.assertEqual("passed", result["status"], result["detail"])
        with self.assertRaises(Blocked):
            run_check(self.project, ["launch-local.cmd", "value & echo ignored"], self.base / "reject")
        with self.assertRaises(Blocked):
            run_check(self.project, ["../launch-local.cmd"], self.base / "outside")
        self.assertFalse((self.base / "unexpected").exists())

    @unittest.skipUnless(
        os.name == "nt" and os.getenv("SE_AGENT_CLI_UI_TEST"), "Uses Edge and a Windows batch file"
    )
    def test_project_batch_is_a_real_browser_entry(self):
        (self.project / "start.bat").write_bytes(
            b"@echo off\r\npython -m http.server %PORT% --bind 127.0.0.1\r\n"
        )
        (self.project / "index.html").write_text("<h1>Ready for user</h1>", "utf8")
        spec = dict(
            kind="browser",
            argv=["start.bat"],
            steps=[dict(action="contains", selector="h1", value="Ready for user")],
        )
        result = run_check(self.project, spec, self.base / "proof")
        self.assertEqual("passed", result["status"], result["detail"])
        self.assertEqual(1, result["browser"]["steps_done"])

    def test_permission_denied_does_not_become_a_success_or_hide_original_output(self):
        (self.project / "test.py").write_text(
            "print('Error: spawnSync git EPERM')\nraise SystemExit(1)\n", "utf8"
        )
        result = run_check(self.project, ["python", "test.py"], self.base / "command")
        self.assertEqual("failed", result["status"])
        self.assertEqual(1, result["exit_code"])
        self.assertIn("spawnSync git EPERM", result["detail"])
        self.assertIn("子进程", result["hint"])
        self.assertIn("git", result["hint"])
        self.assertNotIn("子进程", (self.base / "command" / "output.log").read_text("utf8"))
        (self.project / "test.py").write_text("print('past error: spawnSync git EPERM')\n", "utf8")
        result = run_check(self.project, ["python", "test.py"], self.base / "passed")
        self.assertEqual("passed", result["status"])
        self.assertNotIn("hint", result)

    @unittest.skipUnless(shutil.which("node"), "Node.js not installed")
    def test_probe_reports_both_direct_execution_and_nested_output(self):
        from se_agent.outcome.runtime_notes import node_info

        info = node_info(self.base)
        self.assertTrue(info["ok"], info)
        self.assertTrue(info["optional"])
        self.assertTrue(info["inherited"], info)
        self.assertEqual(not info["capture"], info["limited"])
        if info["limited"]:
            self.assertIn("输出", info["detail"])
            self.assertIn("子进程", info["guidance"])
        else:
            self.assertNotIn("guidance", info)
        self.assertNotIn(str(self.base), json.dumps(info, ensure_ascii=False))

    def test_only_measured_runtime_problems_and_safe_verified_examples_cross_a_step(self):
        from se_agent.outcome import runtime_notes as notes
        from se_agent.outcome.replay import operation

        spec = dict(kind="inspect", argv=["tool", "--suite", "test/*.case"])
        failed = dict(status="failed", spec=spec, operation=operation(spec), hint="当前环境拒绝捕获输出",
                      finished=1, check_id="failure")
        receipt = dict(status="passed", spec=dict(kind="test", argv=["tool", "test/a.case"]),
                       check_id="run", commit_sha="commit", test_inputs={"test/a.case": "hash"},
                       tool="workbench", kind="test")
        secret = dict(receipt, spec=dict(kind="test", argv=["tool", "test/a.case", "--key", "private"]))
        other = dict(receipt, spec=dict(kind="test", argv=["other", "test/a.case"]))
        history = notes.update([], "T1", [failed], [secret, other, dict(receipt, tool="cli"), receipt])
        self.assertNotIn("private", str(history))
        self.assertEqual(notes.briefing(history), [dict(task="T1", tried="tool --suite",
                         observed=failed["hint"], passed_examples=["tool test/a.case"])])
        self.assertEqual(history[0]["passed"][0]["check"], "run")
        self.assertFalse(notes.update([], "T1", [dict(failed, hint="")], [receipt]))
        self.assertFalse(notes.update(history, "T2", [dict(failed, finished=3, status="passed"), failed], []))
        self.assertFalse(notes.update(history, "T2", [], [dict(receipt, spec=dict(spec, kind="test"))]))

    def test_missing_optional_node_is_not_a_gate(self):
        from unittest.mock import patch

        from se_agent.outcome.runtime_notes import node_info

        with patch("se_agent.outcome.runtime_notes.shutil.which", return_value=None):
            info = node_info(self.base)
        self.assertFalse(info["ok"])
        self.assertTrue(info["optional"])
        self.assertNotIn("guidance", info)

    def test_measured_limitation_reaches_the_writer_without_stopping_delivery(self):
        from unittest.mock import patch

        import test_outcome_flow as flow

        f = flow.RealFlow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        seen = []

        def observe(tid, folder, payload):
            seen.append(payload)

        f.cli.fail = observe
        # Keep the production readiness check; inject a measured terminal note only.
        from se_agent.outcome import planning

        original = planning.require_tools

        def report(*args, **kwargs):
            return dict(original(*args, **kwargs), node_runtime={"guidance": "不同输出方式的实测限制"})

        with patch.object(planning, "require_tools", report):
            f.wait(f.begin(), "completed")
        self.assertTrue(seen)
        self.assertIn("不同输出方式的实测限制", seen[0]["runtime_note"])
