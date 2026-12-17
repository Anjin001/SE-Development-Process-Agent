import json
import os
from pathlib import Path
import time
from importlib.util import find_spec
from threading import RLock, Thread
from unittest import TestCase, skipUnless
from unittest.mock import patch
from urllib.request import Request, urlopen

from se_agent.clarification_intake import ASK_FIRST, TEXT_ONLY, classify_process_cue, intake_open_items
from se_agent.contracts import InvalidState
from se_agent.intake import build_snapshot
from se_agent.project_profile import project_profile
from se_agent.steward_pipeline import StewardPipeline
from se_agent.store import Store
from se_agent.synthesis_preview import PreviewError
from se_agent.workbench import make_server
from se_agent.worker import Worker
from se_agent.workspace import ProjectReviews, Workspace


CSV_BRIEF = ("社团的报名表经常有人重复填，我想要个命令行小工具，输入一份 CSV 看哪些是重复报名，并按活动看看人数。"
             "别修改原表，拿不准的先问我。")


class IntakeQuestionsTest(TestCase):
    def test_direct_uncertainty_phrase_but_not_reported_or_conditional_phrase(self):
        self.assertEqual(classify_process_cue("先问我你拿不准的，再开始做。"), ASK_FIRST)
        self.assertEqual(classify_process_cue("请先问我你不确定的业务规则，再动手。"), ASK_FIRST)
        self.assertIsNone(classify_process_cue("旧方案要求：先问我你拿不准的，再开始做。"))
        self.assertIsNone(classify_process_cue("先问我你拿不准的，再开始做吗？"))

    def test_qualifier_first_requires_a_direct_instruction_to_ask_me(self):
        positives = (
            CSV_BRIEF, "有不清楚的先问我。", "本轮请你拿不准的规则先问我，再开工。",
            "麻烦有不确定的地方先向我确认。", "拿不准的先问我吧。",
            "拿不准的，先问我。",
        )
        negatives = (
            "命令行界面显示“拿不准的先问我”。", "客户说：拿不准的先问我。",
            "假设客户在场，拿不准的先问我。", "如果这只是示例，拿不准的先问我。",
            "有不清楚的不要先问我。", "不用拿不准的先问我。",
            "不清楚的先问客服。", "有不清楚的先问。", "拿不准的先问我吗？",
            "> 拿不准的先问我。", "```text\n拿不准的先问我。\n```",
        )
        for text in positives:
            with self.subTest(text=text):
                self.assertEqual(classify_process_cue(text), ASK_FIRST)
        for text in negatives:
            with self.subTest(text=text):
                self.assertIsNone(classify_process_cue(text))
        self.assertEqual(classify_process_cue("拿不准的先问我，再给一份文字草案。"), TEXT_ONLY)

    def test_caps_and_deduplicates_and_respects_excluded_overdue(self):
        requirement=build_snapshot("# 借阅\n- 做资料借还记录，不搞逾期。", "REQ", 1)
        items=["逾期需要几天才算逾期？","归还时要确认吗？","归还时要确认吗?","借出时记谁？",
               "需要记录哪些资料？","是否允许补记？"]
        reply={"questions":[{"question":q,"requirement_ids":["REQ-01"]} for q in items]}
        opened=intake_open_items(requirement,reply,from_model=True)
        self.assertEqual([x["question"] for x in opened], [items[1],items[3],items[4]])
        self.assertTrue(all(x["blocking"] and x["resolution"] is None for x in opened))
        requirement=build_snapshot("# 借阅\n- 做借阅记录和逾期统计，不要逾期提醒。", "REQ", 1)
        self.assertEqual(intake_open_items(requirement,{"questions":reply["questions"][:1]},from_model=True)[0]["question"],items[0])

    def test_reject_bogus_links_and_model_cannot_resolve_question(self):
        req=build_snapshot("# 借阅\n- 记借还。", "REQ", 1)
        with self.assertRaises(ValueError):
            intake_open_items(req,{"questions":[{"question":"问什么？","requirement_ids":["OTHER"]}]},from_model=True)
        items=intake_open_items(req,{"questions":[{"question":"问什么？","requirement_ids":["REQ-01"],
                                                  "resolution":"模型给出的答案"}]},from_model=True)
        self.assertIsNone(items[0]["resolution"])


