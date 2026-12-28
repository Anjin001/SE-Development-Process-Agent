"""Run the actual web UI against temporary SQLite/Git. No provider connection."""

import os
import threading
import unittest
from zipfile import ZipFile

try:
    from . import test_outcome_flow as flow
except ImportError:
    import test_outcome_flow as flow


@unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires Playwright and a local browser")
class RunDesk(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright

        self.fixture = flow.RealFlow()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.team = self.fixture.cli
        self.team.api_key, self.team.base_url = None, ""
        self.pipeline = self.fixture.pipeline
        self.fixture.http()
        self.url = f"http://127.0.0.1:{self.fixture.server.server_port}"
        runtime = sync_playwright().start()
        self.addCleanup(runtime.stop)
        browser = runtime.chromium.launch(
            channel=os.environ.get("SE_AGENT_BROWSER", "msedge"), headless=True, chromium_sandbox=True
        )
        self.addCleanup(browser.close)
        self.errors = []
        self.browser = browser
        self.page = self.window()

    def window(self):
        page = self.browser.new_page(viewport={"width": 1360, "height": 852}, locale="zh-CN")
        page.set_default_timeout(9000)
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(self.url + "/") else r.abort())
        return page

    def visit(self, key, extra=""):
        self.page.goto(self.url + "/?discussion=" + key + extra, wait_until="domcontentloaded")

    def button(self, name, scope=None):
        return (scope or self.page).get_by_role("button", name=name, exact=True)

    def test_follow_up_from_boundary_without_starting_development(self):
        job = self.pipeline.start(
            "仪器预约，管理员审批后生效", dict(engine="outcome", discussion_mode="classic", gates=["spec"])
        )
        current = self.fixture.wait(job["id"], "gate")
        self.assertEqual(current["gate"], "boundary")
        p = self.page
        self.visit(job["id"])
        prompt = p.locator(".ow-question")
        prompt.wait_for()
        self.assertIn("占用", prompt.inner_text())
        self.assertEqual(p.get_by_text(current["boundary"]["question"], exact=True).count(), 1)
        p.locator(".wb-home .sw-compose-row textarea").fill("必须占用，拒绝后释放")
        self.button("发送给主理人").click()
        p.locator(".ow-plan-preview").wait_for(timeout=30000)
        self.assertEqual("必须占用，拒绝后释放", self.team.latest[0]["answer"])
        current = self.pipeline.public(job["id"])
        self.assertEqual(current["gate"], "spec")
        self.assertFalse(current["run_id"])
        self.button("阅读全文").click()
        self.assertIn(current["summary"]["markdown"].strip(), p.locator("dialog.ow-modal pre").text_content())
        self.button("关闭", p.locator("dialog.ow-modal")).click()
        self.assertFalse(self.errors)

    def test_inspect_files_evidence_and_history_on_small_and_large_screens(self):
        key = self.fixture.begin()
        job = self.fixture.wait(key, "completed")
        self.visit(key)
        p = self.page
        self.button("查看编排", p.locator(".ow-jump")).click()
        p.locator('.ow-task[data-task="T3"]').click()
        p.locator(".ow-panel-head h3").filter(has_text="合并分支").wait_for()
        self.assertIn("T2", p.locator(".ow-panel .ow-chips").first.inner_text())
        initial_scale = p.locator(".ow-zoom button").nth(1).inner_text()
        self.button("缩小画布").click()
        self.assertNotEqual(initial_scale, p.locator(".ow-zoom button").nth(1).inner_text())
        p.locator(".ow-zoom button").nth(1).click()
        self.assertEqual(initial_scale, p.locator(".ow-zoom button").nth(1).inner_text())
        self.button("进入对话", p.locator(".ow-panel")).click()
        prompt = p.locator(".ow-bubble.prompt").first
        prompt.locator("summary").first.click()
        self.assertIn("冲突", prompt.locator("pre").first.inner_text())
        self.assertIn(prompt.locator("pre").first.text_content(), self.team.calls)
        self.assertIn("panel=chat", p.url)
        p.reload(wait_until="domcontentloaded")
        p.locator(".ow-bubble.prompt").first.wait_for()
        self.button("实测", p.locator(".ow-panel-tabs")).click()
        p.locator(".ow-record").first.wait_for()
        self.assertIn("route mismatch", p.locator(".ow-panel").inner_text())
        self.button("文件", p.locator(".ow-panel-tabs")).click()
        p.locator(".ow-file").filter(has_text="page.py").first.click()
        p.locator(".ow-modal .ow-fold summary").first.click()
        self.assertIn("/reserve", p.locator(".ow-modal .ow-fold pre").inner_text())
        self.assertIn("/booking", p.locator(".ow-modal .ow-fold pre").inner_text())
        self.button("关闭", p.locator(".ow-modal")).click()
        self.button("执行记录", p.locator(".ow-tabs")).click()
        p.get_by_label("按节点筛选").select_option("T3")
        p.get_by_label("按尝试筛选").select_option(index=1)
        self.button("异常与冲突").click()
        p.locator(".ow-event").filter(has_text="该节点后续已通过").first.wait_for()
        p.get_by_label("搜索执行记录").fill("route mismatch")
        self.assertGreaterEqual(p.locator(".ow-event").count(), 1)
        p.locator(".ow-event .ow-fold summary").first.click()
        self.assertIn("route mismatch", p.locator(".ow-event .ow-fold[open] pre").first.inner_text())
        self.button("交付版本", p.locator(".ow-tabs")).click()
        with p.expect_download() as saved:
            p.locator('.ow-download[download="source.zip"]').click()
        with ZipFile(saved.value.path()) as archive:
            self.assertIn(b"/booking", archive.read("page.py"))
        self.assertIn(job["delivery"]["release_id"], p.locator(".ow-version-detail").inner_text())
        self.assertNotIn("文件缺失或校验异常", p.locator(".ow-version-detail").inner_text())
        with p.expect_download() as product:
            p.locator('.ow-download[download="sample.txt"]').click()
        self.assertEqual("sample.txt", product.value.suggested_filename)
        self.assertEqual(b"booked", product.value.path().read_bytes())
        p.set_viewport_size({"width": 390, "height": 844})
        self.button("编排画布", p.locator(".ow-tabs")).click()
        p.locator('.ow-task[data-task="T4"]').click()
        self.button("实测", p.locator(".ow-panel-tabs")).click()
        p.locator(".ow-record .ow-file").filter(has_text="sample.txt").first.click()
        self.assertEqual("booked", p.locator("dialog.ow-modal pre").first.inner_text())
        self.button("关闭", p.locator(".ow-modal")).click()
        self.button("返回画布", p.locator(".ow-panel")).first.click()
        self.assertTrue(p.locator(".ow-graph").is_visible())
        self.assertTrue(p.locator(".ow-panel").is_hidden())
        self.assertEqual(p.evaluate("document.documentElement.scrollWidth"), 390)
        self.assertFalse(self.errors)

    def test_consultation_is_visible_in_both_node_transcripts(self):
        try:
            from .test_outcome_consultation import route_question
        except ImportError:
            from test_outcome_consultation import route_question

        asked, _ = route_question(self.team)
        key = self.fixture.begin()
        self.fixture.wait(key, "completed")
        self.assertEqual(1, len(asked))
        self.visit(key, "&ow=graph&node=T3&panel=chat")
        p = self.page
        request = p.locator(".ow-consult").filter(has_text="T3 向 T2 请教")
        request.locator("summary").click()
        self.assertIn("endpoint mismatch", request.locator("pre").text_content())
        self.assertIn("服务端接收 /booking", p.locator(".ow-chats").inner_text())
        self.assertIn("后续复验通过", p.locator(".ow-chats").inner_text())
        self.button("查看 T2 的对话").click()
        peer = p.locator(".ow-consult").filter(has_text="T2 给 T3 的建议")
        peer.wait_for()
        self.assertIn("服务端实际接收哪个路径", peer.inner_text())
        self.assertIn("服务端接收 /booking", peer.inner_text())
        self.assertIn("node=T2", p.url)
        self.button("执行记录", p.locator(".ow-tabs")).click()
        event = p.locator(".ow-event").filter(has_text="节点协商").filter(has_text="服务端接收 /booking")
        event.first.wait_for()
        self.assertFalse(self.errors)

    def test_manual_interruption_edit_terminal_and_return_in_same_run(self):
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def block(tid, root, payload):
            if tid == "T3" and payload["action"] == "implement":
                (root / "partial.py").write_text("name='first'\n")
                entered.set()
                release.wait(48)

        self.team.fail = block
        original = self.team.run

        def describe(prompt, workdir=None, **kw):
            if prompt.startswith("用户选择了问节点"):
                return '{"ask_node":"请核对工作副本，解释你保存了哪些改动。"}'
            if prompt == "请核对工作副本，解释你保存了哪些改动。":
                return "当前文件内容是 " + (workdir / "partial.py").read_text()
            return original(prompt, workdir=workdir, **kw)

        self.team.run = describe
        key = self.fixture.begin()
        self.fixture.wait_entered(key, entered)
        rid = self.pipeline.public(key)["run_id"]
        self.visit(key, "&ow=graph&node=T3")
        p = self.page
        panel = p.locator(".ow-panel")
        try:
            self.button("协作", panel).click()
            panel.get_by_label("协作方式").select_option("repair")
            panel.get_by_label("临时任务名称").fill("复查预约冲突")
            panel.get_by_label("调整依据").fill("不要覆盖我的草稿")
            self.button("详情", panel).click()
            self.button("协作", panel).click()
            self.assertEqual("复查预约冲突", panel.get_by_label("临时任务名称").input_value())
            self.assertEqual("不要覆盖我的草稿", panel.get_by_label("调整依据").input_value())
            self.button("接管节点", panel).click()
            p.locator(".ow-alert").filter(has_text="停稳").wait_for()
        finally:
            release.set()
        self.fixture.wait_held(rid, "T3")
        self.button("交还并复验", panel).wait_for(timeout=14000)
        other = self.window()
        other.goto(p.url, wait_until="domcontentloaded")
        self.button("移交到本窗口", other.locator(".ow-panel")).wait_for()
        self.assertFalse(self.button("交还并复验", other.locator(".ow-panel")).count())
        other.close()
        self.button("文件", panel.locator(".ow-panel-tabs")).click()
        panel.locator(".ow-file").filter(has_text="partial.py").first.click()
        modal = p.locator("dialog.ow-modal")
        self.button("编辑", modal).click()
        modal.get_by_label("文件内容").fill("name='manual'\n")
        self.button("保存改动", modal).click()
        modal.wait_for(state="detached")
        self.assertEqual("name='manual'\n", (self.team.roots["T3"] / "partial.py").read_text())
        self.button("终端", panel).click()
        modal.get_by_label("项目命令").fill('python -c "import partial; print(partial.name)"')
        self.button("执行", modal).click()
        modal.get_by_text("查看实际输出").click()
        self.assertEqual("manual", modal.locator(".ow-fold pre").first.inner_text())
        self.button("关闭", modal).click()
        self.button("进入对话", panel).click()
        panel.get_by_label("消息用途").select_option("question")
        panel.get_by_label("给当前 Agent 发消息").fill("请读取 partial.py")
        self.button("发送提问", panel).click()
        panel.locator(".ow-bubble").filter(has_text="当前文件内容是 name='manual'").first.wait_for()
        self.button("交还并复验", panel).click()
        modal.get_by_label("交接说明").fill("保留我在 partial.py 的修改并复测")
        self.button("交还并复验", modal).click()
        modal.wait_for(state="detached")
        job = self.fixture.wait(key, "completed")
        self.assertEqual(rid, job["run_id"])
        self.assertEqual("name='manual'\n", (self.team.roots["T4"] / "partial.py").read_text())
        self.assertEqual([], self.errors)

    def test_create_from_home_review_group_and_deliver_after_one_confirmation(self):
        # Drive the production path from the actual home form. A double replaces
        # _execute so no real CLI can be run and there is no remote model.
        wire = self.fixture.wire()
        p = self.page
        p.goto(self.url + "/?new=1", wait_until="domcontentloaded")
        self.button("设置预算", p.locator(".wb-home")).wait_for()
        self.button("流程设置", p.locator(".wb-home")).click()
        m = p.locator("dialog.ow-modal")
        m.wait_for()
        self.assertTrue(m.get_by_text("只确认方案，之后自动交付", exact=True).is_visible())
        self.button("关闭", m).click()
        p.locator(".wb-home .sw-compose-row textarea").fill(
            "用户可预约设备并查看自己的预约，管理员管理预约。"
        )
        self.button("发送给主理人").click()
        p.locator(".ow-question").wait_for(timeout=30000)
        key = self.pipeline.list()[0]["id"]
        job = self.pipeline.public(key)
        self.assertEqual(["spec"], job["settings"]["gates"])
        p.locator(".ow-group").first.click()
        self.assertIn("管理员", m.inner_text())
        m.get_by_label("向 A 组提问").fill("为什么推荐这个做法？")
        self.button("向小组提问", m).click()
        m.locator(".ow-bubble").filter(has_text="减少误操作").wait_for()
        self.button("完整提示词与回复", m).click()
        logs = p.get_by_role("dialog", name="A 组 · 完整提示词与回复")
        logs.locator("summary").filter(has_text="答疑").first.wait_for()
        self.assertIn("答疑", logs.inner_text())
        self.button("关闭", logs).click()
        self.button("关闭", m).click()
        self.button("仅自己管理的设备", p.locator(".ow-question")).click()
        self.button("发送给主理人").click()
        p.locator(".ow-plan-preview").wait_for()
        self.assertIn("仅自己管理的设备", p.locator(".ow-plan-preview").inner_text())
        self.button("确认方案", p.locator(".wb-home")).click()
        self.button("查看编排", p.locator(".ow-jump")).wait_for(timeout=35000)
        self.button("查看编排", p.locator(".ow-jump")).click()
        p.locator(".ow-task").first.wait_for()
        self.assertEqual(4, p.locator(".ow-task").count())
        current = self.fixture.wait(key, "completed")
        self.assertTrue(current["delivery"]["release_id"])
        self.assertEqual(len(wire.prompts), current["resource_usage"]["calls"])
        self.assertEqual([], self.errors)

    def test_cli_log_opens_the_same_node_and_only_its_owner_can_interrupt(self):
        from se_agent.codebuddy_runtime import CodeBuddyRecoveryRequired

        wire = self.fixture.wire()
        wire.disputed = False
        entered, stop = threading.Event(), threading.Event()
        self.addCleanup(stop.set)

        def block(tid, root, payload):
            if tid != "T3" or payload["action"] != "implement" or entered.is_set():
                return
            (root / "already.py").write_text("saved=True")
            with wire.condition:
                target = next(t for t in wire.active if t[0] == "task" and t[2] == "T3")
                state = wire.active[target]
                state.update(stop_process=stop.set, call_token="first-local-call")
            entered.set()
            stop.wait(38)
            if state["interrupted"].is_set():
                raise CodeBuddyRecoveryRequired("模拟已停稳")

        self.team.fail = block
        key = self.fixture.begin()
        self.fixture.wait_entered(key, entered)
        job = self.pipeline.public(key)
        rid, pid = job["run_id"], job["project_id"]
        p = self.page
        self.visit(key, "&ow=graph&node=T3")
        panel = p.locator(".ow-panel")
        self.button("实时日志", panel).click()
        logs = p.locator(".wb-node-page")
        self.button("打开节点对话与接管", logs).wait_for()
        self.assertFalse(self.button("申请接管", logs).count())
        target = dict(scope="task", owner=rid, node="T3", project_id=pid)
        api = p.request
        response = api.post(
            self.url + "/workspace/node-cli",
            data=dict(target, action="takeover"),
            headers={"Origin": self.url},
        )
        self.assertFalse(response.ok)
        self.assertFalse(
            api.get(self.url + "/workspace/node-cli", params=dict(target, project_id="b" * 32)).ok
        )
        self.button("打开节点对话与接管", logs).click()
        self.button("接管节点", panel).click()
        self.button("停止本次调用", panel).wait_for()
        hold = self.fixture.store.board.hold(rid, "T3")
        self.assertEqual("requested", hold["state"])
        other = self.window()
        other.goto(p.url, wait_until="domcontentloaded")
        other.locator(".ow-panel").get_by_text("等待当前调用停稳").first.wait_for()
        self.assertFalse(self.button("停止本次调用", other.locator(".ow-panel")).count())
        aid = self.fixture.store.snapshot(rid)["tasks"]["T3"]["attempts"][-1]["id"]
        for owner, token in (("other", "first-local-call"), (hold["owner"], "outdated")):
            result = api.post(
                self.url + "/workspace/outcome",
                data=dict(
                    project=pid,
                    run=rid,
                    task="T3",
                    owner=owner,
                    intent="interrupt",
                    request_id="bad",
                    attempt_id=aid,
                    hold_id=hold["request_id"],
                    call_token=token,
                ),
                headers={"Origin": self.url, "X-Window-Id": owner},
            )
            self.assertFalse(result.ok)
            self.assertFalse(stop.is_set())
        other.close()
        p.once("dialog", lambda d: d.accept())
        self.button("停止本次调用", panel).click()
        self.fixture.wait_held(rid, "T3")
        self.assertTrue(stop.is_set())
        self.assertEqual("operator", self.fixture.store.board.get(aid)["category"])
        self.assertEqual("saved=True", (self.team.roots["T3"] / "already.py").read_text())
        self.assertEqual(1, self.team.events.count(("T3", "implement")))
        self.button("交还并复验", panel).click()
        self.button("交还并复验", p.locator("dialog.ow-modal")).click()
        result = self.fixture.wait(key, "completed")
        self.assertEqual(rid, result["run_id"])
        self.assertEqual("saved=True", (self.team.roots["T4"] / "already.py").read_text())
        self.assertEqual([], self.errors)
