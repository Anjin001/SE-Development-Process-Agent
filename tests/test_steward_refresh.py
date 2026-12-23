"""A moving candidate warrants a fresh look, never reusing the old reply."""

import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

import test_outcome_flow as flow
from se_agent.outcome import steward


class StewardRefresh(unittest.TestCase):
    def test_new_candidate_is_read_again_before_a_single_dispatch(self):
        f = flow.RealFlow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def worker(tid, root, payload):
            if tid == "T3" and payload["action"] == "implement":
                (root / "current.py").write_text("version=0")
                entered.set()
                release.wait(50)

        f.cli.fail = worker
        key = f.begin()
        f.wait_entered(key, entered)
        job = f.pipeline.public(key)
        rid = job["run_id"]
        calls = f.store.board.info(rid)["calls"]
        stamp, original = steward._stamp, f.cli.run
        visited = []

        def moving(board, run, tid, task):
            value = stamp(board, run, tid, task)
            if tid != "T3":
                return value
            return (*value[:4], "%040x" % len(visited), *value[5:])

        def answer(prompt, workdir=None, mode="ask", **kwargs):
            if not prompt.startswith("# 项目主理人"):
                return original(prompt, workdir=workdir, mode=mode, **kwargs)
            request = json.loads(prompt.splitlines()[-1])
            count = len(visited)
            self.assertEqual((Path(workdir) / "current.py").read_text(), "version=" + str(count))
            self.assertEqual(bool(request.get("revision_update")), count in (1, 3))
            # First exchange changes twice. The second settles after a fresh read.
            if count < 3:
                visited.append(str(count))
                (f.cli.roots["T3"] / "current.py").write_text("version=" + str(count + 1))
            return json.dumps(dict(target="T3", instruction="基于现场版本 " + str(count)))

        f.cli.run = answer
        try:
            with patch.object(steward, "_stamp", side_effect=moving):
                result = f.pipeline.chat(key, "请修复 T3 的接口冲突")
                self.assertIn("未按过时", result["messages"][-1]["text"])
                self.assertFalse(f.store.board.entries(rid, "T3"))
                result = f.pipeline.chat(key, "再检查 T3 的当前接口并修复")
                self.assertIn("回执", result["messages"][-1]["text"])
            order, = f.store.board.entries(rid, "T3")
            self.assertEqual(order["payload"]["text"], "基于现场版本 3")
            self.assertEqual(f.store.board.info(rid)["calls"], calls + 4)
        finally:
            release.set()
        self.assertEqual(rid, f.wait(key, "completed")["run_id"])
