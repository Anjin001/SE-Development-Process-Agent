"""Smoke-test opt-in closeout on retained branches. No production executor is used."""

import unittest

from se_agent.contracts import InvalidState
from se_agent.outcome import assertions, closeout, evidence
from se_agent.outcome.protocol import digest
import test_outcome_continuation as flow


def command(name, **kwargs):
    return dict(kind="test", argv=["python", name], **kwargs)


class Selection(unittest.TestCase):
    def test_single_shared_preparation_before_the_two_distinct_launches(self):
        from se_agent.outcome.execution import declare_shared, regression_checks

        create = dict(kind="setup", argv=["tool", "create-exclusive"])
        shared = dict(create, workspace="shared")
        readable = dict(kind="setup", argv=["tool", "check-file"], workspace="shared")
        first = command("run.py", workspace="shared", expect="saved")
        second = dict(first, expect="reloaded")
        submitted = [shared, readable, first, second]
        old = [create, first, second]
        self.assertEqual(declare_shared(old, submitted), old)
        prior = declare_shared(old, submitted, include_setup=True)
        batch = regression_checks(submitted, prior, preserve=True)
        batch.sort(key=lambda spec: spec["kind"] != "setup")
        self.assertEqual(batch, submitted)
        self.assertEqual(declare_shared([create], [shared, create], include_setup=True), [create])
        self.assertEqual(declare_shared([shared, create], [shared], include_setup=True), [shared, create])
        for change in (dict(expect="required"), dict(cwd="sub"), dict(timeout_seconds=8),
                       dict(workspace="isolated"), dict(produces=["file"])):
            variant = dict(create, **change)
            self.assertEqual(declare_shared([variant], [shared], include_setup=True), [variant])

    def test_not_enabled_by_another_job_or_model(self):
        d = dict(job="J", run="R", scope="重点路径", seq=1)
        self.assertIsNone(closeout.active(dict(job="J", delivery_focus=d), "other"))
        self.assertIsNone(closeout.active(dict(job="other", delivery_focus=d), "R"))
        self.assertIsNone(closeout.active(dict(job="J", delivery_focus=True), "R"))
        self.assertEqual(closeout.direction(None), "")

    def test_retain_setup_failure_and_pending_order(self):
        prep = dict(kind="setup", argv=["python", "setup.py"])
        old, new, failed, pending = [command(n) for n in ("old", "new", "bad", "pending")]
        specs = [prep, old, failed, pending, new]
        selected = closeout.select(specs, [new], [failed], [digest(assertions.normalized(pending))])
        self.assertEqual(selected, [prep, failed, pending, new])
        self.assertEqual(closeout.select(specs, [], [], []), specs)
        self.assertEqual(len(specs), 5)

    def test_producer_and_shared_prefix_cannot_be_split(self):
        new, old, prep = command("new"), command("old"), command("prep")
        for shared in (command("pair", workspace="shared"), command("build", produces=["x"])):
            self.assertEqual(closeout.select([prep, shared, old], [new], [], []), [prep, shared])

    def test_final_still_needs_a_real_entry_and_the_current_commit(self):
        test = dict(kind="test", tool="workbench", exit_code=0, check_id="x", status="passed", commit_sha="a")
        for status in ([test], [dict(test, kind="entry", commit_sha="b")], [dict(test, kind="entry", exit_code=1)]):
            self.assertTrue(evidence.missing_proof({"phase": "verification"}, {"delivery_focus": True}, status, "a"))


class ActualResume(unittest.TestCase):
    def test_resume_and_publish_without_a_second_writer(self):
        case = flow.ResumeCandidate()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.pause()
        store = case.f.store
        def set_scope(project):
            return closeout.authorize(store, project, case.run_id, case.key, request="简化验收", scope="验证预约入口")
        with self.assertRaises(InvalidState):
            set_scope("other")
        first = set_scope(case.pid)
        self.assertEqual(first, set_scope(case.pid))
        self.assertEqual(closeout.active(store.board.info(case.run_id), case.run_id), first)
        for task in ("T3", "T4", "T3"):
            store.board.put(case.run_id, task, None, "diagnosis", {"closeout_issue": "review"})
        self.assertTrue(closeout.repeated(store.board, case.run_id, "T3", first, "review"))
        self.assertFalse(closeout.repeated(store.board, case.run_id, "T4", first, "review"))
        case.resume()
        self.assertEqual(len(case.payloads), 1)
        with self.assertRaises(InvalidState):
            set_scope(case.pid)
