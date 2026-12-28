"""The planner writes assignments. The transport proves identity, revisions and access."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from se_agent.outcome import references
from se_agent.outcome.instructions import TRANSPORT
from se_agent.outcome.planning import normalize
from se_agent.outcome.protocol import digest
from se_agent.studio import assignment
from se_agent.studio.briefing import Reading


class DispatchEnvelope(unittest.TestCase):
    def setUp(self):
        self.design = dict(tasks=[
            dict(id="reader", title="读入记录", brief="读本地记录。"),
            dict(id="printer", title="输出清单", brief="沿用 reader 的记录，按现行模板输出清单。",
                 tests="比较金额与原始单据", acceptance="清单完整", depends_on=["reader"]),
        ], integration_brief="合入清单并联调。", acceptance_brief="从预览核对第一份单据。")
        self.tasks = normalize(self.design, dict(items=[dict(id="R1")]), dict(decisions=[]))
        self.policy = dict(task_briefs=assignment.capture(self.design, self.tasks))
        self.task = self.tasks[1]
        self.source = dict(task_id="T1", output_id="OUT-01", version=9, commit_sha="deadbeef")
        self.cli = SimpleNamespace(supports_references=True)
        self.reader = Reading(self.cli)
        self.reader.board = object()
        self.reader.assignment = assignment.prepare(self.policy, self.task)
        self.common = dict(action="implement", task=self.task, role="develop",
                           instructions=["仅处理当前月份。"], confirmed={"goal": "整份企划" * 300})
        self.details = dict(inputs=[self.source], blackboard={"tasks": self.tasks})
        self.docs = {"technology": "真实接口" * 400, "product": "产品需求" * 600}

    def render(self):
        message, meta = self.reader.dispatch_prompt(TRANSPORT, self.common, self.details, self.docs)
        self.assertEqual(len(message), meta["inline_chars"])
        return message, json.loads(message.splitlines()[-1])

    def test_real_dependency_matches_planner_alias_and_actual_receipt(self):
        text, sent = self.render()
        self.assertTrue(text.startswith(self.design["tasks"][1]["brief"] + "\n"))
        self.assertEqual([dict(self.source, title="读入记录", planner_id="reader")], sent["inputs"])
        self.assertNotIn("整份企划", text)
        self.assertNotIn("真实接口", text)
        self.assertEqual(self.docs["technology"], self.reader.sources["technology"])
        self.assertEqual(sent["instructions"], self.common["instructions"])
        self.assertEqual(self.design["integration_brief"], self.policy["task_briefs"]["T3"]["text"])
        self.assertEqual(self.design["acceptance_brief"], self.policy["task_briefs"]["T4"]["text"])
        self.assertNotIn("打包", text)
        self.assertFalse(references.authored())
        with self.reader.attached(None):
            self.assertTrue(references.authored())
            self.assertEqual(self.docs["technology"], references.current()["technology"])
            with references.attached({}):
                self.assertFalse(references.authored())
            self.assertTrue(references.authored())
        self.assertFalse(references.authored())

    def test_changed_scope_drops_unverified_alias_and_superseded_brief(self):
        self.task["title"] = "改为外部导入"
        self.reader.assignment = assignment.prepare(self.policy, self.task)
        text, sent = self.render()
        self.assertNotIn("planner_id", sent["inputs"][0])
        self.assertNotIn(self.design["tasks"][1]["brief"], text)
        self.assertEqual("task", self.reader.assignment["origin"])

    def test_selected_choices_and_assigned_samples_are_in_the_message(self):
        choices = [dict(id="d1", choice="页眉"), dict(id="d2", choice="页码"), dict(id="d3", choice="另一节点专用")]
        self.reader.assignment.update(reading=dict(shared=["d1"], assigned=["d2"], revision=digest(choices)))
        self.common["confirmed"]["decisions"] = choices
        self.common["samples"] = [dict(id="s1", text="打印清单")]
        text, sent = self.render()
        self.assertEqual(choices[:2], sent["selected_decisions"])
        self.assertNotIn("另一节点专用", text)
        self.assertEqual(self.common["samples"], sent["samples"])
        self.assertIn("另一节点专用", self.reader.sources["confirmed"])

    def test_missing_index_keeps_files_and_missing_reason(self):
        self.common["design_context"] = dict(visual_anchor="one.png", primary_number=1,
            reference_issues=["未找到第三份参考"], ready_images=2, expected_images=3,
            supporting_views=[dict(number=2, image="two.png")], approved_views={"approved": "front.png"})
        _, sent = self.render()
        self.assertEqual(self.common["design_context"], sent["design_context"])
        self.common["design_context"]["reference_index"] = "pinned.json"
        _, sent = self.render()
        self.assertEqual("pinned.json", sent["design_context"]["reference_index"])
        self.assertNotIn("supporting_views", sent["design_context"])
        self.assertIn("two.png", self.reader.sources["design_context"])

    def test_offline_cli_stdin_matches_the_logged_dispatch_for_both_transports(self):
        from se_agent.codebuddy_runtime import CodeBuddy, cli_node
        from se_agent.codex_runtime import Codex
        from se_agent.outcome import sourcing
        # The real transports and tool sessions are used. Only the executable is
        # replaced with a local stdin echo, with no API or credentials needed.
        program = """
