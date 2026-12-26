"""Regression checks for a changed executor and the pre-dispatch visual review."""

import os
import unittest
from unittest.mock import patch

try:
    from . import test_visual_chat as visual
except ImportError:
    import test_visual_chat as visual

from se_agent.contracts import InvalidReference, InvalidState
from se_agent.studio import portal


def paused_before_dispatch(f, key):
    original = f.pipeline.public(key)["confirmation"]
    with patch("se_agent.outcome.planning.plan_job", side_effect=InvalidState("编排暂时中断")):
        f.pipeline.chat(key, "确认企划", "continue", confirmation=original)
        state = f.wait(key, "failed")
        f.assertEqual(state["stage"], "plan")
        f.assertIsNone(state["run_id"])
        f.assertEqual(state["return_visual"], original)
    f.pipeline._update(key, outcome_provider="previous-cli")
    return original


class Recovery(unittest.TestCase):
    setUp = visual.StudioConversation.setUp
    close_server = visual.StudioConversation.close_server
    wait = visual.StudioConversation.wait
    wire = visual.StudioConversation.wire
    action = visual.StudioConversation.action
    view = visual.StudioConversation.view
    prepare = visual.StudioConversation.prepare
    submit = visual.StudioConversation.submit

    def write(self, action, **fields):
        return portal.write(self.server, dict(action=action, job=self.key, **fields))

    def test_rebind_is_scoped_idempotent_and_does_not_dispatch(self):
        cli = self.prepare(mode="auto")
        original = paused_before_dispatch(self, self.key)
        state = self.pipeline.public(self.key)
        self.assertTrue(state["executor_conflict"]["can_bind"])
        token = state["executor_conflict"]["token"]
        calls = len(cli.prompts)
        with self.assertRaises(InvalidState):
            self.pipeline.chat(self.key, "继续", "continue")
        self.assertEqual(state["messages"], self.pipeline.public(self.key)["messages"])
        with self.assertRaises(InvalidReference):
            self.write("binding", token=token)
        with self.assertRaises(InvalidState):
            self.write("design", op="return_visual", confirmation=original)
        with self.assertRaises(InvalidState):
            self.write("binding", token="stale", authorized=True)
        self.write("binding", token=token, authorized=True)
        with self.assertRaises(InvalidState):
            self.write("binding", token=token, authorized=True)
        restored = self.pipeline.public(self.key)
        self.assertNotIn("executor_conflict", restored)
        self.assertEqual(restored["bound_provider"], cli.execution_backend)
        self.assertEqual(restored["status"], "paused")
        self.assertEqual(restored["return_visual"], original)
        with self.assertRaises(InvalidState):
            self.write("design", op="return_visual", confirmation=dict(original, version=999))
        self.write("design", op="return_visual", confirmation=original)
        with self.assertRaises(InvalidState):
            self.write("design", op="return_visual", confirmation=original)
        self.assertEqual(len(cli.prompts), calls)
        selected = self.pipeline.public(self.key)
        self.assertEqual(selected["gate"], "design")
        self.assertNotIn("return_visual", selected)
        with self.store._lock:
            row = self.pipeline._read(self.key)
            self.assertNotIn("spec", row["accepted"])
            self.assertNotIn("spec", row["confirmed_versions"])
            self.assertEqual(row["prior_visual_confirmation"], original)
        after = self.submit("画三种不同风格", dict(action="draw", count=3))
        self.assertEqual(len(self.fake.draws), 3)
        self.assertIn("目标", self.fake.plans[0]["已有企划与试用稿"])
        self.assertIsNone(after["run_id"])
        self.action("skip")
        retained = self.pipeline.public(self.key)
        self.assertEqual(retained["gate"], "spec")
        self.assertEqual(retained["confirmation"], original)
        self.assertIsNone(retained["run_id"])

    def test_gate_conflict_cannot_consume_a_call_or_accept_the_spec(self):
        cli = self.prepare(mode="auto")
        self.pipeline._update(self.key, outcome_provider="previous-cli")
        before = self.pipeline.public(self.key)
        token = before["executor_conflict"]["token"]
        count = len(cli.prompts)
        for op in ("continue", "visual_from_spec"):
            with self.assertRaises(InvalidState):
                self.pipeline.chat(self.key, "看一张图", op, confirmation=before["confirmation"])
        self.assertEqual(len(cli.prompts), count)
        self.write("binding", token=token, authorized=True)
        restored = self.pipeline.public(self.key)
        self.assertEqual(restored["gate"], "spec")
        self.assertEqual(restored["confirmation"], before["confirmation"])
        self.assertNotIn("return_visual", restored)
        self.assertIsNone(restored["run_id"])

    def test_never_rewind_published_plan_or_running_work(self):
        self.prepare(mode="auto")
        original = paused_before_dispatch(self, self.key)
        for key, value in (("plan_checkpoint", {"version": 1}), ("stage", "start")):
            self.pipeline._update(self.key, **{key: value})
            self.assertNotIn("return_visual", self.pipeline.public(self.key))
            with self.assertRaises(InvalidState):
                self.write("design", op="return_visual", confirmation=original)
            self.pipeline._update(self.key, stage="plan", plan_checkpoint=None)
        with patch.object(self.pipeline.workspace.plans, "latest", return_value={"plan": {}}):
            self.assertNotIn("return_visual", self.pipeline.public(self.key))


@unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires local Playwright")
class RecoveryDesk(unittest.TestCase):
    setUp = visual.VisualDesk.setUp
    window = visual.VisualDesk.window
    button = visual.VisualDesk.button
    goto = visual.VisualDesk.goto

    def test_conflict_shows_rebind_then_reopen_with_no_implicit_approval(self):
        cli, self.job = visual.old.begin(self.fixture, mode="auto")
        self.fixture.wait(self.job, "gate")
        original = paused_before_dispatch(self.fixture, self.job)
        n = len(cli.prompts)
        self.goto("home")
        p = self.page
        p.locator('[data-action="changeExecutor"]').wait_for()
        self.assertEqual(p.locator('#thread [data-action="resume"]').count(), 0)
        self.assertTrue(p.locator("#compose").is_disabled())
        p.locator('[data-action="changeExecutor"]').click()
        p.locator("form[data-form=rebind] button[type=submit]").click()
        p.locator('[data-action="vaReturn"]').click()
        p.locator(".va-home").wait_for()
        self.assertIn("美术选稿", p.locator(".phases").inner_text())
        self.assertTrue(p.locator("#compose").is_enabled())
        self.assertEqual(len(cli.prompts), n)
        self.assertEqual(self.pipeline.public(self.job)["gate"], "design")
        p.reload()
        p.locator(".va-home").wait_for()
        self.assertIsNone(self.pipeline.public(self.job)["run_id"])
        with self.fixture.store._lock:
            self.assertEqual(self.pipeline._read(self.job)["prior_visual_confirmation"], original)
