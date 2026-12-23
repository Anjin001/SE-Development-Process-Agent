"""No vendor calls. The monitor must distinguish a failed launch from a failed product."""

import json
import sqlite3
import unittest
from threading import RLock
from types import SimpleNamespace

from se_agent.studio.history import explain, grouped, task_issues


class Explanation(unittest.TestCase):
    def test_numeric_label_can_be_found_after_controls_without_guessing_which_row(self):
        head = "Locator expected to contain text '可预约：8'\r\nActual value: 统计\r\n    日期\r\n"
        tail = "\r\nCall log:\r\n可预约：8\r\nAria snapshot:\r\n可预约：4"
        self.assertEqual("可预约：10", explain({}, head + "可预约：10" + tail)["actual"])
        self.assertEqual("统计", explain({}, head + "可预约：1\n可预约：2" + tail)["actual"])
        self.assertEqual("统计", explain({}, head + tail)["actual"])
        head = "Locator expected to contain text '共有 1 条'\nActual value: 搜索\n"
        self.assertEqual("共有 20 条", explain({}, head + "按钮共有 20 条，已筛选" + tail)["actual"])
        repeated = head + "按钮共有 20 条，表格共有 2 条"
        self.assertEqual("搜索", explain({}, repeated)["actual"])
        empty = "Locator expected to have text '状态'\nActual value:\nCall log:\n状态"
        self.assertEqual("未记录可见文字", explain({}, empty)["actual"])

    def test_rechecked_is_distinct_from_verified_paused_and_new_batches(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        store = SimpleNamespace(db=db, _lock=RLock())
        db.executescript("""
            CREATE TABLE run_tasks(run_id,task_id,state);
            INSERT INTO run_tasks VALUES ('r','T1','running');
            CREATE TABLE outcome_journal(seq integer primary key,run,task,attempt,kind,created,body);
        """)

        def put(attempt, kind, **body):
            db.execute(
                "INSERT INTO outcome_journal(run,task,attempt,kind,created,body) VALUES (?,?,?,?,?,?)",
                ("r", "T1", attempt, kind, 1, json.dumps(body)),
            )

        def case(job="running"):
            (x,) = task_issues(store, "r", job_status=job)
            return x

        spec = dict(kind="browser", argv=["node", "test.js"], steps=[
            dict(action="click", selector="#updates"),
            dict(action="contains", selector="h1", value="旧页面"),
        ])
        put("T1.1", "checkout")
        put("T1.1", "check_plan", planned=9)
        put("T1.1", "check", status="failed", detail="wrong title", spec=spec)
        put("T1.2", "checkout")
        self.assertEqual(dict(attempt="T1.2"), case()["processing"])
        self.assertNotIn("processing", case("paused"))
        self.assertEqual("paused", case("paused")["paused"])
        put("T1.2", "check_plan", planned=2)
        put("T1.2", "check", status="passed")
        self.assertEqual(dict(attempt="T1.2", batch=1, planned=2, total=1, passed=1), case()["processing"])
        put("T1.2", "check", status="failed", detail="wrong title", spec=spec)
        put("T1.2", "check_plan", planned=1)
        put("T1.2", "check", status="passed")
        for issue in task_issues(store, "r", job_status="running"):
            self.assertEqual(dict(attempt="T1.2", batch=2, planned=1, total=1, passed=1), issue["processing"])
            self.assertNotIn("verified", issue)
        put("T1.2", "verified")
        db.execute("update run_tasks set state='done'")
        groups = grouped(task_issues(store, "r", job_status="completed"))
        self.assertEqual(1, len(groups))
        self.assertNotIn("processing", groups[0])
        self.assertEqual("节点已通过", groups[0]["follow"])
        self.assertEqual(1, groups[0]["verified"]["passed"])

    def test_only_an_unambiguous_single_assertion_change_is_described_to_the_user(self):
        from se_agent.outcome.protocol import digest
        from se_agent.studio.history import _assertion_updates

        original = dict(kind="browser", argv=["test", "one"], steps=[
            dict(action="click", selector="#updates"),
            dict(action="contains", selector="h1", value="旧页面"),
        ])
        updated = dict(original, steps=[original["steps"][0], dict(action="contains", selector="h2", value="新页面")])
        variant = dict(original, argv=["test", "two"])
        edits = _assertion_updates([original, variant], [dict(updated, argv=variant["argv"]), updated])
        self.assertEqual(2, len(edits))
        self.assertEqual({"step": 2, "total": 2, "action": "核对“新页面”"}, edits[digest(original)])
        for different in (
            [updated, updated], [dict(updated, argv=["test", "three"])],
            [dict(updated, steps=updated["steps"][1:])],
            [dict(updated, steps=[dict(action="click", selector="#other"), updated["steps"][1]])],
            [dict(updated, steps=[updated["steps"][0], dict(action="visible", selector="h2")])],
            [dict(updated, expect_no_external=False)],
        ):
            self.assertEqual({}, _assertion_updates([original], different))

    def test_same_invalid_command_collapses_then_links_to_the_actual_recovery(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        store = SimpleNamespace(db=db, _lock=RLock())
        db.executescript("""
            CREATE TABLE run_tasks(run_id,task_id,state);
            INSERT INTO run_tasks VALUES ('r','T2','done'),('r','T3','failed');
            CREATE TABLE outcome_journal(seq integer primary key,run,task,attempt,kind,created,body);
        """)

        def put(attempt, kind, **body):
            db.execute(
                "INSERT INTO outcome_journal(run,task,attempt,kind,created,body) VALUES (?,?,?,?,?,?)",
                ("r", attempt.split(".")[0], attempt, kind, 1, json.dumps(body)),
            )

        for i in (1, 2):
            name = f"T2.{i}"
            put(name, "checkout")
            for _ in range(3 - i):
                put(
                    name,
                    "check",
                    status="failed",
                    failure_stage="command",
                    spec={"kind": "test", "argv": []},
                    detail="no arguments",
                )
            put(name, "diagnosis", problem="no arguments")
            put(name, "blocked", reason="no arguments")
        put("T3.1", "blocked", category="suspended", reason="手动暂停")
        put("T7.1", "repair_seed", task="T2")
        put("T7.1", "test_change", previous=[dict(argv=[])], replacement=[dict(argv=["python", "check.py"])])
        put("T2.3", "checkout")
        for _ in range(3):
            put("T2.3", "check", status="passed")
        put("T2.3", "verified")
        groups = grouped(task_issues(store, "r")[::-1])
        self.assertEqual(1, len(groups))
        issue = groups[0]
        self.assertEqual(3, issue["failed_count"])
        self.assertEqual(1, issue["distinct_checks"])
        self.assertEqual(2, len(issue["occurrences"]))
        self.assertEqual(3, issue["verified"]["passed"])
        self.assertEqual("节点已通过", issue["follow"])
        self.assertEqual("python check.py", issue["change"]["command"])
        self.assertIn("没有运行", issue["context"]["impact"])
        self.assertEqual([], task_issues(store, "another-run"))
        self.assertEqual([], task_issues(store, "r", "T3"))

    def test_matching_messages_may_come_from_different_scenarios(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE run_tasks(run_id,task_id,state);
            INSERT INTO run_tasks VALUES ('r','T4','running');
            CREATE TABLE outcome_journal(seq integer primary key,run,task,attempt,kind,created,body);
        """)
        base = dict(kind="browser", argv=["python", "service.py"], steps=[dict(action="visible", selector="h1")])
        for n, spec in enumerate((base, dict(base, cwd="."), dict(base, path="/other")), 1):
            check = dict(status="failed", kind="browser", batch=n, spec=spec,
                         detail="Locator expected to contain text '总数 9'\nActual value: 清单\n总数 10")
            db.execute("INSERT INTO outcome_journal(run,task,attempt,kind,created,body) "
                       "VALUES ('r','T4','T4.1','check',?,?)", (n, json.dumps(check)))
        card, = grouped(task_issues(SimpleNamespace(db=db, _lock=RLock()), "r"))
        self.assertEqual(3, card["failed_count"])
        self.assertEqual(2, card["distinct_checks"])
        self.assertEqual([3, 1, 1], [c["first_same_check"] for c in card["checks"]])
        store = SimpleNamespace(db=db, _lock=RLock())
        split = grouped(task_issues(store, "r", separate=True), separate=True)
        self.assertEqual([c["seq"] for c in split], [3, 2, 1])
        self.assertEqual([c["failed_count"] for c in split], [1, 1, 1])
        self.assertEqual(grouped(task_issues(store, "r")), [card])

    def test_errors_from_one_attempt_keep_distinct_causes_and_subtask_targets(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE run_tasks(run_id,task_id,state);
            INSERT INTO run_tasks VALUES ('r','T1','running');
            CREATE TABLE outcome_journal(seq integer primary key,run,task,attempt,kind,created,body);
        """)
        store = SimpleNamespace(db=db, _lock=RLock())

        def event(when, step, detail, code, stage):
            data = dict(
                status="failed",
                subtask_ids=[step],
                failure_stage=stage,
                exit_code=code,
                spec=dict(argv=["node", "report.js"], expect=["pass 3", "fail 0"]),
                detail=detail,
            )
            db.execute(
                "INSERT INTO outcome_journal(run,task,attempt,kind,created,body) VALUES ('r','T1','T1.2','check',?,?)",
                (when, json.dumps(data)),
            )

        for n in range(2):
            event(
                10 + n,
                "T1.1",
                f"Error [ERR_MODULE_NOT_FOUND]: Cannot find module 'tmp/{n}/report.js'",
                1,
                "command",
            )
        event(13, "T1.1", "pass 3\nfail 0\n输出未包含预期内容 ['pass 3', 'fail 0']", 0, "expectation")
        event(
            14, "T1.2", "Error [ERR_MODULE_NOT_FOUND]: Cannot find module 'tmp/new/report.js'", 1, "command"
        )
        cards = grouped(task_issues(store, "r"))
        self.assertEqual(3, len(cards))
        self.assertEqual(4, sum(x["failed_count"] for x in cards))
        self.assertEqual(3, len({x["seq"] for x in cards}))
        self.assertIn("report.js", cards[0]["context"]["impact"])
        self.assertNotIn("tmp/", cards[0]["context"]["impact"])
        self.assertIn("有冲突", cards[1]["context"]["impact"])
        self.assertEqual(2, cards[2]["failed_count"])
        self.assertEqual([2, 1], [c["seq"] for c in cards[2]["checks"]])
        self.assertEqual(["T1.2"], cards[0]["checks"][0]["step"])
        self.assertTrue(all("verified" not in x for x in cards))

    def test_a_missing_command_and_a_child_process_denial_are_separate_incidents(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE run_tasks(run_id,task_id,state);
            INSERT INTO run_tasks VALUES ('r','T6','running');
            CREATE TABLE outcome_journal(seq integer primary key,run,task,attempt,kind,created,body);
        """)
        for n, item in enumerate(
            (
                dict(
                    status="failed",
                    failure_stage="command",
                    detail="spawnSync git EPERM",
                    command=["node", "run.js"],
                ),
                dict(
                    status="blocked",
                    failure_stage="environment",
                    detail="找不到指定工具 local.cmd",
                    command=["local.cmd"],
                ),
            )
        ):
            db.execute(
                "INSERT INTO outcome_journal(run,task,attempt,kind,created,body) VALUES ('r','T6','T6.1','check',?,?)",
                (n, json.dumps(item)),
            )
        first, second = grouped(task_issues(SimpleNamespace(db=db, _lock=RLock()), "r"))
        self.assertEqual("执行受阻", first["category"])
        self.assertEqual("local.cmd", first["context"]["expected"])
        self.assertIn("没开始检查产品", first["context"]["impact"])
        self.assertIn("子进程", second["context"]["title"])
        self.assertIn("git", second["context"]["actual"])

    def test_locator_miss_separates_the_old_expectation_from_observed_headings(self):
        spec = dict(
            steps=[
                dict(action="fill", selector="#name", value="private"),
                dict(action="contains", selector="#old", value="未开放"),
            ]
        )
        info = explain(
            dict(kind="browser", spec=spec),
            "Locator expected to be visible\nActual value: None\nError: element(s) not found\n"
            '  - waiting for locator("#old")\nAria snapshot:\n- heading "消息中心" [level=1]\n'
            '  - heading "没有新消息" [level=2]\n- paragraph: unrelated',
        )
        self.assertIn("#old", info["expected"])
        self.assertIn("未开放", info["expected"])
        self.assertIn("没有新消息", info["actual"])
        self.assertNotIn("private", str(info))
        self.assertNotIn("unrelated", str(info))

    def test_resolved_issue_counts_only_the_final_batch_in_the_same_attempt(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE run_tasks(run_id,task_id,state);
            INSERT INTO run_tasks VALUES ('r','T1','done');
            CREATE TABLE outcome_journal(seq integer primary key,run,task,attempt,kind,created,body);
        """)
        for n, (kind, status) in enumerate(
            (
                ("check_plan", ""),
                ("check", "passed"),
                ("check", "failed"),
                ("check_plan", ""),
                ("check", "passed"),
                ("check", "passed"),
                ("verified", ""),
            )
        ):
            db.execute(
                "INSERT INTO outcome_journal(run,task,attempt,kind,created,body) VALUES ('r','T1','T1.1',?,?,?)",
                (kind, n, json.dumps(dict(status=status, detail="not matched"))),
            )
        (issue,) = grouped(task_issues(SimpleNamespace(db=db, _lock=RLock()), "r"))
        self.assertEqual(1, issue["failed_count"])
        self.assertEqual(1, issue["checks"][0]["batch"])
        self.assertEqual("节点已通过", issue["follow"])
        self.assertEqual(2, issue["verified"]["passed"])
        self.assertEqual(2, issue["verified"]["total"])

    def test_expected_and_actual_are_separate_and_never_inferred_from_a_pass_claim(self):
        check = explain(dict(kind="browser"), "Locator expected to contain text 'old'\nActual value: new\n")
        self.assertEqual("old", check["expected"])
        self.assertEqual("new", check["actual"])
        failed = explain(dict(exit_code=0), "通过三次\n输出未包含预期内容 ['四次']")
        self.assertIn("三次", failed["actual"])
        self.assertIn("四次", failed["expected"])
        self.assertNotIn("已通过", failed["impact"])
