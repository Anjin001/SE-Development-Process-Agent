"""Independent product questions should cost only one revision per affected team."""

import json
import os
import unittest
from pathlib import Path

import test_outcome_flow as flow
import test_studio_ui as studio

from se_agent.contracts import InvalidState
from se_agent.outcome import questions


def prepare(f, teams=None):
    original = f.cli.run
    topics = [
        dict(question="预约待批时，别人能否占用这个时段？", impact="两个人可能同时拿到同一台设备。", options=["锁定时段", "允许候补，首位被驳回后顺延"],
             recommendation="保留该时段以免重复预约。", groups=teams if teams is not None else ["A"]),
        dict(question="报表能否包含申请人的电话？", options=["不导出电话", "只保留尾号"],
             recommendation="默认仅导出设备与时间。", groups=[]),
    ]
    f.reviews = []
    f.consultations = []

    def review(prompt, workdir=None, mode="ask", progress=None):
        if "用户在企划反问中先咨询" in prompt:
            f.consultations.append(json.loads(prompt.splitlines()[-1]))
            return "占用时段能避免冲突，审批过慢时会增加等待。"
        if prompt.startswith("# 小组反问"):
            value = json.loads(prompt.splitlines()[-1])
            f.reviews.append(value)
            return "OK" if value["answers"] else {"questions": topics}
        return original(prompt, workdir=workdir, mode=mode, progress=progress)

    f.cli.run = review
    job = f.pipeline.start("仪器预约，管理员审批后生效，主管可查看报表",
                           dict(engine="outcome", discussion_mode="classic", gates=["spec"]))
    return f.wait(job["id"], "gate")


class Interview(unittest.TestCase):
    setUp = flow.RealFlow.setUp
    close_server = flow.RealFlow.close_server
    wait = flow.RealFlow.wait

    def test_ask_before_deciding_is_budgeted_and_does_not_approve_or_rewrite(self):
        job = prepare(self)
        key = job["id"]
        before = self.pipeline._read(key)
        current = self.pipeline.chat(key, "锁定时段有什么代价？", "ask_boundary", confirmation=job["confirmation"])
        after = self.pipeline._read(key)
        self.assertEqual(after["planning_calls"], before["planning_calls"] + 1)
        self.assertEqual(after["drafts"], before["drafts"])
        self.assertEqual(current["gate"], "boundary")
        self.assertEqual(current["confirmation"], job["confirmation"])
        self.assertFalse(current["boundary_answers"])
        self.assertEqual(self.consultations[0]["current_questions"], current["boundary"])
        self.assertIn("增加等待", current["messages"][-1]["text"])
        with self.assertRaises(InvalidState):
            self.pipeline.chat(key, "再解释一下", "ask_boundary", confirmation={})
        self.assertEqual(len(self.consultations), 1)

    def test_unchanged_group_keeps_its_work_when_only_an_unrelated_topic_is_answered(self):
        job = prepare(self)
        self.pipeline.chat(job["id"], "第 2 项　不导出电话", "answer_boundary",
                           settings={"topic_replies": ["", "不导出电话"]}, confirmation=job["confirmation"])
        ready = self.wait(job["id"], "gate")
        self.assertEqual(ready["boundary_answers"][0]["groups"], [])
        self.assertEqual(self.cli.events.count(("A", "draft")), 1)
        self.assertEqual(self.cli.events.count(("B", "draft")), 1)

    def test_late_consultation_cannot_replace_a_decision_from_another_window(self):
        job = prepare(self)
        key, confirmation = job["id"], job["confirmation"]
        original = self.cli.run

        def concurrent_reply(prompt, **kwargs):
            if "用户在企划反问中先咨询" in prompt:
                self.pipeline.chat(key, "锁定到审批结束，不导出电话", "answer_boundary",
                                   confirmation=confirmation)
                return "这条迟到的解释不应写入新阶段。"
            return original(prompt, **kwargs)

        self.cli.run = concurrent_reply
        with self.assertRaisesRegex(InvalidState, "其他窗口"):
            self.pipeline.chat(key, "如何安排？", "ask_boundary", confirmation=confirmation)
        latest = self.wait(key, "gate")
        self.assertEqual(latest["gate"], "spec")
        self.assertEqual(latest["boundary_answers"][0]["answer"], "锁定到审批结束，不导出电话")
        self.assertFalse(any("迟到的解释" in m["text"] for m in latest["messages"]))

    def test_partial_batch_keeps_only_explicit_answers_and_reports_impact(self):
        job = prepare(self)
        issue = job["boundary"]
        self.assertIn("同一台", issue["topics"][0]["impact"])
        with self.assertRaises(InvalidState):
            self.pipeline.chat(job["id"], "第 1 项　锁定时段可行吗？", "answer_boundary",
                               settings={"topic_replies": ["锁定时段", ""]},
                               confirmation=job["confirmation"])
        with self.assertRaises(InvalidState):
            self.pipeline.chat(job["id"], "第 1 项　锁定时段", "answer_boundary",
                               settings={"topic_replies": ["锁定时段", "导出电话"]},
                               confirmation=job["confirmation"])
        self.pipeline.chat(job["id"], "第 1 项　锁定时段", "answer_boundary",
                           settings={"topic_replies": ["锁定时段", ""]}, confirmation=job["confirmation"])
        ready = self.wait(job["id"], "gate")
        history = ready["boundary_answers"]
        self.assertEqual(list(questions.answered_topics(history)),
                         [dict(question=issue["topics"][0]["question"], answer="锁定时段")])
        pending = questions._issue({"questions":issue["topics"]}, {"groups":[{"id":"A"}]},
                                   [{"id":"A"}], history, "followup")
        self.assertEqual(pending["question"], issue["topics"][1]["question"])
        self.assertNotIn("topics",pending)

    def test_one_revision_for_independent_decisions_and_no_duplicate_answers(self):
        job = prepare(self)
        issue = job["boundary"]
        self.assertEqual(len(issue["topics"]), 2)
        self.assertEqual(issue["groups"], ["A"])
        answers = "保留待批时段，导出中只含设备与时间"
        self.pipeline.chat(job["id"], answers, "answer_boundary", confirmation=job["confirmation"])
        ready = self.wait(job["id"], "gate")
        self.assertEqual(ready["gate"], "spec")
        self.assertEqual(self.cli.events.count(("A", "draft")), 2)
        self.assertEqual(self.cli.events.count(("B", "draft")), 1)
        self.assertEqual(self.cli.latest[0]["answer"], answers)
        self.assertEqual(json.dumps(self.reviews[-1], ensure_ascii=False).count(answers), 1)
        with self.assertRaises(InvalidState):
            self.pipeline.chat(job["id"], "修改", "answer_boundary", confirmation=job["confirmation"])

    def test_reply_can_be_applied_at_synthesis_without_rewriting_either_draft(self):
        job = prepare(self, teams=[])
        self.assertEqual(job["boundary"]["groups"], [])
        answer = "审批时锁定，导出不含电话"
        self.pipeline.chat(job["id"], answer, "answer_boundary", confirmation=job["confirmation"])
        current = self.wait(job["id"], "gate")
        self.assertEqual(current["gate"], "spec")
        self.assertEqual(self.cli.events.count(("A", "draft")), 1)
        self.assertEqual(self.cli.events.count(("B", "draft")), 1)
        self.assertEqual(self.reviews[-1]["answers"][0]["answer"], answer)
        self.assertEqual(current["boundary_answers"][0]["answer"], answer)

    def test_open_implementation_question_never_asks_for_an_unneeded_manual_gate(self):
        from se_agent.synthesis import render_spec_markdown

        item = dict(id="OPEN-01", question="列表在小屏怎样排版？", affected_requirement_ids=["REQ-01"],
                    blocking=False, resolution=None)
        def show(**changes):
            return render_spec_markdown({"markdown": "做一个预约页面"}, [], [dict(item, **changes)])

        self.assertIn("可继续开发", show())
        self.assertNotIn("人工决定", show())
        self.assertIn("需要先解决", show(blocking=True))
        self.assertNotIn("需要先解决", show(blocking=True, resolution="只读"))

    def test_optional_list_is_deduplicated_and_bad_outputs_still_need_clarification(self):
        row = dict(groups=[{"id": "A"}, {"id": "B"}])
        parsed = questions.boundary_reply('{"questions":["谁能改派？", "能否撤销？", "谁能改派"]}')
        item = questions._issue(parsed, row, row["groups"], [], "token")
        self.assertEqual([v["question"] for v in item["topics"]], ["谁能改派？", "能否撤销？"])
        self.assertEqual(item["groups"], ["A", "B"])
        self.assertIsNone(questions._issue(parsed, row, row["groups"], [item], "token2"))
        with self.assertRaises(ValueError):
            questions.boundary_reply('{"questions":[{"recommendation":"保持原样"}]}')


@unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires a local browser")
class InterviewUI(unittest.TestCase):
    setUp = studio.StudioUI.setUp
    visit = studio.StudioUI.visit
    tap = studio.StudioUI.tap
    window = studio.StudioUI.window

    def test_pick_edit_defer_and_submit_together(self):
        f, p = self.fixture, self.page
        job = prepare(f)
        self.visit("w/" + job["id"] + "/home")
        p.locator("#compose").fill("锁定时段有什么代价？")
        p.locator("#leadQuestion").click()
        p.get_by_text("占用时段能避免冲突，审批过慢时会增加等待。", exact=False).first.wait_for()
        self.assertEqual(f.pipeline.public(job["id"])["confirmation"], job["confirmation"])
        self.assertTrue(p.locator(".decision").is_visible())
        p.locator("#compose").fill("沿用其他约定")
        self.tap("batchAnswer")
        first = p.locator(".boundaryItem").first
        first.locator(".answers button").first.click()
        self.assertEqual(first.locator("textarea").input_value(), "锁定时段")
        first.locator("textarea").fill("锁定到审批结束")
        p.locator(".boundaryItem").last.locator('[data-n="later"]').click()
        self.tap("close")
        self.assertEqual(f.pipeline.public(job["id"])["gate"], "boundary")
        self.tap("batchAnswer")
        self.assertEqual(first.locator("textarea").input_value(), "锁定到审批结束")
        self.assertIn("开放问题", p.locator("[name=choice1]").input_value())
        for width in [910, 1280]:
            p.set_viewport_size(dict(width=width, height=739))
            self.assertTrue(p.locator("#panel .diabody").evaluate("el=>el.scrollWidth<=el.clientWidth+1"))
        if os.environ.get("SE_STEPS_SHOTS"):
            p.screenshot(path=str(Path(os.environ["SE_STEPS_SHOTS"]) / "decision-batch.png"), animations="disabled")
        p.locator('#replyMany button[type=submit]').click()
        p.locator("#panel").wait_for(state="hidden")
        ready = f.wait(job["id"], "gate")
        self.assertEqual(ready["gate"], "spec")
        self.assertEqual(len(ready["boundary_answers"]), 1)
        answer = ready["boundary_answers"][0]["answer"]
        for part in ("第 1 项", "第 2 项", "锁定到审批结束", "开放问题", "沿用其他约定"):
            self.assertIn(part, answer)
        self.assertFalse(self.errors)
