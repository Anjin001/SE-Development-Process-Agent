"""Exercise the generic final check scheduler and a real Git/SQLite delivery."""
import unittest

import test_outcome_flow as flow
from test_scoped_checks import configure

from se_agent.outcome.acceptance import plan_batch
from se_agent.outcome.execution import regression_checks
from se_agent.outcome.regression import matches
from se_agent.outcome.runner import DEFAULT_CHECK_TIMEOUT
from se_agent.studio.transfer import acceptance_progress


def action(name, kind="test", **kw):
    return dict(kind=kind, argv=["python", name], **kw)


def repair(history, chosen, failed, pending=(), **kwargs):
    original = regression_checks(chosen, history, priority=failed)
    return plan_batch(original, chosen, failed, pending, repairing=True, **kwargs)


class RepairOrder(unittest.TestCase):
    def test_resume_distinguishes_checked_prefix_from_pending_and_failed(self):
        snapshot = dict(failed_checks=[action("launch")], unrun_checks=["other"],
                        last_results=[dict(status="passed", spec=action("prepare"))])
        self.assertIn("待确认修复结果", acceptance_progress(snapshot))
        self.assertIn("1 项尚未执行", acceptance_progress(snapshot))
        snapshot["last_results"].append(dict(status="failed", spec=action("launch")))
        self.assertNotIn("最近通过", acceptance_progress(snapshot))
        self.assertEqual(acceptance_progress({}), "")

    def test_only_the_repro_and_preparation_before_unrelated_checks(self):
        seed = action("prepare", "setup")
        old = action("old")
        build = action("make", produces=["bundle"])
        extra = action("other", produces=["something-else"])
        target = action("launch", "entry")
        last = action("audit")
        history = [seed, old, build, extra, target, last]
        batch = repair(history, [build, target], [target])
        self.assertEqual(batch.checks, [seed, build, target, old, extra, last])
        self.assertEqual(batch.focused, 3)
        implicit = repair([seed, old, build, target, last], [target], [target])
        self.assertEqual(implicit.checks, [seed, build, target, old, last])
        self.assertEqual(implicit.focused, 3)
        clean = dict(target, workspace="clean")
        self.assertEqual(repair([old, build, clean], [clean], [clean]).checks, [clean, old, build])

    def test_uses_named_inputs_and_keeps_waiting_requests(self):
        bundle = action("assemble", produces=["dist/program"])
        data = action("sample", produces=["dist/data"])
        old = action("other")
        app = dict(kind="entry", cwd="dist", argv=["program", "data"])
        next_case = action("also-needed", "entry")
        history = [old, bundle, data, app, next_case]
        batch = repair(history, [bundle, app], [app], [next_case])
        self.assertEqual(batch.checks, [bundle, data, app, next_case, old])
        self.assertEqual(batch.focused, 4)
        self.assertEqual(batch.pending, [next_case])

    def test_full_batch_keeps_strictest_deadline_and_auditable_source(self):
        loose = action("launch", "entry", timeout_seconds=290)
        basic = action("launch", "entry")
        tight = action("launch", "entry", timeout_seconds=70)
        other = action("second")
        prior = [loose, basic, tight, other]
        batch = repair(prior, [loose], [basic], [tight])
        self.assertEqual(batch.checks, [tight, other])
        self.assertEqual(batch.requested, [tight])
        self.assertEqual(batch.failed, [tight])
        self.assertEqual(batch.pending, [])
        self.assertEqual(290, loose["timeout_seconds"])
        self.assertNotIn("timeout_seconds", basic)
        summary = batch.describe({})
        self.assertEqual(summary["merged_deadlines"], [
            dict(position=1, seconds=70, original=[70, DEFAULT_CHECK_TIMEOUT, 290])
        ])
        self.assertEqual(1, summary["remaining"])
        self.assertFalse(matches(batch.checks, [{"spec": tight}]))
        self.assertFalse(matches(batch.checks, [{"spec": loose}, {"spec": other}]))
        self.assertTrue(matches(batch.checks, [{"spec": tight}, {"spec": other}]))

    def test_explicit_repeats_or_distinct_obligations_must_stay(self):
        first = action("sample", timeout_seconds=30)
        second = dict(first, timeout_seconds=60)
        self.assertEqual(repair([first, second], [first, second], [first]).checks, [first, second])
        for patch in [
            dict(expect="assert"), dict(argv=["python", "sample", "1"]), dict(kind="entry"),
            dict(cwd="other"), dict(produces=["bin"]), dict(network="offline"),
            dict(desktop="isolated"), dict(workspace="clean"), dict(workspace="isolated"),
            dict(timeout_seconds=True), dict(timeout_seconds=0), dict(timeout_seconds=3601),
        ]:
            with self.subTest(distinct=patch):
                other = dict(second, **patch)
                self.assertEqual(repair([first, other], [first], [first]).checks, [first, other])
        scene = dict(kind="browser", argv=["serve"], timeout_seconds=30, steps=[{"action": "reload"}])
        self.assertEqual(len(repair([scene, dict(scene, timeout_seconds=45)], [scene], [scene]).checks), 2)

    def test_shared_chains_and_explicit_preserve_use_original_plan(self):
        unit = action("logic")
        build = action("make", produces=["bundle"])
        launch = action("use", "entry", timeout_seconds=30)
        for anchor in (dict(unit, workspace="shared"),
                       dict(kind="browser", argv=[], workspace="linked:" + "a" * 16), unit):
            history = [anchor, build, launch, dict(launch, timeout_seconds=90)]
            batch = repair(history, [launch], [launch], preserve=anchor == unit)
            self.assertEqual(batch.checks, history)
            self.assertFalse(batch.focused or batch.merged)

    def test_preserve_retains_unmarked_data_setup_before_a_requested_consumer(self):
        setup = action("seed-db")
        later = action("open-db", "entry")
        audit = action("audit")
        required = [setup, later, audit]
        original = regression_checks([later], required, priority=[later], preserve=True)
        self.assertEqual(original, required)
        self.assertEqual(regression_checks([action("new"), later], required, preserve=True),
                         [action("new"), *required])
        self.assertEqual(regression_checks([later], required), [later, setup, audit])

    def test_snapshot_boundaries_are_preserved(self):
        build = action("build", produces=["program"])
        launch = action("launch", "entry")
        for snapshot in (action("isolated", workspace="isolated"), action("serve", kind="browser")):
            prior = [snapshot, build, launch, action("other")]
            self.assertEqual(plan_batch(prior, [build, launch], [launch], [], repairing=True).checks, prior)
            prior = [action("fixture"), snapshot, action("other")]
            self.assertEqual(plan_batch(prior, [snapshot], [snapshot], [], repairing=True).checks, prior)

    def test_first_batch_does_not_reorder_a_shared_prefix(self):
        prep = action("fixture")
        build = action("compile", produces=["app"])
        smoke = action("start", "entry")
        history = [prep, build, smoke, action("independent")]
        self.assertEqual(plan_batch(history, [smoke], [], [], repairing=False).checks, history)


