"""Regression for Node 22: loading a test file is not a registered test."""
from pathlib import Path
from subprocess import CompletedProcess
import unittest
from unittest.mock import patch

from se_agent.candidate_checks import run_check
from se_agent.worker import Worker


class NodeTapTest(unittest.TestCase):
    path = "tests/site.test.mjs"

    def record(self, names, *, native=False, exit_code=0):
        rows = ["TAP version 13"]
        for index, title in enumerate(names, 1):
            rows.extend([f"# Subtest: {title}", f"ok {index} - {title}", "  ---",
                         "  duration_ms: 39.33016", "  type: 'test'", "  ..."])
        rows.extend([f"1..{len(names)}", f"# tests {len(names)}", "# suites 0", f"# pass {len(names)}",
                     "# fail 0", "# cancelled 0", "# skipped 0", "# todo 0", "# duration_ms 50.927133"])
        command = ["node", "--test", self.path]
        result = CompletedProcess(command, exit_code, "\r\n".join(rows), "")
        with patch("subprocess.run", return_value=result):
            if native:
                return Worker._native_check(Path.cwd(), "unit_tests", self.path, command)
            return run_check(Path.cwd(), "image", "unit_tests", self.path, command)

    def test_file_load_without_registered_test_is_rejected(self):
        for native in (False, True):
            for name in (self.path, "/work/" + self.path, "./" + self.path, "tests\\site.test.mjs"):
                with self.subTest(native=native, name=name):
                    result = self.record([name], native=native)
                    self.assertEqual(result["status"], "failed")
                    self.assertEqual(result["exit_code"], 0)
                    self.assertIn("TAP version 13", result["detail"])

    def test_named_test_and_mixed_output_are_accepted(self):
        for names in (["温度换算"], ["index.html"], [self.path, "换算后输出结果"]):
            with self.subTest(names=names):
                self.assertEqual(self.record(names)["status"], "passed")

    def test_nonzero_exit_is_still_a_failure(self):
        self.assertEqual(self.record(["温度换算"], exit_code=1)["status"], "failed")
