"""No vendor calls. The monitor must distinguish a failed launch from a failed product."""

import json
import sqlite3
import unittest
from threading import RLock
from types import SimpleNamespace

from se_agent.studio.history import explain, grouped, task_issues


class Explanation(unittest.TestCase):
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
        self.assertEqual(2, len(issue["occurrences"]))
        self.assertEqual(3, issue["verified"]["passed"])
        self.assertEqual("节点已通过", issue["follow"])
        self.assertEqual("python check.py", issue["change"]["command"])
        self.assertIn("没有运行", issue["context"]["impact"])
        self.assertEqual([], task_issues(store, "another-run"))
        self.assertEqual([], task_issues(store, "r", "T3"))

    def test_expected_and_actual_are_separate_and_never_inferred_from_a_pass_claim(self):
        check = explain(dict(kind="browser"), "Locator expected to contain text 'old'\nActual value: new\n")
        self.assertEqual("old", check["expected"])
        self.assertEqual("new", check["actual"])
        failed = explain(dict(exit_code=0), "通过三次\n输出未包含预期内容 ['四次']")
        self.assertIn("三次", failed["actual"])
        self.assertIn("四次", failed["expected"])
        self.assertNotIn("已通过", failed["impact"])
