"""Dispatch should save attention without losing the user's words or the evidence."""

import copy
import json
import unittest
from types import SimpleNamespace

from se_agent.outcome import instructions, references
from se_agent.studio import assignment, obligations
from se_agent.outcome.planning import normalize
from se_agent.studio.briefing import Reading


def decision(key, choice=None):
    return dict(id=key, scope="如何处理" + key + "？", choice=choice or ("用户选择" + key),
                reason="为什么选择它" * 80, draft_ids=["A"], requirement_ids=["R1"])


class PromptViews(unittest.TestCase):
    def test_planner_dispatch_tracks_scope_and_only_the_targeted_steward_note(self):
        proposal = dict(tasks=[dict(id="clock", title="拖动指针", brief="接着已有时钟验证越界拖动。")],
                        integration_brief="联调时间轴", acceptance_brief="从成品测试")
        tasks = normalize(proposal, dict(items=[]), {})
        policy = dict(task_briefs=assignment.capture(proposal, tasks))
        self.assertEqual(policy["task_briefs"]["T3"]["text"], "从成品测试")
        focus = dict(id="T1.1", title="拖到开头")
        before = assignment.prepare(policy, tasks[0], step=focus)
        self.assertEqual(before["origin"], "planner")
        self.assertIn("越界拖动", before["message"])
        self.assertEqual(before, assignment.prepare(policy, tasks[0], step=dict(focus, state="failed")))
        note = dict(owner="steward", request_id="s", state="applied", intent="repair",
                    payload=dict(text="保留上次修复", subtask="T1.1"))
        entries = [note, dict(note, payload=dict(text="别的分支", subtask="T1.2"))]
        after = assignment.prepare(policy, tasks[0], entries=entries, step=focus)
        self.assertNotEqual(before["version"], after["version"])
        self.assertIn("保留上次修复", after["message"])
        self.assertNotIn("别的分支", after["message"])
        self.assertEqual(before, assignment.prepare(policy, tasks[0], entries=[dict(note, state="withdrawn")], step=focus))
        revised = assignment.prepare(policy, dict(tasks[0], completion_condition="改成选择时间范围"))
        self.assertEqual(revised["origin"], "task")
        self.assertNotIn("越界拖动", revised["message"])
        self.assertIn("resolutions", assignment.prepare(policy, tasks[0], resolutions=[dict(uid="confirmed")])["message"])
        reader = Reading(SimpleNamespace(supports_references=True))
        reader.assignment = after
        sent, _ = reader.task_prompt("guide", dict(action="implement"), dict(), {})
        self.assertIn("保留上次修复", sent)
        self.assertEqual(reader.selection["assignment"], after)

    def test_roles_and_inline_fallback(self):
        def guide(phase, **kwargs):
            return instructions.work(dict(phase=phase), browser=False, **kwargs)
        developer = guide("development", repairing=False, references=True)
        self.assertIn(instructions.DEVELOP, developer)
        self.assertNotIn(instructions.ACCEPT, developer)
        self.assertNotIn(instructions.TOOL_DETAILS, developer)
        self.assertIn(instructions.DELIVER, guide("integration", repairing=False, references=True))
        repair = guide("verification", repairing=True, references=False)
        self.assertIn(instructions.TOOL_DETAILS, repair)
        self.assertIn(instructions.REPAIR, repair)
        self.assertIn(instructions.ACCEPT, repair)
        self.assertNotIn("project_reference", repair)

    def test_only_literal_question_answer_pairs_become_local_references(self):
        d = decision("D")
        answered = dict(id="Q1", decision_id="D", resolution=d["choice"], question=d["scope"], blocking=True)
        other = dict(answered, id="Q2", resolution="不同的承诺")
        pending = dict(id="Q3", resolution=None, question="是否导入？")
        raw = dict(decisions=[d], answers=[answered, other, pending], goal="保留原话")
        before = copy.deepcopy(raw)
        reader = Reading(SimpleNamespace(supports_references=True))
        text, _ = reader.task_prompt("guide", dict(confirmed=raw, action="repair"), {}, {})
        sent = json.loads(text.splitlines()[-1])["confirmed"]
        self.assertEqual(sent["goal"], raw["goal"])
        self.assertEqual(sent["decisions"][0]["choice"], d["choice"])
        self.assertEqual(sent["answers"][0]["see"], "D")
        self.assertTrue(sent["answers"][0]["blocking"])
        self.assertEqual(sent["answers"][1:], [other, pending])
        self.assertNotIn(d["reason"], text)
        self.assertEqual(json.loads(references.read(reader.sources, dict(source="agreements"))["text"]), before)
        self.assertEqual(raw, before)
        self.assertEqual(obligations.concise(raw, None)[0]["decisions"], [d])
        raw["decisions"].append(decision("D", "另一个答案"))
        self.assertEqual(obligations.concise(raw, {})[0], raw)
