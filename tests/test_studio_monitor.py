"""The monitor must not recover, migrate or dispatch work in a watched library."""

import json
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from se_agent.desktop import desktop_or_viewer, monitor_server
from se_agent.studio.libraries import Catalog, identity
from se_agent.studio.monitor import live_history, live_project, overview
from se_agent.workbench import SourceDatabaseInUse, source_database_lock


def seed(file, name):
    file.parent.mkdir(exist_ok=True)
    with closing(sqlite3.connect(file)) as db:
        db.executescript("""
        CREATE TABLE steward_jobs(payload TEXT);
        CREATE TABLE studio_preferences(owner TEXT, data TEXT);
        CREATE TABLE outcome_runs(run TEXT, calls INTEGER, settings TEXT);
        CREATE TABLE runs(id TEXT, project_id TEXT, plan_id TEXT, plan_version INTEGER);
        CREATE TABLE plan_tasks(id TEXT, project_id TEXT, plan_id TEXT, plan_version INTEGER, position INTEGER, title TEXT);
        CREATE TABLE run_tasks(run_id TEXT, task_id TEXT, state TEXT);
        CREATE TABLE events(seq INTEGER,run_id TEXT,created_at TEXT,task_id TEXT,type TEXT,payload TEXT);
        INSERT INTO outcome_runs VALUES ('run',11,'{"max_calls":42,"provider":"codebuddy"}');
        INSERT INTO runs VALUES ('run','p','plan',2);
        INSERT INTO plan_tasks VALUES ('t','p','plan',1,1,'obsolete');
        INSERT INTO plan_tasks VALUES ('t','p','plan',2,1,'verify result');
        INSERT INTO run_tasks VALUES ('run','t','running');
        INSERT INTO events VALUES (4,'run','2026-01-02T10:01:00Z','t','worker.progress','{"message":"confirmed"}');
        INSERT INTO events VALUES (5,'run','2026-01-02T10:01:02Z','t','node.prompt','{"text":"secret prompt"}');
        """)
        job = dict(id="start", project_id="p", status="completed", created=1, settings={})
        db.execute("INSERT INTO steward_jobs VALUES(?)", (json.dumps(job),))
        db.execute(
            "INSERT INTO studio_preferences VALUES(?,?)", ("project:start", json.dumps({"title": name}))
        )
        job.update(id="again", status="running", run_id="run")
        db.execute("INSERT INTO steward_jobs VALUES(?)", (json.dumps(job),))
        db.commit()