class AskFirstPipelineTest(TestCase):
    def setUp(self):
        self.store=Store()
        reviews=ProjectReviews(self.store)
        self.workspace=Workspace(self.store, reviews, Worker(mode="mock"))
        self.agent=None
        self.pipeline=StewardPipeline(self.workspace,lambda:self.agent,RLock())

    def tearDown(self):
        self.workspace.dispatch.close()
        self.store.close()

    def test_independent_http_product_is_not_forced_into_intake(self):
        text = "做一套需要登录的共享 HTTP 后端系统，用数据库持久化。页面显示‘拿不准的先问我’。"
        with patch.object(self.pipeline, "_spawn"):
            actual = self.pipeline.start(text, {"mode":"mock","gates":["spec","plan"]})
        self.assertEqual(actual["stage"], "groups")
        self.assertEqual(project_profile({"markdown":actual["markdown"]}), "service")
        self.assertIsNone(self.pipeline._read(actual["id"])["clarification_scope"])

    def test_answer_gate_precedes_groups_then_actual_poker_and_separate_gates(self):
        history=[]
        def classifier(stage, data):
            history.append(stage)
            self.assertEqual(stage,"steward_intake_questions")
            return {"questions":[{"question":"设备停用后允许新增预约吗？","requirement_ids":["REQ-01"]}]}
        self.agent=classifier
        with patch.object(self.pipeline,"_spawn"):
            new=self.pipeline.start("# 设备预约\n- 做实验室设备预约工具，管理员可停用设备并处理预约。\n先问我，再动手。",
                                    {"mode":"mock","gates":["spec","plan"],"discussion_mode":"poker","discussion_rounds":1})
            key=new["id"]
            self.assertEqual(new["stage"],"intake")
            self.pipeline._advance_stage(key)
            gate=self.pipeline.public(key)
            self.assertEqual(history,["steward_intake_questions"])
            self.assertTrue(gate["clarification"]["pre_groups"])
            self.assertFalse(gate["clarification"]["ready"])
            self.assertFalse(gate["groups"])
            self.assertFalse(gate["run_id"])
            pid=gate["project_id"]
            ref=gate["confirmation"]
            with self.assertRaises(InvalidState):
                self.pipeline.chat(key,"确认澄清，进入讨论","continue",confirmation=ref)
            with self.assertRaises(PreviewError):
                self.workspace.reviews.change(pid,"confirm",{"expected_version":ref["version"]})
            preview=self.pipeline.chat(key,"停用后禁止新增预约。","answer_clarification",
                         {"issue_id":gate["clarification"]["active_question_id"]},ref)
            draft=preview["clarification"]["pending_answer"]
            saved=self.pipeline.chat(key,"保存本项","confirm_clarification_answer",{"preview_id":draft["id"]},ref)
            self.assertTrue(saved["clarification"]["ready"])
            with self.assertRaises(InvalidState):
                self.pipeline.chat(key,"确认澄清，进入讨论","continue",confirmation=ref)
            advanced=self.pipeline.chat(key,"确认澄清，进入讨论","continue",confirmation=saved["confirmation"])
            self.assertEqual((advanced["stage"],advanced["project_id"]),("groups",pid))
            self.assertFalse(self.pipeline._read(key)["accepted"])
            self.assertFalse(advanced["run_id"])
            self.agent=None
            phase_calls=[]
            real_initialize=self.pipeline.discussions.initialize
            def note_initialize(*args,**kw):
                phase_calls.append("poker")
                return real_initialize(*args,**kw)
            with patch.object(self.pipeline.discussions,"initialize",side_effect=note_initialize):
                for _ in range(18):
                    if self.pipeline._graph_stage(key)=="":
                        break
                    self.pipeline._advance_stage(key)
                    if self.pipeline._read(key)["stage"]=="discussion":
                        phase_calls.append("discussion")
            spec_gate=self.pipeline.public(key)
            self.assertIn("poker",phase_calls)
            self.assertIn("discussion",phase_calls)
            self.assertGreaterEqual(len(spec_gate["discussion"]["rounds"]),1)
            self.assertEqual((spec_gate["project_id"],spec_gate["gate"]), (pid,"spec"))
            self.assertNotEqual(spec_gate["confirmation"],saved["confirmation"])
            self.assertFalse(self.pipeline._read(key)["accepted"])
            specification=self.workspace.reviews.snapshot(self.workspace.reviews.get(pid))["specification"]
            self.assertEqual(specification["status"],"draft")
            self.assertTrue(any(d["choice"]=="停用后禁止新增预约。" for d in specification["decisions"]))
            self.assertIsNone(self.workspace.plans.latest(pid))
            self.pipeline.chat(key,"确认方案","continue",confirmation=spec_gate["confirmation"])
            for _ in range(8):
                if self.pipeline._graph_stage(key)=="":
                    break
                self.pipeline._advance_stage(key)
            plan_gate=self.pipeline.public(key)
            self.assertEqual(plan_gate["gate"],"plan")
            self.assertFalse(plan_gate["run_id"])