class AcceptanceFlow(unittest.TestCase):
    def test_failed_repairs_stop_early_and_tail_failure_still_blocks_publish(self):
        f = flow.RealFlow()
        f.setUp()
        self.addCleanup(f.doCleanups)
        usual = configure(f.cli)
        guard = action("guard.py")
        build = action("package.py", produces=["product.txt"], timeout_seconds=60)
        app = action("launch.py", "entry", expect="ready", timeout_seconds=90)
        visits = []

        def work(tid, folder, data):
            if tid != "T3":
                answer = usual(tid, folder, data)
                if tid == "T2":
                    (folder / "mode.txt").write_text("ready")
                    (folder / "package.py").write_text(
                        "from pathlib import Path\nwith open('product.txt', 'x') as f: f.write(Path('mode.txt').read_text())"
                    )
                    (folder / "launch.py").write_text("print(open('product.txt').read())")
                    (folder / "guard.py").write_text("from pathlib import Path\nassert not Path('late-error').exists()")
                    answer["checks"].extend([guard, build, app])
                return answer
            visits.append(data["action"])
            if len(visits) < 3:
                (folder / "mode.txt").write_text("bad" + str(len(visits)))
            elif len(visits) == 3:
                (folder / "mode.txt").write_text("ready")
                (folder / "late-error").write_text("invalid")
            else:
                (folder / "late-error").unlink()
                return dict(summary="删除不符合约定的输出", checks=[guard])
            return dict(summary="检查本次构建和启动", checks=[dict(app, timeout_seconds=210)])

        f.cli.fail = work
        job = f.wait(f.begin(parallel=1), "completed", seconds=180)
        run = job["run_id"]
        events = f.store.board.journal(run, "T3")
        checks = [e["body"] for e in events if e["kind"] == "check"]
        second = [x for x in checks if x["batch"] == 2]
        self.assertEqual(len(visits), 4)
        self.assertEqual([x["spec"] for x in second], [build, app])
        self.assertEqual([x["status"] for x in second], ["passed", "failed"])
        self.assertTrue(all(x["acceptance_stage"] == "repair" for x in second))
        third = [x for x in checks if x["batch"] == 3]
        self.assertEqual(third[-1]["spec"], guard)
        self.assertEqual(third[-1]["status"], "failed")
        self.assertEqual(third[-1]["acceptance_stage"], "remaining")
        self.assertEqual(sum(x["spec"] == build for x in third), 1)
        self.assertEqual(sum(x["spec"] == app for x in third), 1)
        self.assertTrue(any(e["kind"] == "check_stage" for e in events))
        final = [x for x in checks if x["batch"] == 4]
        self.assertEqual(final[0]["spec"], guard)
        self.assertTrue(all(c["status"] == "passed" for c in final))
        self.assertEqual(len({c["commit_sha"] for c in final}), 1)
        self.assertEqual(len({c["check_id"] for c in final}), len(final))
        verified = [e["body"]["commit"] for e in events if e["kind"] == "verified"]
        self.assertEqual(verified, [final[0]["commit_sha"]])
        self.assertEqual(f.store.db.execute("SELECT count(*) FROM release_receipts").fetchone()[0], 1)
