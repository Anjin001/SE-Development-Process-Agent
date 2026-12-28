"""Read the actual archive and render immutable events. There are no calls to a vendor."""

import os
import threading
import unittest
from io import BytesIO
from pathlib import Path

import test_outcome_flow as flow
import test_studio_ui as desk

from se_agent.contracts import DomainError, InvalidState
from se_agent.outcome.portal import detail
from se_agent.studio.portal import transcript
from se_agent.studio.preview import TEXT, display, preview
from se_agent.studio.usage import UsageIndex

MD = """# 设备预约 · 使用指南

选择设备和空闲时段后，点击 **提交预约**。可以在“我的预约”查看受理状态。

## 预约流程

| 操作 | 系统反馈 |
|---|---|
| 提交空闲时段 | 显示申请结果 |
| 再次选择占用的时段 | 重新选择时间 |

## 从服务确认状态

~~~python
def check_booking(routes):
    # 查询预约入口
    return routes.get('/booking') == 'ok'
~~~
""".replace("~~~", chr(96) * 3)
SRC = """from datetime import date

def can_reserve(day: date, available: bool) -> bool:
    # 仅检查日期与时段状态
    if day < date.today():
        return False
    return available

def description(available):
    return "可以预约" if available else "请选择其他时段"
"""
HOSTILE = '<img src="bad" onerror="window.triggered=1"><script>bad()</script>'


def sample(team):
    def add(tid, p, payload):
        if tid == "T1":
            (p / "README.md").write_text(MD, encoding="utf8")
            (p / "availability.py").write_text(SRC, encoding="utf8")
            (p / "edge.md").write_text("# 原样显示\n" + HOSTILE, encoding="utf8")
            (p / "unknown.bin").write_bytes(b"\x00\xfd")

    team.fail = add


def more_history(store, run):
    board = store.board
    attempt = board.journal(run, "T1")[0]["attempt"]
    for i in range(65):
        board.put(
            run,
            "T1",
            attempt,
            "prompt",
            dict(
                action="question", question=f"请查看第 {i} 次预约", text="请核对已保存的预约结果和剩余时间。"
            ),
        )
        board.put(
            run,
            "T1",
            attempt,
            "reply",
            dict(
                action="question",
                text=dict(summary=f"第 {i} 次的**预约状态**\n\n- 可在列表中查询\n- 已记录时间"),
            ),
        )
    return attempt


