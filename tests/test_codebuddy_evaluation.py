"""R280: exact CodeBuddy scorecards and group-local evaluation recovery."""
from collections import Counter
from importlib.util import find_spec
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from se_agent.agent_client import AgentError, EvaluationFormatError
from se_agent.codebuddy_runtime import CodeBuddy, cli_node
from se_agent.framework_agents import run_codebuddy_review
from se_agent.synthesis import mock_agent
from se_agent.workbench import make_server
from se_agent.workspace import ProjectReviews
from test_synthesis import handoff


class CodeBuddyEvaluationFormatTest(TestCase):
    def test_only_one_exact_json_object_is_accepted_for_evaluate(self):
        with TemporaryDirectory() as folder:
            cli = CodeBuddy(Path(folder) / "nodes.sqlite3", executable=sys.executable)
            for invalid in (
                '{"reason":"raw "quote" breaks the string"}',
                'Summary before the answer.\n{"criteria":[]}',
                '```json\n{"criteria":[]}\n```',
                '{"criteria":[]} trailing prose',
                '{"criteria":[],"criteria":[1]}',
                '{"criteria":[NaN]}',
                '[{"criteria":[]}]',
            ):
                with self.subTest(invalid=invalid), patch.object(cli, "run", return_value=invalid):
                    with self.assertRaises(EvaluationFormatError):
                        cli._call_json("evaluate", {})
            good = {"draft_id": "A", "criteria": [{"reason": 'A "quoted" example'}]}
            with patch.object(cli, "run", return_value=json.dumps(good)):
                self.assertEqual(cli._call_json("evaluate", {}), good)


HAS_FRAMEWORKS = all(find_spec(name) is not None for name in ("autogen_agentchat", "langgraph"))


class CodeBuddyEvaluationWorkbenchTest(TestCase):
    def setUp(self):
        if not HAS_FRAMEWORKS:
            self.skipTest("requires installed CodeBuddy Workbench frameworks")
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"SE_AGENT_CODEBUDDY_EXECUTABLE": sys.executable}))
        self.app = self.enterContext(make_server(0, str(Path(folder) / "workbench.sqlite3"), codebuddy=True))
        self.addCleanup(self.app.workspace.database.close)
        self.addCleanup(self.app.workspace.dispatch.close)
        self.runtime = self.app.codebuddy
        self.project = self.app.store.create(handoff())["id"]
        self.groups = [d["id"] for d in self.app.store.get(self.project)["drafts"]]

    def test_autogen_preserves_typed_transport_failure(self):
        original = AgentError("controlled downstream failure")
        with self.assertRaises(AgentError) as caught:
            run_codebuddy_review(lambda: (_ for _ in ()).throw(original))
        self.assertIs(caught.exception, original)

    def test_only_bad_group_retries_malformed_then_semantically_invalid_then_valid(self):
        calls = Counter()
        bad = self.groups[-1]
        progress = []

        def model(prompt, **kwargs):
            context = json.loads(prompt.split("\n\n当前输入：\n", 1)[1])
            group = context["draft"]["id"]
            calls[group] += 1
            result = mock_agent("evaluate", context)
            if group == bad:
                if calls[group] == 1:
                    return '{"reason":"raw "quote" breaks the string"}'
                if calls[group] == 2:
                    self.assertEqual(context["validation_error"]["path"], "evaluation.json")
                    result["criteria"][0]["claim_ids"] = []
                elif calls[group] == 3:
                    self.assertEqual(context["validation_error"]["path"], "evaluation.criteria[0].claim_ids")
            return json.dumps(result, ensure_ascii=False)

        with patch.object(self.runtime, "run", side_effect=model), cli_node("workflow", "synthetic-test", "evaluate"):
            result = self.app.store.change(self.project, "evaluate", {}, progress=lambda *e: progress.append(e), actor="steward")
        self.assertEqual([item["draft_id"] for item in result["evaluations"]], self.groups)
        self.assertEqual(calls, Counter({**dict.fromkeys(self.groups, 1), bad: 3}))
        self.assertEqual(sum("正在修正" in event[0] for event in progress), 2)

    def test_exhaustion_shows_group_error_and_resume_reuses_persisted_checkpoint(self):
        calls = Counter()
        broken = True
        bad = self.groups[0]

        def model(prompt, **kwargs):
            context = json.loads(prompt.split("\n\n当前输入：\n", 1)[1])
            group = context["draft"]["id"]
            calls[group] += 1
            if broken and group == bad:
                return '"SECRET-SENTINEL"\n{"not":"parseable"}'
            return json.dumps(mock_agent("evaluate", context))

        steward = self.app.steward
        with patch.object(self.runtime, "run", side_effect=model), patch.object(steward, "_spawn"):
            # Preserve the historical scorecard recovery contract. Native projects use
            # narrative reviews, tested via the offline transport in test_outcome_flow.
            started = steward.start(None, {'engine':'classic'}, self.project)
            job = started["id"]
            steward._background(job)
            failed = steward.public(job)
            self.assertEqual((failed["status"], failed["stage"], failed["project_id"]), ("failed", "evaluate", self.project))
            self.assertIn(f"{bad} 组评审", failed["error"])
            self.assertIn("已尝试 3 次", failed["error"])
            self.assertNotIn("内部错误", failed["error"])
            self.assertNotIn("SECRET-SENTINEL", failed["error"])
            self.assertEqual(calls, Counter({**dict.fromkeys(self.groups, 1), bad: 3}))

            loaded = ProjectReviews(self.app.workspace.database, self.runtime).get(self.project)
            self.assertEqual(loaded["evaluations"], [])
            self.assertEqual([x["draft_id"] for x in loaded["evaluation_checkpoint"]], self.groups[1:])
            self.assertTrue(any("正在修正 evaluation.json" in x["title"] for x in failed["events"]))

            broken = False
            calls.clear()
            steward.chat(job, "重试", "retry")
            steward._advance_stage(job)
            resumed = steward.public(job)
            self.assertEqual((resumed["stage"], resumed["project_id"]), ("merge", self.project))
            self.assertEqual(calls, Counter({bad: 1}))
            result = self.app.store.get(self.project)
            self.assertNotIn("evaluation_checkpoint", result)
            self.assertEqual([x["draft_id"] for x in result["evaluations"]], self.groups)
