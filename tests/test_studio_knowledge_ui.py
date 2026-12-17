"""Exercise desktop knowledge, handoff, prompt trace and opt-in lesson controls."""

import types
import os
from pathlib import Path
import unittest

import test_studio_ui as desk
import test_studio_decisions as decisions
from test_scoped_checks import configure
from se_agent.outcome import references
from se_agent.studio import lessons


@unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "needs a local Edge/Chromium runtime")
class KnowledgeUI(unittest.TestCase):
    setUp = desk.StudioUI.setUp
    window = desk.StudioUI.window
    tap = desk.StudioUI.tap
    visit = desk.StudioUI.visit
    button = desk.StudioUI.button

    def shot(self, name):
        if os.environ.get("SE_STEPS_SHOTS"):
            self.page.screenshot(path=str(Path(os.environ["SE_STEPS_SHOTS"]) / (name + ".png")),animations="disabled")

    def test_product_choice_is_a_separate_discussion_until_explicit_confirmation(self):
        p,f=self.page,self.fixture
        f.studio_wire=types.MethodType(decisions.Decisions.studio_wire,f)
        f.start=types.MethodType(decisions.Decisions.start,f)
        key=decisions.Decisions.prepare(f)
        job=f.wait(key,"paused")
        self.visit("w/"+key+"/home")
        p.locator(".d-case").wait_for()
        self.shot("decision-home")
        p.locator(".d-case [data-action=node]").click()
        p.locator("#nodeTabs [data-tab=chat]").click()
        self.assertEqual(p.locator("#agentform select").input_value(), "discussion")
        p.locator("#agentform textarea").fill(f.question)
        p.locator("#agentform button[type=submit]").click()
        self.assertEqual(p.locator("#d-ask input").input_value(), f.question)
        self.assertFalse(f.store.board.pending(job["run_id"], "T1"))
        p.locator("#d-ask button").click()
        p.locator(".d-msg").filter(has_text=f.draft).wait_for(timeout=25000)
        self.assertEqual(f.pipeline.public(key)["status"],"paused")
        self.assertIn("T2",p.locator(".d-affected>div").nth(1).inner_text())
        p.locator("[data-action=dFill]").first.click()
        self.assertIn("只保留",p.locator("#d-confirm textarea").input_value())
        p.locator("#d-confirm textarea").fill(f.answer)
        self.shot("decision-confirm")
        self.tap("close")
        p.locator(".d-case [data-action=decisions]").click()
        self.assertEqual(p.locator("#d-confirm textarea").input_value(),f.answer)
        p.locator('[form="d-confirm"]').click()
        p.locator("#panel").wait_for(state="hidden")
        completed=f.wait(key,"completed",seconds=150)
        self.assertEqual(completed["run_id"],job["run_id"])
        self.assertEqual(f.branched.count("T2"),1)
        self.assertFalse(any(f.draft in prompt for prompt in f.prompts))
        self.visit("w/"+key+"/knowledge")
        self.tap("dHistory")
        p.locator(".d-inline").filter(has_text=f.answer).wait_for()
        self.assertFalse(self.errors)

    def test_private_material_and_lesson_actions_dont_dispatch_a_new_attempt(self):
        p, f = self.page, self.fixture
        self.team.supports_references = True
        work = configure(self.team)
        def reply(tid, root, context):
            result = work(tid, root, context)
            if tid == "T1" and context["action"] == "repair":
                result["lesson"] = dict(
                    symptom="大整数在数量展示时变成零", when="计算结果传递给展示层", action="保留整数计算结果，再进行展示",
                    avoid="重复改写已经通过的计算模块", exception="输入校验本身出错时先修复输入",
                )
            if references.current():
                references.collect([dict(source="requirement", start=0,end=8,at=1700000000,mode="read")])
            return result
        self.team.fail = reply
        key = f.begin()
        job = f.wait(key,"completed")
        before = len(self.team.calls)
        self.visit("w/"+key+"/knowledge")
        p.locator("#k-detail .k-paper").wait_for()
        self.shot("k-docs")
        p.locator('.k-search input').fill("预约")
        p.locator('.k-search input').press("Enter")
        p.locator('#k-detail mark').first.wait_for()
        self.tap("kOutline")
        p.locator("#k-outline .k-source").first.wait_for()
        p.locator('[data-action=kTab][data-tab=calls]').click()
        p.locator(".k-metrics").wait_for()
        p.locator("#k-tools select").select_option("T1")
        p.locator("#k-list .k-row").filter(has_text="修复问题").first.click()
        p.locator(".k-cap h2").filter(has_text="修复问题").wait_for()
        self.shot("k-calls")
        self.assertIn("实际查阅",p.locator("#k-detail").inner_text())
        p.locator(".k-sources button").first.click()
        self.tap("kBack")
        p.locator(".k-metrics").wait_for()
        p.locator('[data-action=kTab][data-tab=handoff]').click()
        p.locator("#k-tools select").select_option("T1")
        p.locator("#k-detail .k-step").first.wait_for()
        self.shot("k-steps")
        self.assertIn("T1.1",p.locator("#k-detail").inner_text())
        p.locator('[data-action=kTab][data-tab=lessons]').click()
        p.locator(".k-advice").wait_for()
        self.shot("k-lessons")
        self.tap("kEdit")
        p.locator('[name=action]').fill("计算结束后直接传递整数")
        p.locator(".k-editor [type=submit]").click()
        p.locator(".k-advice").filter(has_text="计算结束后直接传递整数").wait_for()
        p.locator("[data-op=disable]").click()
        p.locator("#k-detail .k-pill").filter(has_text="已停用").wait_for()
        self.tap("kOptions")
        p.locator("input[name=shared]").check()
        p.locator(".k-editor [type=submit]").click()
        p.locator(".k-editor").wait_for(state="detached")
        self.assertTrue(lessons.listing(f.store,job["project_id"])["shared"])
        for w in (1024, 780, 1280):
            p.set_viewport_size(dict(width=w, height=750))
            self.assertLessEqual(p.locator("#content").evaluate("el=>el.scrollWidth-el.clientWidth"), 2)
            self.assertLessEqual(p.locator("#k-detail").evaluate("el=>el.scrollWidth-el.clientWidth"), 2)
        self.shot("k-paused")
        self.assertFalse(self.errors)
        self.assertEqual(before,len(self.team.calls))