class ReadOnlyMonitor(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.file = self.home / "workbench.sqlite3"
        self.catalog = Catalog(self.home, self.file)
        self.other = self.home / "子目录" / "workbench.sqlite3"
        seed(self.other, "现场")
        self.catalog.remember(self.other, "外部库")
        self.token = "b" * 64

    def test_live_project_targets_the_exact_iteration_and_stays_read_only(self):
        seed(self.file, "同名本机库")
        before = self.other.read_bytes()
        key = identity(self.other)
        with source_database_lock(str(self.other)):
            first = live_project(self.catalog, dict(library=key, job="start"))["project"]
            second = live_project(self.catalog, dict(library=key, job="again"))["project"]
            self.assertEqual(("现场", 1, []), (first["title"], first["round"], first["tasks"]))
            self.assertEqual(("现场", 2, 11), (second["title"], second["round"], second["calls"]))
            self.assertEqual("verify result", second["tasks"][0]["title"])
            self.assertNotIn("secret prompt", json.dumps(second))
            with self.assertRaises(ValueError):
                live_project(self.catalog, dict(library=key, job="missing"))
            with self.assertRaises(ValueError):
                live_project(self.catalog, dict(library=str(self.other), job="again"))
        self.assertEqual(before, self.other.read_bytes())

    def test_locked_primary_opens_a_viewer_but_invalid_paths_do_not(self):
        seed(self.file, "正在执行")
        before = self.file.read_bytes()
        with source_database_lock(str(self.file)), patch("se_agent.desktop.make_server") as start:
            with desktop_or_viewer(self.home, self.token, library_home=self.home) as http:
                self.assertTrue(http.monitor_only and http.occupied)
                self.assertFalse(hasattr(http, "steward"))
                serving = threading.Thread(target=http.serve_forever, daemon=True)
                serving.start()
                try:
                    def request(path, data=None):
                        return Request(f"http://127.0.0.1:{http.server_port}" + path, data=data,
                                       headers={"X-SE-Desktop": self.token})
                    with urlopen(request("/desktop"), timeout=4) as reply:
                        self.assertIn(b'data-occupied="true"', reply.read())
                    with urlopen(request("/native/progress/project?library=default&job=again"), timeout=4) as reply:
                        self.assertEqual(2, json.load(reply)["project"]["round"])
                    with self.assertRaises(HTTPError) as err:
                        urlopen(request("/workspace/studio", b"{}"), timeout=4)
                    self.assertEqual(405, err.exception.code)
                finally:
                    http.shutdown()
                    serving.join(3)
            start.assert_not_called()
            with self.assertRaises(SourceDatabaseInUse), source_database_lock(str(self.file)):
                self.fail("the original writer was evicted")
        self.assertEqual(before, self.file.read_bytes())
        with self.assertRaises(SourceDatabaseInUse), desktop_or_viewer(
            self.home, self.token, db=self.other.parent, library_home=self.home
        ):
            self.fail("a directory cannot be opened as a library")

    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires Playwright")
    def test_busy_desktop_shows_step_progress_and_filters_the_live_node_without_new_writes(self):
        from playwright.sync_api import expect, sync_playwright

        from se_agent.cli_registry import event_paths
        from se_agent.codebuddy_runtime import CodeBuddy

        seed(self.file, "原库")
        with closing(sqlite3.connect(self.file)) as db:
            db.executescript("""
                ALTER TABLE steward_jobs ADD COLUMN id TEXT;
                UPDATE steward_jobs SET id=json_extract(payload,'$.id');
                ALTER TABLE plan_tasks ADD COLUMN depends_on TEXT DEFAULT '[]';
                ALTER TABLE plan_tasks ADD COLUMN completion_condition TEXT DEFAULT '验证输入和输出';
                CREATE TABLE outcome_journal(seq integer primary key,run,task,attempt,kind,created,body);
                CREATE TABLE outcome_attempts(task TEXT, run TEXT, data TEXT);
                INSERT INTO outcome_attempts VALUES('t','run',
                    '{"subtasks":[{"id":"t.1","title":"读取已有文件","state":"checked"}]}');
            """)
        path = event_paths(self.file)["codebuddy"]
        wire = CodeBuddy(path, executable=self.home / "no-executable")
        wire._record(("task", "run", "t"), "failure", "当前节点的中断")
        wire._record(("task", "run", "other"), "failure", "另一节点的中断")
        before = path.read_bytes()
        with source_database_lock(str(self.file)), desktop_or_viewer(
            self.home, self.token, library_home=self.home
        ) as http, sync_playwright() as runtime:
            serving = threading.Thread(target=http.serve_forever, daemon=True)
            serving.start()
            try:
                browser = runtime.chromium.launch(channel=os.getenv("SE_AGENT_BROWSER", "msedge"),
                                                  headless=True, chromium_sandbox=True)
                page = browser.new_page(viewport={"width": 900, "height": 660},
                                        extra_http_headers={"X-SE-Desktop": self.token})
                writes, errors = [], []
                page.on("request", lambda req: writes.append(req.method) if req.method != "GET" else None)
                page.on("pageerror", lambda err: errors.append(str(err)))
                page.goto(f"http://127.0.0.1:{http.server_port}/desktop")
                page.locator(".watch-row").filter(has_text="原库").locator(".open-work").click()
                expect(page.locator(".live-header h1")).to_have_text("原库")
                expect(page.locator(".live-label")).to_contain_text("第 2 轮")
                expect(page.locator(".live-budget")).to_have_text("调用 11 / 42")
                node = page.locator('details[data-node="t"]')
                expect(node).to_contain_text("t.1")
                expect(node).to_contain_text("读取已有文件")
                node.locator('[data-log="issues"]').click()
                expect(page.locator("#streambody")).to_contain_text("当前节点的中断")
                expect(page.locator("#streambody")).not_to_contain_text("另一节点的中断")
                page.locator("[data-act=close]").click()
                with closing(sqlite3.connect(self.file)) as db:
                    db.execute("UPDATE outcome_runs SET calls=12")
                    db.commit()
                page.locator("[data-sync]").click()
                expect(page.locator(".live-budget")).to_have_text("调用 12 / 42")
                expect(node).to_have_attribute("open", "")
                page.locator("[data-return]").click()
                expect(page.locator(".overview")).to_be_visible()
                self.assertEqual(1, len(page.context.pages))
                self.assertFalse(writes)
                self.assertEqual(before, path.read_bytes())
                self.assertEqual(errors, [])
                browser.close()
            finally:
                http.shutdown()
                serving.join(3)

    def test_reader_reports_new_tools_during_an_unfinished_call_without_sending_or_writing(self):
        from se_agent.cli_registry import event_paths
        from se_agent.codebuddy_runtime import CodeBuddy

        with closing(sqlite3.connect(self.other)) as db:
            db.executescript("""
                ALTER TABLE steward_jobs ADD COLUMN id TEXT;
                UPDATE steward_jobs SET id=json_extract(payload,'$.id');
                CREATE TABLE outcome_journal(seq integer primary key,run,task,attempt,kind,created,body);
            """)
        path = event_paths(self.other)["codebuddy"]
        wire = CodeBuddy(path, executable=self.home / "no-executable")
        scene = ("task", "run", "t")
        wire._record(scene, "failure", "先前中断")
        wire._record(scene, "prompt", "保留分支")
        act = dict(type="tool_use", name="Read", input=dict(file_path="src/view.js"))
        wire._record(scene, "cli", dict(type="assistant", message=dict(content=[act])))
        q = dict(library=identity(self.other), job="again", scope="task")
        before = self.other.read_bytes(), path.read_bytes()
        report = live_history(self.catalog, dict(q, stream="issues"))
        self.assertEqual("读取文件 · view.js", report["tools"]["task"]["title"])
        self.assertEqual("先前中断", report["issues"][0]["reason"])
        self.assertEqual("待跟进", report["issues"][0]["follow"])
        self.assertEqual(2, report["scopes"]["task"]["count"])
        self.assertEqual([], report["events"])
        self.assertEqual(["error", "prompt"], [x["kind"] for x in live_history(self.catalog, q)["events"]])
        self.assertEqual(before, (self.other.read_bytes(), path.read_bytes()))
        wire._record(scene, "cli", dict(type="result", result="已经完成"))
        latest = live_history(self.catalog, q)
        self.assertFalse(latest.get("tools"))
        self.assertEqual("后续已有回复", latest["issues"][0]["follow"])
        wire._record(("task", "run", "other"), "failure", "不属于当前节点")
        exact = live_history(self.catalog, dict(q, node="t"))
        self.assertTrue(exact["events"])
        self.assertEqual({"t"}, {r["node"] for r in exact["events"]})
        self.assertNotIn("不属于当前节点", json.dumps(exact, ensure_ascii=False))

    def test_across_libraries_no_full_logs_or_duplicate_revisions(self):
        seed(self.file, "首页")
        before = self.other.read_bytes()
        view = overview(self.catalog)
        self.assertEqual([], view["issues"])
        self.assertEqual(["首页", "现场"], [x["title"] for x in view["projects"]])
        row = view["projects"][1]
        self.assertEqual(identity(self.other), row["library"])
        self.assertEqual(2, row["rounds"])
        self.assertEqual(11, row["calls"])
        self.assertEqual(42, row["limit"])
        self.assertEqual("codebuddy", row["provider"])
        self.assertEqual([dict(id="t", title="verify result", state="running")], row["tasks"])
        self.assertNotIn("secret prompt", str(view))
        self.assertNotIn(str(self.home), str(view))
        self.assertEqual(before, self.other.read_bytes())

    def test_missing_and_invalid_libraries_do_not_break_the_rest(self):
        bad = self.home / "bad.sqlite3"
        bad.write_text("not sqlite", encoding="utf8")
        self.catalog.remember(bad, "已损坏")
        a = overview(self.catalog)
        self.assertEqual(1, len(a["issues"]))
        self.assertEqual("现场", a["projects"][0]["title"])
        self.other.unlink()
        self.assertEqual(2, len(overview(self.catalog)["issues"]))
        self.assertFalse(self.other.exists())
        self.assertFalse(self.file.exists())

    def test_snapshot_tracks_only_committed_updates_and_archived_projects_are_hidden(self):
        with closing(sqlite3.connect(self.other)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("UPDATE outcome_runs SET calls=12")
            self.assertEqual(11, overview(self.catalog)["projects"][0]["calls"])
            db.commit()
            self.assertEqual(12, overview(self.catalog)["projects"][0]["calls"])
            db.execute("UPDATE studio_preferences SET data=?", ('{"archived":true}',))
            db.commit()
            self.assertEqual([], overview(self.catalog)["projects"])

    @unittest.skipUnless(os.name == "nt", "Windows mandatory byte locks")
    def test_released_desktop_displays_last_activity_without_resuming_the_job(self):
        from se_agent.workbench import source_database_lock

        marker = self.other.with_name("workbench.lock")
        before = self.other.read_bytes()
        saved = overview(self.catalog)["projects"][0]
        self.assertNotIn("host_closed", saved)
        self.assertFalse(marker.exists())
        marker.write_bytes(b"older version")
        self.assertEqual(saved, overview(self.catalog)["projects"][0])
        for _ in range(2):
            with source_database_lock(str(self.other)):
                self.assertEqual(saved, overview(self.catalog)["projects"][0])
            self.assertEqual(dict(saved, host_closed=True), overview(self.catalog)["projects"][0])
        self.assertEqual(before, self.other.read_bytes())
        self.assertEqual(marker.read_bytes(), b" ")

    def test_only_live_states_can_be_marked_as_interrupted(self):
        seed(self.file, "测试")
        with closing(sqlite3.connect(self.file)) as db:
            db.execute("DELETE FROM steward_jobs WHERE json_extract(payload, '$.status')='running'")
            db.commit()
        with patch("se_agent.studio.monitor._released_desktop", return_value=True):
            rows = {r["status"]: r for r in overview(self.catalog)["projects"]}
        self.assertNotIn("host_closed", rows["completed"])
        self.assertTrue(rows["running"]["host_closed"])

    @unittest.skipUnless(os.name == "nt" and os.getenv("SE_AGENT_CLI_UI_TEST"), "Windows and local browser")
    def test_overview_separates_saved_activity_from_live_execution(self):
        from playwright.sync_api import expect, sync_playwright
        from se_agent.workbench import source_database_lock

        with monitor_server(self.home, self.token) as http, sync_playwright() as runtime:
            serving = threading.Thread(target=http.serve_forever, daemon=True)
            serving.start()
            try:
                browser = runtime.chromium.launch(channel=os.getenv("SE_AGENT_BROWSER", "msedge"),
                                                  headless=True, chromium_sandbox=True)
                page = browser.new_page(extra_http_headers={"X-SE-Desktop": self.token})
                writes = []
                page.on("request", lambda request: writes.append(request.method) if request.method != "GET" else None)
                with source_database_lock(str(self.other)):
                    page.goto(f"http://127.0.0.1:{http.server_port}/desktop")
                    expect(page.locator(".watch-row[data-group=active]")).to_have_count(1)
                row = page.locator(".watch-row[data-group=attention]")
                expect(row).to_contain_text("工作台已关闭", timeout=12000)
                expect(row).to_contain_text("仅显示上次记录")
                expect(row).to_contain_text("打开后可能续跑并使用额度")
                row.locator(".expand").click()
                expect(row.locator(".node-list")).to_contain_text("上次执行中")
                with source_database_lock(str(self.other)):
                    expect(page.locator(".watch-row[data-group=active]")).to_have_count(1, timeout=12000)
                self.assertFalse(writes)
                browser.close()
            finally:
                http.shutdown()
                serving.join(3)

    def test_monitor_handler_only_offers_protected_read_routes(self):
        with (
            patch("se_agent.desktop.make_server", side_effect=AssertionError("No worker")),
            monitor_server(self.home, self.token) as http,
        ):
            serving = threading.Thread(target=http.serve_forever, daemon=True)
            serving.start()
            try:

                def get(path, token=self.token, method="GET"):
                    req = Request(
                        f"http://127.0.0.1:{http.server_port}" + path,
                        headers={"X-SE-Desktop": token},
                        method=method,
                    )
                    with urlopen(req, timeout=4) as conn:
                        return conn.read()

                self.assertIn(b"monitor.js", get("/desktop"))
                self.assertIn(b"/native/progress", get("/desktop/monitor.js"))
                self.assertEqual(1, len(json.loads(get("/native/progress"))["projects"]))
                self.assertFalse(json.loads(get("/native/status"))["busy"])
                self.assertEqual(
                    str(self.other), json.loads(get("/native/library/" + identity(self.other)))["database"]
                )
                for path, token, method, code in [
                    ("/native/progress", "", "GET", 403),
                    ("/workspace/studio", self.token, "GET", 404),
                    ("/desktop/app.js", self.token, "GET", 404),
                    ("/native/progress", self.token, "POST", 405),
                    ("/native/release/anything", self.token, "GET", 404),
                ]:
                    with self.assertRaises(HTTPError) as err:
                        get(path, token, method)
                    self.assertEqual(code, err.exception.code)
            finally:
                http.shutdown()
                serving.join(3)
        self.assertFalse(self.file.exists())
