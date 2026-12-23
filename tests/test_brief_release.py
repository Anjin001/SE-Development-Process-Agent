"""Replay an existing scoped-repair fixture. The model is offline, execution is real."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

import test_outcome_flow as flow
from test_scoped_checks import configure
from se_agent.studio import brief_strategy as strategy


class BriefRelease(unittest.TestCase):
    def replay(self, arm):
        case = flow.RealFlow()
        try:
            case.setUp()
            team = case.cli
            team.supports_references = team.supports_repair_briefs = True
            configure(team)
            normal = team.run
            seen = []

            def scripted(prompt, *args, **kwargs):
                if flow.task_request(prompt).get("action") == "rebrief":
                    seen.append(prompt)
                    return "核对展示入口读取的数值。保留已得到实测的整数计算逻辑。"
                return normal(prompt, *args, **kwargs)

            team.run = scripted
            request = case.pipeline.start("用户预约设备并查看结果", dict(
                goal_only=True, mode="real", gates=["spec"], engine="outcome", parallel=1,
                delivery_directory=str(case.home / "delivery"),
            ))
            key = request["id"]
            ready = case.wait(key, "gate")
            self.assertEqual(ready["gate"], "spec")
            pid = ready["project_id"]
            strategy.choose(case.store, pid, dict(strategy=arm, revision=0))
            case.pipeline.chat(key, "确认方案", "continue", confirmation=ready["confirmation"])
            job = case.wait(key, "completed", seconds=150)
            self.assertEqual(strategy.view(case.store, pid, job["run_id"])["active"], arm)
            self.assertTrue(seen)
            self.assertTrue(all(p.startswith(strategy.GUIDES[arm]) for p in seen))
            rows = [json.loads(r[0]) for r in case.store.db.execute(
                "SELECT body FROM outcome_journal WHERE run=? AND kind='check' ORDER BY seq", (job["run_id"],)
            )]
            self.assertTrue(any(x.get("status") == "failed" for x in rows))
            self.assertEqual(rows[-1]["status"], "passed")
            # An independent consumer reads only the delivered files. Expected
            # output is not taken from the last stdout, a review, or the worker.
            with TemporaryDirectory() as tmp, ZipFile(Path(job["delivery"]["release_directory"]) / "source.zip") as z:
                payload = {n: z.read(n) for n in ("value.py", "show.py", "view")}
                for name, data in payload.items():
                    (Path(tmp) / name).write_bytes(data)
                output = subprocess.check_output([sys.executable, "-B", "view"], cwd=tmp, timeout=20)
                self.assertEqual(output.strip(), b"10000000000000001")
            return payload, job["resource_usage"]["calls"]
        finally:
            case.doCleanups()

    def test_each_version_is_actually_sent_and_can_reach_a_checked_release(self):
        first, used = self.replay(strategy.BASE)
        second, spent = self.replay(strategy.CANDIDATE)
        self.assertEqual(first, second)
        self.assertGreater(used, 0)
        self.assertGreater(spent, 0)
