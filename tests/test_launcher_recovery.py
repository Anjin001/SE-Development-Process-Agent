"""Reproduce a desktop transport startup failure without touching a paid model."""

import json
import os
import subprocess
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_outcome_flow as flow

from se_agent.agent_client import AgentError
from se_agent.codebuddy_runtime import CodeBuddy
from se_agent.outcome import availability
from se_agent.outcome.protocol import Blocked, category
from se_agent.outcome.resources import ExecutionTime, active_window

LAUNCH_ERROR = "The resident agent service needs a product file before it can start."


class LauncherTransport(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.cli = CodeBuddy(self.root / "diagnostic.sqlite3", executable="buddycn.cmd")

    def wire(self, lines):
        code = (
            "import sys\nsys.stdin.read()\n"
            + "".join("print(" + repr(line) + ",flush=True)\n" for line in lines)
            + "sys.exit(1)"
        )
        args = ([sys.executable, "-u", "-c", code], sys.executable)
        events = []
        with patch.object(self.cli, "_arguments", return_value=args):
            return self.cli._execute(
                self.root, "hello", lambda *v: events.append(v), mode="ask", session=None, permissions=()
            )

    def test_only_diagnostics_before_the_stream_can_be_launcher_errors(self):
        with self.assertRaises(Blocked) as failure:
            self.wire([LAUNCH_ERROR])
        self.assertEqual(category(failure.exception), "service")
        self.assertIn("本地服务", str(failure.exception))
        for lines in ([json.dumps({"type": "assistant"}), LAUNCH_ERROR], ["not enough information"]):
            with self.assertRaisesRegex(AgentError, "stream-json"):
                self.wire(lines)
        end = json.dumps({"type": "result", "is_error": True, "result": "insufficient credits"})
        with self.assertRaises(AgentError) as quota:
            self.wire([LAUNCH_ERROR, end])
        self.assertEqual(category(quota.exception), "quota")

    def test_probe_does_not_supply_project_arguments_or_agent_credentials(self):
        with patch.dict(os.environ, SE_AGENT_API_KEY="never-send"), patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, stdout="CodeBuddy IDE CLI --help")
            self.assertTrue(self.cli.launcher_ready(5))
            args, kwargs = run.call_args
            self.assertIn("--help", str(args[0]))
            self.assertNotIn("stream-json", str(args[0]))
            self.assertNotIn("SE_AGENT_API_KEY", kwargs["env"])
            self.assertEqual(subprocess.DEVNULL, kwargs["stdin"])
            run.return_value = subprocess.CompletedProcess([], 0, stdout=LAUNCH_ERROR)
            self.assertFalse(self.cli.launcher_ready(5))
            run.side_effect = subprocess.TimeoutExpired("help", 5)
            self.assertFalse(self.cli.launcher_ready(5))
            self.cli.executable = Path("codebuddy")
            self.assertFalse(self.cli.launcher_ready(5))
            self.assertEqual(3, run.call_count)


class Reconnect(unittest.TestCase):
    def setUp(self):
        self.row = dict(
            id="job",
            status="running",
            phase=1,
            stage="confirm",
            planning_seconds=0,
            planning_calls=2,
            settings={"max_seconds": 200, "max_calls": 4},
        )
        clock = ExecutionTime()
        db = SimpleNamespace(board=SimpleNamespace(clock=clock), tx=nullcontext, _lock=nullcontext())
        self.pipeline = SimpleNamespace(
            db=db,
            _event=Mock(),
            _read=lambda key: self.row,
            _update=lambda key, **changes: self.row.update(changes),
        )
        self.cli = SimpleNamespace(launcher_ready=Mock())

    def test_positive_probe_required_with_cancellation_and_no_paid_retry(self):
        def pause(**kwargs):
            self.row.update(status="pausing")
            return False

        self.cli.launcher_ready.side_effect = pause
        self.assertFalse(availability.wait_for_launcher(self.pipeline, self.row.copy(), self.cli))
        self.assertEqual(1, self.cli.launcher_ready.call_count)
        self.assertIsNone(active_window())
        self.assertEqual(2, self.row["planning_calls"])
        self.assertGreaterEqual(self.row["planning_seconds"], 0)
        self.row["status"] = "running"
        self.row["planning_calls"] = 4
        with self.assertRaises(Blocked) as exhausted:
            availability.wait_for_launcher(self.pipeline, self.row.copy(), self.cli)
        self.assertEqual("budget", category(exhausted.exception))
        self.assertEqual(1, self.cli.launcher_ready.call_count)
        self.row.update(planning_calls=2, planning_seconds=202)
        with self.assertRaises(Blocked) as time_out:
            availability.wait_for_launcher(self.pipeline, self.row.copy(), self.cli)
        self.assertEqual("budget", category(time_out.exception))
        self.assertIsNone(active_window())

    def test_probe_backoff_does_not_use_unbounded_local_resources(self):
        moments = [0.0]

        def delay(s):
            moments[0] += s

        with (
            patch.object(availability, "monotonic", side_effect=lambda: moments[0]),
            patch.object(availability, "sleep", side_effect=delay),
        ):
            self.cli.launcher_ready.side_effect = [False, False, True]
            self.assertTrue(availability.wait_for_launcher(self.pipeline, self.row.copy(), self.cli))
            self.assertEqual(moments[0], 6)
            self.assertEqual(self.row["planning_calls"], 2)
            self.cli.launcher_ready.side_effect = None
            self.cli.launcher_ready.return_value = False
            with self.assertRaises(Blocked) as err:
                availability.wait_for_launcher(self.pipeline, self.row.copy(), self.cli)
            self.assertEqual("capability", category(err.exception))
            self.assertEqual(moments[0], 6 + 2 * availability.CLI_TIMEOUT_SECONDS)
            self.assertLess(self.cli.launcher_ready.call_count, 40)
            self.assertIsNone(active_window())


class LauncherFlow(unittest.TestCase):
    setUp = flow.RealFlow.setUp
    close_server = flow.RealFlow.close_server
    wait = flow.RealFlow.wait
    begin = flow.RealFlow.begin

    def test_recover_the_same_discussion_and_work_node_on_new_service_evidence(self):
        events = []
        original = self.cli.run

        def run(prompt, *args, **kwargs):
            if "按可独立验证" in prompt and "plan" not in events:
                events.append("plan")
                raise Blocked("service", "本机执行器未能启动")
            return original(prompt, *args, **kwargs)

        def interactive(tid, path, body):
            if tid == "T3" and "branch" not in events:
                events.append("branch")
                raise Blocked("service", "本机执行器未能启动")

        def ready(**kwargs):
            events.append("checked")
            return True

        self.cli.run = run
        self.cli.fail = interactive
        self.cli.launcher_ready = ready
        job = self.wait(self.begin(), "completed", seconds=170)
        self.assertEqual(["plan", "checked", "branch", "checked"], events)
        run = self.server.workspace.run(job["project_id"], job["run_id"])
        self.assertEqual(2, len(run["tasks"]["T3"]["attempts"]))
        self.assertEqual("completed", run["state"])
        self.assertTrue((Path(job["delivery"]["release_directory"]) / "source.zip").is_file())
