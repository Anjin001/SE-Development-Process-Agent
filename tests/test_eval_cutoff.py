import json
import sqlite3
import unittest

from eval.cutoff import snapshot
from se_agent.outcome.interventions import retained_runs


class VisibleEvidence(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE outcome_journal(seq,run,task,attempt,kind,body)")

    def put(self, seq, kind, data, *, task="T1", aid="A"):
        self.db.execute("INSERT INTO outcome_journal VALUES(?,?,?,?,?,?)",
                        (seq, "round", task, aid, kind, json.dumps(data)))

    def test_time_scope_is_immutable_after_a_new_attempt_and_a_late_verdict(self):
        self.put(1, "change", dict(commit="old"))
        self.put(2, "check_plan", dict(planned=1, deferred=2, batch=1, commit="old"))
        base = dict(status="passed", tool="workbench", started=10, exit_code=0, check_id="c",
                    commit_sha="old", plan_seq=2, batch=1, carried_from="earlier command")
        self.put(3, "check", base)
        self.put(4, "consultation", dict(answer="hypothesis"))
        old = snapshot(self.db, "round", "T1", 4)
        self.assertEqual(old["passed"], 1)
        self.assertEqual(old["linked"], 1)
        self.assertTrue(old["checks"][0]["inherited_spec"])
        self.assertEqual(old["plan"]["deferred"], 2)
        self.put(5, "check", base, task="T2")
        self.put(6, "check", dict(base, execution="not_started"))
        self.put(7, "check", dict(base, commit_sha="other"))
        self.assertEqual(snapshot(self.db, "round", "T1", 7)["observations_after_advice"], [])
        self.put(8, "check", dict(base, check_id="new", status="failed", exit_code=1))
        self.put(9, "verified", dict(commit="new"), aid="B")
        self.assertEqual(snapshot(self.db, "round", "T1", 4), old)
        self.assertEqual(snapshot(self.db, "round", "T1", 9, "A")["observations_after_advice"], [8])
        self.assertEqual(snapshot(self.db, "round", "T1", 9)["passed"], 0)
        with self.assertRaises(ValueError):
            snapshot(self.db, "alternate", "T1", 9)

    def test_retained_scope_excludes_first_dispatch_and_later_explicit_reopens(self):
        self.db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY,run_id,task_id,type,payload)")

        def add(kind, task, **kw):
            self.db.execute("INSERT INTO events(run_id,task_id,type,payload) VALUES('r',?,?,?)",
                            (task, kind, json.dumps(kw)))

        add("artifact.approved", "T1")
        add("task.reopened", "T2", affected=["T2"], retained=["T1", "T3"])
        add("task.dispatched", "T3")
        self.assertEqual(retained_runs(self.db, "r"), 0)
        add("task.dispatched", "T1")
        self.assertEqual(retained_runs(self.db, "r"), 1)
        add("artifact.approved", "T1")
        add("plan.adjusted", "T2", affected=["T2"], retained=["T1"])
        add("task.reopened", "T1", affected=["T1"], retained=["T2"])
        add("task.dispatched", "T1")
        self.assertEqual(retained_runs(self.db, "r"), 1)
