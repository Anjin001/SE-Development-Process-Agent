import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from eval import paired, runner
from se_agent.contracts import InvalidReference, InvalidState
from se_agent.outcome.rebrief import guidance
from se_agent.store import Store
from se_agent.studio import brief_strategy as strategy

try:
    from .test_studio_knowledge import seed
except ImportError:
    from test_studio_knowledge import seed


class PinnedPolicy(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.addCleanup(self.store.close)
        seed(self.store)
        seed(self.store, "P2", "R2")

    def test_change_only_new_round_and_rollback_without_mutating_existing_run(self):
        db = self.store.db
        old = db.execute("SELECT settings FROM outcome_runs WHERE run='R'").fetchone()[0]
        state = strategy.view(self.store, "P", "R")
        self.assertEqual(strategy.BASE, state["active"])
        self.assertEqual(state["revision"], 0)
        change = dict(strategy=strategy.CANDIDATE, revision=0)
        self.assertEqual(strategy.choose(self.store, "P", change)["revision"], 1)
        self.assertEqual(strategy.pin(db, "P2")["id"], strategy.BASE)
        self.assertIsNone(strategy.view(self.store, "P2", "R")["active"])
        db.execute("INSERT INTO outcome_plans VALUES('P','Plan',1,'{}')")
        db.execute("UPDATE runs SET state='completed' WHERE id='R'")
        db.execute("INSERT INTO runs(id,project_id,plan_id,plan_version,started_at) VALUES('next','P','Plan',1,'now')")
        policy = self.store.board.start(db, "next", dict(id="Plan", version=1, project_id="P"))
        self.assertEqual(strategy.resolve(policy), strategy.CANDIDATE)
        self.assertIn("证据", guidance({}, strategy.resolve(policy)))
        with self.assertRaises(InvalidState):
            strategy.choose(self.store, "P", dict(strategy=strategy.BASE, revision=0))
        with self.assertRaises(InvalidReference):
            strategy.choose(self.store, "P", dict(strategy="custom", revision=1))
        strategy.choose(self.store, "P", dict(strategy=strategy.BASE, revision=1))
        new = strategy.view(self.store, "P", "next")
        self.assertEqual((new["selected"], new["active"]), (strategy.BASE, strategy.CANDIDATE))
        self.assertEqual([e["revision"] for e in new["history"]], [2, 1])
        self.assertEqual(db.execute("SELECT settings FROM outcome_runs WHERE run='R'").fetchone()[0], old)
        self.assertEqual(self.store.board.info("next")["calls"], 0)

    def test_unrecognized_digest_falls_back_without_trusting_foreign_template(self):
        stale = dict(brief_strategy=dict(strategy.describe(strategy.CANDIDATE), sha256="invalid"))
        self.assertEqual(strategy.resolve(stale), strategy.BASE)


class Pairs(unittest.TestCase):
    def test_metrics_do_not_turn_a_pause_or_missing_release_into_a_delivery(self):
        stopped = dict(status="paused", resource_usage=dict(calls=9, max_calls=9, seconds=83))
        metrics = runner.observed_metrics(stopped)
        self.assertEqual((metrics["calls"], metrics["execution_seconds"]), (9, 83))
        self.assertTrue(metrics["budget_exhausted"])
        self.assertIsNone(metrics["credits"])
        self.assertIsNone(metrics["human_approvals"])
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            delivery = root / "delivery"
            folder = delivery / "rev"
            folder.mkdir(parents=True)
            (folder / "app.py").touch()
            done = dict(status="completed", delivery=dict(release_directory=str(folder)))
            self.assertEqual(runner.release_path(done, delivery), folder.resolve())
            self.assertIsNone(runner.release_path(dict(stopped,delivery=done["delivery"]), delivery))
            for invalid in ("", str(root), str(root / "missing")):
                self.assertIsNone(runner.release_path(dict(done, delivery=dict(directory=invalid)), delivery))
            (root / "hidden_tests").mkdir()
            (root / "hidden_tests/t.py").touch()
            with patch("eval.runner.subprocess.run", side_effect=FileNotFoundError()):
                self.assertEqual(runner.run_checks(root, folder)[0]["status"], "unobserved")

    def test_paired_packets_order_and_results_are_independent(self):
        received = []
        def read(prompt):
            profile = json.loads(prompt.splitlines()[-1])
            self.assertFalse({"task", "arm", "gold", "answer"} & profile.keys())
            received.append(prompt)
            return json.dumps(dict(outcome="ready", evidence=profile["current"]["id"]))
        report = paired.run(provider=read, model="offline-test", repeats=2)
        self.assertTrue(set(r[0] for r in paired.HELD_OUT).isdisjoint(r[0] for r in paired.CALIBRATION))
        self.assertEqual(len(received), len(paired.HELD_OUT) * 4)
        rows = report["records"]
        for index in range(0, len(rows), 2):
            self.assertEqual(rows[index]["input"], rows[index + 1]["input"])
            self.assertNotEqual(rows[index]["prompt"], rows[index + 1]["prompt"])
        self.assertEqual(rows[0]["arm"], rows[3]["arm"])
        self.assertNotEqual(rows[0]["arm"], rows[len(rows)//2]["arm"])
        self.assertEqual(report["arms"][strategy.BASE]["missed"], [4, 4])
        self.assertEqual(report["arms"][strategy.BASE]["untested_pass"], [4, 4])
        with self.assertRaises(ValueError):
            paired.compare(rows[:-1])
        with self.assertRaises(ValueError):
            paired.compare([dict(rows[0], input="other"), *rows[1:]])
        rows[0]["missed"] = False
        self.assertEqual(paired.compare(rows, live=True)["conclusion"], "regression")

    def test_incomplete_or_uncited_is_not_correct_and_failure_does_not_trigger_a_live_loop(self):
        provider = Mock(side_effect=TimeoutError)
        report = paired.run(provider=provider, model="timeout-test", repeats=1)
        self.assertEqual(provider.call_count, 1)
        self.assertEqual(report["conclusion"], "more_evidence")
        self.assertTrue(all(row["unfinished"] == 8 for row in report["arms"].values()))
        self.assertFalse(paired.score(dict(prediction="ready", cited=False), paired.HELD_OUT[2])["correct"])

    def test_costs_include_interrupted_trials_missing_charges_and_zero_deliveries(self):
        report = dict(metrics=dict(calls=5, credits=1, release=True, hidden_tests_passed=True, scope_violation=False,
                                   human_edits=0, human_approvals=0),
                      elapsed_seconds=12, checks=[dict(status="passed")])
        incomplete = dict(report, metrics=dict(report["metrics"], release=False, budget_exhausted=True, calls=6))
        costs = paired.delivery_costs([report, incomplete])
        self.assertEqual(costs["qualified_deliveries"], 1)
        self.assertEqual(costs["exhausted"], 1)
        self.assertEqual(costs["per_delivery"], dict(calls=11, credits=2, seconds=24, interventions=0))
        failed = paired.delivery_costs([incomplete, dict(report, checks=[])])
        self.assertEqual(failed["qualified_deliveries"], 0)
        self.assertTrue(all(n is None for n in failed["per_delivery"].values()))
        self.assertIsNone(paired.delivery_costs([dict(report, metrics=dict(report["metrics"], credits=None))])[
            "total"]["credits"])
