import os
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from se_agent.codebuddy_runtime import (
    CodeBuddy,
    CodeBuddyRecoveryRequired,
    _call_stopper,
    _cli_scratch,
    cli_node,
)
from se_agent.outcome.diagnostics import coordination_key, failure_key, remedy_key
from se_agent.outcome.protocol import Blocked, category
from se_agent.outcome.resources import ExecutionTime, active_window


class RetryHistory(unittest.TestCase):
    def test_account_change_is_not_quota_or_a_product_failure(self):
        error = "Session authentication changed. Resume the session before continuing."
        self.assertEqual("login", category(error))
        self.assertEqual("login", category(error + " Previous quota exceeded."))
        self.assertEqual("quota", category("insufficient credits"))

    def test_output_errors_need_no_top_level_message_and_revisions_matter(self):
        error = dict(
            code="OUTPUT_INVALID", problems=[{"message": "产物未生成", "details": {"paths": ["题卷.html"]}}]
        )
        original = dict(
            base="v1",
            inputs=[],
            candidate="id-a",
            tree="same",
            last_results=[
                dict(
                    check_id="c1",
                    status="failed",
                    spec={"argv": ["python", "check.py"]},
                    detail="expected 5, got 3 in 1.11 s",
                )
            ],
        )
        second = dict(
            original,
            candidate="id-b",
            last_results=[
                dict(original["last_results"][0], check_id="c2", detail="expected 5, got 3 in 8 s")
            ],
        )
        marker = failure_key(original, error)
        self.assertEqual(marker, failure_key(second, error))
        self.assertNotEqual(marker, failure_key(second, dict(error, problems=[{"message": "未提交源码"}])))
        self.assertNotEqual(marker, failure_key(dict(second, tree="changed"), error))
        second["last_results"][0]["detail"] = "expected 5, got 4 in 8 s"
        self.assertNotEqual(marker, failure_key(second, error))

    def test_aliases_and_fresh_dispatch_ids_do_not_create_new_solutions(self):
        d = dict(strategy="比较两侧路由", target="T1")
        a = remedy_key(d, "T1")
        self.assertEqual(a, remedy_key(dict(strategy=" 比较两侧路由\n", random_id=23, role="steward"), "T1"))
        self.assertNotEqual(a, remedy_key(dict(d, repair="检查后端"), "T1"))
        self.assertNotEqual(a, remedy_key(dict(d, depends_on=[]), "T1"))
        old = dict(owner="steward", request_id="id1", intent="repair", payload=dict(text="核对路由"))
        self.assertEqual(coordination_key([old]), coordination_key([old, dict(old, request_id="id2")]))
        self.assertNotEqual(
            coordination_key([old]), coordination_key([old, dict(old, owner="user", request_id="id2")])
        )


class ExecutionWindows(unittest.TestCase):
    def test_shared_limit_accounts_for_staggered_calls_and_other_runs(self):
        meter = ExecutionTime()
        with patch("se_agent.outcome.resources.monotonic", return_value=0) as clock:
            a = meter.begin("R", 90)
            left_a = active_window()
            clock.return_value = 20
            self.assertEqual(left_a(), 70)
            b = meter.begin("R", 90)
            self.assertEqual(active_window()(), 35)
            c = meter.begin("other", 18)
            clock.return_value = 25
            self.assertEqual(meter.elapsed("R"), 30)
            self.assertEqual(active_window()(), 13)
            self.assertEqual(meter.finish(c), 5)
            self.assertEqual(meter.finish(b), 5)
            self.assertEqual(left_a(), 60)
            meter.adjust("R", 10)
            self.assertEqual(left_a(), 70)
            clock.return_value = 95
            self.assertEqual(left_a(), 0)
            self.assertEqual(meter.finish(a), 95)
            self.assertIsNone(active_window())
            self.assertEqual(meter.elapsed("R"), 0)

    def test_real_concurrent_child_processes_are_stopped_at_the_shared_limit(self):
        meter = ExecutionTime()
        together = Barrier(2, timeout=10)
        with TemporaryDirectory() as temp:
            runtime = CodeBuddy(Path(temp) / "cli.db", sys.executable)

            def worker(tid):
                with cli_node("task", "RUN", tid):
                    slot = meter.begin("RUN", 3.6)
                    try:
                        together.wait()
                        with self.assertRaisesRegex(Blocked, "时间预算"):
                            runtime.run(tid)
                    finally:
                        duration = meter.finish(slot)
                return duration

            cmd = [sys.executable, "-u", "-c", "import time,sys; sys.stdin.readline(); time.sleep(12)"]
            with (
                patch.object(runtime, "_arguments", return_value=(cmd, sys.executable)),
                ThreadPoolExecutor(2) as t,
            ):
                times = list(t.map(worker, ("T1", "T2")))
            self.assertGreaterEqual(sum(times), 3.54)
            self.assertLess(sum(times), 6.9, times)
            self.assertFalse(runtime.active)
            self.assertEqual(meter.elapsed("RUN"), 0)

    def test_expired_stop_callback_cannot_address_a_different_call(self):
        process = object()
        with patch("se_agent.codebuddy_runtime._stop_owned_cli") as fallback:
            with _call_stopper(process, sys.executable) as stop:
                stop()
            stop()
            fallback.assert_called_once_with(process, sys.executable)

    @unittest.skipUnless(os.name == "nt", "Windows process groups")
    def test_stop_after_launcher_exits_closes_descendant_pipe_and_keeps_peer(self):
        # Spawn the child only after the caller has attached the group. The
        # launcher exits but the child keeps the CLI's output handle open.
        launch = (
            "import subprocess, sys\n"
            "sys.stdin.readline()\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(12)'], "
            "stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stdout)\n"
            "print('launched', p.pid, flush=True)\n"
        )
        wait = "import sys; sys.stdin.readline(); print('peer completed')"
        options = dict(stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       creationflags=subprocess.CREATE_NO_WINDOW, encoding="utf-8")
        with subprocess.Popen([sys.executable, "-u", "-c", wait], **options) as peer:
            try:
                with _call_stopper(peer, sys.executable) as expired:
                    pass
                with subprocess.Popen([sys.executable, "-u", "-c", launch], **options) as launcher:
                    with _call_stopper(launcher, sys.executable) as stop:
                        launcher.stdin.write("go\n")
                        launcher.stdin.flush()
                        self.assertEqual(launcher.wait(timeout=6), 0)
                        expired()
                        stop()
                        stop()
                        self.assertIn("launched", launcher.communicate(timeout=3)[0])
                self.assertIsNone(peer.poll())
                self.assertEqual(peer.communicate("go\n", timeout=4)[0].strip(), "peer completed")
            finally:
                if peer.poll() is None:
                    peer.kill()

    def test_late_temp_handle_does_not_mask_primary_error(self):
        with (
            patch("se_agent.codebuddy_runtime.TemporaryDirectory") as temporary,
            patch("se_agent.codebuddy_runtime.Thread") as bg,
        ):
            temporary.return_value.cleanup.side_effect = PermissionError("still open")
            messages = []
            with self.assertRaisesRegex(CodeBuddyRecoveryRequired, "超时"):
                with _cli_scratch(lambda *e: messages.append(e)):
                    raise CodeBuddyRecoveryRequired("调用超时")
            self.assertIn("临时目录", messages[0][1])
            bg.return_value.start.assert_called_once()
