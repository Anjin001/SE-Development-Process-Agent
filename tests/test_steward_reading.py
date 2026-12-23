"""A reading list changes the delivery of the approved text, never its meaning."""

import copy
import json
import unittest
from types import SimpleNamespace

from se_agent.outcome.planning import normalize
from se_agent.outcome.protocol import dump
from se_agent.studio import assignment, obligations
from se_agent.studio.briefing import Reading


class AssignedReading(unittest.TestCase):
    def setUp(self):
        self.rows = [dict(id=f"D{i}", scope=f"功能 {i}", choice=f"决定 {i} " + "保留当时完整选择。" * 50)
                     for i in range(1, 10)]
        self.proposal = dict(shared_decision_ids=["D1"], tasks=[
            dict(title="保存", decision_ids=["D2"], brief="核对保存的边界"),
            dict(title="查询", decision_ids=[r["id"] for r in self.rows[2:-1]]),
        ])
        self.tasks = normalize(self.proposal, dict(items=[]), dict(decisions=self.rows))
        self.policy = dict(task_briefs=assignment.capture(self.proposal, self.tasks, self.rows))
        self.confirmed = dict(goal="真正的原始要求", decisions=self.rows, answers=[],
                              clarification=["补充说明"], entry="用户入口")
        self.source = "## 决定\n" + dump(self.rows)

    def invoke(self, *, cli=True, task=None, role="develop", action="implement", advice=None,
               instructions=None, confirmed=None, source=None, policy=None, history=None, links=None):
        task = task or self.tasks[0]
        r = Reading(SimpleNamespace(supports_references=cli))
        r.assignment = assignment.prepare(policy or self.policy, task)
        if advice:
            r.assignment["repair"] = advice
        if cli:
            r.sources["agreements"] = self.source if source is None else source
        r.catalog.update(decision_history=dump(history or {}), decision_links=dump(links or []))
        common = dict(confirmed=confirmed or self.confirmed, task=task, action=action, role=role,
                      instructions=instructions or [])
        before = copy.deepcopy(common)
        prompt, _ = r.task_prompt("guide", common, {}, {})
        self.assertEqual(before, common)
        view = json.loads(prompt.splitlines()[-1])["confirmed"]
        self.assertEqual(view["goal"], "真正的原始要求")
        self.assertEqual(view["clarification"], ["补充说明"])
        self.assertEqual(view["entry"], "用户入口")
        return view, r.selection.get("allocation", {})

    def test_steward_selects_related_shared_and_unclaimed_with_lookup_for_the_rest(self):
        view, audit = self.invoke()
        self.assertEqual(audit["inline"], ["D1", "D2", "D9"])
        self.assertGreater(audit["saved_chars"], 0)
        self.assertEqual(len(dump(self.confirmed)) - len(dump(view)), audit["saved_chars"])
        self.assertEqual(view["other_decisions"], audit["on_demand"])
        for ref, original in zip(view["other_decisions"], self.rows[2:-1], strict=True):
            self.assertTrue(self.source[ref["start"]:].startswith(dump(original)))
        other, _ = self.invoke(task=self.tasks[1])
        self.assertEqual([o["id"] for o in other["other_decisions"]], ["D2"])

    def test_links_answers_updates_and_repair_may_only_expand_direct_reading(self):
        links = obligations.links(self.rows, [dict(earlier="D3", later="D4", scope="保留原有记录")])
        links.append(dict(source="cross_reference", mentioned_by="D4", related="D5"))
        row = self.rows[6]
        confirmed = dict(self.confirmed, answers=[dict(decision_id="D7", question=row["scope"],
                                                       resolution=row["choice"])])
        view, audit = self.invoke(action="repair", advice=dict(read_also=["D6"]), links=links,
                                  history=dict(revised=[{"id": "D5"}]), confirmed=confirmed)
        self.assertEqual(audit["inline"], ["D1", "D2", "D3", "D4", "D5", "D6", "D7", "D9"])
        self.assertEqual(view["answers"][0]["see"], "D7")
        self.assertEqual(view["other_decisions"][0]["id"], "D8")
        self.assertFalse(self.invoke(links=links, history=dict(added=["D6", "D7", "D8"]))[1])

    def test_full_context_on_unknown_scope_changes_and_independent_review(self):
        for case in [dict(cli=False), dict(source="草稿"), dict(role="steward"), dict(action="review"),
                     dict(task=self.tasks[-2]), dict(task=self.tasks[-1]), dict(instructions=["最新决议"]),
                     dict(task=dict(self.tasks[0], depends_on=["T2"])), dict(policy=dict(task_briefs={})),
                     dict(confirmed=dict(self.confirmed, resolutions=[dict(uid="z", choice="改变范围")])),
                     dict(advice=dict(read_also=["D66"]))]:
            with self.subTest(case=list(case)):
                view, audit = self.invoke(**case)
                self.assertFalse(audit)
                self.assertEqual(view["decisions"], self.rows)
        for shared in (None, True, ["不存在"], [[]]):
            proposal = dict(self.proposal, shared_decision_ids=shared)
            self.assertNotIn("reading", assignment.capture(proposal, self.tasks, self.rows)["T1"])
        malformed = copy.deepcopy(self.proposal)
        malformed["tasks"][0]["decision_ids"].append("missing")
        self.assertNotIn("reading", assignment.capture(malformed, self.tasks, self.rows)["T1"])
        self.rows[0]["choice"] = "后来修订的文本"
        self.assertFalse(self.invoke(source=dump(self.rows))[1])

    def test_scoped_development_reviewer_uses_pinned_plan_instead_of_writer_instructions(self):
        task = self.tasks[0]
        plan = assignment.saved_for(self.policy, task)
        self.assertFalse(assignment.saved_for(self.policy, dict(task, title="已转派")))
        docs = dict(product="真实产品验收条件\n" * 2100, technology="技术参考资料\n" * 2210)
        checks = [dict(status="failed", detail="保存之前丢失了用户输入")]

        def invoke(**kwargs):
            r = Reading(SimpleNamespace(supports_references=True))
            r.board = True
            r.catalog = dict(docs, specification="正式规格\n" * 900, agreements=self.source)
            r.sources.update(r.catalog)
            r.review_scope = plan["reading"]
            common = dict(action="review", task=task, role="develop", confirmed=self.confirmed)
            text, meta = r.task_prompt("独立检查", {**common, **kwargs}, dict(checks=checks), docs,
                                       include_product=True)
            self.assertNotIn(plan["text"], text)
            self.assertEqual(len(text), meta["inline_chars"])
            result = json.loads(text.splitlines()[-1])
            self.assertIn("保存之前丢失了用户输入", text)
            self.assertEqual(r.sources["product"], docs["product"])
            return r, result

        reader, data = invoke()
        self.assertEqual(reader.selection["allocation"]["inline"], ["D1", "D2", "D9"])
        self.assertIn("excerpts", data["product_proposal"])
        self.assertNotIn("excerpts", data["implementation_plan"])
        self.assertEqual(reader.sources["technology"], docs["technology"])
        self.assertEqual(data["confirmed"]["goal"], self.confirmed["goal"])
        self.assertEqual(data["confirmed"]["clarification"], ["补充说明"])
        for alternative in [dict(instructions=["用户要求"]), dict(previous_instructions=["跟进"]),
                            dict(role="steward"), dict(task=self.tasks[-1]),
                            dict(confirmed=dict(self.confirmed, resolutions=[dict(uid="update")]))]:
            with self.subTest(change=list(alternative)):
                reader, data = invoke(**alternative)
                self.assertFalse(reader.selection["allocation"])
                self.assertEqual(data["confirmed"]["decisions"], self.rows)
