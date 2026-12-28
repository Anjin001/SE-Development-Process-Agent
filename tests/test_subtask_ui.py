"""Test scoped conversation and repair in the desktop frontend against real Git and SQLite."""

import os
import threading
import unittest
from pathlib import Path

import test_studio_ui as desk
from test_scoped_checks import configure, share_cases


@unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires a local Playwright browser")
class SubtaskUI(unittest.TestCase):
    setUp = desk.StudioUI.setUp
    window = desk.StudioUI.window
    button = desk.StudioUI.button
    visit = desk.StudioUI.visit
    tap = desk.StudioUI.tap

    def test_follow_shared_test_back_to_the_original_record(self):
        f, p = self.fixture, self.page
        share_cases(f, configure(self.team))
        job = f.wait(f.begin(), "completed")
        self.visit("w/" + job["id"] + "/graph")
        p.locator(".tile[data-taskid=T1] .nodetitle").click()
        step = p.locator('[data-stepid="T1.2"]')
        step.wait_for()
        self.assertIn("沿用 T1.1 的实测", step.inner_text())
        step.locator('button[data-tab="tests"]').click()
        p.locator("#nodebody").filter(has_text="未重复执行").wait_for()
        if os.getenv("SE_STEPS_SHOTS"):
            p.screenshot(path=str(Path(os.environ["SE_STEPS_SHOTS"]) / "shared-batch.png"), animations="disabled")
        self.button("查看原始实测").click()
        p.locator(".checkcard").filter(has_text="both").wait_for()
        self.assertIn("T1.1", p.locator("#stepscope").inner_text())
        self.assertFalse(self.errors)

    def test_observe_ask_and_repair_one_child_while_the_next_is_running(self):
        work = configure(self.team, third=True)
        run = self.team.run
        entered, go = threading.Event(), threading.Event()
        self.addCleanup(go.set)
        seen, answers = [], []

        def respond(prompt, workdir=None, **kw):
            if prompt.startswith("用户选择了问节点"):
                answers.append(prompt)
                return '{"ask_node":"请解释这项整数计算如何保证精度。"}'
            if prompt == "请解释这项整数计算如何保证精度。":
                return "保留精度的整数 " + (workdir / "value.py").read_text()
            return run(prompt, workdir=workdir, **kw)

        self.team.run = respond

        def hold(tid, folder, payload):
            step = payload.get("current_subtask")
            if tid == "T1":
                seen.append(step)
                if step == "T1.2" and not entered.is_set():
                    entered.set()
                    go.wait(95)
                if step == "T1.1" and payload["instructions"]:
                    self.assertEqual("T1.1", payload["instruction_targets"][0]["subtask"])
                    (folder / "value.py").write_text("def value(): return 10**16 + 1\n")
            reply = work(tid, folder, payload)
            if step == "T1.1" and payload["instructions"]:
                (folder / "value.py").write_text("def value(): return 10**16 + 1\n")
            return reply

        self.team.fail = hold
        key = self.fixture.begin()
        self.fixture.wait_entered(key, entered)
        page = self.page
        self.visit("w/" + key + "/graph")
        units = page.locator(".childpin")
        units.nth(2).wait_for()
        self.assertEqual(3, units.count())
        self.assertIn("已自测", units.first.inner_text())
        self.assertIn("进行中", units.nth(1).inner_text())
        self.assertIn("待处理", units.nth(2).inner_text())
        if os.getenv("SE_STEPS_SHOTS"):
            page.screenshot(path=str(Path(os.environ["SE_STEPS_SHOTS"]) / "canvas.png"))
        current = page.locator("#livework .worklink").filter(has_text="T1.2")
        current.wait_for()
        self.assertGreaterEqual(current.evaluate("el=>el.getBoundingClientRect().height"), 40)
        for _ in range(4):
            self.tap("zoomOut")
        self.assertGreaterEqual(current.evaluate("el=>el.getBoundingClientRect().height"), 40)
        current.click()
        page.locator("#stepscope").filter(has_text="T1.2").wait_for()
        self.tap("close")
        self.tap("fit")
        self.tap("toggleSteps")
        self.assertFalse(units.count())
        self.tap("allSteps")
        units.nth(1).click()
        page.locator("#stepscope").filter(has_text="T1.2").wait_for()
        self.assertEqual(1, page.locator(".unitrow").count())
        self.tap("close")
        self.visit("w/" + key + "/artifacts")
        page.locator(".unitjump").filter(has_text="T1.2").click()
        first = page.locator('[data-stepid="T1.1"]')
        first.filter(has_text="自测通过").wait_for()
        self.assertIn("进行中", page.locator('[data-stepid="T1.2"]').inner_text())
        self.assertIn("第 1 次", page.locator(".taskfacts").inner_text())
        if os.getenv("SE_STEPS_SHOTS"):
            page.screenshot(path=str(Path(os.environ["SE_STEPS_SHOTS"]) / "subtasks.png"))
        first.locator('[data-tab="tests"]').click()
        page.locator(".checkcard").filter(has_text="numeric").wait_for()
        self.assertNotIn("show.py", page.locator("#nodebody").inner_text())
        page.locator('#nodeTabs [data-tab="chat"]').click()
        form = page.locator("#agentform")
        form.locator("textarea").fill("只解释这一项如何处理精度")
        form.locator("[type=submit]").click()
        page.locator(".transcript.response").filter(has_text="保留精度的整数").wait_for()
        self.assertIn("T1.1", answers[0])
        self.assertIn("numeric", answers[0])
        self.assertNotIn("show.py", answers[0])
        self.assertFalse(go.is_set())
        form.locator("select").select_option("repair")
        form.locator("textarea").fill("仅用整数运算重写实现")
        page.locator('#nodeTabs [data-tab="tests"]').click()
        page.locator('#nodeTabs [data-tab="chat"]').click()
        self.assertEqual("仅用整数运算重写实现", form.locator("textarea").input_value())
        self.assertEqual("repair", form.locator("select").input_value())
        if os.getenv("SE_STEPS_SHOTS"):
            page.screenshot(path=str(Path(os.environ["SE_STEPS_SHOTS"]) / "followup.png"))
        form.locator("[type=submit]").click()
        from playwright.sync_api import expect

        expect(form.locator("textarea")).to_have_value("")
        go.set()
        done = self.fixture.wait(key, "completed")
        self.assertEqual("T1.1", seen[0])
        self.assertEqual(["T1.2", "T1.1"], seen[1:3])
        self.assertEqual(2, seen.count("T1.1"))
        self.assertEqual(2, seen.count("T1.2"))
        journal = self.fixture.store.board.journal(done["run_id"], "T1", subtask="T1.2")
        self.assertNotIn("question", [r["body"].get("action") for r in journal])
        self.assertFalse(self.errors)
