"""Keep the exact verified inputs after a mistaken repair, including after restart."""

import json
import os
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import test_outcome_flow as flow
import test_studio_ui as desktop

from se_agent.contracts import InvalidState
from se_agent.gitcheck import CommitVerifier
from se_agent.outcome.reassignment import preview, withdraw


def reroute(f):
    started, finish = threading.Event(), threading.Event()
    f.addCleanup(finish.set)
    seen = []

    def work(tid, folder, payload):
        if tid == "T4" and payload["action"] == "implement":
            (folder / "final-note.txt").write_text("last acceptance branch")
            return dict(repair=dict(target="T1", reason="检查仍要求旧的页面标题"))
        if tid == "T1" and payload["action"] == "repair":
            (folder / "parked.txt").write_text("keep in history")
            started.set()
            finish.wait(90)
            return dict(summary="重新检查", checks=[["python", "check-page"]])

    def diagnose(prompt):
        seen.append(json.loads(prompt.splitlines()[-1]))
        return dict(strategy="排查页面检查里的旧标题", target="T1")

    f.cli.fail = work
    f.cli.diagnosis = diagnose
    key = f.begin()
    f.wait_entered(key, started)
    try:
        f.pipeline.chat(key, "暂停", "pause")
    finally:
        finish.set()
    job = f.wait(key, "paused")
    return job, seen


class RepairRecovery(unittest.TestCase):
    def setUp(self):
        self.f = f = flow.RealFlow()
        f.setUp()
        self.addCleanup(f.doCleanups)

    def test_reject_stale_graph_or_unprovable_commit_restore_only_verified_dependencies(self):
        f = self.f
        job, seen = reroute(f)
        run, pid = job["run_id"], job["project_id"]
        store = f.store
        impact = seen[-1]["reassignment_impact"]
        self.assertEqual("T4", impact["current"])
        self.assertEqual({"T1", "T3"}, set(impact["reopened"]))
        scope = preview(store, run)
        self.assertEqual({"T1", "T3"}, set(scope["approvals"]))
        self.assertEqual(["T4"], scope["pending"])
        before = store.snapshot(run)
        self.assertEqual("done", before["tasks"]["T2"]["state"])
        parked = scope["parked"][0]
        folder = Path(store.board.get(parked)["workspace"])
        self.assertEqual("keep in history", (folder / "parked.txt").read_text())
        body = dict(token=scope["token"])
        with self.assertRaises(InvalidState):
            withdraw(f.pipeline, pid, run, dict(token="another revision"))
        with patch.object(CommitVerifier, "exists", return_value=False), self.assertRaises(InvalidState):
            withdraw(f.pipeline, pid, run, body)
        self.assertEqual(before, store.snapshot(run))
        self.assertEqual(scope, preview(store, run))
        with self.assertRaises(InvalidState), store.tx() as db:
            db.execute(
                "UPDATE attempt_validation SET checks='[]' WHERE attempt_id=?",
                (scope["approved"][-1]["attempt"],),
            )
            withdraw(f.pipeline, pid, run, body)
        self.assertEqual(before, store.snapshot(run))
        calls = store.board.info(run)["calls"]
        result = withdraw(f.pipeline, pid, run, body)
        self.assertEqual(["T4"], result["pending"])
        self.assertEqual(calls, store.board.info(run)["calls"])
        self.assertEqual("paused", f.pipeline.public(job["id"])["status"])
        self.assertIsNone(preview(store, run))
        after = store.snapshot(run)
        self.assertEqual(before["revision"] + 1, after["revision"])
        self.assertEqual("ready", after["tasks"]["T4"]["state"])
        self.assertTrue(after["tasks"]["T1"]["attempts"][-1]["parked"])
        self.assertEqual("withdrawn", store.board.entries(run, "T1")[-1]["state"])
        with self.assertRaises(InvalidState):
            withdraw(f.pipeline, pid, run, body)
        self.assertEqual(after, store.snapshot(run))
        self.assertTrue((folder / "parked.txt").exists())
        f.pipeline.chat(job["id"], "继续", "continue")
        done = f.wait(job["id"], "completed")
        self.assertEqual(run, done["run_id"])
        self.assertEqual(1, f.cli.events.count(("T1", "implement")))
        self.assertEqual(1, f.cli.events.count(("T1", "repair")))
        self.assertEqual(1, f.cli.events.count(("T3", "review")))
        with ZipFile(Path(done["delivery"]["release_directory"]) / "source.zip") as z:
            self.assertNotIn("parked.txt", z.namelist())
            self.assertEqual(b"last acceptance branch", z.read("final-note.txt"))


@unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires a local Playwright browser")
class RepairUI(unittest.TestCase):
    setUp = desktop.StudioUI.setUp
    window = desktop.StudioUI.window
    visit = desktop.StudioUI.visit

    def test_withdraw_repair_preview_and_resume_in_place(self):
        from playwright.sync_api import expect

        f, p = self.fixture, self.page
        job, _ = reroute(f)
        key, run = job["id"], job["run_id"]
        self.visit("w/" + key + "/graph")
        undo = p.locator('#topactions [data-action="undoRepair"]')
        undo.click()
        form = p.locator('form[data-form="undoRepair"]')
        expect(form.locator("li")).to_have_count(2)
        expect(form).to_contain_text("仍需验证　T4")
        before = f.store.snapshot(run)
        form.locator('[data-action="close"]').click()
        self.assertEqual(before, f.store.snapshot(run))
        undo.click()
        if os.getenv("SE_STEPS_SHOTS"):
            p.screenshot(
                path=str(Path(os.environ["SE_STEPS_SHOTS"]) / "undo-scope.png"), animations="disabled"
            )
        form.locator("button[type=submit]").click()
        expect(form).to_have_count(0, timeout=15000)
        expect(undo).to_have_count(0)
        self.assertEqual("paused", self.pipeline.public(key)["status"])
        p.reload()
        p.locator(".tile[data-taskid=T1] .nodetitle").click()
        expect(p.locator("#tryPicker")).to_contain_text("采用第 1 次成果")
        expect(p.locator("#tryPicker")).to_contain_text("已撤回改派")
        expect(p.locator("#panel")).to_contain_text("已恢复第 1 次通过的成果")
        p.locator("#panel [data-action=close]").click()
        p.locator("#topactions [data-action=resume]").click()
        done = f.wait(key, "completed")
        self.assertEqual(run, done["run_id"])
        self.assertEqual([], self.errors)