import sys,json,hashlib
packet=sys.stdin.buffer.read().decode("utf8").replace("\\r\\n","\\n")
codex=sys.argv[-1]=="codex"
message=packet if codex else json.loads(packet)["message"]["content"]
result=hashlib.sha256(message.encode("utf8")).hexdigest()
if codex:
    print(json.dumps(dict(type="item.completed",item=dict(type="agent_message",text=result))))
    print(json.dumps(dict(type="turn.completed")))
else:
    print(json.dumps(dict(type="result", result=result)))
"""
        import hashlib
        dispatch, _ = self.render()
        access = SimpleNamespace(access=lambda *a, **kw: dict(mode="local", writer=True), collect=lambda folder: None)
        for runner, key in [(Codex, "codex"), (CodeBuddy, "buddycn")]:
            with self.subTest(key=key), TemporaryDirectory() as tmp:
                root = Path(tmp)
                cli = runner(str(root / "events.sqlite3"), str(root / (key + ".cmd")))
                argv = [sys.executable, "-B", "-X", "utf8", "-c", program, key]
                with (patch.object(cli, "_arguments", return_value=(argv, sys.executable)),
                      patch.object(sourcing, "current", return_value=access),
                      patch.object(sourcing, "references", return_value=""),
                      cli_node("task", "sample-run", "A"), self.reader.attached(None)):
                    received = cli.run(dispatch, mode="craft", workdir=root)
                    self.assertEqual(hashlib.sha256(dispatch.encode("utf8")).hexdigest(), received)

    def test_sketch_is_available_on_demand_without_sending_the_markup(self):
        self.docs["interface"] = '<section id="add" data-page="清单" data-note="填写用途">登记</section>'
        text, sent = self.render()
        self.assertNotIn("<section", text)
        self.assertIn("interface", sent["available_sources"])
        self.assertEqual(references.read(self.reader.sources, {"source": "interface"})["text"],
                         self.docs["interface"])

    def test_no_lookup_preserves_the_current_document_names_and_contents(self):
        self.reader.enabled = False
        self.docs["interface"] = '<section id="add" data-page="清单" data-note="填写用途">登记</section>'
        text, sent = self.render()
        self.assertEqual(sent["implementation_plan"], self.docs["technology"])
        self.assertEqual(sent["product_proposal"], self.docs["product"])
        self.assertIn("填写用途", sent["interface_preview"])
        self.assertNotIn("<section", text)
        self.assertNotIn("project_reference", text)

    def test_retest_suggestion_is_evidence_and_never_a_planner_instruction(self):
        self.common["action"] = "repair"
        self.reader.assignment["repair"] = dict(source="verification", text="采样第二批")
        self.details["feedback"] = "未覆盖第二批"
        text, sent = self.render()
        self.assertNotIn("采样第二批", text.splitlines()[0])
        self.assertEqual("采样第二批", sent["verification_suggestion"])
        self.assertIn("第二批", sent["feedback"])
