"""An owner message chooses real work. Only the external decision and image provider are stubs."""

import json
import os
import unittest
import uuid
from unittest.mock import patch

import test_design_studio as studio
import test_visual_chat as visuals
from se_agent.contracts import InvalidState
from se_agent.studio import spec_questions


def decisions(cli, *replies):
    seen = []
    pending = iter(replies)
    run = cli._execute

    def answer(workdir, prompt, on_event, **options):
        if not prompt.startswith((spec_questions.GUIDE, spec_questions.OWNER)):
            return run(workdir, prompt, on_event, **options)
        seen.append(prompt)
        result = next(pending)
        if callable(result):
            result = result()
        if isinstance(result, dict):
            result = json.dumps(result, ensure_ascii=False)
        on_event("cli", dict(type="result", result=result))
        return result, None

    cli._execute = answer
    return seen


def plan(n=3):
    return dict(
        action="views",
        title="现场操作",
        views=[dict(title=f"状态 {i + 1}", prompt=f"确认反馈 {i + 1}") for i in range(n)],
    )


class OwnerActions(unittest.TestCase):
    setUp = visuals.StudioConversation.setUp
    close_server = visuals.StudioConversation.close_server
    wait = visuals.StudioConversation.wait
    wire = visuals.StudioConversation.wire
    action = visuals.StudioConversation.action
    view = visuals.StudioConversation.view
    prepare = visuals.StudioConversation.prepare
    submit = visuals.StudioConversation.submit
    add = visuals.StudioConversation.add

    def tell(self, text, command="steward_spec", **settings):
        confirmation = self.pipeline.public(self.key)["confirmation"]
        self.pipeline.chat(
            self.key, text, command, {"request_id": uuid.uuid4().hex, **settings}, confirmation=confirmation
        )
        result = self.wait(self.key, "gate")
        self.assertIsNone(result.get("run_id"))
        return result

    def test_follow_up_keeps_complete_old_list_and_reuses_owner_decision(self):
        cli = self.prepare()
        self.add(1)
        self.add(2)
        winner = self.view()["design"]["cards"][-1]["id"]
        self.action("adopt", card=winner)
        original = self.wait(self.key, "gate")["confirmation"]
        self.pipeline._message(self.key, "user", "只咨询 · 能给我逐项对照的建议吗？")
        last = "第十二张应显示恢复后结果"
        self.pipeline._message(self.key, "steward", ("每种状态给一张对照图。" * 53) + last)
        for i in range(5):
            self.pipeline._message(self.key, "steward", f"历史修订 {i}")
        seen = decisions(cli, dict(plan(12), refs=[2, 1]))
        result = self.tell("那就补一下，按刚才的顺序来")
        self.assertEqual(result["gate"], "design")
        self.assertEqual(len(seen), 1)
        self.assertIn(last, seen[0])
        self.assertFalse(self.fake.plans, "the same decision must not be sent for a second model turn")
        self.assertFalse(self.fake.draws)
        art = self.view()["design"]
        self.assertEqual(len(art["view_plan"]["views"]), 12)
        self.assertEqual(art["winner"], winner)
        self.submit("按已核对的清单出图", dict(action="make_views", count=30, views=[{}]))
        art = self.view()["design"]
        self.assertEqual(len(self.fake.draws), 12)
        self.assertEqual(art["winner"], winner)
        self.assertEqual([v["number"] for v in art["view_sets"][0]["views"]], list(range(3, 15)))
        self.assertEqual(self.fake.draws[0][1], [visuals.fixture_png(2), visuals.fixture_png(1)])
        back = self.submit("先保留原方案返回", dict(action="return_spec"))
        self.assertEqual(back["confirmation"], original)
        self.assertEqual(back["visual_chat"]["images"], 14)

    def test_consultation_and_quoted_action_cannot_spend_image_budget(self):
        cli = self.prepare(mode="auto")
        before = self.pipeline.public(self.key)["confirmation"]
        seen = decisions(
            cli,
            dict(action="draw", reply="只是咨询。", count=9),
            '示例 {"action":"draw","count":8} 只是说明。',
            dict(action="reply", reply="保留原稿"),
        )
        for message, command in (
            ("问问绘制建议", "ask_spec"),
            ("解释一下协议", "steward_spec"),
            ("还有别的建议吗", "steward_spec"),
        ):
            job = self.tell(message, command, decision=dict(action="draw", count=4))
            self.assertEqual(job["confirmation"], before)
            self.assertEqual(job["gate"], "spec")
        self.assertEqual(len(seen), 3)
        self.assertFalse(self.fake.draws)

    def test_single_chat_draw_inspect_assemble_and_keep_original(self):
        cli = self.prepare(mode="auto")
        original = self.pipeline.public(self.key)["confirmation"]
        seen = decisions(
            cli, dict(action="draw", count=2, title="多角度"), dict(action="inspect", refs=[2, 1])
        )
        self.tell("直接画两张独立候选")
        self.assertEqual(len(self.fake.draws), 2)
        self.assertFalse(self.fake.plans)
        self.submit(
            "把第二张放前面，组一套",
            dict(
                action="assemble",
                title="对照",
                views=[dict(number=2, title="主图"), dict(number=1, title="细节")],
            ),
        )
        self.assertEqual(len(self.fake.draws), 2)
        self.assertEqual(self.view()["design"]["view_sets"][0]["views"][0]["number"], 2)
        self.submit("回到原方案", dict(action="return_spec"))
        job = self.tell("两张图实际看起来有什么不同？")
        self.assertEqual(self.fake.eyes[-1], [visuals.fixture_png(102), visuals.fixture_png(101)])
        self.assertEqual(job["confirmation"], original)
        self.assertEqual(len(seen), 2)
        self.assertEqual(job["gate"], "spec")
        self.assertFalse(self.view()["design"].get("winner"))

    def test_design_chat_edits_one_view_and_reuses_the_untouched_source(self):
        self.prepare()
        self.add(1)
        self.add(2)
        self.submit("解释这个请求", '示例 {"action":"draw","count":9} 只是说明。')
        self.assertFalse(self.fake.draws)
        proposal = dict(
            action="draw",
            title="细调",
            sequence=True,
            views=[dict(title="保持原图", number=1), dict(title="调整视角", replace=2)],
        )
        self.submit("只重画第二张", dict(proposal, count=2))
        self.assertFalse(self.fake.draws)
        self.assertTrue(self.view()["design"]["view_plan"])
        self.submit("就重画第二张", dict(proposal, count=1))
        art = self.view()["design"]
        self.assertEqual([1, 3], [v["number"] for v in art["view_sets"][-1]["views"]])
        self.assertEqual(1, len(self.fake.draws))
        self.assertEqual(self.fake.draws[0][1], [visuals.fixture_png(1), visuals.fixture_png(2)])
        self.assertEqual(len(art["cards"]), 3)
        self.assertFalse(art.get("winner"))

    def test_continue_without_chosen_art_is_not_development_consent(self):
        self.prepare()
        self.add(1)
        ready = self.submit(
            "先不选了，继续写企划，做一个输入响应实验",
            dict(action="continue_plan", samples=["输入后多久能得到反馈"], interactive=False),
        )
        self.assertEqual(ready["gate"], "spec")
        self.assertNotIn("interface", ready["confirmation"]["documents"])
        self.assertEqual(self.view()["design"]["samples"][0]["sample"], "输入后多久能得到反馈")
        self.assertEqual(len(self.view()["design"]["cards"]), 1)
        self.assertFalse(self.fake.draws)

    def test_request_a_clickable_alternative_from_the_same_conversation(self):
        cli = self.prepare(mode="auto")
        before = self.pipeline.public(self.key)["confirmation"]
        decisions(cli, dict(action="prototype"))
        updated = self.tell("补一个可以点击的试用稿")
        self.assertEqual(updated["gate"], "spec")
        self.assertEqual(updated["confirmation"]["version"], before["version"])
        self.assertIn("interface", updated["confirmation"]["documents"])
        self.assertFalse(self.fake.draws)
        history = [entry["text"] for entry in updated["messages"]]
        self.assertLess(history.index("补一个可以点击的试用稿"), len(history) - 1)

    def test_a_short_follow_up_reaches_the_next_writer_without_duplicating_the_user_turn(self):
        cli = self.prepare(mode="auto")
        captured = []
        original = cli._execute

        def capture(workdir, prompt, on_event, **kwargs):
            captured.append(prompt)
            return original(workdir, prompt, on_event, **kwargs)

        cli._execute = capture
        note = "仅用局部提示显示重新排队"
        decisions(cli, note, dict(action="prototype"), dict(action="revise", context="增加候补转入提醒"))
        self.tell("上一步失败时如何提示", "ask_spec")
        self.tell("就按这个做个试用稿")
        self.assertTrue(any(note in prompt and "discussion_context" in prompt for prompt in captured))
        captured.clear()
        message = "把最后一条也写进企划"
        job = self.tell(message)
        self.assertTrue(
            any("增加候补转入提醒" in prompt and "discussion_context" in prompt for prompt in captured)
        )
        self.assertEqual([m["text"] for m in job["messages"] if m["role"] == "user"].count(message), 1)
        self.assertFalse(self.fake.draws)

    def test_a_stale_owner_reply_cannot_switch_a_new_choice(self):
        cli = self.prepare(mode="auto")

        def replace():
            self.pipeline._message(self.key, "user", "保留当前图，不要再画了。")
            return dict(action="draw", count=1)

        decisions(cli, replace)
        with self.assertRaises(InvalidState):
            self.tell("做一张")
        self.assertFalse(self.fake.draws)
        self.assertEqual(self.pipeline.public(self.key)["gate"], "spec")

    def test_revise_dispatches_off_the_current_version_and_does_not_approve(self):
        cli = self.prepare(mode="auto")
        before = self.pipeline.public(self.key)["confirmation"]
        decisions(cli, dict(action="revise"))
        after = self.tell("请修改企划，把取消预约也包括进去")
        self.assertGreater(after["confirmation"]["version"], before["version"])
        self.assertFalse(self.fake.draws)


@unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires local Playwright")
class OwnerUI(unittest.TestCase):
    setUp = visuals.VisualDesk.setUp
    window = visuals.VisualDesk.window
    button = visuals.VisualDesk.button
    goto = visuals.VisualDesk.goto

    def test_approved_still_links_to_art_and_notes_without_promising_interaction(self):
        import test_adaptive_studio as adaptive

        f, p = self.fixture, self.page
        adaptive.Adaptive.start(f, dict(view_plan=adaptive.VIEW_PLAN))
        self.job = f.key
        f.action = lambda op, **fields: studio.Studio.action(f, op, **fields)
        f.view = lambda: studio.Studio.view(f)
        ready = adaptive.Adaptive.pick(f)
        self.goto("home")
        button = p.locator(".docbutton[data-kind=interface]")
        button.filter(has_text="视觉说明").wait_for()
        button.click()
        p.locator(".docbody").filter(has_text="基准").wait_for()
        self.assertFalse(p.locator("#uiPlayer,[data-action=uiZoom],[data-action=exportInterface]").count())
        p.locator(".toolbar [href$='/atelier']").click()
        p.locator("#studio-design").wait_for()
        self.assertEqual(f.pipeline.public(self.job)["confirmation"], ready["confirmation"])
        self.assertIsNone(f.pipeline.public(self.job)["run_id"])
        self.assertFalse(self.errors)

    def test_suggested_views_are_editable_without_drawing_or_reopening_approval(self):
        import test_adaptive_studio as adaptive

        f, p = self.fixture, self.page
        job = adaptive.Adaptive.start(f, dict(view_plan=adaptive.VIEW_PLAN, samples=[adaptive.EXPERIMENT]))
        self.assertEqual("design", job["gate"])
        self.job = f.key
        self.goto("home")
        p.locator(".vs-approach summary").click()
        self.assertIn(adaptive.EXPERIMENT["check"], p.locator(".vs-approach").inner_text())
        p.locator("[data-action=vsPlan]").click()
        p.locator("#vsAdd").click()
        p.locator(".vs-title").last.fill("停止")
        p.locator("#vsSave").click()
        p.locator(".vs-notice").filter(has_text="停止").wait_for()
        self.goto("atelier")
        with p.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/workspace/studio")
        ):
            p.locator(".vs-path [data-action=dsSkip]").click()
        first = f.wait(self.job, "gate")
        self.assertEqual(first["gate"], "spec")
        self.goto("home")
        p.locator("[data-action=vsResumeDraft]").click()
        p.locator("#vsSave").wait_for()
        self.assertEqual(p.locator(".vs-title").count(), 3)
        self.assertEqual(p.locator(".vs-title").last.input_value(), "停止")
        self.assertIn("3", p.locator("#vsMake").inner_text())
        p.locator("#vsSave").click()
        p.locator("#vsSave").wait_for(state="hidden")
        p.locator("[data-action=vaBack]").click()
        p.locator(".signoff [data-action=confirm]").wait_for()
        after = f.pipeline.public(self.job)
        self.assertEqual(after["confirmation"], first["confirmation"])
        self.assertEqual(after["resource_usage"]["calls"], first["resource_usage"]["calls"])
        self.assertFalse(after["visual_chat"]["images"])
        self.assertFalse(after.get("run_id"))
        self.assertFalse(self.errors)

    def test_spec_enter_drafts_a_set_then_draws_and_returns_by_chat(self):
        f, p = self.fixture, self.page
        self.cli, self.job = studio.begin(f, mode="auto")
        fake = visuals.Transport(f.home, self.cli)
        env = patch.dict(os.environ, CODEX_HOME=str(f.home))
        env.start()
        self.addCleanup(env.stop)
        before = f.wait(self.job, "gate")["confirmation"]
        seen = decisions(self.cli, "建议分三张表现开始、进行和中止。", plan())
        self.goto("home")
        box = p.locator("#compose")
        box.fill("建议什么样的图？")
        box.press("Enter")
        p.locator(".vs-receipt").wait_for()
        self.assertFalse(fake.draws)
        box.fill("那就按刚才的补一下")
        box.press("Enter")
        p.locator("[data-action=vsPlan]").wait_for(timeout=22000)
        self.assertIn("建议分三张", seen[1])
        self.assertFalse(fake.draws)
        fake.answers.append(dict(action="make_views"))
        box.fill("这三张现在全部画出来")
        box.press("Enter")
        p.locator(".va-mini img").nth(2).wait_for(timeout=26000)
        self.assertEqual(len(fake.draws), 3)
        fake.answers.append(dict(action="return_spec"))
        box.fill("回原方案，不要换稿")
        box.press("Enter")
        p.locator("#specAsk").wait_for()
        self.assertEqual(f.pipeline.public(self.job)["confirmation"], before)
        self.assertFalse(self.errors)

    def test_from_legacy_consultation_uses_edited_quote_without_starting_draws(self):
        f, p = self.fixture, self.page
        self.cli, self.job = studio.begin(f, mode="auto")
        fake = visuals.Transport(f.home, self.cli)
        f.wait(self.job, "gate")
        f.pipeline._message(self.job, "user", "只咨询 · 有几张？")
        f.pipeline._message(self.job, "steward", "先看局部细节")
        self.goto("home")
        p.set_viewport_size({"width": 480, "height": 820})
        p.locator("#compose").fill("保留原有色彩")
        p.locator("[data-action=vsFromProposal]").click()
        form = p.locator("[data-form=vsFromProposal]")
        self.assertEqual(form.locator("[name=context]").input_value(), "先看局部细节")
        self.assertEqual(form.locator("[name=notes]").input_value(), "保留原有色彩")
        form.locator("[name=context]").fill("调整成远近两个视角")
        fake.answers.append(dict(plan(2), action="draw", count=2))
        form.locator("button[type=submit]").click()
        p.locator("[data-action=vsPlan]").wait_for(timeout=20000)
        self.assertIn("调整成远近", fake.plans[0]["本次要求"])
        self.assertFalse(fake.draws)
        self.assertIsNone(f.pipeline.public(self.job).get("run_id"))
        self.assertFalse(self.errors)
