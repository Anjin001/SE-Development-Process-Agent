"""Regression for observed Windows Node TAP file loading, not a registered behavioral case."""
from pathlib import Path
from subprocess import CompletedProcess
import unittest
from unittest.mock import patch
from se_agent.candidate_checks import run_check
from se_agent.worker import Worker

WINDOWS_PLACEHOLDER_TAP = (
    'TAP version 13\r\n'
    '# Subtest: tests\\\\site.test.mjs\r\n'
    'ok 1 - tests\\\\site.test.mjs\r\n'
    '  ---\r\n'
    '  duration_ms: 56.4168\r\n'
    '  ...\r\n'
    '1..1\r\n'
    '# tests 1\r\n'
    '# suites 0\r\n'
    '# pass 1\r\n'
    '# fail 0\r\n'
    '# cancelled 0\r\n'
    '# skipped 0\r\n'
    '# todo 0\r\n'
    '# duration_ms 61.7807\r\n'
)

WINDOWS_HASH_PATH_PLACEHOLDER_TAP = (
    'TAP version 13\n'
    '# Subtest: tests with space\\\\section\\#report.test.mjs\n'
    'ok 1 - tests with space\\\\section\\#report.test.mjs\n'
    '  ---\n'
    '  duration_ms: 56.8492\n'
    '  ...\n'
    '1..1\n'
    '# tests 1\n'
    '# suites 0\n'
    '# pass 1\n'
    '# fail 0\n'
    '# cancelled 0\n'
    '# skipped 0\n'
    '# todo 0\n'
    '# duration_ms 63.0678\n'
)

GENUINE_FILENAME_LIKE_TAP = (
    'TAP version 13\n'
    '# Subtest: tests/archive/report.test.mjs\n'
    'ok 1 - tests/archive/report.test.mjs\n'
    '  ---\n'
    '  duration_ms: 0.5393\n'
    '  ...\n'
    '1..1\n'
    '# tests 1\n'
    '# suites 0\n'
    '# pass 1\n'
    '# fail 0\n'
    '# cancelled 0\n'
    '# skipped 0\n'
    '# todo 0\n'
    '# duration_ms 68.6147\n'
)

GENUINE_NESTED_EXACT_TITLE_TAP = (
    'TAP version 13\n'
    '# Subtest: arithmetic suite\n'
    '    # Subtest: tests\\\\registration.test.mjs\n'
    '    ok 1 - tests\\\\registration.test.mjs\n'
    '      ---\n'
    '      duration_ms: 0.4593\n'
    '      ...\n'
    '    1..1\n'
    'ok 1 - arithmetic suite\n'
    '  ---\n'
    '  duration_ms: 0.9865\n'
    "  type: 'suite'\n"
    '  ...\n'
    '1..1\n'
    '# tests 1\n'
    '# suites 1\n'
    '# pass 1\n'
    '# fail 0\n'
    '# cancelled 0\n'
    '# skipped 0\n'
    '# todo 0\n'
    '# duration_ms 69.4288\n'
)


class EscapedWindowsNodeTapEvidenceTest(unittest.TestCase):
    @staticmethod
    def results(raw, path):
        command = ["node", "--test", path]
        report = CompletedProcess(command, 0, raw, "")
        with patch("se_agent.worker.subprocess.run", return_value=report):
            native = Worker._native_check(Path.cwd(), "unit_tests", path, command)
        with patch("se_agent.candidate_checks._docker_cli", return_value="unused"), \
             patch("se_agent.candidate_checks._docker_call", return_value=report):
            adapter = run_check(Path.cwd(), "not-invoked", "unit_tests", path, command)
        return native, adapter

    def test_file_load_only_with_real_tap_escapes_is_not_evidence(self):
        for path, tap in (("tests/site.test.mjs", WINDOWS_PLACEHOLDER_TAP),
                           ("tests with space/section#report.test.mjs", WINDOWS_HASH_PATH_PLACEHOLDER_TAP)):
            with self.subTest(path=path):
                for result in self.results(tap, path):
                    self.assertEqual(result["status"], "failed")
                    self.assertEqual(result["exit_code"], 0)

    def test_genuine_filename_like_and_nested_exact_titles_still_pass(self):
        for tap in (GENUINE_FILENAME_LIKE_TAP, GENUINE_NESTED_EXACT_TITLE_TAP):
            with self.subTest(tap=tap):
                for result in self.results(tap, "tests/registration.test.mjs"):
                    self.assertEqual(result["status"], "passed")
