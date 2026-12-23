"""Exercise the generic final check scheduler and a real Git/SQLite delivery."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import test_outcome_flow as flow
from test_scoped_checks import configure

from se_agent.outcome.acceptance import plan_batch
from se_agent.outcome.branches import git
from se_agent.outcome.evidence import test_inputs as tracked_tests
from se_agent.outcome.execution import Attempt, FINAL_REVIEW, regression_checks
from se_agent.outcome.regression import matches
from se_agent.outcome.runner import DEFAULT_CHECK_TIMEOUT, _command_clock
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

    def test_new_steps_follow_their_own_anchors_in_a_partly_inherited_request(self):
        seed = action("fixture")
        build = action("build", produces=["bundle"])
        probe = action("probe", workspace="shared")
        inspect = action("inspect", workspace="isolated")
        audit = action("audit")
        current, second = action("new"), action("retry", "entry", network="offline")
        third = action("final", "entry")
        history = [seed, build, inspect, probe, audit]
        # Explicit defaults refer to the original command. The two insertions
        # fall on different sides of the isolated snapshot.
        request = [current, dict(build, cwd="."), second, probe, third]
        plan = regression_checks(request, history, preserve=True)
        self.assertEqual(plan, [current, seed, build, second, inspect, probe, third, audit])
        self.assertEqual(regression_checks([probe, build, third], history, preserve=True),
                         [seed, build, inspect, probe, third, audit])
        self.assertEqual(regression_checks([inspect, third], history, preserve=True),
                         [seed, build, inspect, third, probe, audit])

    def test_stronger_later_observation_cannot_displace_a_requested_precondition(self):
        prior = action("seed", expect="ready", workspace="shared")
        stronger = dict(prior, expect=["ready", "finished"])
        use = action("use")
        self.assertEqual(regression_checks([prior, use, stronger], [prior], preserve=True),
                         [prior, use, stronger])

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


class AcceptanceDiagnostics(unittest.TestCase):
    def test_entry_patch_follows_the_last_measured_revision_without_a_new_edit_gate(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            git(root, "init", "-q")
            source = root / "tools" / "an arbitrary name"
            source.parent.mkdir()
            source.write_text("initial")
            git(root, "add", ".")
            git(root, "commit", "-qm", "initial")
            first = git(root, "rev-parse", "HEAD")
            source.write_text("measured")
            git(root, "commit", "-qam", "measured")
            measured = git(root, "rev-parse", "HEAD")
            source.write_text("corrected")
            (root / "unrelated").write_text("unrelated")
            git(root, "add", ".")
            git(root, "commit", "-qm", "change")
            head = git(root, "rev-parse", "HEAD")
            stub = SimpleNamespace(
                branch=SimpleNamespace(path=root, checkout=first),
                attempt_checks=[dict(commit_sha=measured, kind="entry"), dict(commit_sha=head, kind="inspect")],
            )
            spec = action(source.name, kind="entry", cwd="tools")
            self.assertEqual(tracked_tests(root, spec), {})
            revision = Attempt.test_patch(stub, [], head, [spec, action("../unrelated", kind="entry")])
            self.assertEqual(revision["compared_to"], measured)
            self.assertEqual(revision["files"], [])
            self.assertEqual(revision["entry_inputs"], ["tools/an arbitrary name"])
            self.assertIn("-measured", revision["patch"])
            self.assertIn("+corrected", revision["patch"])
            self.assertNotIn("unrelated", revision["patch"])
            self.assertEqual(Attempt.test_patch(stub, [], measured, [spec]), {"files": [], "patch": ""})
            stub.review_feedback = dict(commit=first)
            stub.test_patch = Attempt.test_patch.__get__(stub)
            reading = SimpleNamespace(sources={}, versions={})
            details = dict(commit=head, checks=[dict(spec=spec)])
            self.assertTrue(Attempt.attach_entry_changes(stub, reading, details))
            item = json.loads(reading.sources["entry_changes"])
            self.assertEqual(item["compared_to"], first)
            self.assertIn("-initial", item["patch"])
            self.assertIn("+corrected", item["patch"])
            self.assertNotIn("unrelated", item["patch"])
            self.assertEqual(reading.versions["entry_changes"], head)
            self.assertFalse(Attempt.attach_entry_changes(stub, reading, dict(details, commit=first)))
            self.assertFalse(Attempt.attach_entry_changes(stub, reading, dict(details, commit="--stat")))

    def test_command_timeout_excludes_preparation_and_reports_both_phases_on_error(self):
        row = {}
        with patch("se_agent.outcome.runner.time.monotonic", side_effect=[102.5, 110.75]):
            with self.assertRaises(TimeoutError), _command_clock(row, 5, 8) as deadline:
                self.assertEqual(deadline, 110.5)
                raise TimeoutError()
        self.assertEqual(row["timing"], dict(prepare_seconds=97.5, command_seconds=8.25, limit_seconds=8))


class AcceptanceFlow(unittest.TestCase):
    def test_local_reproducer_keeps_the_full_scenario_and_the_returned_review(self):
        f = flow.RealFlow()
        f.setUp()
        self.addCleanup(f.doCleanups)
        usual = configure(f.cli)
        end_to_end = action("scenario.py", "entry", expect="complete")
        focus = action("scenario.py", expect="first step")
        visits, reviews = [], []
        review_guides = {}
        finding = "未通过，请检查提交后再打开的结果"
        original = f.cli.run

        def review(prompt, *args, **kw):
            answer = original(prompt, *args, **kw)
            data = flow.task_request(prompt)
            if data.get("action") == "review":
                review_guides[data["task"]["id"]] = prompt.rsplit("\n", 1)[0]
                if data["task"]["id"] == "T3":
                    reviews.append(data)
                    if len(reviews) == 1:
                        return finding
            return answer

        def work(tid, folder, data):
            if tid != "T3":
                answer = usual(tid, folder, data)
                if tid == "T2":
                    (folder / "result.txt").write_text("initial complete")
                    (folder / "scenario.py").write_text("print(open('result.txt').read())")
                    answer["checks"].append(end_to_end)
                return answer
            visits.append(data)
            value = ["initial complete", "empty", "first step", "first step complete"][len(visits) - 1]
            (folder / "result.txt").write_text(value)
            if len(visits) <= 2:
                return dict(summary="检查完整链路", checks=[end_to_end])
            return dict(summary="复验第一步", strategy="局部定位，保留原有验收", checks=[focus])

        f.cli.run, f.cli.fail = review, work
        job = f.wait(f.begin(parallel=1), "completed", seconds=180)
        events = f.store.board.journal(job["run_id"], "T3")
        records = [e["body"] for e in events if e["kind"] == "check"]
        focused = [r for r in records if r["batch"] == 3]
        self.assertEqual([(r["spec"], r["status"]) for r in focused],
                         [(focus, "passed"), (end_to_end, "failed")])
        self.assertEqual(len(visits), 4)
        self.assertEqual(len(reviews), 2)
        self.assertIn(FINAL_REVIEW, review_guides["T3"])
        self.assertNotIn(FINAL_REVIEW, review_guides["T1"])
        self.assertNotIn("review_feedback", visits[1])
        self.assertIn(finding, visits[1]["recent"][-1]["problem"])
        self.assertIn(finding, visits[3]["review_feedback"]["problem"])
        self.assertEqual(reviews[-1]["review_feedback"], visits[3]["review_feedback"])
        self.assertEqual(reviews[-1]["review_feedback"]["commit"], reviews[0]["commit"])
        self.assertIsNone(f.store.board.get(events[-1]["attempt"]).get("review_feedback"))
        self.assertTrue(any(r["batch"] == 4 and r["spec"] == end_to_end and
                            r["status"] == "passed" for r in records))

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
            return dict(summary="检查本次构建和启动", check_order="preserve",
                        checks=[build, dict(app, timeout_seconds=210)])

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
