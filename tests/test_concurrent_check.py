"""Exercise two real project commands. No real AI provider is involved."""
import copy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from se_agent.outcome import concurrent_check, evidence, execution, regression, runner
from se_agent.outcome.resources import ExecutionTime


HANDSHAKE = """
import sys, time
from pathlib import Path
me, other = sys.argv[1:]
Path(me + '.signal').touch()
start = time.monotonic()
while not Path(other + '.signal').exists():
    if time.monotonic() - start > 8:
        raise RuntimeError("no response")
    time.sleep(.02)
print(me + ' contacted ' + other)
"""


class CheckPair(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.tree = self.root / "tree"
        self.tree.mkdir()
        for name in ("left.py", "right.py"):
            (self.tree / name).write_text(HANDSHAKE, "utf8")
        self.side = dict(argv=["python", "right.py", "right", "left"], expect="right contacted left")
        self.spec = dict(kind="test", argv=["python", "left.py", "left", "right"],
                         expect="left contacted right", alongside=self.side, timeout_seconds=18)

    def check(self, **extra):
        spec, = execution.normalize_checks(dict(checks=[self.spec]))
        row = runner.run_check(self.tree, spec, self.root / "proof", **extra)
        return dict(row, tool="workbench", commit_sha="s")

    def test_two_measured_processes_need_both_receipts_and_peer_evidence(self):
        clock = ExecutionTime()

        class Clock:
            def begin(self, run):
                return clock.begin(run, 50)

            def charge(self, run, span):
                self.billed = clock.finish(span)

        account = Clock()
        row = self.check(accounting=(account, "r"))
        self.assertEqual(row["status"], "passed", row["detail"])
        self.assertGreater(account.billed, 0)
        self.assertEqual(clock.elapsed("r"), 0)
        pair = row["concurrent"]
        self.assertTrue(pair["observed_at"])
        self.assertEqual(pair["observation"], "windows-child" if os.name == "nt" else "process-poll")
        self.assertNotEqual(row["check_id"], pair["peer"]["check_id"])
        self.assertIn("right contacted left", (self.root / "proof" / pair["log"]).read_text("utf8"))
        self.assertEqual(set(evidence.test_inputs(self.tree, row["spec"])), {"left.py", "right.py"})
        task = dict(phase="development")
        self.assertFalse(evidence.missing_proof(task, {}, [row], "s"))
        for bad in (dict(row, files=[]), dict(row, concurrent={}), dict(row, exit_code=1),
                    dict(row, concurrent=dict(pair, observed_at=row["finished"] + 1)),
                    dict(row, check_id=pair["peer"]["check_id"]),
                    dict(row, concurrent=dict(pair, observed_at=None))):
            self.assertTrue(evidence.missing_proof(task, {}, [bad], "s"))
        forged = copy.deepcopy(row)
        forged["concurrent"]["peer"]["spec"]["argv"] = ["other"]
        self.assertTrue(evidence.missing_proof(task, {}, [forged], "s"))

    def test_consecutive_child_processes_cannot_pass_via_overlapping_launchers(self):
        first, second = self.root / "first", self.root / "second"
        first.write_text("116444736000000000 116444736010000000")
        second.write_text("116444736010000000 116444736020000000")
        check = lambda: concurrent_check._child_overlap([first, second])
        self.assertIsNone(check())
        second.write_text("116444736005000000 116444736020000000")
        self.assertEqual(check(), .5)
        second.unlink()
        self.assertIsNone(check())

    def test_short_repair_keeps_a_build_only_named_by_the_peer(self):
        self.side.update(argv=["python", "probe.py", "result.bin"], cwd="out")
        pair, = execution.normalize_checks(dict(checks=[self.spec]))
        build = dict(kind="test", argv=["build"], produces=["out/result.bin"])
        batch = regression.selection([build, pair], [pair], [], allow_defer=True, intermediate=True)
        self.assertEqual(batch, [build, pair])

    def test_overlap_alone_does_not_satisfy_a_product_assertion(self):
        self.side["expect"] = "different required behavior"
        row = self.check()
        self.assertTrue(row["concurrent"]["observed_at"])
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["concurrent"]["peer"]["failure_stage"], "expectation")

    def test_two_successful_processes_without_observed_overlap_do_not_pass(self):
        with patch.object(concurrent_check.Observation, "started", lambda *_: None):
            row = self.check()
        self.assertEqual(row["concurrent"]["peer"]["status"], "passed")
        self.assertEqual(row["status"], "failed")
        self.assertIn("未观察到", row["detail"])

    def test_invalid_command_releases_the_other_waiter_before_launch(self):
        self.side["argv"] = ["python", "../other.py"]
        start = time.monotonic()
        with self.assertRaisesRegex(runner.Blocked, "项目内路径"):
            self.check()
        self.assertLess(time.monotonic() - start, 15)
        self.assertFalse((self.tree / "left.signal").exists())

    def test_missing_tool_is_identified_and_does_not_start_the_first_command(self):
        self.side["argv"] = ["se_no_such_local_tool_69f4"]
        row = self.check()
        self.assertFalse((self.tree / "left.signal").exists())
        self.assertEqual(row["execution"], "not_started")
        self.assertEqual(row["concurrent"]["peer"]["failure_stage"], "environment")
        self.assertFalse(row["concurrent"]["observed_at"])
        self.assertEqual(row["status"], "failed")

    def test_shared_environment_keeps_restrictions_and_cannot_recurse(self):
        self.spec.update(network="offline", desktop="isolated")
        spec, = execution.normalize_checks(dict(checks=[self.spec]))
        self.assertEqual(spec["alongside"]["network"], "offline")
        self.assertEqual(spec["alongside"]["desktop"], "isolated")
        with self.assertRaises(ValueError):
            execution.normalize_checks(dict(checks=[dict(self.spec, alongside=self.spec)]))

    @unittest.skipUnless(os.name == "nt" and os.getenv("SE_AGENT_CLI_UI_TEST"), "Windows integration")
    def test_restricted_and_offline_commands_really_exchange_markers_in_one_snapshot(self):
        from se_agent.outcome.windows_child import packaged_runtime

        if not packaged_runtime():
            self.skipTest("requires a bundled runtime for the AppContainer")
        self.side["network"] = "offline"
        row = self.check()
        self.assertEqual(row["status"], "passed", row["detail"])
        self.assertEqual(row["execution"], "windows-restricted")
        self.assertEqual(row["concurrent"]["peer"]["network"]["mode"], "offline")
