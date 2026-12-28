"""Only an explicit resolution propagates. Product decisions must not stall independent work."""

import json
import time
import unittest

import test_outcome_flow as flow
import test_studio_documents as studio

from se_agent.contracts import InvalidState
from se_agent.studio import decisions, documents, monitor, portal


class Decisions(unittest.TestCase):
    setUp = flow.RealFlow.setUp
    close_server = flow.RealFlow.close_server
    wait = flow.RealFlow.wait
    wire = flow.RealFlow.wire
    studio_wire = studio.StudioFlow.studio_wire
    start = studio.StudioFlow.start

    def prepare(self, internal=False):
        self.wire_cli = self.studio_wire()
        team = self.cli
        orig = team.run
        self.need = "是否保留预约历史供本人查看？"
        self.answer = "只保留本人记录，保留三十天后清理"
        self.question = "假设取消所有记录会怎样"
        self.draft = "暂时讨论完全不留历史的代价"
        self.diagnoses = []
        self.prompts = []
        self.branched = []
        def run(prompt, workdir=None, mode="ask", progress=None):
            if prompt.startswith(decisions.GUIDE):
                return self.draft
            if prompt.startswith("当前节点受阻"):
                self.diagnoses.append(prompt)
                if internal == "blocked":
                    return json.dumps(dict(blocked="没有新的可行方案"), ensure_ascii=False)
                if internal:
                    return json.dumps(dict(strategy="自行调整内部接口", role="steward"), ensure_ascii=False)
                return json.dumps(dict(decision_request=dict(
                    question=self.need, impact="本人回看将受影响", options=["保留本人记录", "取消查询"],
                    recommendation="只保留本人的预约"
                )), ensure_ascii=False)
            if flow.task_request(prompt).get("action") in ("implement", "repair"):
                self.prompts.append(prompt)
            return orig(prompt, workdir=workdir, mode=mode, progress=progress)
        team.run = run
        def work(tid, folder, payload):
            if tid in ("T1", "T2"):
                self.branched.append(tid)
                if tid == "T1" and self.branched.count(tid) == 1:
                    (folder / "draft.txt").write_text("preserved")
                    return json.dumps({"decision_request": "核对两个要求的取舍"}, ensure_ascii=False)
                if tid == "T1":
                    assert (folder / "draft.txt").read_text() == "preserved"
                    (folder / "page.py").write_text("path='/booking'\n")
                else:
                    time.sleep(0.6)
                    (folder / "service.py").write_text("routes={'/booking':'ok'}\n")
                (folder / ("test-"+tid)).write_text("import " + ("page" if tid == "T1" else "service"))
                return json.dumps(dict(summary="继续已有成果", checks=[["python","test-"+tid]]))
        team.fail = work
        key = self.start()
        job = self.wait(key, "gate")
        self.pipeline.chat(key, "确认方案", "continue", confirmation=job["confirmation"])
        return key

    def test_escalate_only_product_choice_and_keep_discussion_out_of_repair(self):
        key = self.prepare()
        job = self.wait(key, "paused")
        self.assertTrue(job["decision_wait"])
        self.assertEqual(job["decisions_waiting"][0]["question"], self.need)
        run = job["run_id"]
        row = self.store.snapshot(run)
        self.assertEqual(row["tasks"]["T2"]["state"], "done")
        self.assertEqual(row["tasks"]["T1"]["state"], "failed")
        self.assertEqual(len(self.diagnoses), 1)
        before = self.store.board.info(run)["documents"]["revisions"]
        ctx = dict(job=key, run=run, task="T1")
        case = portal.read(self.server, dict(job=key, view="decisions"))[0]
        self.assertEqual(case["affected"][0], "T1")
        self.assertIn("T2", case["retained"])
        ctx.update(uid=case["uid"], token=case["token"])
        discuss = dict(ctx, action="decision_discuss", text=self.question, request_id="from-first-window")
        follow = portal.write(self.server, discuss)
        calls = self.store.board.info(run)["calls"]
        for copy in (discuss, dict(discuss, request_id="second-window")):
            self.assertEqual(portal.write(self.server, copy)["messages"], follow["messages"])
        self.assertEqual(self.store.board.info(run)["calls"], calls)
        self.assertEqual(follow["messages"][0]["answer"], self.draft)
        overview, = monitor.inspect_database(self.home / "isolated.sqlite3")
        self.assertEqual(overview["choices"], ["T1"])
        self.assertNotIn(self.draft, str(overview))
        self.assertNotIn(self.question, str(overview))
        self.assertEqual(self.store.board.info(run)["documents"]["revisions"], before)
        self.assertFalse(self.store.board.pending(run,"T1"))
        with self.assertRaises(InvalidState):
            portal.write(self.server, dict(ctx, action="decision_confirm", text="过时的决定"))
        ctx["token"] = follow["token"]
        confirm = dict(ctx, action="decision_confirm", text=self.answer, request_id="confirm-from-first")
        applied = portal.write(self.server, confirm)
        for copy in (confirm, dict(confirm, request_id="confirm-from-second")):
            self.assertEqual(portal.write(self.server, copy)["decided"], applied["decided"])
        self.assertEqual(applied["state"], "decided")
        self.assertNotEqual(applied["revisions"]["product"], before["product"])
        self.assertNotEqual(applied["revisions"]["technology"], before["technology"])
        done = self.wait(key, "completed", seconds=145)
        self.assertEqual(done["operator_activity"]["product_changes"], 1)
        self.assertEqual(done["operator_activity"]["total"], 1)
        self.assertEqual(run, done["run_id"])
        self.assertEqual(self.branched.count("T2"), 1)
        self.assertEqual(self.branched.count("T1"), 2)
        self.assertEqual(decisions.effective(self.store,run,"T2"), [])
        self.assertEqual(decisions.effective(self.store,run,"T3")[0]["resolution"], self.answer)
        self.assertTrue(any(self.answer in p for p in self.prompts))
        archive = portal.read(self.server, dict(job=key, view="decisions"))[0]
        self.assertEqual(archive["question"], self.need)
        self.assertEqual(archive["messages"][0]["answer"], self.draft)
        private = (self.need, self.question, self.draft, "取消查询", "只保留本人的预约")
        for detail in private:
            self.assertNotIn(detail, json.dumps(decisions.effective(self.store, run), ensure_ascii=False))
            self.assertFalse(any(detail in p for p in self.prompts), detail)
        self.assertFalse(done["decisions_waiting"])
        self.assertFalse(monitor.inspect_database(self.home / "isolated.sqlite3")[0].get("choices"))
        for text in documents.read_pinned(self.store, self.store.board.info(run)).values():
            self.assertIn(self.answer, text)
            for detail in private:
                self.assertNotIn(detail, text)
        with self.assertRaises(InvalidState):
            portal.write(self.server, dict(ctx, action="decision_confirm", text=self.answer))

    def test_manual_question_on_accepted_input_holds_dependents_and_can_be_withdrawn(self):
        key = self.prepare()
        job = self.wait(key, "paused")
        run = job["run_id"]
        ctx = dict(job=key, run=run)
        with self.assertRaises(InvalidState):
            self.pipeline.chat(key, "继续", "continue")
        self.assertEqual(self.pipeline.public(key)["status"], "paused")
        first = decisions.listing(self.store,run)[0]
        with self.assertRaises(InvalidState):
            portal.write(self.server, dict(ctx, action="decision_withdraw", uid=first["uid"], token=first["token"]))
        portal.write(self.server, dict(ctx, task="T2", action="decision_open", text="我的暂时设想"))
        portal.write(self.server, dict(ctx, action="decision_confirm", uid=first["uid"], token=first["token"],
                                       text=self.answer))
        self.wait(key, "paused")
        self.assertEqual(self.store.snapshot(run)["tasks"]["T1"]["state"], "done")
        self.assertTrue(self.store.board.ready(run, "T1"))
        self.assertFalse(self.store.board.ready(run, "T3"))
        self.assertFalse(self.store.snapshot(run)["tasks"]["T3"]["attempts"])
        second = decisions.pending(self.store.db, run)[0]
        before = self.store.board.info(run)["documents"]
        view = next(v for v in decisions.listing(self.store,run) if v["uid"] == second["uid"])
        self.assertTrue(view["changed"])
        portal.write(self.server, dict(ctx, action="decision_withdraw", uid=view["uid"], token=view["token"]))
        done = self.wait(key, "completed", seconds=135)
        self.assertEqual(done["run_id"], run)
        self.assertEqual(self.branched.count("T2"), 1)
        self.assertEqual(self.store.board.info(run)["documents"], before)
        self.assertFalse(any("我的暂时设想" in p for p in self.prompts))

    def test_confirmation_on_failed_job_resumes_the_same_workspace(self):
        key = self.prepare(internal="blocked")
        job = self.wait(key, "failed")
        run = job["run_id"]
        ctx = dict(job=key, run=run, task="T1")
        portal.write(self.server, dict(ctx, action="decision_open", text=self.need))
        case = decisions.listing(self.store,run)[0]
        portal.write(self.server, dict(ctx, action="decision_confirm", uid=case["uid"], token=case["token"],
                                       text=self.answer))
        done = self.wait(key, "completed", seconds=135)
        self.assertEqual(run, done["run_id"])
        self.assertEqual(self.branched.count("T1"), 2)
        self.assertTrue(any(self.answer in p for p in self.prompts))

    def test_steward_handles_a_worker_conflict_without_user_approval(self):
        key = self.prepare(internal=True)
        job = self.wait(key, "completed", seconds=150)
        self.assertEqual(len(self.diagnoses), 1)
        self.assertTrue(any("自行调整内部接口" in p for p in self.prompts))
        self.assertEqual(decisions.listing(self.store, job["run_id"]), [])
        self.assertEqual(self.branched.count("T2"), 1)
