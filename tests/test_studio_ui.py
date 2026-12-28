"""Drive the shipping desktop pages against Git, SQLite and the offline CLI fixture."""

import os
import threading
import unittest
from zipfile import ZipFile

import test_run_desk as desk
import test_studio_documents as docs

from se_agent.studio.usage import UsageIndex


@unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires a local Playwright browser")
class StudioUI(unittest.TestCase):
    setUp = desk.RunDesk.setUp
    window = desk.RunDesk.window
    button = desk.RunDesk.button

    def visit(self, path):
        self.page.goto(self.url + "/desktop#" + path)
        self.page.wait_for_selector("#rail .brand")

    def tap(self, name):
        self.page.locator('[data-action="' + name + '"]:visible').first.click()

    def test_choose_tool_then_inspect_early_evidence(self):
        from test_toolchain import portable, project

        f, p = self.fixture, self.page
        errors = []
        p.on("pageerror", lambda ex: errors.append(str(ex)))
        job, _, _ = project(f, portable(f.home))
        self.visit("w/" + job + "/proposal")
        p.locator(".ws-callout button").click()
        p.locator(".ws-stages").get_by_text("预约后得到回执").wait_for()
        p.locator("#ws-command").fill("absent-command-example")
        self.tap("toolFind")
        p.locator(".ws-program").filter(has_text="absent-command-example").wait_for()
        self.tap("toolBind")
        p.locator(".ws-state.chosen").wait_for()
        self.tap("toolBind")
        p.locator(".ws-state.chosen").wait_for(state="detached")
        self.tap("toolBind")
        p.locator(".ws-state.chosen").wait_for()
        self.tap("confirm")
        f.wait(job, "completed", seconds=140)
        self.visit("w/" + job + "/graph")
        p.locator(".tile[data-taskid=T2]").filter(has_text="最小可用版").wait_for()
        p.locator(".tile[data-taskid=T1] .nodetitle").click()
        p.locator(".ev-examples").filter(has_text="已有实测记录").filter(has_text="回执可被读取").wait_for()
        self.assertEqual(errors, [])

    def test_project_specific_milestone_shows_its_own_goal_and_real_receipt(self):
        from test_toolchain import portable, project

        f, p = self.fixture, self.page
        label = "回读<预约回执>"
        goal = "对照发出的地址与已保存的结果"
        job, _, _ = project(f, portable(f.home), milestone=dict(label=label, objective=goal))
        self.visit("w/" + job + "/proposal")
        p.locator(".ws-callout button").click()
        self.tap("toolBind")
        p.locator(".ws-state.chosen").wait_for()
        self.tap("confirm")
        f.wait(job, "completed", seconds=140)
        self.visit("w/" + job + "/graph")
        p.locator(".tile[data-taskid=T1]").filter(has_text=label).locator(".nodetitle").click()
        info = p.locator("#panel .ev-examples").filter(has_text=label)
        info.filter(has_text="已有实测记录").filter(has_text="回执可被读取").wait_for()
        self.assertIn(goal, info.inner_text())

    def test_choose_visual_and_redraw_before_confirming(self):
        import test_design_studio as visual

        f, p = self.fixture, self.page
        errors = []
        p.on("pageerror", lambda ex: errors.append(str(ex)))
        wire, key = visual.begin(f)
        self.assertEqual(f.wait(key, "gate")["gate"], "design")
        self.visit("w/" + key + "/home")
        p.locator('#thread [href$="/atelier"]').first.click()
        p.locator("#ds-count").wait_for()
        self.assertEqual(p.locator(".ds-tick:checked").count(), 1)
        self.assertEqual(p.locator("#ds-count").input_value(), "2")
        p.get_by_text("从本地导入 SKILL.md", exact=True).click()
        p.locator("#ds-local").set_input_files(dict(
            name="SKILL.md", mimeType="text/markdown", buffer="name: 视觉检查\n先核对按钮间距".encode()))
        self.tap("dsLocal")
        local = p.locator(".ds-skill").filter(has_text="视觉检查")
        local.locator(".ds-tick").check()
        local.locator(".ds-consent").check()
        self.tap("dsGenerate")
        p.locator('.ds-card [data-action="dsAdopt"]').nth(1).wait_for(timeout=22000)
        p.locator(".ds-stage iframe").first.wait_for()
        self.assertEqual(p.locator(".ds-card").count(), 2)
        self.assertTrue(any("先核对按钮间距" in q for q in wire.prompts if q.startswith(visual.design.DRAW)))
        self.tap("dsTry")
        view = p.frame_locator("#ds-trial iframe")
        view.get_by_label("用途").fill("测试用例")
        view.get_by_text("提交预约").click()
        view.get_by_text("测试用例").wait_for()
        p.keyboard.press("Escape")
        p.locator("#panel").wait_for(state="hidden")
        self.tap("dsChange")
        p.locator('#panel textarea[name=locked]').fill("保留状态")
        p.locator('#panel textarea[name=note]').fill("改成冷色")
        p.locator('#panel button[type=submit]').click()
        p.locator('.ds-card [data-action="dsAdopt"]').nth(2).wait_for(timeout=22000)
        p.locator(".ds-card").first.get_by_text("暮色", exact=True).wait_for()
        p.set_viewport_size(dict(width=930, height=780))
        self.assertTrue(p.locator("#content").evaluate("el=>el.scrollWidth<=el.clientWidth+2"))
        self.tap("dsAdopt")
        p.locator('#studio-design [href$="/proposal"]').filter(has_text="阅读并确认").wait_for(timeout=20000)
        self.assertEqual(f.pipeline.public(key)["gate"], "spec")
        self.tap("dsReselect")
        p.locator('[data-action="dsSkip"]').wait_for()
        self.tap("dsSkip")
        p.locator('[data-action="dsReselect"]').wait_for()
        self.assertFalse(errors)

    def test_review_compares_verified_image_and_pins_local_baseline(self):
        import base64
        from pathlib import Path
        import test_design_studio as visual

        f, p = self.fixture, self.page
        _, key = visual.begin(f)
        visual.with_picture(f)
        f.wait(key, "gate")
        self.visit("w/" + key + "/atelier")
        p.select_option("#ds-pref", "strict")
        p.select_option("#ds-count", "1")
        self.tap("dsGenerate")
        self.tap("dsAdopt")
        p.locator('[data-action="dsReselect"]').wait_for(timeout=20000)
        f.pipeline.chat(key, "确认", "continue", confirmation=f.pipeline.public(key)["confirmation"])
        job = f.wait(key, "paused", "completed", seconds=155)
        self.assertTrue(job.get("decision_wait"))
        p.reload()
        p.locator("#ds-result img").wait_for()
        p.locator('.ds-judge [data-action="decisions"]').first.click()
        p.locator("#ds-after img").wait_for()
        p.select_option("#ds-outcome", "baseline")
        p.fill("#d-confirm textarea", "沿用已核对的布局")
        p.locator('[form="d-confirm"]').click()
        p.locator("#panel").wait_for(state="hidden")
        done = f.wait(key, "completed", "paused", seconds=160)
        self.assertEqual(done["status"], "completed", done.get("decisions_waiting"))
        release = Path(done["delivery"]["release_directory"])
        image, = release.glob("approved-*.png")
        self.assertEqual(image.read_bytes(), base64.b64decode(visual.PNG))
        p.reload()
        p.locator("#ds-source summary").filter(has_text="已认可的局部基准").first.click()
        p.locator("#ds-source details img.ds-image").wait_for()
        self.assertFalse(self.errors)

    def test_interface_preview_offline_equivalence_and_interaction(self):
        from test_interface_design import wire_ui, SKETCH
        from se_agent.studio.ui_design import standalone

        f, p = self.fixture, self.page
        wire_ui(f)
        job = docs.StudioFlow.start(f)
        initial = f.wait(job, "gate")["confirmation"]
        self.visit("w/" + job + "/proposal")
        p.locator('[data-action="readDoc"][data-kind="interface"]').first.click()
        ui = p.frame_locator("#uiPlayer iframe")
        ui.get_by_label("用途").fill("检修 042")
        ui.get_by_text("提交预约").click()
        ui.get_by_text("时段已占用").wait_for()
        ui.get_by_text("检修 042").wait_for()
        p.evaluate("() => Studio.renderDocuments(true)")
        ui.get_by_text("重新选择").click()
        self.assertEqual(ui.get_by_label("用途").input_value(), "检修 042")
        p.locator('[data-action="uiZoom"]').click()
        p.locator(".uid-full").wait_for()
        p.keyboard.press("Escape")
        self.assertFalse(p.locator(".uid-full").count())
        p.locator('.uid-states button').filter(has_text="空白").click()
        ui.get_by_text("没有可用时段").wait_for()
        ui.get_by_text("更换日期").click()
        with p.expect_download() as capture:
            self.tap("exportInterface")
        output = f.home / "离线界面.html"
        capture.value.save_as(output)
        self.assertEqual(standalone(SKETCH), output.read_text("utf8"))
        same = p.locator(".uid-fp").inner_text()
        for width in (1330, 390):
            with self.browser.new_context(viewport=dict(width=width, height=873), offline=True) as ctx:
                q = ctx.new_page()
                q.set_default_timeout(7000)
                q.on("pageerror", lambda err: self.errors.append(str(err)))
                q.goto(output.as_uri())
                sample = q.frame_locator("iframe")
                sample.get_by_label("用途").fill("明天")
                sample.get_by_text("提交预约").click()
                sample.get_by_text("换到次日").click()
                sample.get_by_text("编号 E-42").wait_for()
                sample.get_by_text("明天").wait_for()
                self.assertEqual(same, q.locator(".uid-fp").inner_text())
                sample.get_by_text("新预约").click()
                self.assertEqual(sample.get_by_label("用途").input_value(), "")
                self.assertTrue(q.evaluate("document.documentElement.scrollWidth<=innerWidth"))
                q.get_by_label("试用窗口宽度").select_option("390")
                sample.locator(".layout").wait_for()
                self.assertEqual(1, sample.locator(".layout").evaluate(
                    "(el)=>getComputedStyle(el).gridTemplateColumns.split(' ').length"))
        self.tap("uiDraft")
        p.fill("#panel textarea", "编号要换颜色")
        p.locator("#panel button[type=submit]").click()
        p.locator("#uidRevision").wait_for(timeout=25000)
        ui.get_by_text("提交预约").click()
        ui.get_by_text("换到次日").click()
        ui.locator("strong").filter(has_text="编号 E-42").wait_for()
        p.locator("#uidRevision").select_option(str(initial["documents"]["interface"]))
        p.locator(".uid-meta").filter(has_text="历史界面稿").wait_for()
        self.assertFalse(p.locator('[data-action="confirm"]:visible').count())
        self.assertEqual("gate", self.pipeline.public(job)["status"])
        self.assertFalse(self.errors, self.errors)

    def test_offline_interface_blocks_active_markup_and_network(self):
        from se_agent.studio.ui_design import standalone

        raw = """<section id="attack" data-page="输入" onclick="alert('bad')">
        <style>@import url(https://invalid/style);.img{background:url('https://invalid/image')}</style>
        <script>parent.document.body.innerHTML='oops'</script><img src="https://invalid/bad">
        <form action="https://invalid/data"><input type="file" name="memo">
        <button data-go="done">下一步</button></form></section>
        <section id="done" data-page="结果"><div data-show="memo"></div></section>"""
        out = self.fixture.home / "prototype.html"
        out.write_text(standalone(raw), encoding="utf8")
        calls = []
        q = self.browser.new_page()
        q.set_default_timeout(8000)
        q.on("pageerror", lambda err: self.errors.append(str(err)))
        q.route("https://**/*", lambda r: (calls.append(r.request.url), r.abort()))
        q.goto(out.as_uri())
        ui = q.frame_locator("iframe")
        self.assertEqual(ui.locator('input').get_attribute("type"), "text")
        ui.locator('input').fill("<script>no</script>")
        ui.get_by_text("下一步").click()
        ui.get_by_text("<script>no</script>").wait_for()
        self.assertEqual(ui.locator("script,iframe,form,img").count(), 0)
        self.assertEqual(q.locator("iframe").get_attribute("sandbox"), "allow-same-origin")
        self.assertFalse(calls)
        self.assertFalse(self.errors, self.errors)

    def test_local_check_from_settings_shows_runtime_results(self):
        self.visit("settings")
        self.tap("localCheck")
        p = self.page
        p.locator("#runtimeHealth .healthitem").first.wait_for(timeout=30000)
        text = p.locator("#runtimeHealth").inner_text()
        for item in ("版本管理", "终端与数据读写", "本地服务与浏览器", "Node.js"):
            self.assertIn(item, text)
        self.assertTrue(p.locator('[data-action="localCheck"]').is_enabled())

    def test_project_sidebar_keeps_reported_estimated_and_credits_separate(self):
        docs.StudioFlow.studio_wire(self.fixture)
        key = docs.StudioFlow.start(self.fixture)
        self.fixture.wait(key, "gate")
        p = self.page
        p.route("**/workspace/studio?view=meter&*", lambda route: route.fulfill(json={
            "codex": {"actual": {"input": 1000000, "cached": 5000000, "output": 427121},
                      "estimated": {"input": 44998}},
            "codebuddy": {"credits": 23},
        }))
        self.visit("w/" + key + "/home")
        rail = p.locator(".railcost")
        rail.wait_for()
        self.assertEqual(rail.locator(".costline span").all_text_contents(), ["已上报", "估算", "积分"])
        values = rail.locator(".costline b").all_text_contents()
        self.assertEqual([v.replace(",", "") for v in values], ["6427121", "44998", "23"])
        self.assertIn("/usage", rail.get_attribute("href"))
        self.assertIn("已上报", p.locator("#liveCost").inner_text())
        self.assertIn("未上报部分约", p.locator("#liveCost").inner_text())
        self.assertTrue(rail.evaluate("(el) => el.scrollWidth <= el.clientWidth"))

    def test_live_document_is_a_preview_until_the_reply_is_saved(self):
        w = docs.StudioFlow.studio_wire(self.fixture)
        self.fixture.server.usage_index = UsageIndex({"codebuddy": self.fixture.home / "offline.sqlite3"})
        release = threading.Event()
        self.addCleanup(release.set)
        ready = threading.Event()
        original = w._execute

        def stream(workdir, prompt, on_event, **kwargs):
            if prompt.startswith(docs.documents.OVERVIEW) and "正式立项企划书" in prompt:
                part = dict(type="text", text="# 预约企划初稿\\n\\n请核实演示版")
                on_event("cli", dict(type="assistant", message=dict(role="assistant", content=[part])))
                ready.set()
                release.wait(32)
            return original(workdir, prompt, on_event, **kwargs)

        w._execute = stream
        key = docs.StudioFlow.start(self.fixture)
        self.assertTrue(ready.wait(20))
        p = self.page
        self.visit("w/" + key + "/home")
        p.locator("#liveCost").filter(has_text="Token").wait_for()
        self.button("看草稿").click()
        p.locator(".docmeta").filter(has_text="草稿").wait_for()
        self.assertIn("请核实演示版", p.locator(".docbody").inner_text())
        self.assertFalse(
            p.locator(
                '[data-action="confirm"]:visible,[data-action="editDoc"]:visible,[data-action="exportDoc"]:visible'
            ).count()
        )
        release.set()
        self.fixture.wait(key, "gate")
        p.locator(".docbody").filter(has_text="验收矩阵").wait_for()
        self.assertTrue(p.locator('[data-action="confirm"]').is_visible())
        self.assertNotIn("请核实演示版", p.locator(".docbody").inner_text())

    def test_active_run_takes_an_observation_without_resuming_or_marking_passed(self):
        from se_agent.desktop import DesktopHandler
        from se_agent.studio.incoming import Incoming
        from test_evidence_inputs import observations
        from test_outcome_continuation import ResumeCandidate

        self.f = w = self.fixture
        self.entered, self.handoff, self.payloads = threading.Event(), threading.Event(), []
        self.addCleanup(self.handoff.set)
        self.pipeline.incoming = Incoming()
        self.addCleanup(self.pipeline.incoming.close)
        w.server.desktop = True
        w.server.desktop_key = "a" * 64
        w.server.RequestHandlerClass = DesktopHandler
        p = self.page
        p.set_extra_http_headers({"X-SE-Desktop": w.server.desktop_key})
        ResumeCandidate.pause(self)
        self.visit("w/" + self.key + "/home")
        self.tap("jobMenu")
        self.tap("evidenceFiles")
        panel = p.locator("#panel form[data-form=evidenceFiles]")
        panel.locator("[name=task]").select_option("T3")
        panel.locator("textarea").fill("取回本轮验收记录")
        panel.locator("input[type=file]").set_input_files(
            {"name": "同版观察.zip", "mimeType": "application/zip", "buffer": observations()})
        with p.expect_response(lambda r: r.url.endswith("/workspace/outcome")
                               and r.request.method == "POST") as resp:
            panel.locator("button[type=submit]").click()
        self.assertTrue(resp.value.ok, resp.value.text())
        panel.wait_for(state="hidden")
        self.assertEqual("paused", self.pipeline.public(self.key)["status"])
        self.tap("jobMenu")
        self.tap("evidenceFiles")
        self.assertIn("取回本轮验收记录", panel.text_content())
        self.assertFalse(self.errors, self.errors)

    def test_history_file_is_inspected_before_start_and_delivers_from_that_commit(self):
        from pathlib import Path
        from se_agent.desktop import DesktopHandler
        from se_agent.studio.incoming import Incoming
        from test_incoming_history import updated_bundle

        w = self.fixture
        docs.StudioFlow.studio_wire(w)
        self.pipeline.incoming = Incoming()
        self.addCleanup(self.pipeline.incoming.close)
        w.server.desktop = True
        w.server.desktop_key = "a" * 64
        w.server.RequestHandlerClass = DesktopHandler
        p = self.page
        p.set_extra_http_headers({"X-SE-Desktop": w.server.desktop_key})
        key = docs.StudioFlow.start(w)
        v1 = w.wait(key, "gate")
        self.pipeline.chat(key, "确认方案", "continue", confirmation=v1["confirmation"])
        v1 = w.wait(key, "completed")
        delivery = v1["delivery"]
        repo = self.pipeline.workspace.delivery.target(v1["project_id"])["repo"]
        path, tip = updated_bundle(w.home, repo, delivery["git_commit"])
        self.visit("w/" + key + "/home")
        p.locator("#thread .decision.success").wait_for()
        self.tap("iterate")
        p.set_viewport_size({"width": 986, "height": 616})
        p.locator(".iterationHistory summary").click()
        p.fill("#panel textarea", "保留外部改动，再让本人可以取消预约。")
        upload = p.locator(".iterationHistory input[data-kind=history]")
        submit = p.locator("#panel button[type=submit]")
        status = p.locator(".iterationHistory [role=status]").first
        upload.set_input_files({"name": "empty.bundle", "mimeType": "application/octet-stream", "buffer": b"bad"})
        status.filter(has_text="核对完整历史").wait_for()
        self.assertTrue(submit.is_disabled())
        p.locator("[data-clear-history]").first.click()
        self.assertTrue(submit.is_enabled())
        upload.set_input_files(path)
        status.filter(has_text=tip[:10]).wait_for(timeout=30000)
        kit = w.home / "kit.zip"
        with ZipFile(kit, "w") as z:
            z.writestr("bundle.txt", "version 1")
        p.locator(".iterationHistory input[data-kind=material]").set_input_files(kit)
        p.locator(".iterationHistory [role=status]").last.filter(has_text="SHA-256").wait_for()
        self.assertTrue(submit.is_enabled())
        self.assertTrue(p.locator("#panel").evaluate("el=>el.scrollWidth<=el.clientWidth+1"))
        if os.getenv("SE_STEPS_SHOTS"):
            p.screenshot(path=str(Path(os.environ["SE_STEPS_SHOTS"]) / "external-history.png"))
        before = Path(delivery["release_directory"]) / "source.zip"
        with ZipFile(before) as archive:
            self.assertNotIn("external.txt", archive.namelist())
        with p.expect_response(lambda r: r.url.endswith("/workspace/outcome") and r.request.method == "POST",
                               timeout=30000) as res:
            submit.click()
        self.assertTrue(res.value.ok, res.value.text()[:350])
        p.wait_for_function("old=>!location.hash.includes(old)", arg=key, timeout=30000)
        second = p.url.partition("#w/")[2].split("/")[0]
        pending = w.wait(second, "gate")
        self.assertEqual(pending["gate"], "spec")
        self.assertEqual(self.pipeline._read(second)["design"]["samples"][0]["sample"], "两人提交相同申请")
        self.assertEqual(tip, pending["iteration_base"]["commit"])
        self.assertEqual(delivery["git_commit"], pending["iteration_base"]["source_update"]["parent"])

        def new_feature(tid, root, context):
            if tid == "T1":
                self.assertEqual("an external change", (root / "external.txt").read_text("utf8").strip())
                with ZipFile(root / ".se-local/inputs/material.zip") as z:
                    self.assertEqual(b"version 1", z.read("bundle.txt"))
                (root / "new.py").write_text("can_cancel=True\n", "utf8")

        self.team.fail = new_feature
        self.pipeline.chat(second, "确认方案", "continue", confirmation=pending["confirmation"])
        done = w.wait(second, "completed", seconds=155)
        release = done["delivery"]
        self.assertEqual(delivery["release_id"], release["parent_release"])
        self.assertEqual(tip, release["baseline"])
        self.assertEqual(kit.stat().st_size, release["build_material"]["bytes"])
        self.assertEqual(pending["iteration_base"]["source_update"], release["source_update"])
        self.assertIn("new.py", release["changed_paths"])
        self.assertNotIn("external.txt", release["changed_paths"])
        with ZipFile(Path(release["release_directory"]) / "source.zip") as archive:
            self.assertIn("external.txt", archive.namelist())
            self.assertNotIn(".se-local/inputs/material.zip", archive.namelist())
        self.visit("w/" + second + "/versions")
        p.locator(".versionbox").filter(has_text="1 次外部提交").first.wait_for()
        self.assertFalse(self.errors, self.errors)

    def test_project_documents_download_usage_and_iteration(self):
        w = docs.StudioFlow.studio_wire(self.fixture)
        self.fixture.server.usage_index = UsageIndex({"codebuddy": self.fixture.home / "offline.sqlite3"})
        p = self.page
        self.visit("projects")
        self.tap("new")
        self.assertEqual(p.locator("#panel [name=ui_preview]").input_value(), "adaptive")
        p.fill("#panel [name=title]", "我的预约平台")
        p.fill("#panel [name=goal]", "成员预约实验室里的设备，并查看自己的结果")
        p.locator("#panel details summary").click()
        p.fill("#panel [name=directory]", str(self.fixture.home / "experiment"))
        p.fill("#panel [name=delivery]", str(self.fixture.home / "archive"))
        self.button("开始讨论").click()
        p.wait_for_url("**#w/*/home")
        key = p.url.partition("#w/")[2].split("/")[0]
        self.fixture.wait(key, "gate")
        p.locator("#thread .vs-approach summary").click()
        self.assertIn("核对成功的预约数量", p.locator("#thread .vs-approach").inner_text())
        p.locator('a[href$="/proposal"]').first.click()
        p.locator(".markdown").filter(has_text="验收矩阵").first.wait_for()
        self.tap("editDoc")
        text = "# 本轮企划\n\n预约并查看结果，失败时提供反馈。\n"
        text += "".join(f"\n## 示例 {i}\n\n" + "核实预约。 " * 24 for i in range(25))
        p.fill("#panel textarea", text)
        p.locator("#panel button[type=submit]").click()
        p.locator(".markdown").filter(has_text="提供反馈").first.wait_for()
        p.locator(".toc").nth(9).click()
        scroll = "() => document.querySelector('#content').scrollTop"
        position = p.evaluate(scroll)
        self.assertGreater(position, 200)
        p.locator('.tab[data-kind="technology"]').click()
        p.wait_for_selector('.tab.active[data-kind="technology"]')
        self.assertEqual(p.evaluate(scroll), 0)
        p.locator('.tab[data-kind="product"]').click()
        self.assertAlmostEqual(position, p.evaluate(scroll), delta=2)
        p.locator("#content").evaluate("el=>el.scrollTop=el.scrollHeight")
        p.locator(".readmeter").filter(has_text="100%").wait_for(state="attached")
        self.assertIn("示例 24", p.locator(".toc.current").inner_text())
        self.tap("docTop")
        self.assertEqual(p.evaluate(scroll), 0)
        self.tap("confirm")
        self.fixture.wait(key, "completed")
        size = p.viewport_size
        p.set_viewport_size({"width": 986, "height": 616})
        self.visit("w/" + key + "/home")
        p.locator("#thread .decision.success").wait_for()
        p.wait_for_function(
            """() => {
            const box = document.querySelector('#thread').getBoundingClientRect();
            const row = document.querySelector('#thread .decision.success').getBoundingClientRect();
            const nav = document.querySelector('.navbody');
            return row.top >= box.top - 1 && row.bottom <= box.bottom + 1 &&
                nav.scrollHeight <= nav.clientHeight + 1;
        }""",
            timeout=5500,
        )
        p.set_viewport_size(size)
        p.locator('a[href$="/graph"]').first.click()
        p.locator(".tile[data-taskid=T3] .nodetitle").click()
        self.button("进入 Agent 对话").click()
        self.assertIn(p.locator(".transcript.robot pre").first.text_content(), w.prompts)
        self.button("实测记录").click()
        p.locator(".checkcard .filelink").first.click()
        p.wait_for_selector("#filecontent")
        self.tap("close")
        p.locator('a[href$="/usage"]').first.click()
        self.tap("debit")
        p.fill("#panel [name=amount]", "2.5")
        p.fill("#panel [name=note]", "离线账单用例")
        p.locator("#panel button[type=submit]").click()
        p.get_by_text("离线账单用例", exact=True).wait_for()
        self.tap("rates")
        p.fill("#panel [name=input]", "1")
        p.fill("#panel [name=output]", "5")
        p.locator("#panel button[type=submit]").click()
        p.wait_for_selector("#panel", state="hidden")
        with p.expect_download() as usage:
            self.tap("exportUsage")
        self.assertIn("离线账单用例", usage.value.path().read_text("utf-8-sig"))
        p.locator('a[href$="/versions"]').first.click()
        with p.expect_download() as product:
            p.get_by_role("link", name="下载成品", exact=True).click()
        self.assertEqual(product.value.suggested_filename, "sample.txt")
        self.assertEqual(product.value.path().read_text(), "booked")
        with p.expect_download() as source:
            p.get_by_role("link", name="下载源码").click()
        with ZipFile(source.value.path()) as archive:
            self.assertIn("flow.py", archive.namelist())
        self.tap("iterate")
        p.fill("#panel textarea", "可以取消本人的预约")
        p.locator("#panel button[type=submit]").click()
        p.wait_for_url("**#w/*/home")
        second = p.url.partition("#w/")[2].split("/")[0]
        self.assertNotEqual(key, second)
        self.assertEqual("spec", self.fixture.wait(second, "gate")["gate"])

        def new_feature(tid, root, context):
            if tid == "T1":
                (root / "本次改动.py").write_text("owner_may_cancel=True\n", "utf8")

        self.team.fail = new_feature
        self.visit("w/" + second + "/versions")
        p.locator(".revisionchip").nth(1).wait_for()
        self.assertIn("继承第 1 轮", p.locator(".revisionchip").nth(1).get_attribute("title"))
        self.visit("w/" + second + "/proposal")
        self.tap("confirm")
        self.fixture.wait(second, "completed")
        p.set_viewport_size({"width": 986, "height": 616})
        self.visit("w/" + second + "/versions")
        p.locator(".revisionchip").first.click()
        p.wait_for_selector("#published-1:focus")
        self.tap("compare")
        p.locator(".compareList button").filter(has_text="本次改动.py").first.click()
        p.locator(".patchline.added").filter(has_text="owner_may_cancel").wait_for()
        p.locator("#cmpSwap").click()
        p.locator(".compareList button").filter(has_text="本次改动.py").first.click()
        p.locator(".patchline.removed").filter(has_text="owner_may_cancel").wait_for()
        self.assertTrue(p.locator(".comparebox").evaluate("v=>v.clientWidth>=v.scrollWidth-1"))
        p.keyboard.press("Escape")
        self.visit("projects")
        p.get_by_text("我的预约平台", exact=True).first.wait_for()
        self.assertFalse(self.errors)

    def test_change_parallel_count_in_place_without_resuming_or_rounding_budget(self):
        f, p = self.fixture, self.page
        job = f.wait(f.begin(max_calls=3, max_seconds=361), "failed")
        rid = job["run_id"]
        before = f.store.snapshot(rid)
        self.visit("w/" + job["id"] + "/home")
        self.tap("parallel")
        field = p.locator('[data-form="parallel"] select')
        self.assertEqual(field.input_value(), "2")
        field.select_option("3")
        p.locator('[data-form="parallel"] button[type="submit"]').click()
        field.wait_for(state="detached")
        p.reload()
        self.tap("parallel")
        self.assertEqual(field.input_value(), "3")
        self.assertEqual(f.store.board.info(rid)["max_seconds"], 361)
        self.assertEqual(f.store.snapshot(rid)["tasks"], before["tasks"])
        self.assertEqual(f.pipeline.public(job["id"])["status"], "failed")
        self.assertFalse(self.errors)

    def test_compact_graph_can_retract_a_temporary_task_and_view_the_record(self):
        from se_agent.outcome.changes import amend

        job = self.fixture.wait(self.fixture.begin(max_calls=3), "failed")
        rid = job["run_id"]
        for note in ("甲", "乙", "丙"):
            amend(self.fixture.store, rid, "T1", reason="检查" + note, repair="修复" + note)
        p = self.page
        p.set_viewport_size({"width": 986, "height": 616})
        self.visit("w/" + job["id"] + "/graph")
        p.wait_for_selector(".tile[data-taskid=T7]")
        self.assertTrue(
            p.eval_on_selector(
                "#viewport", "v=>v.scrollWidth<=v.clientWidth+1&&v.scrollHeight<=v.clientHeight+1"
            )
        )
        # A maximised WebView2 can have a fractional viewport on a 150% display.
        # The spacer may exceed that area only when the user zooms in.
        p.add_style_tag(content="#viewport{right:1.34px;bottom:2.31px}")
        self.tap("fit")
        p.wait_for_timeout(140)
        self.assertTrue(p.eval_on_selector("#viewport", """async v=>{
            const spacer=v.querySelector('#space'), world=v.querySelector('#world'), sizes=new Set();
            for(let i=0;i<10;i++){
                await new Promise(resolve=>requestAnimationFrame(resolve));
                sizes.add(world.style.transform);
                if(parseFloat(spacer.style.width)>v.getBoundingClientRect().width ||
                   parseFloat(spacer.style.height)>v.getBoundingClientRect().height)return false;
            }
            return sizes.size===1;
        }"""))
        self.assertTrue(p.evaluate("""()=>{
            const controls=[...document.querySelectorAll('.canvasupper,.canvaslower')];
            return [...document.querySelectorAll('.tile')].every(tile=>{
                const r=tile.getBoundingClientRect();
                return controls.every(control=>{
                    const c=control.getBoundingClientRect();
                    return r.left>=c.right||r.right<=c.left||r.top>=c.bottom||r.bottom<=c.top;
                });
            });
        }"""))
        first = p.locator("#zoomlabel").text_content()
        self.tap("zoomIn")
        self.assertNotEqual(first, p.locator("#zoomlabel").text_content())
        self.tap("fit")
        p.locator(".tile[data-taskid=T7] .editnode").click()
        self.tap("withdrawTask")
        p.fill("#panel [data-form=withdraw] textarea", "丙的检查由上游甲合并处理")
        p.locator("#panel button[type=submit]").click()
        p.wait_for_selector(".tile[data-taskid=T7]", state="detached")
        self.assertEqual(6, p.locator(".tile").count())
        self.tap("reviewHistory")
        p.locator("#panel .qa").filter(has_text="撤回 T7").wait_for()
        self.tap("viewPastTask")
        self.assertEqual("T7", p.locator("#streamfilter input[name=node]").input_value())
        self.assertFalse(self.errors)

    def test_pausing_preserves_takeover_and_stop_for_the_current_call(self):
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        calls = []

        def block(tid, root, context):
            if tid == "T3" and context["action"] == "implement":
                entered.set()
                release.wait(60)

        def stop(scope, action, **fields):
            calls.append((scope, action, fields["call_token"]))
            release.set()

        self.team.interruptible = lambda scope, project: {"stop_token": "specific-invocation"}
        self.team.control = stop
        self.team.fail = block
        key = self.fixture.begin()
        self.fixture.wait_entered(key, entered)
        rid = self.pipeline.public(key)["run_id"]
        p = self.page
        try:
            self.visit("w/" + key + "/graph")
            self.tap("pause")
            p.locator('[data-action="pause"]').first.wait_for(state="hidden")
            self.assertEqual("pausing", self.pipeline.public(key)["status"])
            p.locator(".tile[data-taskid=T3] .nodetitle").click()
            self.button("人工接管").click()
            self.tap("takeover")
            self.tap("stopCall")
            self.assertTrue(release.wait(8))
            self.assertEqual(calls, [(("task", rid, "T3"), "stop_call", "specific-invocation")])
            self.fixture.wait_held(rid, "T3")
            self.fixture.wait(key, "paused")
            self.assertFalse(self.errors)
        finally:
            release.set()

    def test_running_graph_operator_handoff_does_not_lose_input(self):
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def block(tid, root, payload):
            if tid == "T3" and payload["action"] == "implement":
                (root / "partial.py").write_text("name='first'\n")
                entered.set()
                release.wait(70)

        self.team.fail = block
        old = self.team.run

        def ask(prompt, workdir=None, **kwargs):
            if prompt.startswith("用户选择了问节点"):
                return '{"ask_node":"请查阅副本并说明已写下的内容。"}'
            if prompt == "请查阅副本并说明已写下的内容。":
                return "当前文件 " + (workdir / "partial.py").read_text()
            return old(prompt, workdir=workdir, **kwargs)

        self.team.run = ask
        key = self.fixture.begin()
        self.fixture.wait_entered(key, entered)
        run = self.pipeline.public(key)["run_id"]
        p = self.page
        p.set_viewport_size({"width": 986, "height": 616})
        self.visit("projects")
        p.locator("#projectSummary").filter(has_text="1 个执行中").wait_for()
        tile = p.locator(".projectcard").filter(has=p.locator(".nextproject"))
        self.assertIn("T3 ·", tile.locator(".cardprogress").get_attribute("title"))
        self.assertTrue(tile.evaluate("el=>el.scrollWidth<=el.clientWidth+1"))
        tile.locator(".nextproject").click()
        p.wait_for_url("**#w/" + key + "/graph")
        self.visit("w/" + key + "/artifacts")
        row = p.locator(".assetrow").filter(has=p.locator('[data-task="T3"]'))
        row.locator(".filemeta.current").filter(has_text="实时改动").wait_for()
        row.locator('[data-action="assetFile"][data-path="partial.py"]').click()
        p.locator("#filecontent").filter(has_text="first").wait_for()
        self.tap("close")

        def old_activity(route):
            response = route.fetch()
            data = response.json()
            for node in data["nodes"]:
                if node["id"] == "T3":
                    node["activity"] = [{"label": "正在核对本地文件", "elapsed_seconds": 137}]
            route.fulfill(response=response, json=data)

        p.route("**/workspace/outcome?view=overview*", old_activity)
        self.visit("w/" + key + "/graph")
        p.set_viewport_size({"width": 1140, "height": 740})
        p.wait_for_selector(".tile[data-taskid=T3]")
        try:
            self.tap("zoomOut")
            self.tap("addTask")
            p.fill("#panel [name=title]", "检查历史预约")
            p.fill("#panel [name=completion_condition]", "检查历史预约可以保留")
            p.fill("#panel [name=text]", "加强回归")
            self.tap("planPreview")
            p.locator("#preview").filter(has_text="保留成果").wait_for()
            self.tap("close")
            self.assertIn("上次更新 2 分", p.locator(".tile[data-taskid=T3] .tilebottom").inner_text())
            p.locator(".tile[data-taskid=T3] .nodetitle").click()
            p.locator(".liveevents").filter(has_text="2 分 17 秒 前").wait_for()
            self.assertIn("正在核对本地文件", p.locator(".liveevents").inner_text())
            self.button("进入 Agent 对话").click()
            p.fill("#agentform textarea", "当前文件如何？")
            p.locator("#agentform button[type=submit]").click()
            p.locator(".transcript.response").filter(has_text="节点回复").filter(has_text="当前文件").first.wait_for()
            self.button("人工接管").click()
            self.tap("takeover")
            p.locator(".takeintro").filter(has_text="等待当前调用停稳").wait_for()
        finally:
            release.set()
        self.fixture.wait_held(run, "T3")
        self.tap("reloadNode")
        self.button("打开文件").click()
        p.locator('#filetree [data-path="partial.py"]').click()
        self.tap("editFile")
        p.fill("#editor textarea", "name='manual'\n")
        self.tap("reloadNode")
        p.wait_for_selector('#panel [data-working="1"]', state="hidden")
        self.assertEqual("name='manual'\n", p.locator("#editor textarea").input_value())
        p.locator("#editor button[type=submit]").click()
        p.locator("#filecontent").filter(has_text="manual").wait_for()
        self.button("人工接管").click()
        p.fill("#panel [name=command]", 'python -c "import partial; print(partial.name)"')
        p.locator("[data-form=terminal] button[type=submit]").click()
        p.locator("#termresult").filter(has_text="manual").wait_for()
        p.fill("#panel [data-form=handBack] textarea", "保留手工修复，运行集成回归")
        self.button("交还并复验").click()
        result = self.fixture.wait(key, "completed")
        self.assertEqual(run, result["run_id"])
        self.assertFalse(self.errors)
