"""Regression for multi-line evidence from a clean checkout of a project."""

import tempfile
import unittest
from pathlib import Path

from se_agent.outcome.execution import normalize_checks, regression_checks
from se_agent.outcome.runner import run_check, verify_output


class OutputExpectations(unittest.TestCase):
    def test_all_literals_are_required_even_when_the_process_exits_successfully(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            root = base / "source"
            root.mkdir()
            (root / "report.py").write_text("print('汇总\\ntests 24\\npass 24\\nfail 0')\n", encoding="utf8")
            spec = {"argv": ["python", "report.py"], "expect": ["fail 0", "tests 24", "pass 24"]}
            (strong,) = normalize_checks({"checks": [spec]})
            result = run_check(root, strong, base / "all")
            self.assertEqual("passed", result["status"], result["detail"])
            self.assertEqual(spec["expect"], result["spec"]["expect"])
            weak = dict(strong, expect="tests 24")
            self.assertIn(strong, regression_checks([weak], [strong]))
            missing = dict(strong, expect=["tests 24", "pass 25", "fail 0", "新断言"])
            no = run_check(root, missing, base / "partial")
            self.assertEqual(0, no["exit_code"])
            self.assertEqual("failed", no["status"])
            failure = no["detail"].split("输出未包含预期内容")[-1]
            self.assertIn("pass 25", failure)
            self.assertIn("新断言", failure)
            self.assertNotIn("tests 24", failure)
            bad = dict(strong, argv=["python", "-c", "print('fail 0');exit(1)"], expect=["fail 0"])
            self.assertEqual("failed", run_check(root, bad, base / "error")["status"])

    def test_output_literals_do_not_turn_into_patterns_or_empty_checks(self):
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "output.log"
            log.write_bytes(b"ready\r\nall good")
            verify_output(log, "ready\nall good")
            verify_output(log, ["ready\nall", "good"])
            for bad in ("r.*dy", ["absent"], [None], [""], ["ready", 42], {"contains": "ready"}, True):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    verify_output(log, bad)
