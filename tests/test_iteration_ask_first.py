"""R284: exercise the Studio revise entry point without contacting a model."""
from copy import deepcopy
from threading import RLock
import time
from unittest import TestCase
from unittest.mock import patch

from se_agent.contracts import InvalidState
from se_agent.discussion_workflow import _new
from se_agent.steward_pipeline import StewardPipeline
from se_agent.store import Store
from se_agent.synthesis_preview import PreviewError
from se_agent.worker import Worker
from se_agent.workspace import ProjectReviews, Workspace


class IterationClarificationTest(TestCase):
    def setUp(self):
        self.db=Store()
        self.reviews=ProjectReviews(self.db)
        self.workspace=Workspace(self.db,self.reviews,Worker(mode="mock"))
        self.agent=None
        self.pipeline=StewardPipeline(self.workspace,lambda:self.agent,RLock())

    def tearDown(self):
        self.workspace.dispatch.close()
        self.db.close()

    def completed(self):
        started=self.pipeline.start("做一个实验室预约网页，列出可借用设备。",{"mode":"mock","discussion_mode":"classic"})
        for _ in range(300):
            j=self.pipeline.public(started["id"])
            if j["status"]=="completed":
                return j
            if j["status"]=="failed":
                self.fail(j["error"])
            time.sleep(.05)
        self.fail("fixture did not finish")

    def test_studio_revise_clarifies_delta_then_poker_spec_and_start_gates(self):
        old=self.completed()
        key,pid,run=old["id"],old["project_id"],old["run_id"]
        # Only the test supplies a stable parent commit; real Git is not used.
        commit="a"*40
        old_plan=deepcopy(self.workspace.plans.latest(pid)["plan"])
        base=deepcopy(self.reviews.snapshot(self.reviews.get(pid)))
        v=base["specification"]["version"]
        sid=base["specification"]["id"]
        old_handoff=self.reviews.version_handoff(pid,sid,v)
        old_run=deepcopy(self.workspace.run(pid,run))
        old_releases=deepcopy(self.workspace.delivery.releases(pid))
        archived=_new()
        archived["rounds"]=[{"number":1,"version":v},{"number":2,"version":v},{"number":3,"version":v}]
        self.pipeline._update(key,discussion=archived)
        delta="新增设备停用，并明确需要怎样处理该设备的已确认预约。先问我你拿不准的，再开始做。"
        with patch.object(self.pipeline,"_spawn"), patch.object(self.pipeline,"_iteration_base",return_value=(run,commit)):
            nxt=self.pipeline.chat(key,delta,command="revise",settings={"follow_gates":True})
            self.assertEqual((nxt["id"],nxt["project_id"],nxt["stage"]), (key,pid,"intake"))
            self.assertEqual(nxt["iteration_base"],{"run_id":run,"commit":commit})
            self.assertEqual(nxt["phase"],old["phase"]+1)
            self.assertFalse(nxt["groups"])
            self.assertIsNone(nxt["run_id"])
            record=self.pipeline._read(key)
            self.assertEqual(record["discussion_archive"][-1],archived)
            self.assertFalse(record["spec_return"]["pending"])
            self.assertFalse(record["accepted"])
            self.assertEqual(self.reviews.version_handoff(pid,sid,v),old_handoff)
            self.assertGreater(self.reviews.get(pid)["requirement"]["version"],old_handoff["requirement"]["version"])
            draft=self.reviews.snapshot(self.reviews.get(pid))["specification"]
            self.assertEqual(draft["status"],"draft")
            with self.assertRaises(PreviewError):
                self.reviews.change(pid,"confirm",{"expected_version":draft["version"]})
            calls=[]
            def classifier(stage,ctx):
                calls.append((stage,deepcopy(ctx)))
                ids=ctx["iteration_context"]["delta_requirement_ids"]
                return {"questions":[
                    dict(question="需要重新定义设备列表吗？",requirement_ids=["REQ-01"]),
                    dict(question="停用设备后怎么处理已确认的预约？",requirement_ids=ids)]}
            self.agent=classifier
            self.pipeline._advance_stage(key)
            asked=self.pipeline.public(key)
            self.assertEqual([stage for stage,_ in calls],["steward_intake_questions"])
            self.assertEqual(calls[0][1]["iteration_context"]["request"],delta)
            self.assertEqual(calls[0][1]["iteration_context"]["base_version"],v)
            self.assertTrue(asked["clarification"]["pre_groups"])
            self.assertFalse(asked["groups"])
            self.assertEqual([q["question"] for q in asked["clarification"]["questions"]],
                             ["停用设备后怎么处理已确认的预约？"])
            ref=asked["confirmation"]
            with self.assertRaises(InvalidState):
                self.pipeline.chat(key,"确认澄清，进入讨论","continue",confirmation=ref)
            preview=self.pipeline.chat(key,"保留已确认预约；停用后禁止新增预约。","answer_clarification",
                         {"issue_id":asked["clarification"]["active_question_id"]},ref)
            answer=preview["clarification"]["pending_answer"]
            saved=self.pipeline.chat(key,"保存这条答复","confirm_clarification_answer",{"preview_id":answer["id"]},ref)
            go=self.pipeline.chat(key,"确认澄清，进入讨论","continue",confirmation=saved["confirmation"])
            self.assertEqual((go["stage"],go["project_id"]),("groups",pid))
            self.assertFalse(self.pipeline._read(key)["accepted"])
            self.agent=None
            for _ in range(32):
                if not self.pipeline._graph_stage(key): break
                self.pipeline._advance_stage(key)
            after=self.pipeline.public(key)
            self.assertEqual(after["settings"]["discussion_mode"],"poker")
            self.assertGreaterEqual(len(after["discussion"]["rounds"]),1)
            self.assertEqual((after["gate"],after["run_id"]),("spec",None))
            self.assertNotEqual(after["confirmation"],saved["confirmation"])
            spec=self.reviews.snapshot(self.reviews.get(pid))["specification"]
            self.assertEqual(spec["status"],"draft")
            self.assertTrue(any(d["choice"]=="保留已确认预约；停用后禁止新增预约。" for d in spec["decisions"]))
            self.pipeline.chat(key,"确认方案","continue",confirmation=after["confirmation"])
            for _ in range(10):
                if not self.pipeline._graph_stage(key):break
                self.pipeline._advance_stage(key)
            gated=self.pipeline.public(key)
            self.assertEqual((gated["gate"],gated["run_id"]),("plan",None))
            self.assertEqual(gated["iteration_base"],nxt["iteration_base"])
        self.assertEqual(self.reviews.version_handoff(pid,sid,v),old_handoff)
        self.assertEqual(self.workspace.run(pid,run),old_run)
        self.assertEqual(self.workspace.delivery.releases(pid),old_releases)
        self.assertEqual(self.db.get_plan(pid,old_plan["id"],old_plan["version"])["plan"],old_plan)

    def test_ordinary_revision_does_not_reopen_clarification_or_poker(self):
        old=self.completed()
        pid=old["project_id"]
        original=deepcopy(self.reviews.get(pid))
        with patch.object(self.pipeline,"_spawn"):
            revised=self.pipeline.chat(old["id"],"增加一个按名称筛选设备的输入框。",command="revise",
                                       settings={"follow_gates":True})
        self.assertEqual((revised["stage"],revised["project_id"]),("decisions",pid))
        self.assertEqual(revised["settings"]["discussion_mode"],"classic")
        self.assertNotIn("clarification",revised)
        self.assertEqual(self.reviews.get(pid),original)
