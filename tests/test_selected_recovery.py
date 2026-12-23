import json
import unittest

import test_outcome_flow as flow

from se_agent.outcome import landmarks, resume
from se_agent.outcome.protocol import dump


class SelectedRecovery(unittest.TestCase):
    def test_new_brief_excludes_rejected_assumptions_but_keeps_counterexample(self):
        prior = dict(attempt="a", summary="discard", pending_diagnosis=12, strategy="discard",
                     last_results=[dict(status="failed", detail="actual != expected"),
                                   dict(status="passed", detail="expensive log")])
        brief = dump(resume.facts(prior, dict(strategy="discard", restored=["readme"])))
        self.assertIn("actual != expected", brief)
        self.assertNotIn("discard", brief)
        self.assertNotIn("expensive log", brief)
        self.assertIn("12", brief)
        self.assertEqual("discard", prior["strategy"])

    def test_automatic_repair_uses_selected_tree_and_current_evidence(self):
        f = flow.RealFlow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.stopped = []
        self.selected = None
        new_roots = []

        def implement(tid, path, context):
            if tid != "T3" or context["action"] == "merge":
                return
            if context["role"] == "steward":
                new_roots.append(path)
                self.assertNotEqual(self.stopped[-1], path)
                self.assertEqual("stable", (path / "feature").read_text())
                self.assertIn("保留用户筛选结果", dump(context))
                self.assertIn("missing route", dump(context))
                self.assertEqual([k for k, v in context.items() if "discard_old_hypothesis" in dump(v)], [])
                (path / "page.py").write_text("path='/booking'\n")
                return dict(summary="已保留筛选条件并修复路由", checks=[["python", "flow.py"]])
            self.stopped.append(path)
            (path / "feature").write_text("stable" if len(self.stopped) == 1 else "regression")
            (path / "flow.py").write_text("import page,service\nassert page.path in service.routes, "
                                         "'missing route'\nprint('booked')\n")
            return dict(summary="discard_old_hypothesis", strategy="discard_old_hypothesis",
                        checks=[["python", "flow.py"]])

        def diagnose(prompt):
            record = json.loads(prompt.splitlines()[-1])
            points = record["recovery_points"]
            self.assertGreaterEqual(len(points), 2)
            self.selected = points[-1]["id"]
            return dict(strategy="保留用户筛选结果，先恢复稳定实现，再对照实测变更请求地址",
                        recovery=dict(point=self.selected, fresh=True), target="T3", role="steward")

        f.cli.diagnosis, f.cli.fail = diagnose, implement
        job = f.wait(f.begin(), "completed", seconds=180)
        rid, pid = job["run_id"], job["project_id"]
        board = f.store.board
        self.assertEqual(1, len(new_roots))
        self.assertEqual("regression", (self.stopped[-1] / "feature").read_text())
        self.assertEqual("stable", (new_roots[0] / "feature").read_text())
        rows = board.journal(rid, "T3")
        event = next(x for x in rows if x["kind"] == "context_reset")
        self.assertEqual(self.selected, board.get(event["attempt"])["origin"]["point"])
        self.assertTrue(any("discard_old_hypothesis" in dump(x) for x in rows if x["seq"] < event["seq"]))
        self.assertTrue(any(x["kind"] == "verified" for x in rows if x["seq"] > event["seq"]))
        view = landmarks.preview(f.pipeline, pid, rid, "T3", point=self.selected, path="page.py")
        self.assertIn("/booking", view["diff"])
        self.assertFalse(view["approved_then"])
        self.assertTrue(view["same_inputs"])
