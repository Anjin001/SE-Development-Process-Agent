"""Ordinary and arbitrated repairs must share one durable per-task budget."""
from threading import RLock
import unittest
from unittest.mock import patch

from se_agent.contracts import InvalidState
from se_agent.steward_pipeline import MAX_DEVELOPMENT_RETRIES, StewardPipeline
from se_agent.store import Store
from se_agent.worker import Worker
from se_agent.workspace import ProjectReviews, Workspace


class StewardRetryBudgetTest(unittest.TestCase):
    def setUp(self):
        self.db = Store()
        self.addCleanup(self.db.close)
        self.workspace = Workspace(self.db, ProjectReviews(self.db), Worker(mode="mock"))
        self.addCleanup(self.workspace.dispatch.close)
        self.pipeline = StewardPipeline(self.workspace, lambda: None, RLock())
        with patch.object(self.pipeline, "_spawn"):
            self.key = self.pipeline.start("验证静态网页。", {})["id"]
        self.pipeline._update(self.key, project_id="project", run_id="run", stage="develop",
                              retries={"T2": 2})
        self.task = {"state": "failed", "attempts": [{"id": "T2.3"}]}
        self.run = {"state": "active", "mode": "auto", "dispatch": "active",
                    "tasks": {"T1": {"state": "done"}, "T2": self.task}}
        self.issue = {"id": 1, "source": "T2", "attempt_id": "T2.3",
                      "decision": {"outcome": "keep", "diagnosis": "test", "reason": "修复测试替身"}}

    def test_credit_exhaustion_does_not_retry_groups(self):
        from se_agent.agent_client import AgentError
        self.pipeline._update(self.key, stage="race", run_id=None, status="running")
        with patch.object(self.pipeline, "_advance", side_effect=AgentError(
                "A 组：Codex 执行失败（1）Your workspace is out of credits.")) as call:
            self.pipeline._background(self.key)
        call.assert_called_once()
        row=self.pipeline._read(self.key)
        self.assertEqual(row["failure"]["failure_code"],"PROVIDER_CREDITS_EXHAUSTED")
        self.assertFalse(row.get("stage_retries"))

    def test_varying_evidence_stops_before_more_model_calls_and_keeps_final_issue(self):
        issues = []

        def report(run, body, **kwargs):
            issues.append(dict(body, id=len(issues) + 1))

        def coordinate(project, run, body, agent):
            issues[-1]["decision"] = self.issue["decision"]
            return {"issues": issues}

        def retry(*args, **kwargs):
            self.task["state"] = "ready"

        with (patch.object(self.db, "snapshot", return_value=self.run),
              patch.object(self.db.arbitration, "report", side_effect=report),
              patch.object(self.db.arbitration, "read", return_value={"issues": issues}),
              patch.object(self.workspace, "coordinate", side_effect=coordinate) as model,
              patch.object(self.db, "retry", side_effect=retry) as queue):
            # Two ordinary retries were already consumed. Each TAP duration is different.
            for number in range(3, MAX_DEVELOPMENT_RETRIES + 2):
                attempt = f"T2.{number}"
                self.task.update(state="failed", attempts=[{"id": attempt}])
                evidence = f"not ok 1 - 交互失败\nduration_ms: {number}.39"
                failures = [{"task_id": "T2", "attempt_id": attempt, "diagnostic": evidence}]
                row = self.pipeline._read(self.key)
                if number <= MAX_DEVELOPMENT_RETRIES:
                    self.pipeline._pause_for_arbitration(row, failures, agent=object())
                else:
                    with self.assertRaises(InvalidState) as caught:
                        self.pipeline._pause_for_arbitration(row, failures, agent=object())
                    self.assertEqual(caught.exception.details["failure_code"], "ARBITRATION_REQUIRED")
                    self.assertIn("自动重试", str(caught.exception))
        self.assertEqual(model.call_count, MAX_DEVELOPMENT_RETRIES - 2)
        self.assertEqual(queue.call_count, model.call_count)
        self.assertEqual(self.pipeline._read(self.key)["retries"], {"T2": MAX_DEVELOPMENT_RETRIES})
        self.assertEqual(issues[-1]["evidence"], evidence)
        self.assertNotIn("decision", issues[-1])

    def test_transaction_rechecks_budget_but_explicit_action_can_continue(self):
        self.pipeline._update(self.key, retries={"T2": MAX_DEVELOPMENT_RETRIES})
        with (patch.object(self.db, "snapshot", return_value=self.run),
              patch.object(self.db, "retry") as queue):
            self.pipeline.continue_after_arbitration("project", "run", self.issue, automatic=True)
            queue.assert_not_called()
            self.pipeline.continue_after_arbitration("project", "run", self.issue)
            queue.assert_called_once_with("run", "T2", note="修复测试替身")
        self.assertEqual(self.pipeline._read(self.key)["retries"]["T2"], MAX_DEVELOPMENT_RETRIES)

    def test_stale_result_is_not_charged_and_upstream_repair_counts_against_source(self):
        stale = dict(self.issue, attempt_id="T2.2")
        upstream = dict(self.issue, decision=dict(self.issue["decision"], repair_task_id="T1"))
        with (patch.object(self.db, "snapshot", return_value=dict(self.run, plan_ref={"id": "P", "version": 1})),
              patch.object(self.db, "retry") as queue,
              patch.object(self.db, "plan_tasks", return_value=[{"id": "T2", "phase": "verification"}]),
              patch.object(self.db, "_return_upstream") as send_back):
            self.pipeline.continue_after_arbitration("project", "run", stale, automatic=True)
            queue.assert_not_called()
            self.assertEqual(self.pipeline._read(self.key)["retries"], {"T2": 2})
            self.pipeline.continue_after_arbitration("project", "run", upstream, automatic=True)
            send_back.assert_called_once()
        self.assertEqual(self.pipeline._read(self.key)["retries"], {"T2": 3})
