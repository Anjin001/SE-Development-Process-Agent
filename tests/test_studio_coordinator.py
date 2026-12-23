"""Project-level conversations use real workspaces and records. Only the model is offline."""

import json
import os
from pathlib import Path
import threading
import unittest

import test_outcome_flow as flow
import test_scoped_checks as scoped
import test_studio_ui as ui

from se_agent.contracts import InvalidState
from se_agent.outcome.portal import overview, verified_count
from se_agent.studio import decisions


def stub(team, handler):
    original = team.run

    def run(prompt, *args, **kwargs):
        if prompt.startswith("# 项目主理人"):
            return json.dumps(handler(json.loads(prompt.splitlines()[-1])), ensure_ascii=False)
        return original(prompt, *args, **kwargs)

    team.run = run


class Lead(unittest.TestCase):
    def test_recheck_requires_same_attempt_and_workbench_proof(self):
        record = dict(check_id="a", commit_sha="current", tool="workbench", kind="test",
                      status="passed", exit_code=0)
        artifact = dict(attempt_id="a1", commit_sha="current")
        params = [dict(state="done"), dict(id="a1"), artifact]
        self.assertEqual(1, verified_count(*params, dict(verified_checks=[record])))
        for change in [dict(commit_sha="old"), dict(tool="agent"), dict(exit_code=3),
                       dict(status="failed"), dict(check_id=None)]:
            self.assertEqual(0, verified_count(*params, dict(verified_checks=[record, {**record, **change}])))
        for state, attempt in [("ready", "a1"), ("done", "a2")]:
            self.assertEqual(0, verified_count(dict(state=state), dict(id=attempt), artifact,
                                               dict(verified_checks=[record])))

    def test_conversation_targets_a_step_without_forwarding_the_user_thread(self):
        f = flow.RealFlow()
        f.setUp()
        self.addCleanup(f.doCleanups)
        work = scoped.configure(f.cli)
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        calls, answers = [], []
        private = "猜测可能是保密的结算逻辑"
        action = "修正展示精度并用真实边界输入复验"

        def hold(tid, path, payload):
            calls.append(payload)
            if tid == "T1" and payload.get("current_subtask") == "T1.2" and not entered.is_set():
                entered.set()
                release.wait(60)
            return work(tid, path, payload)

        def lead(ctx):
            answers.append(ctx)
            if "错误编号" in ctx["message"]:
                return dict(target="T1.77", instruction=action)
            return dict(target="T1.2", instruction=action, reply="已查阅输出分支")

        f.cli.fail = hold
        stub(f.cli, lead)
        key = f.begin()
        f.wait_entered(key, entered)
        job = f.pipeline.public(key)
        rid = job["run_id"]
        args = dict(run_id=rid, hint="T1.2")
        before = f.store.board.info(rid)["calls"]
        try:
            with self.assertRaises(InvalidState):
                f.pipeline.chat(key, "请修复", "coordinate", {"run_id": "old"})
            self.assertEqual(before, f.store.board.info(rid)["calls"])
            draft = f.pipeline.chat(key, "让 T1 修复，" + private, "lead_ask", args)
            self.assertEqual("已查阅输出分支", draft["messages"][-1]["text"])
            self.assertTrue(answers[-1]["question_only"])
            self.assertTrue(answers[-1]["progress"]["T1"]["steps"]["items"])
            self.assertEqual("T1", answers[-1]["inspecting"])
            self.assertEqual("T1.2", answers[-1]["focus"])
            result = f.pipeline.chat(key, "错误编号", "coordinate", args)
            self.assertIn("没有这个子任务", result["messages"][-1]["text"])
            self.assertFalse(f.store.board.entries(rid))
            request = dict(args, request_id="same-fix")
            receipt = f.pipeline.chat(key, private + "。请解决显示错误", "coordinate", request)
            after = len(answers)
            f.pipeline.chat(key, private + "。请解决显示错误", "coordinate", request)
            self.assertEqual(after, len(answers))
            self.assertIn("T1.2 已登记", receipt["messages"][-1]["text"])
            item, = f.store.board.entries(rid)
            self.assertEqual(("steward", "T1.2", action),
                             (item["owner"], item["payload"]["subtask"], item["payload"]["text"]))
        finally:
            release.set()
        f.wait(key, "completed", seconds=150)
        view = overview(f.pipeline, job["project_id"], rid, "local")
        receipt, = view["instructions"]
        owner = next(n for n in view["nodes"] if n["id"] == receipt["task"])
        self.assertEqual("verified", receipt["state"])
        self.assertEqual("主理人", receipt["actor"])
        self.assertEqual(owner["attempt"], receipt["attempt"])
        self.assertEqual(receipt["measured"]["attempt"], receipt["attempt"])
        self.assertGreater(receipt["measured"]["seq"], receipt["measured"]["prompt"])
        self.assertGreater(receipt["measured"]["passed"], 0)
        self.assertGreater(owner["verified"], 0)
        self.assertIn(action, json.dumps(calls, ensure_ascii=False))
        self.assertNotIn(private, json.dumps(calls, ensure_ascii=False))

    def test_live_product_question_blocks_only_affected_branch_until_decided(self):
        f = flow.RealFlow()
        f.setUp()
        self.addCleanup(f.doCleanups)
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        seen = []
        question, draft = "是否允许查看他人记录？", "所有人都能看"
        final = "仍然只允许查看本人预约记录"

        def hold(tid, folder, payload):
            seen.append(payload)
            if tid in ("T1", "T2"):
                if tid == "T1" and not entered.is_set():
                    entered.set()
                    release.wait(60)
                if tid == "T1":
                    (folder / "page.py").write_text("path='/booking'\n")
                else:
                    (folder / "service.py").write_text("routes={'/booking': 'ok'}\n")
                (folder / tid).write_text("import " + ("page" if tid == "T1" else "service"))
                return dict(summary="分支实测", checks=[["python", tid]])

        def lead(ctx):
            if "修复" in ctx["message"]:
                return dict(target="T1", instruction="暂时尝试全员公开")
            return dict(target="T1", decision_request=dict(question=question, options=[draft, "保持原范围"]),
                        instruction="不应下发")

        f.cli.fail = hold
        stub(f.cli, lead)
        key = f.begin()
        f.wait_entered(key, entered)
        job = f.pipeline.public(key)
        rid, project = job["run_id"], job["project_id"]
        args = dict(run_id=rid, hint="T1")
        try:
            f.pipeline.chat(key, draft, "lead_ask", args)
            self.assertFalse(decisions.listing(f.store, rid))
            answer = f.pipeline.chat(key, draft, "coordinate", args)
            self.assertIn(question, answer["messages"][-1]["text"])
            self.assertIn(question, answer["decisions_waiting"][0]["question"])
            case, = decisions.listing(f.store, rid)
            self.assertIn("T2", case["retained"])
            self.assertIn("T1", case["busy"])
            with self.assertRaises(InvalidState):
                decisions.decide(f.pipeline, project, rid, {**case, "text": final})
            paused = f.pipeline.chat(key, "先修复", "coordinate", args)
            self.assertIn("取舍", paused["messages"][-1]["text"])
            self.assertFalse(f.store.board.entries(rid))
        finally:
            release.set()
        f.wait(key, "paused")
        self.assertEqual(f.store.snapshot(rid)["tasks"]["T2"]["state"], "done")
        current, = decisions.listing(f.store, rid)
        decisions.decide(f.pipeline, project, rid, {**current, "text": final})
        f.wait(key, "completed", seconds=145)
        actions = overview(f.pipeline, project, rid, "local")["instructions"]
        self.assertEqual(actions[0]["actor"], "产品决定")
        self.assertEqual(actions[0]["state"], "verified")
        self.assertNotIn(draft, json.dumps(seen, ensure_ascii=False))
        self.assertIn(final, json.dumps(seen, ensure_ascii=False))


@unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires a local Playwright browser")
class LeadUI(unittest.TestCase):
    setUp = ui.StudioUI.setUp
    window = ui.StudioUI.window
    visit = ui.StudioUI.visit
    tap = ui.StudioUI.tap

    def capture(self, name):
        if os.getenv("SE_STEPS_SHOTS"):
            self.page.screenshot(path=str(Path(os.environ["SE_STEPS_SHOTS"]) / (name + ".png")),
                                 animations="disabled")

    def test_ask_at_home_coordinate_on_graph_and_observe_proof_back_at_home(self):
        from playwright.sync_api import expect

        f, p = self.fixture, self.page
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        calls, prompts = [], []
        question = "提交预约时提示找不到页面，能看出原因吗？"
        request = "请查清预约提交失败的原因，协调处理。"
        task = "统一预约入口与服务端地址，用真实请求验证预约结果。"

        def hold(tid, path, ctx):
            calls.append(ctx)
            if tid == "T3" and not entered.is_set():
                entered.set()
                release.wait(95)

        def lead(ctx):
            prompts.append(ctx)
            return dict(reply="页面和服务使用了不同的预约地址，正在联调。", target="T3", instruction=task)

        self.team.fail = hold
        stub(self.team, lead)
        key = f.begin()
        f.wait_entered(key, entered)
        rid = f.pipeline.public(key)["run_id"]
        try:
            self.visit("w/" + key + "/home")
            p.fill("#compose", question)
            p.click("#leadQuestion")
            expect(p.locator("#thread")).to_contain_text("正在联调", timeout=18000)
            self.assertTrue(prompts[-1]["question_only"])
            self.assertFalse(f.store.board.pending(rid, "T3"))
            self.visit("w/" + key + "/graph")
            self.tap("lead")
            expect(p.locator("#leadHistory")).to_contain_text(question)
            p.locator("#agentform textarea").fill(request)
            p.locator("#agentform [type=submit]").click()
            expect(p.locator("#leadHistory .lead-state").first).to_have_text("已派发", timeout=16000)
            self.assertFalse(prompts[-1]["question_only"])
            item, = f.store.board.pending(rid, "T3")
            self.assertEqual(item["payload"]["text"], task)
            self.capture("lead-graph")
            p.set_viewport_size(dict(width=980, height=690))
            self.capture("lead-narrow")
            p.set_viewport_size(dict(width=1360, height=852))
            self.tap("close")
            self.visit("w/" + key + "/home")
            expect(p.locator("#thread .lead-state").first).to_have_text("已派发")
            p.fill("#compose", "我先想一想")
            self.capture("lead-before")
        finally:
            release.set()
        f.wait(key, "completed", seconds=160)
        expect(p.locator("#thread .lead-state").first).to_have_text("节点已复验", timeout=16000)
        expect(p.locator("#thread .lead-item").first).to_contain_text("项实测通过")
        expect(p.locator("#compose")).to_have_value("我先想一想")
        self.assertNotIn(question, json.dumps(calls, ensure_ascii=False))
        self.assertNotIn(request, json.dumps(calls, ensure_ascii=False))
        self.assertIn(task, json.dumps(calls, ensure_ascii=False))
        self.capture("lead-done")
        # The long planning entry used to push the minutes onto a second line.
        stamps = p.locator(".updates li small")
        expect(stamps.first).to_be_visible()
        split_times = stamps.evaluate_all("""xs => xs.filter(x =>
          x.getBoundingClientRect().height > parseFloat(getComputedStyle(x).lineHeight) + 1
        ).map(x => x.textContent)""")
        self.assertEqual(split_times, [])
        expect(p.locator(".updates li span").first).to_have_attribute(
            "title", p.locator(".updates li span").first.text_content()
        )
        p.locator("#chatbox .primary").click()
        expect(p.locator("#notice")).to_contain_text("草稿")
        self.assertEqual(f.pipeline.public(key)["status"], "completed")
        self.assertFalse(self.errors)
