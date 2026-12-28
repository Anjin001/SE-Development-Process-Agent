"""Exercise desktop knowledge, handoff, prompt trace and opt-in lesson controls."""

import json
import types
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import test_studio_ui as desk
import test_studio_decisions as decisions
from test_outcome_flow import task_request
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

    def test_question_history_identifies_real_recipient_and_exact_handoff(self):
        from playwright.sync_api import expect

        p, board = self.page, self.fixture.store.board
        key = self.fixture.begin()
        self.fixture.wait(key, "completed")
        run = self.fixture.pipeline.public(key)["run_id"]
        owner = self.fixture.store.snapshot(run)["tasks"]["T1"]["attempts"][-1]["id"]
        def sent(role, text, **fields):
            return board.put(run, "T1", owner, "prompt", dict(
                action="question", role=role, question="还差多少？", text=text, _materials={}, **fields))
        def replied(seq, role, text):
            board.put(run, "T1", owner, "reply", dict(action="question", role=role, text=text, prompt_seq=seq))
        old = sent("steward", "按记录回答。")
        replied(old, "steward", "正在检查。")
        first = sent("steward", "给执行者拟问。", handoff_required=True)
        draft = "你刚报告已经修正取整问题，请核对新用例，告诉用户还有哪些结果待确认。"
        replied(first, "steward", json.dumps({"ask_node": draft}))
        second = sent("node", draft, forwarded_by=first, handoff_required=True)
        replied(second, "node", "只剩最后一次复核。")
        before = len(self.team.calls)
        self.visit("w/" + key + "/knowledge")
        p.locator('[data-action=kTab][data-tab=calls]').click()
        rows = p.locator("#k-list .k-row")
        rows.filter(has_text="主理人转给节点").first.click()
        expect(p.locator(".k-cap h2")).to_contain_text("主理人转给节点")
        expect(p.locator(".k-facts")).to_contain_text(f"主理人拟问 #{first}")
        expect(p.locator(".k-kv").filter(has_text="转交原文")).to_contain_text(draft)
        self.shot("node-received")
        rows.filter(has_text="主理人拟问").first.click()
        expect(p.locator(".k-cap h2")).to_contain_text("主理人拟问")
        expect(p.locator(".k-facts")).to_contain_text(f"发送记录 #{second}")
        expect(p.locator(".k-kv").filter(has_text="转交原文")).to_contain_text(draft)
        self.shot("steward-draft")
        rows.filter(has_text="发给主理人").first.click()
        expect(p.locator(".k-cap h2")).to_contain_text("发给主理人")
        expect(p.get_by_text("这次由主理人直接回答，未转给节点。")).to_be_visible()
        self.shot("previous-question")
        self.assertEqual(before, len(self.team.calls))

    def test_failure_explanation_links_to_the_steward_and_pinned_evidence(self):
        p, team = self.page, self.team
        team.supports_references = team.supports_repair_briefs = True
        configure(team)
        normal = team.run
        tip = "先核对展示入口是否读取同一个值，不要重复改动已经通过的计算逻辑。"

        def run(prompt, *args, **kwargs):
            if task_request(prompt).get("action") == "rebrief":
                return tip
            return normal(prompt, *args, **kwargs)

        team.run = run
        peer = dict(step="T2.1", title="显示 <输出>", files=["shared.py"], checks=2,
                    checked_commit="0123456789ab", candidate="2"*12)
        prior = dict(payload={"text":"请核对同一份 <候选> 安装包"}, request_id="earlier")
        with patch("se_agent.studio.triage.peer_work", return_value=[peer]), \
                patch("se_agent.studio.assignment.directions", return_value=(None, prior)):
            key = self.fixture.begin()
            self.fixture.wait(key, "completed")
        count = len(team.calls)
        self.visit("w/" + key + "/knowledge")
        p.locator('[data-action=kTab][data-tab=calls]').click()
        p.locator("#k-tools select").select_option("T1")
        p.locator("#k-list .k-row").filter(has_text="独立复核").first.click()
        p.locator("#k-detail .prompt-read summary").click()
        p.locator("#k-detail .prompt-read dl").get_by_text("请核对同一份 <候选> 安装包", exact=True).wait_for()
        p.locator("#k-list .k-row").filter(has_text="修复问题").first.click()
        target = p.locator("#k-detail")
        target.get_by_text("这次为什么要修", exact=True).first.wait_for()
        self.assertIn(tip, target.inner_text())
        self.assertIn("原任务与补充要求", target.inner_text())
        self.assertIn("实际发送", target.locator(".prompt-size").inner_text())
        target.locator(".prompt-read summary").click()
        self.assertIn("工作目标", target.locator(".prompt-read dl").inner_text())
        self.assertIn("实发原文", target.inner_text())
        self.assertEqual(target.locator(".k-fold[open]").count(), 0)
        jump = target.locator("[data-action=kCall]").filter(has_text="查看主理人调用")
        jump.scroll_into_view_if_needed()
        self.shot("repair-decision")
        jump.click()
        p.locator(".k-cap h2").filter(has_text="主理人调整简报").wait_for()
        target.locator(".prompt-read summary").click()
        details = target.locator(".prompt-read dl").inner_text()
        self.assertIn("T2.1", details)
        self.assertIn("显示 <输出>", details)
        self.assertIn("后续已有新版本", details)
        self.assertIn("当前分支仍需复验", details)
        target.locator(".prompt-read summary").click()
        self.assertIn(tip, target.inner_text())
        self.assertIn("python show.py", target.inner_text())
        self.shot("repair-answer")
        target.locator('[data-source="repair_evidence"]').first.click()
        target.get_by_text("show.py", exact=False).first.wait_for()
        self.assertEqual(count, len(team.calls))
        self.assertFalse(self.errors)

    def test_compare_saved_source_and_evidence_without_reopening_a_completed_run(self):
        from playwright.sync_api import expect

        p, team = self.page, self.team
        configure(team)
        key = self.fixture.begin()
        self.fixture.wait(key, "completed")
        calls = len(team.calls)
        self.visit("w/" + key + "/graph")
        p.locator(".tile[data-taskid=T1] .nodetitle").click()
        p.locator("#nodeTabs [data-tab=compare]").click()
        picker = p.locator("#rc-points")
        expect(picker).to_be_visible()
        expect(p.locator(".rc-proof")).to_contain_text("同批通过")
        self.assertGreater(picker.locator("option").count(), 1)
        picker.select_option(index=1)
        p.locator(".rc-paths button").filter(has_text="show.py").first.click()
        expect(p.locator("#rc-code pre")).to_contain_text("print(value())")
        expect(p.locator("#rc-options")).to_contain_text("历史运行")
        expect(p.locator("form.rc-next")).to_have_count(0)
        for width, height in ((1376, 908), (986, 616), (740, 587)):
            p.set_viewport_size(dict(width=width, height=height))
            p.locator("#rc-code").scroll_into_view_if_needed()
            self.assertTrue(p.locator("#nodebody").evaluate("b=>b.scrollWidth<=b.clientWidth+1"))
            self.shot("version-compare-" + str(width))
        self.assertEqual(calls, len(team.calls))
        self.assertFalse(self.errors)

    def test_queue_fresh_observation_once_from_the_same_node(self):
        from playwright.sync_api import expect

        p, f = self.page, self.fixture
        job = f.wait(f.begin(max_calls=3), "failed")
        self.visit("w/" + job["id"] + "/graph")
        p.locator(".tile[data-taskid=T1] .nodetitle").click()
        p.locator("#nodeTabs [data-tab=compare]").click()
        p.locator(".rc-next [name=observe]").check()
        p.locator(".rc-next [name=fresh]").check()
        p.locator(".rc-next textarea").fill("先核对最近一次响应")
        self.shot("choose-resume")
        p.locator(".rc-next [type=submit]").click()
        expect(p.locator("#rc-options")).to_contain_text("已登记")
        matches = [a for a in f.store.board.entries(job["run_id"], "T1") if a["payload"].get("recovery")]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["payload"]["recovery"], dict(observe=True, fresh=True))
        self.assertFalse(self.errors)

    def test_trace_and_strategy_selection_do_not_restart_completed_work(self):
        from playwright.sync_api import expect

        p, team = self.page, self.team
        configure(team)
        key = self.fixture.begin()
        self.fixture.wait(key, "completed")
        count = len(team.calls)
        self.visit("w/" + key + "/graph")
        p.locator(".tile[data-taskid=T1] .nodetitle").click()
        p.locator("#nodeTabs [data-tab=trace]").click()
        expect(p.locator(".ev-summary")).to_contain_text("有已通过的版本")
        expect(p.locator(".ev-summary")).to_contain_text("对应实测")
        p.locator('[data-trace-filter="tests"]').click()
        p.locator(".ev-checks summary").first.click()
        self.shot("node-trace")
        p.locator('.ev-navigation [data-trace-go="0"]').click()
        expect(p.locator('[data-trace-filter="all"]')).to_have_attribute("aria-pressed", "true")
        p.locator(".ev-row [data-action=knowledgeJump]").first.click()
        p.locator("#k-list .selected").wait_for()
        p.locator('[data-action=kTab][data-tab=strategy]').click()
        expect(p.locator(".br-version")).to_have_count(2)
        expect(p.locator(".br-version.selected")).to_contain_text("本轮使用")
        expect(p.locator(".br-area")).to_contain_text("未调用模型")
        self.shot("brief-strategy")
        self.tap("briefSelect")
        expect(p.locator(".br-version.selected .br-id")).to_have_text("B")
        expect(p.locator(".br-version").first).to_contain_text("本轮使用")
        self.tap("kRefresh")
        self.tap("briefSelect")
        expect(p.locator(".br-version.selected .br-id")).to_have_text("A")
        self.assertEqual(count, len(team.calls))
        self.assertFalse(self.errors)

    def test_repair_referral_shows_applied_dispatch_beside_original_advice(self):
        p, team = self.page, self.team
        team.supports_references = team.supports_repair_briefs = True
        original = team.run

        def run(prompt, *args, **kwargs):
            if task_request(prompt).get("action") == "rebrief":
                return dict(coordinate="两条分支使用了不同地址")
            return original(prompt, *args, **kwargs)

        team.run = run
        team.diagnosis = lambda _: dict(strategy="保留当前页面并核对服务地址", target="T3")
        key = self.fixture.begin()
        self.fixture.wait(key, "completed")
        self.visit("w/" + key + "/knowledge")
        p.locator('[data-action=kTab][data-tab=calls]').click()
        p.locator("#k-tools select").select_option("T3")
        p.locator("#k-list .k-row").filter(has_text="主理人调整简报").first.click()
        target = p.locator("#k-detail")
        target.get_by_text("实际派发的修复", exact=True).wait_for()
        for text in ("两条分支使用了不同地址", "T3 · 主理人接手", "保留当前页面并核对服务地址", "该次任务复验通过"):
            self.assertIn(text, target.inner_text())
        self.shot("coordination")
        self.assertFalse(self.errors)

    def test_wide_markdown_is_readable_by_row_without_modifying_the_document(self):
        import test_studio_documents as docs

        p, f = self.page, self.fixture
        docs.StudioFlow.studio_wire(f)
        key = docs.StudioFlow.start(f)
        f.wait(key, "gate")
        p.set_viewport_size(dict(width=1178, height=725))
        self.visit("w/" + key + "/proposal")
        self.tap("editDoc")
        matrix = (
            "# 验收矩阵\n\n## 关键操作\n\n"
            "| 序号 | 场景 | 前置条件 | 样例 | 步骤 | 预期结果 | 核对方式 |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n"
            "| P1 | 预约设备 | 两位成员已登录 | A \\| B | 选择同一时段 | 仅一人成功 | 查看记录 |\n"
            "| P2 | 取消后重订 | 预约存在 | 设备 B | 取消并重新预约 | 历史完整 | 核对两条记录 |\n\n"
            "## 原文示例\n\n"
            '| a | b | c | "><img src=x onerror=alert(1)> | e | f |\n'
            "| --- | --- | --- | --- | --- | --- |\n"
            "| 1 | 2 | 3 | 四 | 五 | 六 |\n"
        )
        p.fill("#panel textarea", matrix)
        p.locator("#panel button[type=submit]").click()
        table = p.locator(".docbody .readingGrid").first
        table.get_by_role("switch").wait_for()
        self.assertTrue(table.get_by_role("switch").is_checked())
        self.assertIn("A | B", table.inner_text())
        self.assertEqual(p.locator(".readingGrid img").count(), 0)
        cell = table.locator("tbody tr").first.locator("td").last
        self.assertEqual(cell.get_attribute("data-field"), "核对方式")
        self.assertEqual(cell.inner_text(), "查看记录")
        for width in [835, 1178]:
            p.set_viewport_size(dict(width=width, height=725))
            self.assertTrue(table.evaluate("x=>x.scrollWidth<=x.clientWidth+1"))
            self.assertTrue(cell.evaluate("x=>getComputedStyle(x).display==='grid'"))
        self.shot("decision-matrix")
        table.get_by_role("switch").uncheck()
        self.assertEqual(table.locator("thead tr th").count(), 7)
        self.assertEqual(table.locator("tbody tr").count(), 2)
        self.assertEqual(cell.evaluate("x=>getComputedStyle(x).display"), "table-cell")
        self.tap("editDoc")
        self.assertEqual(p.locator("#panel textarea").input_value().strip(), matrix.strip())
        self.assertFalse(self.errors)

    def test_product_choice_is_a_separate_discussion_until_explicit_confirmation(self):
        p,f=self.page,self.fixture
        f.studio_wire=types.MethodType(decisions.Decisions.studio_wire,f)
        f.start=types.MethodType(decisions.Decisions.start,f)
        key=decisions.Decisions.prepare(f)
        job=f.wait(key,"paused")
        self.visit("projects")
        p.locator('#filters [data-scope=gate]').click()
        p.locator('.projectcard [data-action=cardDecision]').first.click()
        p.locator("#d-confirm textarea").wait_for()
        self.tap("close")
        p.locator('a[href="#projects"]').first.click()
        p.locator('#filters [data-scope=gate].active').wait_for()
        self.visit("w/"+key+"/graph")
        p.locator("#livework .needsinput").filter(has_text="待讨论").click()
        p.locator("#d-confirm textarea").wait_for()
        self.tap("close")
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
            if tid == "T1" and context.get("current_subtask") == "T1.2" and context["action"] == "implement":
                result["strategy"] = dict(reason="核实显示层的输入", trace="first-diagnostic")
            if tid == "T1" and context["action"] == "repair":
                result["lesson"] = dict(
                    symptom="大整数在数量展示时变成零", cause="展示层读取了错误的值",
                    when="计算结果传递给展示层", action="保留整数计算结果，再进行展示",
                    avoid="重复改写已经通过的计算模块", exception="输入校验本身出错时先修复输入",
                )
            if references.current():
                references.collect([
                    dict(source="requirement", start=0, end=8, at=1700000000, mode="read",
                         paged=True, next_start=8),
                    dict(at=1700000001, mode="search", query="预约", found=True,
                         hits=[dict(source="specification", start=0)]),
                    dict(at=1700000002, mode="read", query="未知词条", found=False),
                    dict(at=1700000003, mode="index"),
                ])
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
        self.assertIn("请求 4 次，返回正文 2 次，未命中 1 次", p.locator("#k-detail").inner_text())
        self.assertIn("按页返回 · 第 1 至 8 个字符", p.locator("#k-detail").inner_text())
        self.assertIn("检索命中", p.locator('.k-sources [data-source="specification"]').inner_text())
        self.assertIn("已查阅", p.locator('.k-sources [data-source="requirement"]').inner_text())
        self.assertIn("上下文分配",p.locator("#k-detail").inner_text())
        p.locator("#k-detail .k-brief").wait_for()
        self.assertIn("show.py", p.locator("#k-detail .k-hints").inner_text())
        search = p.get_by_label("搜索此次调用的快照")
        search.fill("预约")
        search.press("Enter")
        p.locator("#k-snapshot-hits .k-source").first.click()
        self.tap("kBack")
        p.locator(".k-metrics").wait_for()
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
        panel = p.locator("#k-detail")
        self.assertIn("展示层读取了错误的值", panel.inner_text())
        self.assertIn("当时仍未通过的做法", panel.inner_text())
        self.assertNotIn("first-diagnostic", panel.inner_text())
        raw = panel.locator("summary").filter(has_text="变更与尝试原文")
        raw.click()
        self.assertIn("first-diagnostic", panel.inner_text())
        raw.click()
        status = p.locator("#k-list .k-row small").first
        self.assertTrue(status.evaluate("el => el.clientWidth >= el.scrollWidth"))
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