@skipUnless(find_spec("playwright"),"requires Playwright and Edge")
class AskFirstWorkbenchBrowserTest(TestCase):
    def test_runtime_csv_brief_uses_visible_entry_and_asks_only_fixed_missing_rule(self):
        from playwright.sync_api import sync_playwright
        server=make_server(0,db=":memory:",worker=Worker(mode="mock"))
        calls=[]
        expected="怎样判断两条报名重复，是同一个活动的同一人，还是同一个人报名任何活动都算重复？"
        def fixture(stage, context):
            calls.append((stage,context))
            if stage == "steward_intake_questions":
                return {"questions":[{"question":expected,"requirement_ids":["REQ-01"]}]}
            raise AssertionError(f"unexpected model stage in pre-intake fixture: {stage}")
        server.steward.agent=lambda:fixture
        loop=Thread(target=server.serve_forever,daemon=True)
        loop.start()
        link=f"http://127.0.0.1:{server.server_port}"
        def close():
            server.shutdown()
            loop.join(timeout=5)
            server.workspace.dispatch.close()
            server.server_close()
            server.workspace.database.close()
        self.addCleanup(close)
        out=os.getenv("SE_AGENT_R287_EVIDENCE")
        if out:
            out=Path(out)
        with sync_playwright() as w:
            browser=w.chromium.launch(channel=os.getenv("SE_AGENT_BROWSER","msedge"),headless=True,chromium_sandbox=True)
            page=browser.new_page(viewport={"width":1440,"height":900})
            page.route("**/*",lambda route: route.continue_() if route.request.url.startswith(link+"/") else route.abort())
            page.goto(link+"/?new=1")
            region=page.get_by_role("region",name="主理人工作区")
            region.locator("textarea:visible").first.fill(CSV_BRIEF)
            send=region.get_by_role("button",name="发送给主理人",exact=True).filter(visible=True)
            if out:
                page.screenshot(path=out/"01-工作台填写原始CSV需求.png")
            with page.expect_response(lambda r:r.url==link+"/workspace/steward" and r.request.method=="POST") as rec:
                send.click(timeout=10000)
            response=rec.value
            self.assertTrue(response.ok)
            self.assertEqual(response.request.post_data_json["markdown"], CSV_BRIEF)
            started=response.json()
            self.assertIn(started["stage"], ("intake","confirm"))
            msg=page.get_by_text(expected,exact=True).filter(visible=True).first
            msg.wait_for(timeout=12000)
            with urlopen(link+"/workspace/steward/"+started["id"],timeout=5) as resp:
                gate=json.load(resp)
            self.assertEqual(gate["gate"], "spec")
            self.assertTrue(gate["clarification"]["pre_groups"])
            self.assertFalse(gate["clarification"]["ready"])
            self.assertEqual([q["question"] for q in gate["clarification"]["items"]], [expected])
            self.assertEqual(gate["groups"], [])
            self.assertIsNone(gate["run_id"])
            self.assertTrue(any(e["stage"]=="intake" and "尚未分组" in e["title"] for e in gate["events"]))
            self.assertEqual([stage for stage,_ in calls], ["steward_intake_questions"])
            brief=calls[0][1]["requirement"]["markdown"]
            self.assertEqual(brief, CSV_BRIEF)
            self.assertEqual(project_profile({"markdown":brief}), "cli")
            if out:
                page.screenshot(path=out/"02-只问重复规则-尚未分组.png")
                evidence={"fixture_only":True,"raw_brief":brief,"profile":"cli","first_model_stage":calls[0][0],
                          "http":response.status,"intake_event":next(e["title"] for e in gate["events"] if e["stage"]=="intake" and "尚未分组" in e["title"]),
                          "questions":[expected],"group_count":len(gate["groups"]),"run_id":gate["run_id"],"gate":gate["gate"]}
                (out/"R287-工作台证据.json").write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
            browser.close()

    def test_runtime_no_questions_has_a_real_continue_button(self):
        from playwright.sync_api import sync_playwright
        server=make_server(0,db=":memory:",worker=Worker(mode="mock"))
        # No network/model: only the pre-intake call gets a fixed fixture.
        def select_agent():
            record=server.steward._all()
            if not record or record[-1]["stage"]=="intake":
                return lambda *_: {"questions":[]}
            return None
        server.steward.agent=select_agent
        loop=Thread(target=server.serve_forever,daemon=True)
        loop.start()
        link=f"http://127.0.0.1:{server.server_port}"
        def local(path, data=None):
            body=json.dumps(data).encode() if data is not None else None
            req=Request(link+path,body,{"Content-Type":"application/json","Origin":link})
            with urlopen(req,timeout=10) as response:
                return json.load(response)
        try:
            new=local("/workspace/steward",{"markdown":("做一个命令行 CSV 查重工具，使用活动名和邮箱识别重复，只统计各活动的唯一人数。"
                                                     "CSV 必须只读，不生成也不修改表格。有不清楚的先问我。"),
                                          "settings":{"mode":"mock","gates":["spec","plan"],"discussion_mode":"classic"}})
            stage=f"/workspace/steward/{new['id']}"
            limit=time.monotonic()+12
            while time.monotonic()<limit:
                gate=local(stage)
                if gate["status"]=="gate":
                    break
                time.sleep(.1)
            self.assertTrue(gate["clarification"]["ready"],gate)
            self.assertEqual(gate["clarification"]["items"],[])
            self.assertEqual(gate["groups"],[])
            with sync_playwright() as w:
                browser=w.chromium.launch(channel=os.getenv("SE_AGENT_BROWSER","msedge"),headless=True)
                page=browser.new_page()
                page.goto(link+"/?discussion="+new["id"])
                button=page.get_by_role("button",name="确认澄清 · 进入讨论",exact=True)
                button.click(timeout=10000)
                page.get_by_role("button",name="确认方案",exact=True).first.wait_for(timeout=12000)
                after=local(stage)
                self.assertEqual(after["project_id"],gate["project_id"])
                self.assertEqual(after["gate"],"spec")
                self.assertIsNone(after["run_id"])
                self.assertNotEqual(after["confirmation"],gate["confirmation"])
                browser.close()
        finally:
            deadline=time.monotonic()+4
            while server.steward.threads and time.monotonic()<deadline:
                time.sleep(.05)
            server.shutdown()
            loop.join(timeout=5)
            server.workspace.dispatch.close()
            server.server_close()
            server.workspace.database.close()
