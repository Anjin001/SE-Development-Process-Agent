"""Open previous projects in the same desktop without moving or merging their databases."""

import hashlib
import json
import os
import random
import shutil
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import test_outcome_flow as flow
import test_studio_documents as docs

from se_agent.desktop import busy, desktop_server
from se_agent.studio import portal
from se_agent.studio.libraries import identity
from se_agent.workbench import source_database_lock
from se_agent.worker import Worker


class UnifiedHome(unittest.TestCase):
    wire = flow.RealFlow.wire
    wait = flow.RealFlow.wait
    studio_wire = docs.StudioFlow.studio_wire

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.token = "e" * 64
        self.root = self.home / "主工作台"
        self.old = self.home / "归档" / "workbench.sqlite3"
        self.old.parent.mkdir()

    @contextmanager
    def serving(self, root):
        self.cli = flow.Team()
        self.cli.api_key = None
        self.cli.base_url = ""
        with desktop_server(
            root, self.token, library_home=root, worker=Worker(native_cli=self.cli)
        ) as server:
            self.server = server
            self.pipeline = server.steward
            self.studio_wire()
            self.url = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield server
            finally:
                server.shutdown()
                thread.join(4)

    def call(self, path, data=None, *, chooser=False):
        headers = {"X-SE-Desktop": self.token, "Content-Type": "application/json", "Origin": self.url}
        if chooser:
            headers["X-SE-Chooser"] = hashlib.sha256(("choose:" + self.token).encode()).hexdigest()
        req = Request(
            self.url + path, data=json.dumps(data).encode() if data is not None else None, headers=headers
        )
        with urlopen(req, timeout=30) as stream:
            return json.load(stream)

    def prepare(self):
        with self.serving(self.old.parent):
            jid = docs.StudioFlow.start(self)
            self.wait(jid, "gate")
            portal.configure(self.pipeline, jid, dict(title="原项目"))
        return jid

    def test_preview_is_desktop_only_and_paths_require_the_native_chooser(self):
        job = self.prepare()
        file = self.home / "demo.html"
        file.write_text("demo", "utf8")
        path = "/native/project-preview"
        data = dict(job=job, path=str(file))
        with self.serving(self.root) as server:
            server.catalog.remember(self.old, "原项目")
            data["library"] = identity(self.old)
            with self.assertRaises(HTTPError) as denied:
                self.call(path, data)
            self.assertNotEqual(200, denied.exception.code)
            self.assertFalse(self.call(path, dict(data, op="inspect"))["choices"])
            with self.assertRaises(HTTPError) as denied:
                urlopen(Request(self.url + path), timeout=4)
            self.assertEqual(403, denied.exception.code)
            self.assertTrue(self.call(path, data, chooser=True)["ok"])
            result = self.call(path, dict(data, op="inspect"))
            entry = result["choices"][0]
            self.assertEqual(entry["kind"], "page")
            with patch("se_agent.studio.preview_runtime.open_external") as opened:
                self.call(path, dict(data, op="open", path="unused.exe", entry=entry["id"]))
                opened.assert_called_once_with(file)
                server.monitor_only = True
                with self.assertRaises(HTTPError) as blocked:
                    self.call(path, dict(data, op="open", entry=entry["id"]))
                self.assertEqual(blocked.exception.code, 405)
                self.assertEqual(opened.call_count, 1)
                server.monitor_only = False

    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires Playwright")
    def test_card_always_opens_the_chooser_before_a_single_preview(self):
        from playwright.sync_api import expect, sync_playwright

        job = self.prepare()
        file = self.home / "demo.html"
        file.write_text("demo", "utf8")
        with self.serving(self.root) as server, sync_playwright() as runtime:
            server.catalog.remember(self.old, "原项目")
            server.previews.bind(dict(job=job, library=identity(self.old)), file)
            browser = runtime.chromium.launch(channel=os.getenv("SE_AGENT_BROWSER", "msedge"), headless=True)
            page = browser.new_page(viewport={"width": 1024, "height": 680},
                                    extra_http_headers={"X-SE-Desktop": self.token})
            page.add_init_script("window.chrome.webview=Object.assign(new EventTarget(),{postMessage() {}})")
            with patch("se_agent.studio.preview_runtime.open_external") as opened:
                page.goto(self.url + "/desktop")
                for _ in range(2):
                    page.locator('[data-action="projectPreview"]').first.click()
                    expect(page.locator(".pv-version")).to_have_count(1)
                    expect(page.locator(".pv-entry")).to_contain_text("demo.html")
                    expect(page.locator(".pv-heading")).to_contain_text("本机预览")
                    opened.assert_not_called()
                    page.keyboard.press("Escape")
                page.locator('[data-action="projectPreview"]').first.click()
                page.locator('[data-action="previewOpen"]').click()
                expect(page.locator(".pv-result")).to_contain_text("已请求")
                opened.assert_called_once_with(file)
            browser.close()

    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires Playwright")
    def test_same_name_builds_keep_their_individual_launch_ids(self):
        from playwright.sync_api import expect, sync_playwright

        job = self.prepare()

        def option(n, file, archive=None, **flags):
            return dict(id=str(n), entry=file, package=archive or file, kind="app", origin="product",
                        zipped=bool(archive), size=16384, digest=f"{n:010x}", check=n, **flags)

        choices = [option(1, "bin/alpha.exe", "app.zip"), option(2, "alpha.exe"),
                   option(4, "bin/alpha.exe", "app.zip"), option(3, "other.exe")]
        starts = []

        def preview(body):
            if body["op"] == "versions":
                return dict(versions=[dict(job=job, phase=1, kind="release", release="a" * 16)])
            if body["op"] == "inspect":
                return dict(choices=choices)
            starts.append((body["op"], body["entry"], body["confirm"]))
            if body["op"] == "status":
                return dict(running=False, observation=dict(state="closed", message="预览程序已退出。"))
            return dict(running=True)

        with self.serving(self.root) as server, sync_playwright() as runtime:
            server.catalog.remember(self.old, "原项目")
            browser = runtime.chromium.launch(channel=os.getenv("SE_AGENT_BROWSER", "msedge"), headless=True)
            page = browser.new_page(viewport={"width": 960, "height": 680},
                                    extra_http_headers={"X-SE-Desktop": self.token})
            page.add_init_script("window.chrome.webview=Object.assign(new EventTarget(),{postMessage() {}})")
            with patch.object(server.previews, "handle", side_effect=preview):
                page.goto(self.url + "/desktop")
                trigger = page.locator('[data-action="projectPreview"]').first
                trigger.click()
                family = page.locator(".pv-family")
                expect(family.locator(".pv-entry")).to_have_count(3)
                expect(family.locator(".pv-entry:visible")).to_have_count(1)
                expect(family.locator(".pv-entry").first).to_contain_text("检查 4")
                expect(page.locator(".pv-main>.pv-entry")).to_contain_text("other.exe")
                family.locator("summary").click()
                expect(family.locator(".pv-entry:visible")).to_have_count(3)
                self.assertFalse(starts)
                older = family.locator(".pv-entry").filter(has_text="检查 1")
                older.locator('[data-action="previewOpen"]').click()
                expect(older.locator(".pv-result")).to_contain_text("程序已启动")
                expect(older.locator(".pv-result")).to_contain_text("功能尚未核实")
                self.assertEqual(starts, [("open", "1", True)])
                page.keyboard.press("Escape")
                choices[0]["preferred"] = True
                trigger.click()
                expect(family.locator(".pv-entry").first).to_contain_text("上次打开")
                self.assertEqual(len(starts), 1)
                page.keyboard.press("Escape")
                choices[0]["running"] = True
                trigger.click()
                last = family.locator(".pv-entry").first
                last.get_by_role("button", name="查看运行状态").click()
                expect(last.locator(".pv-result")).to_contain_text("预览程序已退出")
                expect(last.locator(".pv-live")).to_have_count(0)
                expect(last.get_by_role("button", name="重新打开")).to_be_visible()
                self.assertEqual(starts[-1], ("status", "1", False))
                self.assertEqual(len(starts), 2)
            browser.close()

    def test_explicit_mount_reuses_the_right_workspace_and_closes_every_lock(self):
        job = self.prepare()
        uid = identity(self.old)
        with self.serving(self.root) as root:
            path = "/native/hub/attach"
            with self.assertRaises(HTTPError) as refused:
                self.call(path, dict(path=str(self.old)))
            self.assertEqual(403, refused.exception.code)
            self.assertEqual(uid, self.call(path, dict(path=str(self.old)), chooser=True)["id"])
            api = "/lib/" + uid + "/workspace/studio"
            with self.assertRaises(HTTPError):
                self.call(api + "?view=projects")
            self.assertEqual([], self.call("/workspace/studio?view=projects")["projects"])
            rows = self.call("/native/hub/projects")["projects"]
            self.assertEqual([job], [r["id"] for r in rows])
            self.assertEqual(uid, rows[0]["library"])
            self.assertEqual(job, self.call("/native/hub/usage/" + uid + "/" + job)["job"])
            self.assertFalse(root.hub.active)
            self.assertFalse((root.catalog.home / "Libraries").exists())
            with source_database_lock(str(self.old)), self.assertRaises(HTTPError) as locked:
                self.call("/native/hub/activate/" + uid, {})
            self.assertEqual(409, locked.exception.code)
            self.assertFalse(root.hub.active)
            with ThreadPoolExecutor(max_workers=4) as workers:
                replies = list(workers.map(lambda _: self.call("/native/hub/activate/" + uid, {}), range(4)))
            self.assertTrue(all(x["backed_up"] for x in replies))
            self.assertEqual([uid], list(root.hub.active))
            secondary = root.hub.get(uid)
            self.assertTrue((Path(secondary.backup_path) / self.old.name).is_file())
            self.assertEqual(
                1, len(list((root.catalog.home / "Libraries").glob("*/Backups/*/workbench.sqlite3")))
            )
            self.assertFalse(busy(root))
            self.call(api, dict(action="project", job=job, title="仅改旧项目"))
            self.assertEqual("仅改旧项目", self.call(api + "?view=projects")["projects"][0]["title"])
            self.assertEqual([], portal.library(self.pipeline))
            self.assertEqual(1, len(self.call("/native/progress")["projects"]))
            self.assertEqual("仅改旧项目", self.call("/native/hub/projects")["projects"][0]["title"])
        with source_database_lock(str(self.old)):
            self.assertTrue(self.old.is_file())
        with self.serving(self.root):
            self.assertEqual("仅改旧项目", self.call("/native/hub/projects")["projects"][0]["title"])
            self.assertFalse(self.server.hub.active)
            self.call("/native/hub/forget/" + uid, {})
            self.assertEqual([], self.call("/native/hub/projects")["projects"])
            self.assertTrue(self.old.is_file())

    def test_same_job_id_in_two_copies_is_never_resolved_by_job_id_alone(self):
        job = self.prepare()
        self.root.mkdir()
        shutil.copy2(self.old, self.root / "workbench.sqlite3")
        with self.serving(self.root) as root:
            uid = root.hub.attach(self.old)["id"]
            root.hub.activate(uid)
            path = "/lib/" + uid + "/workspace/studio"
            self.call(path, dict(action="project", job=job, title="旧库分支", pinned=True))
            self.call("/workspace/studio", dict(action="project", job=job, title="本机分支"))
            self.assertEqual("本机分支", self.call("/workspace/studio?view=projects")["projects"][0]["title"])
            self.assertEqual("旧库分支", self.call(path + "?view=projects")["projects"][0]["title"])
            with self.assertRaises(HTTPError):
                self.call("/lib/" + uid + "/native/hub/attach", dict(path=str(self.old)), chooser=True)
            with self.assertRaises(HTTPError):
                self.call(
                    "/lib/" + ("a" * 24) + "/workspace/studio", dict(action="project", job=job, title="错误")
                )
            self.assertFalse(portal.library(root.steward)[0]["pinned"])

    def test_random_project_switch_edit_archive_and_restart_match_reference_state(self):
        """Mix a main project and two copies with identical job IDs. Check every operation."""
        job = self.prepare()
        self.root.mkdir()
        another = self.old.parent.parent / "归档副本" / self.old.name
        another.parent.mkdir()
        shutil.copy2(self.old, another)
        shutil.copy2(self.old, self.root / self.old.name)
        uids = ["", identity(self.old), identity(another)]
        rng = random.Random(20261217)
        current = {(uid, job): dict(title="原项目", pinned=False, archived=False) for uid in uids}

        def check():
            actual = {}
            for row in self.call("/workspace/studio?view=projects")["projects"]:
                actual["", row["id"]] = row
            for row in self.call("/native/hub/projects")["projects"]:
                self.assertNotIn((row["library"], row["id"]), actual)
                actual[row["library"], row["id"]] = row
            self.assertEqual(
                current, {k: {f: v[f] for f in ("title", "pinned", "archived")} for k, v in actual.items()}
            )

        actions = ["open"] * 25 + ["rename"] * 23 + ["pinned"] * 24 + ["archived"] * 24 + ["new"] * 4
        rng.shuffle(actions)
        for epoch in range(5):
            with self.serving(self.root):
                if not epoch:
                    for db in (self.old, another):
                        self.call("/native/hub/attach", dict(path=str(db)), chooser=True)
                check()
                for i, action in enumerate(actions[epoch * 20 : epoch * 20 + 20]):
                    uid, jid = rng.choice(list(current))
                    if action == "new":
                        jid = docs.StudioFlow.start(self)
                        self.wait(jid, "gate")
                        uid = ""
                    elif uid:
                        self.call("/native/hub/activate/" + uid, {})
                    api = ("/lib/" + uid if uid else "") + "/workspace/"
                    if action == "open":
                        self.assertEqual(jid, self.call(api + "steward/" + jid)["id"])
                        rows = self.call(api + "studio?view=projects")["projects"]
                        self.assertEqual(
                            current[uid, jid]["title"], next(r["title"] for r in rows if r["id"] == jid)
                        )
                    else:
                        if action == "new":
                            current[uid, jid] = dict(title="", pinned=False, archived=False)
                        values = current[uid, jid]
                        edit = (
                            dict(title=f"项目 · {epoch + 1}-{i} № {rng.randrange(1000)}")
                            if action in ("rename", "new")
                            else {action: not values[action]}
                        )
                        self.call(api + "studio", dict(action="project", job=jid, **edit))
                        values.update(edit)
                    check()
        with self.serving(self.root):
            check()
            self.assertEqual(7, len(current))

    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires Playwright")
    def test_locked_project_opens_live_reader_and_reconnects_in_the_same_window(self):
        from playwright.sync_api import expect, sync_playwright

        old = self.prepare()
        before = self.old.read_bytes()
        with self.serving(self.root) as root, sync_playwright() as runtime:
            uid = root.hub.attach(self.old)["id"]
            browser = runtime.chromium.launch(
                channel=os.getenv("SE_AGENT_BROWSER", "msedge"), headless=True, chromium_sandbox=True
            )
            page = browser.new_page(locale="zh-CN", viewport={"width": 1100, "height": 730},
                                    extra_http_headers={"X-SE-Desktop": self.token})
            # Simulate only the native notification transport. The browser still
            # talks to a real, locked library throughout the switch request.
            page.add_init_script("""if (top === self) {
              window.chrome ??= {};
              window.nativeCalls = [];
              const webview = window.chrome.webview = new EventTarget();
              webview.postMessage = req => window.nativeCalls.push(req);
              window.fromHost = init => webview.dispatchEvent(new MessageEvent("message", init));
            }""")
            posts, errors = [], []
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.on("request", lambda req: posts.append(req.url) if req.method != "GET" else None)
            with source_database_lock(str(self.old)):
                page.goto(f"{self.url}/desktop#w/{old}/{uid}/home")
                frame = page.frame_locator("#progress-frame")
                expect(frame.locator(".live-view h1")).to_have_text("原项目", timeout=10000)
                expect(frame.locator(".live-label")).to_contain_text("第 1 轮")
                owner = page.get_by_role("button", name="回到完整工作台")
                owner.click()
                self.assertEqual([{"action": "wakeOwner", "id": uid}], page.evaluate("nativeCalls.filter(m => m.action === 'wakeOwner')"))
                page.evaluate("id => fromHost({data:{action:'ownerStatus',id,ok:false}})", uid)
                expect(page.locator("#notice")).to_contain_text("没有找到运行中的编辑窗口")
                owner.click()
                page.evaluate("id => fromHost({data:{action:'ownerStatus',id,ok:true}})", uid)
                expect(page.locator("#notice")).to_contain_text("已通知原工作台")
                frame.locator("button[data-log=full]").click()
                expect(frame.locator("#watchtitle")).to_have_text("原项目")
                frame.locator("[data-act=close]").click()
                self.assertFalse(root.hub.active)
                self.assertEqual(before, self.old.read_bytes())
                self.assertEqual([self.url+"/native/hub/activate/"+uid], posts)
            page.get_by_role("button", name="重新连接").click()
            expect(page.locator("#progress-frame")).to_have_count(0)
            expect(owner).to_have_count(0)
            expect(page.locator("#rail")).to_contain_text("执行画布")
            page.wait_for_selector("#content:not(:has(.boot))", timeout=10000)
            self.assertIn(uid, root.hub.active)
            self.assertEqual(len(page.context.pages), 1)
            self.assertEqual(errors, [])
            browser.close()

    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires Playwright")
    def test_open_one_saved_issue_from_the_embedded_overview_without_submitting(self):
        from playwright.sync_api import expect, sync_playwright

        from se_agent.cli_registry import event_paths
        from se_agent.codebuddy_runtime import CodeBuddy

        old = self.prepare()
        path = event_paths(self.old)["codebuddy"]
        wire = CodeBuddy(path, executable=self.home / "no-executable")
        target = ("workflow", old, "lead")
        wire._record(target, "failure", "历史库核对定位")
        wire._record(target, "failure", "历史库核对定位")
        wire._record(target, "cli", dict(type="result", result="已恢复"))
        wire._record(target, "failure", "另外一条需要跟进")
        before = path.read_bytes()
        with self.serving(self.root) as root, sync_playwright() as runtime:
            # Two libraries with the same display name cannot be distinguished by title.
            local = docs.StudioFlow.start(self)
            self.wait(local, "gate")
            portal.configure(self.pipeline, local, dict(title="原项目"))
            uid = root.hub.attach(self.old)["id"]
            browser = runtime.chromium.launch(
                channel=os.getenv("SE_AGENT_BROWSER", "msedge"), headless=True, chromium_sandbox=True
            )
            p = browser.new_page(
                locale="zh-CN", viewport={"width": 1080, "height": 725},
                extra_http_headers={"X-SE-Desktop": self.token},
            )
            p.set_default_timeout(10000)
            errors, posts = [], []
            p.on("pageerror", lambda error: errors.append(str(error)))
            p.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
            p.route("**/*", lambda route: route.continue_()
                    if route.request.url.startswith(self.url + "/") else route.abort())
            p.goto(self.url + "/desktop#progress")
            frame = p.frame_locator("#progress-frame")
            expect(frame.locator(".watch-row")).to_have_count(2)
            # Find the project containing the history entry without assuming a sort order.
            for button in frame.locator(".view-log").all():
                button.click()
                frame.locator("#panel [data-tab=issues]").click()
                expect(frame.locator("#watchstatus")).to_contain_text("历史")
                if frame.locator(".olderissues").count():
                    break
                frame.locator("#panel [data-act=close]").click()
            grouping = frame.get_by_label("问题归组")
            grouping.select_option("single")
            expect(frame.locator(".casefile").filter(has_text="历史库核对定位")).to_have_count(2)
            grouping.select_option("group")
            expect(frame.locator(".casefile").filter(has_text="历史库核对定位")).to_have_count(1)
            frame.locator(".olderissues > summary").click()
            source = frame.locator(".casefile").filter(has_text="历史库核对定位")
            expect(source).to_be_visible()
            source.locator('[data-action="watchIssue"]').click()
            p.wait_for_url(f"**#w/{old}/{uid}/home")
            expect(p.locator(".casefile.located")).to_contain_text("历史库核对定位")
            expect(p.locator(".casefile.located")).not_to_contain_text("另外一条需要跟进")
            expect(p.locator("#issuecount")).to_have_text("1")
            expect(p.locator("#streambody .olderissues")).to_have_attribute("open", "")
            p.get_by_label("问题归组").select_option("single")
            expect(p.locator(".casefile").filter(has_text="历史库核对定位")).to_have_count(2)
            self.assertEqual(len(p.context.pages), 1)
            self.assertTrue(all(url.endswith("/native/hub/activate/" + uid) for url in posts), posts)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual([], errors)
            browser.close()

    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires Playwright")
    def test_single_view_new_projects_history_search_and_restart(self):
        from playwright.sync_api import sync_playwright

        old = self.prepare()
        with sync_playwright() as runtime:
            browser = runtime.chromium.launch(
                channel=os.getenv("SE_AGENT_BROWSER", "msedge"), headless=True, chromium_sandbox=True
            )
            page = browser.new_page(
                locale="zh-CN",
                viewport={"width": 1024, "height": 680},
                extra_http_headers={"X-SE-Desktop": self.token},
            )
            page.set_default_timeout(15000)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.route(
                "**/*",
                lambda route: (
                    route.continue_() if route.request.url.startswith(self.url + "/") else route.abort()
                ),
            )

            def view():
                page.goto(self.url + "/desktop#projects")
                page.locator("#rail .brand").wait_for()

            def home():
                page.locator('#rail a[href="#projects"]').first.click()
                page.locator("#content h1").filter(has_text="我的项目").wait_for()

            def card(title):
                return page.locator("article.projectcard").filter(has_text=title)

            with self.serving(self.root) as root:
                view()
                for n in range(2):
                    page.locator('#rail [data-action="new"]').click()
                    page.fill('#panel [name="title"]', f"新项目{n + 1}")
                    page.fill('#panel [name="goal"]', f"预约设备并查看第{n + 1}个预约结果")
                    page.locator("#panel button[type=submit]").click()
                    page.wait_for_url("**#w/*/home")
                    key = page.url.partition("#w/")[2].split("/")[0]
                    self.wait(key, "gate")
                    home()
                    card(f"新项目{n + 1}").wait_for()
                    self.assertEqual(n + 1, page.locator("article.projectcard").count())
                uid = root.hub.attach(self.old)["id"]
                page.locator('#top [data-action="refresh"]').click()
                card("原项目").locator("h3 a").click()
                page.wait_for_url(f"**#w/{old}/{uid}/home")
                page.locator('#rail a[href$="/proposal"]').first.click()
                page.locator(".markdown").filter(has_text="验收矩阵").first.wait_for()
                home()
                card("新项目1").locator("h3 a").click()
                page.wait_for_url("**#w/*/home")
                self.assertNotIn(uid, page.url)
                home()
                self.assertEqual(3, page.locator(".projectcard").count())
                page.locator("#localfilter").fill("原项目")
                self.assertEqual(1, page.locator(".projectcard").count())
                self.assertEqual(1, len(page.context.pages))
                self.assertEqual(2, len(portal.library(root.steward)))
                rng = random.Random(2718)
                for turn in range(20):
                    title = rng.choice(("原项目", "新项目1", "新项目2"))
                    page.locator("#localfilter").fill(title)
                    self.assertEqual(1, page.locator("article.projectcard").count())
                    target = card(title).locator("h3 a")
                    route = target.get_attribute("href")
                    self.assertTrue(route.startswith("#w/") and route.endswith("/home"))
                    target.click()
                    page.wait_for_url("**" + route)
                    self.assertEqual(title == "原项目", uid in page.url)
                    if turn in (4, 9, 14):
                        page.reload()
                        page.locator("#rail .brand").wait_for()
                    home()
                    self.assertEqual(1, len(page.context.pages))
            with self.serving(self.root):
                view()
                self.assertEqual(3, page.locator(".projectcard").count())
                for title in ("新项目1", "新项目2", "原项目"):
                    self.assertEqual(1, card(title).count())
                self.assertFalse(self.server.hub.active)
                self.assertEqual([], errors)
            browser.close()
