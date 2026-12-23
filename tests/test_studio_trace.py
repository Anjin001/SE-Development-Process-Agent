import json
import sqlite3
import unittest
from threading import RLock
from types import SimpleNamespace

from se_agent.contracts import InvalidReference
from se_agent.studio.trace import PAGE, listing
from se_agent.studio.triage import forecast


class JournalTrace(unittest.TestCase):
    def setUp(self):
        db = self.db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
          CREATE TABLE runs(id,project_id,plan_id,plan_version);
          INSERT INTO runs VALUES('r','p','p1',1),('other','q','p2',1);
          CREATE TABLE run_tasks(run_id,task_id);
          INSERT INTO run_tasks VALUES('r','a'),('r','b'),('other','a');
          CREATE TABLE outcome_journal(seq INTEGER PRIMARY KEY,run,task,attempt,kind,created,body);
          CREATE TABLE artifacts(run_id,task_id,attempt_id,commit_sha,status,origin);
          CREATE TABLE attempts(id,task_id,run_id,state);
          CREATE TABLE outcome_runs(run,calls,seconds,settings,stop_reason);
          CREATE TABLE outcome_plans(project,plan,version,settings);
          CREATE TABLE events(run_id,seq,type,payload);
        """)
        self.store = SimpleNamespace(db=db, _lock=RLock())
        self.job = dict(run_id="r", project_id="p")
        self.save = lambda *a: db.execute("INSERT INTO outcome_journal VALUES(?,?,?,?,?,0,?)",
                                          (*a[:-1],json.dumps(a[-1])))

    def view(self, **q):
        self.db.execute("PRAGMA query_only=ON")
        try:
            return listing(self.store, self.job, q)
        finally:
            self.db.execute("PRAGMA query_only=OFF")

    def test_forecast_uses_observed_cost_and_does_not_guess_missing_phases(self):
        nodes = [dict(id=x, phase="development", state="done" if x in "ab" else "ready") for x in "abcd"]
        nodes.append(dict(id="v", phase="verification", state="blocked"))
        seq = 0
        for run, task, count in [("r","a",2), ("other","a",7), ("r","b",5), ("r","c",1), ("r","d",6)]:
            for _ in range(count):
                seq += 1
                self.save(seq, run, task, "aa", "prompt", {})
        self.db.execute("PRAGMA query_only=ON")
        self.assertEqual(forecast(self.db, "r", nodes),
                         dict(remaining=3, estimates=[dict(node="c",samples=2,spent=1,low=1,high=4)],
                              delivery=["v"],unknown=["d","v"]))
        self.assertFalse(forecast(self.db, "r", nodes[:2]))
        self.assertEqual(forecast(self.db, "other", nodes)["unknown"], ["c","d","v"])

    def test_only_the_scheduled_operation_may_link_to_the_batch(self):
        self.save(1, "r", "a", "aa", "check_plan", dict(
            commit="x", batch=1, subtask_ids=[], items=[
                dict(key="first", when="planned"), dict(key="unrun", when="deferred")]))
        for n, key in enumerate(["first", "unrun", "absent"], 2):
            self.save(n, "r", "a", "aa", "check", dict(
                commit_sha="x", batch=1, plan_seq=1, plan_item=key, check_id=key, status="passed"))
        self.assertEqual([(r["plan_item"], r["source"]) for r in self.view(node="a")["events"]
                          if r["kind"] == "check"], [("absent", None), ("unrun", None), ("first", 1)])

    def test_run_boundary_source_version_scope_and_paging(self):
        self.save(1,"other","a","aa","check_plan",dict(commit="x",batch=1))
        self.save(2,"r","a","aa","check_plan",dict(commit="x",batch=1))
        self.save(3,"r","b","aa","check_plan",dict(commit="x",batch=1))
        base = dict(commit_sha="x",tool="workbench",check_id="1",batch=1,status="passed")
        for seq, change in enumerate([dict(plan_seq=1), dict(plan_seq=3), dict(plan_seq=2,commit_sha="y"),
                                      dict(plan_seq=2,subtask_ids=["a.2"]), {},dict(plan_seq=2)], 4):
            self.save(seq,"r","a","aa","check",{**base,**change})
        with self.assertRaises(InvalidReference):
            self.view(anchor=1)
        with self.assertRaises(InvalidReference):
            self.view(node="a",anchor=3)
        with self.assertRaises(InvalidReference):
            listing(self.store,{**self.job,"project_id":"q"},{})
        events = self.view(node="a")["events"]
        self.assertEqual([e["source"] for e in events if e["source"]], [2])
        self.assertEqual(sum(e["unlinked"] for e in events),5)
        for n in range(10, PAGE*3):
            self.save(n,"r","a","aa","diagnosis",dict(problem="token=privatedata"))
        page = self.view(node="a")
        rows = []
        while True:
            rows.extend(page["events"])
            if not page["before"]:
                break
            page = self.view(node="a",before=str(page["before"]))
        self.assertNotIn("privatedata",str(rows))
        self.assertEqual([e["seq"] for e in rows],list(range(PAGE*3-1,3,-1))+[2])

    def test_advice_execution_and_approval_are_separate(self):
        self.save(1,"r","a","aa","consult_request",dict(key="k"))
        self.save(2,"r","a","aa","consultation",dict(answer="已经完成",key="k",request_seq=1))
        self.save(3,"r","a","aa","check",dict(status="passed",execution="not_started"))
        self.save(4,"r","a","aa","verified",dict(commit="x"))
        self.save(5,"r","a","aa","verified",dict(commit="y"))
        self.db.execute("INSERT INTO artifacts VALUES('r','a','aa','x','approved','agent')")
        self.db.execute("INSERT INTO attempts VALUES('aa','a','r','succeeded')")
        rows = self.view()["events"]
        self.assertEqual([e["state"] for e in rows], ["info","approved","unrun","info","info"])
        self.assertEqual(rows[3]["source"],1)

    def test_show_actual_and_expected_only_when_failure_ref_matches_scope_and_revision(self):
        data = dict(failure_stage="expectation", command=["python", "show.py"], check_id="k",
                    status="failed", tool="workbench", exit_code=0, detail="4\n输出未包含预期内容 5",
                    commit_sha="x", subtask_ids=["a.1"], spec=dict(expect="5"))
        self.save(1, "r", "a", "aa", "check", data)
        diag = dict(problem="缺少证据", commit="x", failed_check="k", subtask_ids=["a.1"])
        self.save(2, "r", "a", "aa", "diagnosis", diag)
        note = self.view(node="a")["summary"]["finding"]
        self.assertEqual([note["check"],note["actual"],note["expected"]], [1,"4","5"])
        for n, patch in enumerate([dict(commit="y"),dict(subtask_ids=["a.2"]),dict(failed_check=None)], 3):
            self.save(n, "r", "a", "aa", "diagnosis", {**diag, **patch})
            self.assertNotIn("check", self.view(node="a")["summary"]["finding"])
        self.save(6, "r", "a", "aa", "check", data)
        self.save(7, "r", "a", "aa", "diagnosis", diag)
        self.assertNotIn("check", self.view(node="a")["summary"]["finding"])

    def test_after_a_diagnosis_count_only_same_attempt_receipts_not_plans_or_unrun(self):
        self.save(1, "r", "a", "aa", "diagnosis", dict(problem="观察缺失"))
        self.save(2, "r", "a", "aa", "check_plan", dict(planned=8, deferred=2))
        check = dict(tool="workbench", check_id="c", status="passed", commit_sha="x", exit_code=0)
        self.save(3, "r", "a", "aa", "check", check)
        self.save(4, "r", "a", "aa", "check", dict(check, execution="not_started"))
        self.save(5, "r", "a", "other", "check", check)
        self.save(6, "r", "b", "aa", "check", check)
        self.save(7, "r", "a", "aa", "check", dict(check, status="failed", exit_code=1))
        summary = self.view(node="a")["summary"]
        self.assertEqual(summary["after"], dict(passed=1, failed=1, last=7, plan=dict(seq=2,deferred=2)))
        self.assertFalse(summary["approved"])

    def test_an_unstarted_check_cannot_close_a_consultation(self):
        self.save(1, "r", "a", "aa", "consultation", dict(answer="只补测本次问题。\n其余细节"))
        self.save(2, "r", "a", "aa", "check", dict(tool="workbench", started=1, check_id="t",
                                                  execution="not_started", status="passed"))
        self.save(3, "r", "a", "aa", "check", dict(tool="workbench", commit_sha="abc",
                                                  status="passed", check_id="z"))
        report = self.view(node="a")
        self.assertEqual(report["summary"]["advice"], "只补测本次问题。")
        self.assertEqual(report["events"][0]["state"], "unknown")
        self.save(4, "r", "a", "aa", "check", dict(tool="workbench", commit_sha="abc", started=10,
                                                  status="failed", check_id="z"))
        self.assertNotIn("awaiting", self.view(node="a")["summary"])

    def test_only_the_bound_receipt_can_account_for_a_specific_suggestion(self):
        self.save(1, "r", "a", "aa", "consultation", dict(answer="核实具体行为", linked=True))
        for i, attempt in enumerate(["another", "aa"], 2):
            self.save(i, "r", "a", attempt, "check", dict(tool="workbench", check_id="x", started=4,
                     status="passed", commit_sha="abc", exit_code=0))
            self.assertEqual(1, self.view(node="a")["summary"]["awaiting"])

    def test_budget_changed_after_stop_does_not_prove_resumption(self):
        self.db.executescript("""
          INSERT INTO outcome_plans VALUES('p','p1',1,'{"max_calls":20}');
          INSERT INTO outcome_runs VALUES('r',20,240,'{"max_calls":30}','quota');
          INSERT INTO events VALUES('r',2,'node.blocked','{"category":"budget"}'),
             ('r',3,'budget.adjusted','{"max_calls":30}');
        """)
        budget=self.view()["budget"]
        self.assertEqual((budget["at_stop"]["max_calls"],budget["max_calls"],budget["calls"]),(20,30,20))