class ResponseDisconnect(unittest.TestCase):
    def test_cancelled_refresh_wont_send_an_output_folder_error_to_a_closed_window(self):
        from unittest.mock import Mock

        from se_agent.synthesis_preview import PreviewHandler

        for error in (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            for headers in (True, False):
                handler = Mock(close_connection=False)
                (handler.end_headers if headers else handler.wfile.write).side_effect = error
                PreviewHandler.respond(handler, 200, {"ok": True})
                self.assertTrue(handler.close_connection)
                handler.send_response.assert_called_once_with(200)
        handler = Mock(close_connection=False)
        handler.wfile.write.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            PreviewHandler.respond(handler, 200, {"ok": True})


class Reader(unittest.TestCase):
    def setUp(self):
        self.f = flow.RealFlow()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def test_archive_is_scoped_verified_and_never_expanded(self):
        f = self.f
        sample(f.cli)
        job = f.wait(f.begin(), "completed")
        pid = job["project_id"]
        record = f.pipeline.workspace.delivery.releases(pid)[0]
        q = dict(release=record["release_id"], file="source.zip")

        def read(project=pid, **params):
            return preview(f.pipeline, project, dict(q, **params))

        self.assertIn("README.md", [r["name"] for r in read()["files"]])
        self.assertEqual(MD, read(member="README.md")["content"].replace("\r\n", "\n"))
        self.assertNotIn("content", read(member="unknown.bin"))
        self.assertIn("预约", read(file="requirement.md")["content"])
        for extra in (
            dict(project="other"),
            dict(file="../source.zip"),
            dict(member="../page.py"),
            dict(file="task.md", member="README.md"),
            dict(release="no-such-release"),
        ):
            with self.subTest(extra=extra), self.assertRaises(DomainError):
                read(**extra)
        # This is the isolated test's throwaway archive, never a user's delivery.
        archive = Path(record["release_directory"]) / "source.zip"
        with archive.open("ab") as stream:
            stream.write(b"not-the-delivered-archive")
        with self.assertRaises(InvalidState):
            read(member="README.md")

    def test_previous_and_live_pages_do_not_duplicate_an_event(self):
        f = self.f
        job = f.wait(f.begin(), "completed")
        pid, rid = job["project_id"], job["run_id"]
        attempt = more_history(f.store, rid)

        def page(after=0, **kwargs):
            return detail(f.pipeline, pid, rid, "T1", None, "tab", after, **kwargs)

        latest = page(tail=True)
        self.assertTrue(latest["older"])
        self.assertFalse(latest["more"])
        self.assertEqual(120, len(latest["journal"]))
        self.assertIn("第 64 次", str(latest["journal"][-1]["body"]))
        older = page(before=latest["journal"][0]["seq"])
        self.assertFalse(older["older"])
        f.store.board.put(rid, "T1", attempt, "human", dict(text="刚刚补充"))
        new = page(after=latest["journal"][-1]["seq"])
        self.assertEqual(1, len(new["journal"]))
        combined = older["journal"] + latest["journal"] + new["journal"]
        self.assertEqual(f.store.board.journal(rid, "T1", limit=300), combined)

    def test_large_text_binary_and_small_images(self):
        big = b"a" * (TEXT + 3)
        data = display("a.txt", BytesIO(big), len(big))
        self.assertTrue(data["truncated"])
        self.assertEqual(TEXT, len(data["content"]))
        image = b"\x89PNG\r\n\x1a\n"
        self.assertIn("data:image/png;base64,", display("example.png", BytesIO(image), len(image))["image"])
        self.assertNotIn("content", display("a.bin", BytesIO(b"\0a"), 2))

    def test_recent_conversation_excludes_other_nodes_and_fetches_history(self):
        f = self.f
        wire = f.wire()
        f.server.usage_index = UsageIndex({"codebuddy": f.home / "offline.sqlite3"})
        target = ("workflow", "example", "plan")
        for n in range(23):
            wire._record(target, "prompt", "说明 " + str(n))
            wire._record(target, "cli", dict(type="result", result="回复 " + str(n)))
        wire._record(("workflow", "example", "other"), "prompt", "不可见")

        def fetch(**extra):
            return transcript(f.server, dict(id="example"), dict(provider="codebuddy", node="plan", **extra))

        first = fetch(tail="1")
        self.assertTrue(first["older"])
        self.assertEqual(40, len(first["events"]))
        self.assertEqual("回复 22", first["events"][-1]["body"])
        previous = fetch(before=first["events"][0]["seq"])
        self.assertFalse(previous["older"])
        self.assertEqual(6, len(previous["events"]))
        self.assertEqual("说明 0", previous["events"][0]["body"])
        self.assertTrue(fetch()["more"])


@unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires a local Playwright browser")
class InspectUI(unittest.TestCase):
    setUp = desk.StudioUI.setUp
    window = desk.StudioUI.window
    button = desk.StudioUI.button
    visit = desk.StudioUI.visit
    tap = desk.StudioUI.tap

    def capture(self, name):
        if os.getenv("SE_STEPS_SHOTS"):
            self.page.screenshot(
                path=str(Path(os.environ["SE_STEPS_SHOTS"]) / (name + ".png")), animations="disabled"
            )

    def test_read_delivery_branch_and_follow_long_history(self):
        from playwright.sync_api import expect

        sample(self.team)
        job = self.fixture.wait(self.fixture.begin(), "completed")
        key, rid = job["id"], job["run_id"]
        p = self.page
        self.visit("w/" + key + "/versions")
        self.tap("inspectRelease")
        doc = p.locator("#readerbody .readme")
        expect(doc.locator("h2")).to_have_text("设备预约 · 使用指南")
        expect(doc.locator("strong")).to_have_text("提交预约")
        self.assertEqual(2, doc.locator("tbody tr").count())
        self.assertIn("return", doc.locator(".sourcefence").inner_text())
        self.assertGreater(doc.locator(".sourcefence .hljs-keyword").count(), 0)
        self.capture("readme")
        self.button("原文").click()
        source = p.locator("#archivecontent")
        expect(source).to_be_visible()
        self.assertEqual(MD, source.text_content())
        self.button("预览").click()
        self.assertTrue(doc.is_visible())
        search = p.locator("#readerfind")
        search.fill("ability.py")
        files = p.locator("#readerfiles button")
        expect(files).to_have_count(1)
        files.first.click()
        expect(source).to_contain_text("can_reserve")
        self.assertEqual(SRC, source.text_content())
        self.assertGreater(source.locator(".hljs-keyword").count(), 1)
        self.assertIn("2", p.locator(".lineindex").inner_text())
        search.fill("")
        self.capture("python")
        self.button("自动换行").click()
        self.assertFalse(p.locator(".lineindex").is_visible())
        files.filter(has_text="edge.md").click()
        expect(doc).to_contain_text(HOSTILE)
        self.assertEqual(0, doc.locator("img,script").count())
        self.assertFalse(p.evaluate("window.triggered"))
        files.filter(has_text="unknown.bin").click()
        p.locator("#readerbody .blank").wait_for()
        p.set_viewport_size(dict(width=600, height=690))
        files.filter(has_text="README.md").click()
        expect(doc).to_be_visible()
        self.assertTrue(p.locator(".archiveview").evaluate("x=>x.scrollWidth<=x.clientWidth+1"))
        self.tap("close")
        p.set_viewport_size(dict(width=1360, height=852))
        self.visit("w/" + key + "/graph")
        subtitle = p.locator("#diatitle + small")
        for phase, role in (("integration", "集成"), ("verification", "验收")):
            p.locator(f".tile.{phase} .nodetitle").click()
            expect(subtitle).to_contain_text(f"{role} Agent · 编排")
            expect(subtitle).not_to_contain_text("待审查")
            result = p.locator(".verified-result")
            expect(result.locator("h4")).to_contain_text("项实测通过")
            expect(result.locator("h4")).to_contain_text("独立复核通过")
            expect(result.locator("details p").first).to_be_hidden()
            result.locator("summary").click()
            expect(result.locator("details p").first).to_be_visible()
            self.tap("close")
        p.locator(".tile[data-taskid=T1] .nodetitle").click()
        expect(subtitle).to_contain_text("开发 Agent · 编排")
        p.locator('#nodeTabs [data-tab="files"]').click()
        p.locator("#filetree button").filter(has_text="README.md").first.click()
        expect(p.locator("#fileview .readme strong")).to_have_text("提交预约")
        self.assertEqual(MD, p.locator("#filecontent").text_content())
        p.locator('#nodeTabs [data-tab="chat"]').click()
        round1 = p.locator(".conversation").filter(has_text="工作台实测").first
        if not round1.evaluate("x=>x.open"):
            round1.locator("summary").first.click()
        expect(round1.locator(".receipt")).to_contain_text("README.md")
        round1.locator("[data-action=jumpCheck]").click()
        expect(p.locator(".checkcard").first).to_be_visible()
        self.tap("close")
        more_history(self.fixture.store, rid)
        p.locator(".tile[data-taskid=T1] .nodetitle").click()
        self.button("进入 Agent 对话").click()
        expect(p.locator(".conversation").first).to_contain_text("第 64 次")
        last = p.locator(".conversation").first
        expect(last.locator(".response strong")).to_have_text("预约状态")
        self.assertNotIn("[object Object]", last.inner_text())
        self.assertNotIn("— 字", last.inner_text())
        self.assertEqual(1, p.locator(".conversation[open]").count())
        last.locator(".response .traceblock summary").click()
        self.tap("olderNode")
        expect(p.locator(".conversation").filter(has_text="第 0 次预约")).to_have_count(1)
        self.assertEqual(1, last.locator(".traceblock[open]").count())
        self.assertEqual(1, p.locator(".conversation").filter(has_text="第 64 次预约").count())
        # More than a tail page arrives between two polls. No manual reload or history
        # request should be needed to see the last question.
        more_history(self.fixture.store, rid)
        self.fixture.store.board.put(
            rid,
            "T1",
            self.fixture.store.board.journal(rid, "T1")[0]["attempt"],
            "reply",
            dict(action="question", text=dict(summary="刚刚收到最后回复")),
        )
        self.tap("reloadNode")
        expect(p.locator(".conversation").first).to_contain_text("刚刚收到最后回复")
        self.assertFalse(self.errors)

    def test_newest_first_after_multiple_pages_and_open_problem_from_summary(self):
        from playwright.sync_api import expect

        from se_agent.codebuddy_runtime import CodeBuddy

        f = self.fixture
        job = f.wait(f.begin(), "completed")
        p = self.page
        wire = CodeBuddy(f.home / "offline.sqlite3", executable=f.home / "no-executable")
        f.server.usage_index = UsageIndex({"codebuddy": f.home / "offline.sqlite3"})
        target = ("task", job["run_id"], "T3")

        def burst(start, count):
            for n in range(start, start + count):
                wire._record(target, "prompt", f"核对预约的结果 · {n}")
                wire._record(
                    target,
                    "cli",
                    dict(type="result", result=f"**第 {n} 项**\n- 已收到数据\n- 等待工作台检查"),
                )

        burst(1, 52)
        self.visit("w/" + job["id"] + "/home")
        self.tap("prompts")
        box = p.locator("#streambody")
        newest = box.locator(".conversation").first
        expect(newest).to_contain_text("第 52 项")
        self.assertEqual("task", p.locator("#streamfilter select[name=scope]").input_value())
        expect(p.locator("#streamstatus")).to_contain_text("40 / 104")
        self.tap("olderEvents")
        expect(p.locator("#streamstatus")).to_contain_text("80 / 104")
        self.assertIn("第 52 项", newest.inner_text())
        previous = box.locator(".conversation").nth(9)
        previous.locator("summary").first.click()
        previous.locator(".robot .traceblock summary").click()
        previous.scroll_into_view_if_needed()
        self.assertGreater(box.evaluate("el=>el.scrollTop"), 25)
        burst(53, 24)
        self.tap("refreshEvents")
        expect(newest).to_contain_text("第 76 项")
        expect(p.locator("#newentries")).to_be_visible()
        expect(p.locator("#streamstatus")).to_contain_text("128 / 152")
        self.assertEqual(1, box.locator(".conversation .robot .traceblock[open]").count())
        self.tap("goLatest")
        self.assertEqual(0, box.evaluate("el=>el.scrollTop"))
        self.assertEqual(1, box.locator(".conversation").filter(has_text="第 76 项").count())
        self.tap("olderEvents")
        expect(p.locator("#streamstatus")).to_contain_text("152 / 152")
        self.assertEqual(76, box.locator(".conversation").count())
        self.assertFalse(p.locator("#prevstream").is_visible())
        activity = dict(type="tool_use", name="Read", input=dict(file_path="src/booking.py"))
        wire._record(target, "cli", dict(type="assistant", message=dict(content=[activity])))
        self.tap("refreshEvents")
        expect(p.locator("#streamstatus")).to_contain_text("读取文件 · booking.py")
        p.locator('[data-stream="issues"]').click()
        expect(p.locator("#streamstatus")).to_contain_text("最近问题")
        expect(p.locator("#streamstatus")).to_contain_text("读取文件 · booking.py")
        expect(p.locator(".allclear")).to_contain_text("当前没有待跟进的异常")
        p.locator(".olderissues > summary").click()
        case = p.locator(".casefile").filter(has_text="route mismatch").first
        expect(case).to_be_visible()
        self.assertIn("节点已通过", case.inner_text())
        self.capture("issues")
        case.get_by_role("button", name="处理经过", exact=True).click()
        expect(p.locator(".ev-row.current")).to_be_visible()
        self.capture("issue-trace")
        self.button("返回问题").click()
        expect(case).to_be_visible()
        case.locator(".issuetrace > summary").click()
        self.button("定位实测", case).first.click()
        expect(p.locator(".checkcard.located")).to_contain_text("route mismatch")
        self.button("返回问题").click()
        expect(case).to_be_visible()
        self.assertFalse(self.errors)

    def test_open_an_active_issue_drafts_evidence_and_only_sends_on_request(self):
        from playwright.sync_api import expect

        f, p = self.fixture, self.page
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        asked, original = [], self.team.run

        def hold(tid, folder, payload):
            if tid == "T3" and payload["action"] == "implement":
                (folder / "partial.py").write_text("name='first'\n")
                entered.set()
                release.wait(100)

        def respond(prompt, workdir=None, **kwargs):
            if prompt.startswith("用户选择了问节点"):
                asked.append(prompt)
                return '{"ask_node":"请查看本分支，说明指定检查失败的原因。"}'
            if prompt == "请查看本分支，说明指定检查失败的原因。":
                return "读取分支副本确认记录 " + (workdir / "partial.py").read_text()
            return original(prompt, workdir=workdir, **kwargs)

        self.team.run, self.team.fail = respond, hold
        key = f.begin()
        f.wait_entered(key, entered)
        run = self.pipeline.public(key)["run_id"]
        board = f.store.board
        attempt = board.journal(run, "T3")[0]["attempt"]
        board.put(
            run,
            "T3",
            attempt,
            "check",
            dict(
                status="failed",
                failure_stage="expectation",
                exit_code=0,
                kind="test",
                detail="预约成功\n输出未包含预期内容 已预约",
                command=["python", "check.py"],
                spec=dict(argv=["python", "check.py"]),
                check_id="sample-test-01",
                subtask_ids=["T3.1"],
            ),
        )
        try:
            self.visit("w/" + key + "/home")
            expect(p.locator('.conversation .cardhead [data-action="issues"]')).to_be_visible()
            self.tap("issues")
            case = p.locator(".casefile").filter(has_text="预约成功").first
            expect(case).to_be_visible()
            expect(p.locator("#issuecount")).to_have_text("0")
            expect(p.locator("#streamstatus")).to_contain_text("系统处理中")
            expect(case.locator(".issuenext")).to_contain_text("正在执行")
            selection = p.locator("#streamfilter [name=issue]")
            selection.select_option("open")
            expect(case).to_have_count(0)
            expect(p.locator(".allclear")).to_contain_text("仍有节点正在执行")
            selection.select_option("processing")
            expect(case).to_be_visible()
            selection.select_option("all")
            expect(case).to_be_visible()
            board.put(run, "T3", attempt, "test_change", dict(
                reason="改用实际控件文本校验，保留原断言", files=[], entry_inputs=["tools/drive.py"],
                patch="-before\n+after <input>", compared_to="a" * 40, commit="b" * 40
            ))
            board.put(run, "T3", attempt, "check_plan", dict(
                planned=1, merged_deadlines=[dict(position=1, seconds=30, original=[30, 60])]
            ))
            board.put(run, "T3", attempt, "check", dict(
                status="passed", spec=dict(argv=["python", "check.py"]),
                timing=dict(prepare_seconds=86, command_seconds=12, limit_seconds=30)
            ))
            self.tap("refreshEvents")
            expect(case.locator(".issuenext")).to_contain_text("1 / 1 项实测通过，等待复核")
            expect(case.locator(".turnstate")).to_have_text("系统处理中")
            self.capture("active")
            expect(case.locator(".issuenext")).to_contain_text("当前第 1 批")
            clue = case.locator('[data-mode="steward"]')
            expect(clue).to_have_text("给主理人补充线索")
            self.assertNotIn("primary", (clue.get_attribute("class") or "").split())
            clue.click()
            expect(p.locator("#agentform select")).to_have_value("steward")
            expect(p.locator("#chathint")).to_contain_text("交给主理人")
            self.assertIn("请主理人", p.locator("#agentform textarea").input_value())
            self.assertIn("无需重复派发", p.locator("#agentform textarea").input_value())
            self.assertFalse(board.pending(run, "T3"))
            self.tap("backIssues")
            case.locator('[data-mode="leadAsk"]').click()
            expect(p.locator("#agentform select")).to_have_value("ask")
            expect(p.locator("#chathint")).to_contain_text("只读分析")
            self.assertIn("不修改文件", p.locator("#agentform textarea").input_value())
            self.assertFalse(board.pending(run, "T3"))
            self.tap("backIssues")
            case.locator(".direct-tools summary").click()
            case.locator('[data-mode="repair"]').click()
            intent = p.locator("#agentform select")
            text = p.locator("#agentform textarea")
            expect(intent).to_have_value("repair")
            # Opening a problem in chat must agree with the incident card. There
            # was one failure before this plan, followed by one successful check.
            checks = [r["seq"] for r in board.journal(run, "T3") if r["kind"] == "check"]
            self.assertEqual(2, len(checks))
            turn = p.locator("#nodebody .conversation").first
            expect(turn.locator(".turnstate")).to_have_text("本批 1 / 1 通过")
            receipt = turn.locator(".receipt")
            expect(receipt).to_contain_text("早先实测")
            expect(receipt).to_contain_text("相同命令按较短时限执行，少跑 1 次")
            expect(receipt).to_contain_text("改用实际控件文本校验，保留原断言")
            expect(receipt).to_contain_text("tools/drive.py")
            expect(receipt.locator(".checkdiff pre")).to_contain_text("+after <input>")
            expect(receipt.locator(".checkdiff input")).to_have_count(0)
            expect(receipt).to_contain_text("1 项未通过")
            expect(receipt).not_to_contain_text("还需处理")
            expect(receipt.get_by_role("button", name="看实测", exact=True)).to_have_attribute(
                "data-seq", str(checks[1])
            )
            expect(receipt.get_by_role("button", name="看早先失败")).to_have_attribute(
                "data-seq", str(checks[0])
            )
            for part in ("T3.1", "已预约", "预约成功", "python check.py", "sample-test-01", "仍存在"):
                self.assertIn(part, text.input_value())
            text.fill(text.input_value() + "\n请保留这条手动补充")
            self.tap("backIssues")
            case.locator('[data-mode="note"]').click()
            expect(intent).to_have_value("note")
            expect(p.locator("#chathint")).to_contain_text("不打断")
            self.tap("backIssues")
            case.locator('[data-mode="repair"]').click()
            self.assertIn("请保留这条手动补充", text.input_value())
            self.tap("backIssues")
            case.locator('[data-mode="question"]').click()
            expect(intent).to_have_value("question")
            self.assertIn("不修改文件", text.input_value())
            expect(p.locator("#chathint")).to_contain_text("共两次调用")
            self.assertNotIn("请保留这条手动补充", text.input_value())
            self.assertFalse(asked)
            self.assertFalse(board.pending(run, "T3"))
            self.capture("draft")
            p.locator("#agentform button[type=submit]").click()
            expect(p.locator(".transcript.response").filter(has_text="读取分支副本确认记录")).to_contain_text(
                "first"
            )
            expect(text).to_have_value("")
            self.assertEqual(0, p.locator("#nodebody").evaluate("el=>el.scrollTop"))
            self.assertEqual(1, len(asked))
            self.assertIn("sample-test-01", asked[0])
            self.assertFalse(board.pending(run, "T3"))
            self.assertEqual({attempt}, {r["attempt"] for r in board.journal(run, "T3")})
            original_turn = p.locator("#nodebody .conversation").filter(has_text="早先实测")
            for name, seq in (("看早先失败", checks[0]), ("看实测", checks[1])):
                if not original_turn.evaluate("el=>el.open"):
                    original_turn.locator("summary").first.click()
                original_turn.get_by_role("button", name=name, exact=True).click()
                expect(p.locator(f'.checkcard[data-check-seq="{seq}"]')).to_be_focused()
                if seq == checks[1]:
                    expect(p.locator(f'.checkcard[data-check-seq="{seq}"]')).to_contain_text(
                        "准备环境 1 分 26 秒 · 命令执行 12 秒 · 命令时限 30 秒"
                    )
                p.locator('#nodeTabs [data-tab="chat"]').click()
            self.assertEqual(1, len(asked))
            self.tap("backIssues")
            board.put(run, "T3", attempt, "check_plan", dict(planned=4))
            board.put(run, "T3", attempt, "check", dict(
                status="failed", kind="browser", check_id="other", batch=2,
                detail="Locator expected to contain text '空闲：4'\nActual value: 搜索\n  空闲：3\nCall log:",
                spec=dict(kind="browser", argv=["test"])))
            board.put(run, "T3", attempt, "check_plan", dict(planned=3))
            self.tap("refreshEvents")
            expect(p.locator("#streamstatus")).to_contain_text("系统处理中 1 个节点")
            expect(p.locator(".casefile:visible")).to_have_count(1)
            expect(p.locator(".casefile:visible .expectpair")).to_contain_text("空闲：3")
            expect(p.locator(".casefile:visible .issuenext")).to_contain_text("当前第 3 批")
            expect(p.locator(".casefile:visible .issuenext")).to_contain_text("第 2 批留下的记录")
            expect(case).not_to_be_visible()
            p.locator('details[data-fold="earlier-processing"] > summary').click()
            expect(case).to_be_visible()
            self.assertFalse(board.pending(run, "T3"))
            self.assertFalse(self.errors)
        finally:
            release.set()

    def test_follow_a_message_from_queue_to_prompt_and_recheck(self):
        from playwright.sync_api import expect

        f, p = self.fixture, self.page
        started, writing, release, finish = (threading.Event() for _ in range(4))
        for event in (release, finish):
            self.addCleanup(event.set)
        calls = []

        def hold(tid, folder, payload):
            if tid != "T3":
                return
            calls.append(payload)
            if payload["action"] == "implement":
                (folder / "page.py").write_text("path='/booking'\n")
                (folder / "flow.py").write_text(
                    "import page, service\nassert service.routes.get(page.path)=='ok'\nprint('booked')\n"
                )
                started.set()
                release.wait(90)
            else:
                writing.set()
                finish.wait(90)
            return dict(summary="实测预约和服务的连接", checks=[["python", "flow.py"]])

        self.team.fail = hold
        key = f.begin()
        f.wait_entered(key, started)
        try:
            self.visit("w/" + key + "/graph")
            p.locator(".tile[data-taskid=T3] .nodetitle").click()
            p.locator('#nodeTabs [data-tab="chat"]').click()
            p.locator("#agentform select").select_option("note")
            note = "请从用户预约入口实际提交，保留原有服务端检查。"
            p.locator("#agentform textarea").fill(note)
            p.locator("#agentform button[type=submit]").click()
            receipt = p.locator(".sentnotes")
            expect(receipt.locator("summary")).to_contain_text("已排队", timeout=15000)
            receipt.locator("summary").click()
            expect(receipt.locator("p")).to_have_text(note)
            release.set()
            f.wait_entered(key, writing)
            expect(receipt.locator("summary")).to_contain_text("已写入提示词", timeout=15000)
            expect(receipt.locator("p")).to_be_visible()
            expect(p.locator(".turnstate").filter(has_text="先处理新要求")).to_be_visible()
            self.capture("receipt")
            self.tap("instructionPrompt")
            expect(p.locator(".conversation pre:visible").filter(has_text=note)).to_be_visible()
            self.assertEqual([note], calls[-1]["instructions"])
            finish.set()
            self.fixture.wait(key, "completed")
            expect(receipt.locator("summary")).to_contain_text("本次节点复验通过", timeout=15000)
            self.assertEqual(2, len(calls))
            self.assertFalse(self.errors)
        finally:
            release.set()
            finish.set()
