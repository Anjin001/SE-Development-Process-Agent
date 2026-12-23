import json
import sqlite3
import unittest
from threading import RLock
from types import SimpleNamespace

import test_outcome_flow as flow
from se_agent.studio import triage
from se_agent.studio.trace import listing


class Triage(unittest.TestCase):
    def test_observations_remain_separate_and_in_scope(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("create table outcome_journal(seq integer primary key,run,task,attempt,kind,body)")
        board = SimpleNamespace(db=db,store=SimpleNamespace(_lock=RLock()))
        graph = dict(tasks=[dict(id=k,phase="development",state="running",depends_on=deps)
                            for k,deps in {"a":["z"],"b":["z"],"c":[],"d":["a"],"z":[]}.items()])
        for i,(key,kind,step) in enumerate([("b","diagnosis","b1"),("b","verified",""),("a","diagnosis","a2"),
                                            ("a","diagnosis","a1"),("c","diagnosis","c1"),("d","diagnosis","d1"),
                                            ("d","diagnosis","d1"),("b","diagnosis","b2")],1):
            db.execute("insert into outcome_journal values(?,? ,?,'id',?,?)",
                       (i,"else" if i==7 else "r",key,kind,json.dumps(dict(problem="same",subtask_ids=[step]))))
        rows=triage.related(board,"r","a",graph,before=8,steps=["a1"])
        self.assertEqual([i["seq"] for i in rows],[6,3])
        self.assertEqual(triage.workload(graph,"a")["waiting_for_this"],["d"])
        graph["tasks"][-1]["state"]="done"
        self.assertEqual(triage.workload(graph,"a")["open_nodes"],4)

    def test_quoted_hints_and_endorsements_cannot_request_a_shortcut(self):
        self.assertFalse(triage.evidence_request('an example {"ok":false,"verify_next":"copy"}'))
        self.assertFalse(triage.evidence_request({"ok":True,"verify_next":"copy"}))
        self.assertFalse(triage.evidence_request({"ok":False,"verify_next":{"command":"copy"}}))
        self.assertEqual(triage.evidence_request({"ok":False,"verify_next":"verify"}),"verify")


class TriageRun(unittest.TestCase):
    def test_direct_observation_saves_a_call_but_not_the_action_or_independent_review(self):
        f=flow.RealFlow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        invoke=f.cli.run
        f.cli.supports_repair_briefs=True
        reviews=[]
        def answer(prompt,*args,**kw):
            req=flow.task_request(prompt)
            tid=(req.get("task") or {}).get("id")
            if req.get("action")=="rebrief":
                return "对照实际请求和响应，检查路由"
            if tid=="T1" and req.get("action")=="review":
                reviews.append(req.get("commit"))
                if len(reviews)==1:
                    return json.dumps({"ok":False,"verify_next":"请从新进程检查地址"})
            if tid=="T1" and req.get("action")=="repair":
                self.assertEqual(kw["mode"], "ask")
                self.assertNotEqual(kw["workdir"], f.cli.roots["T1"])
                (kw["workdir"] / "page.py").write_text("raise AssertionError('must not be adopted')")
                return json.dumps(dict(summary="补做观察",checks=[["python","-c",
                      "import page; print('observed',page.path); assert page.path.startswith('/')"]]))
            return invoke(prompt,*args,**kw)
        f.cli.run=answer
        job=f.wait(f.begin(),"completed",seconds=175)
        self.assertEqual(len(reviews),2)
        self.assertEqual(reviews[0],reviews[1])
        rows=f.store.board.journal(job["run_id"],"T1")
        self.assertFalse(any(x["kind"]=="prompt" and x["body"].get("action")=="rebrief" for x in rows))
        self.assertTrue(any(x["kind"]=="strategy" and x["body"]["source"]=="verification" for x in rows))
        self.assertTrue(any(x["kind"]=="check" and x["body"]["status"]=="passed" and
                            "observed" in str(x["body"]["command"]) for x in rows))
        trace=listing(f.store,job,dict(node="T1"))
        self.assertTrue(any(e["state"]=="approved" for e in trace["events"]))
        self.assertTrue(any(e["kind"]=="check" and e["source"] for e in trace["events"]))
