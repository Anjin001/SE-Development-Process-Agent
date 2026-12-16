"""R296 regression for native CLI text comparisons and diagnostic-only evidence."""
import json
from pathlib import Path
import subprocess
import sys
from unittest import TestCase
from unittest.mock import Mock, patch

from se_agent.cli_delivery_contract import (
    CLI_TEXT_TEST_GUIDE, CLI_VERIFICATION_PATH, CliContract, cli_conditions,
    cli_line_ending_hint,
)
from se_agent.worker import OutputContentError, Worker


class CliTextVerificationTest(TestCase):
    def test_real_binary_captures_and_only_crlf_normalization_cross_platform(self):
        fixture = "状态：成功\n预算：45.10\n余额：-0.01\n".encode("utf-8")
        windows = fixture.replace(b"\n", b"\r\n")

        def emit(payload):
            return subprocess.run(
                [sys.executable, "-B", "-c", "import sys; sys.stdout.buffer.write(bytes.fromhex(sys.argv[1]))",
                 payload.hex()], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10).stdout

        def compare_text_only(payload):
            # Example for generated tests, not a normalization in the product or worker.
            return payload.decode("utf-8").replace("\r\n", "\n")

        lf, crlf = emit(fixture), emit(windows)
        self.assertEqual(lf, fixture)
        self.assertEqual(crlf, windows)
        self.assertNotEqual(crlf, lf)  # Byte-exact acceptance remains byte-exact.
        self.assertEqual(compare_text_only(lf), compare_text_only(crlf))
        for bad in (
            windows.replace("预算：45.10\r\n".encode(), b""),
            windows + b"extra\r\n",
            b"\r\n".join(windows.split(b"\r\n")[1:3] + windows.split(b"\r\n")[0:1] + [b""]),
            windows.replace(b"45.10", b"45.11"),
            windows.replace(b"45.10", b"45.10 "),
            windows.removesuffix(b"\r\n"),
            windows.replace(b"\r\n", b"\r", 1),
        ):
            with self.subTest(bad=bad):
                self.assertNotEqual(compare_text_only(emit(bad)), compare_text_only(lf))

    def test_guidance_only_in_actual_verification_prompt_not_unchanged_plan(self):
        entry, verify = cli_conditions(CliContract(inputs=("argv",), outputs=("stdout",)))
        self.assertNotIn(CLI_TEXT_TEST_GUIDE, entry)
        self.assertNotIn(CLI_TEXT_TEST_GUIDE, verify)
        self.assertIn("原始 bytes", CLI_TEXT_TEST_GUIDE)
        self.assertIn("单独 CR", CLI_TEXT_TEST_GUIDE)
        native = Mock()
        native.run.return_value = "test fixture"
        worker = Worker(native_cli=native)
        for phase, path, want in (
            ("verification", CLI_VERIFICATION_PATH, True),
            ("development", CLI_VERIFICATION_PATH, False),
            ("verification", "tests/test_site.py", False),
        ):
            with self.subTest(phase=phase, path=path):
                task = {"id":"T3","phase":phase,"write_paths":[path],"outputs":[]}
                worker._run_codebuddy_artifacts(Path.cwd(), task, {"run_id":"R296-QA"}, {}, None)
                call = native.run.call_args
                prompt = json.loads(call.args[0])
                self.assertEqual(prompt.get("cli_text_test_guide"), CLI_TEXT_TEST_GUIDE if want else None)
                self.assertEqual(call.kwargs["mode"], "craft")
                self.assertNotIn("permissions", call.kwargs)

    def test_distinguishes_text_comparison_from_actual_change_or_byte_exact(self):
        a, b = "活动 A\n预算 45.10\n余额 -0.01", "活动 A\r\n预算 45.10\r\n余额 -0.01"
        self.assertIn("CRLF/LF", cli_line_ending_hint(f"AssertionError: {a!r} != {b!r}"))
        self.assertIn("CRLF/LF", cli_line_ending_hint(f"AssertionError: {a!r} not found in {'标题：报表' + chr(10) + b!r}"))
        for changed in (
            b.replace("45.10", "45.11"), b + "\r\n额外", b.replace("\r", "", 1).replace("\r\n", "\r", 1),
            "\r\n".join(reversed(b.split("\r\n"))), b.removesuffix("余额 -0.01"),
        ):
            self.assertEqual(cli_line_ending_hint(f"AssertionError: {a!r} != {changed!r}"), "")
        self.assertEqual(cli_line_ending_hint(f"AssertionError: {a.encode()!r} != {b.encode()!r}"), "")

    def test_shortened_unittest_diff_only_reports_a_clue(self):
        log = ("AssertionError: '记录[13 chars]束。\\r\\n金额[20 chars]尾' != '记录[13 chars]束。\\n金额[18 chars]尾'\n"
               "- 记录金额\n?       -\n+ 记录金额")
        self.assertIn("无法仅凭摘要确认", cli_line_ending_hint(log))
        first, minus, *rest = log.split("\n")
        self.assertEqual(cli_line_ending_hint(log), cli_line_ending_hint("\n".join([first, minus, "", *rest])))
        self.assertEqual(cli_line_ending_hint(log.replace("+ 记录金额", "+ 金额错误")), "")

    def test_worker_preserves_failure_exit_code_and_old_output(self):
        raw = "AssertionError: 'First\\nSecond' not found in 'First\\r\\nSecond'\nFAILED (failures=1)"
        with patch("se_agent.worker.subprocess.run", return_value=subprocess.CompletedProcess(
                args=[], returncode=1, stdout="", stderr=raw)):
            check = Worker._native_check(Path.cwd(), "unit_tests", CLI_VERIFICATION_PATH, ["python","-B"])
            other = Worker._native_check(Path.cwd(), "unit_tests", "tests/test_other.py", ["python","-B"])
        self.assertEqual((check["status"], check["exit_code"]), ("failed", 1))
        self.assertIn("原失败和退出码保留", check["detail"])
        self.assertTrue(check["detail"].endswith(raw))
        self.assertEqual(other["detail"], raw)
        seen = []
        with self.assertRaises(OutputContentError):
            Worker._record_check(check, seen)
        self.assertEqual(seen, [check])
