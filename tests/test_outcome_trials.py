import json
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import patch

import test_outcome_flow as flow
from se_agent.outcome import trials
from se_agent.outcome.protocol import Blocked


class Trials(unittest.TestCase):
    def setUp(self):
        f = self.f = flow.RealFlow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.calls = []
        self.paths = {}
        self.scenario = "adopt"
        self.check = ["python", "-c", "import page; assert page.path == '/booking', page.path"]
        self.attach()

    def attach(self):
        f = self.f
        run = f.cli.run

        def invoke(prompt, **kwargs):
            req = flow.task_request(prompt)
            action = req.get("action")
            root = kwargs.get("workdir")
            if (req.get("task") or {}).get("id") != "T3":
                return run(prompt, **kwargs)
            self.calls.append(action)
            if action == "repair" and not self.paths:
                self.paths["base"] = Path(root)
                return dict(trial="检查更换调用方的路由是否有效", checks=[self.check])
            if action == "trial_edit":
                self.paths["trial"] = Path(root)
                self.assertNotEqual(root, self.paths["base"])
                self.assertEqual(kwargs["mode"], "craft")
                (root / "trial-only").write_text("experimental result")
                if self.scenario != "failed":
                    (root / "page.py").write_text("path='/booking'\n")
                return "仅改调用方，不改服务"
            if action == "trial_choice":
                self.assertEqual(kwargs["mode"], "ask")
                self.assertIn("alternative", json.dumps(req))
                if self.scenario == "drift":
                    (self.paths["base"] / "manual").write_text("newer edit")
                return dict(adopt=True, reason="新副本可访问服务，继续验证")
            if action == "repair" and self.paths:
                self.paths["selected"] = Path(root)
                if self.scenario in ("drift", "failed"):
                    (root / "page.py").write_text("path='/booking'\n")
                return dict(summary="复测真实请求", checks=[["python", "flow.py"]])
            return run(prompt, **kwargs)
        f.cli.run = invoke

    def complete(self):
        job = self.f.wait(self.f.begin(), "completed", seconds=180)
        return self.results(job)

    def results(self, job):
        rid = job["run_id"]
        rows = self.f.store.board.journal(rid, "T3")
        results = trials.listing(self.f.store.db, rid, "T3")
        self.assertEqual(len(results), 1, results)
        probes = [r["body"] for r in rows if r["kind"] == "trial_check"]
        self.assertEqual([r["side"] for r in probes], ["base", "alternative"])
        self.assertEqual(probes[0]["command"], probes[1]["command"])
        self.assertEqual(self.calls.count("trial_edit"), 1)
        self.assertEqual(results[0]["calls"], self.calls.count("trial_choice") + 1)
        self.assertEqual(len([r for r in rows if r["kind"] == "verified"]), 1)
        self.assertFalse(any(r.get("trial") for r in self.f.store.board.get(rows[-1]["attempt"])["verified_checks"]))
        return results[0], rows

    def test_committed_adoption_is_independent_and_reverified_after_interrupted_intent(self):
        f = self.f
        dbfile = f.home / "resume.sqlite3"

        def stop(worker, item):
            with f.store._lock:
                db = sqlite3.connect(dbfile)
                try:
                    f.store.db.backup(db)
                finally:
                    db.close()
            raise Blocked("suspended", "simulated stop between intent and switch")

        with patch.object(trials, "_promote", stop):
            key = f.begin()
            state = f.wait(key, "failed", "paused", seconds=155)
        self.assertTrue(dbfile.exists(), (self.calls, state.get("error")))
        f.close_server()
        f.cli = flow.Team()
        self.attach()
        f.server = flow.make_server(0, dbfile, worker=flow.Worker(native_cli=f.cli))
        f.pipeline = f.server.steward
        f.store = f.server.workspace.database
        info, rows = self.results(f.wait(key, "completed", seconds=155))
        self.assertEqual(info["state"], "adopted")
        self.assertEqual(self.calls.count("trial_choice"), 1)
        self.assertEqual(len(set(self.paths.values())), 3)
        self.assertFalse((self.paths["base"] / "trial-only").exists())
        self.assertEqual((self.paths["selected"] / "trial-only").read_text(), "experimental result")
        selected = next(x for x in rows if x["kind"] == "trial_adopted")
        self.assertTrue(any(x["seq"] > selected["seq"] and x["kind"] == "check" for x in rows))
        self.assertIn("review", self.calls)

    def test_late_success_does_not_replace_an_edited_parent(self):
        self.scenario = "drift"
        info, _ = self.complete()
        self.assertEqual(info["state"], "superseded")
        self.assertEqual(self.paths["base"], self.paths["selected"])
        self.assertEqual((self.paths["selected"] / "manual").read_text(), "newer edit")
        self.assertFalse((self.paths["selected"] / "trial-only").exists())

    def test_two_failing_routes_leave_the_parent_selected(self):
        self.scenario = "failed"
        info, _ = self.complete()
        self.assertEqual(info["state"], "retained")
        self.assertEqual([p["status"] for p in info["probes"]], ["failed", "failed"])
        self.assertNotIn("trial_choice", self.calls)
        self.assertEqual(self.paths["base"], self.paths["selected"])
