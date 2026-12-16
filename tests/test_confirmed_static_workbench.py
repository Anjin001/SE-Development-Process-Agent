"""R282 routing integration across the first persisted plan and steward review."""
from threading import RLock
from unittest import TestCase
from unittest.mock import patch

from se_agent.contracts import InvalidState
from se_agent.intake import build_snapshot
from se_agent.steward_pipeline import StewardPipeline
from se_agent.store import Store
from se_agent.worker import Worker
from se_agent.workspace import ProjectReviews, Workspace
from test_confirmed_static_profile import DELIVERY, R06_TEXT


class ConfirmedStaticWorkbenchTest(TestCase):
    def setUp(self):
        self.db=Store()
        self.workspace=Workspace(self.db, ProjectReviews(self.db), Worker(mode="mock"))
        self.steward=StewardPipeline(self.workspace,lambda:None,RLock())

    def tearDown(self):
        self.workspace.dispatch.close()
        self.db.close()

    def create_review(self, text=R06_TEXT, delivery=DELIVERY):
        req=build_snapshot(text,"REQ-fixture",1)
        refs=[r["id"] for r in req["items"]]
        result=self.workspace.reviews.create(dict(requirement=req,drafts=[]),goal_only=True)
        pid=result["id"]
        decision=dict(id="DEC-01",scope="交付形态",choice=delivery,reason="明确确认",
                      requirement_ids=refs,draft_ids=[])
        self.workspace.reviews.change(pid,"publish-goal",dict(expected_version=0, markdown=text,
                                      decisions=[decision],open_items=[],notes_markdown=""),actor="steward")
        return self.workspace.reviews.change(pid,"confirm",{"expected_version":1})

    def rows(self, pid):
        return [dict(row) for row in self.db.db.execute(
            "SELECT plan_version,write_paths,outputs FROM plan_tasks WHERE project_id=? ORDER BY plan_version,position",(pid,))]

    def ensure_static(self, row_data):
        import json
        paths=[p for r in row_data for p in json.loads(r["write_paths"])]
        self.assertIn("index.html", paths)
        self.assertNotIn("app/main.py", paths)
        self.assertNotIn("db/schema.sql", paths)
        self.assertNotIn("docs/api-contract.json", paths)
        self.assertTrue(all("web_health" not in r["outputs"] for r in row_data))

    def test_first_persisted_baseline_and_reviewed_plan_are_both_offline(self):
        review=self.create_review()
        pid=review["id"]
        self.assertEqual(self.rows(pid), [])
        with patch.object(self.steward,"_spawn"):
            job=self.steward.start(None,{"mode":"mock","gates":["plan"]},project_id=pid)
            self.assertEqual(job["stage"],"plan")
            self.steward._advance_stage(job["id"])
            self.steward._advance_stage(job["id"])
        final=self.steward.public(job["id"])
        self.ensure_static(self.rows(pid))
        self.assertEqual((final["gate"], final["run_id"]), ("plan",None))

    def test_legacy_http_checkpoint_is_not_reused_and_history_is_preserved(self):
        review=self.create_review()
        pid=review["id"]
        old=self.workspace.plans.generate(review,1,profile_requirement=review["requirement"])["plan"]
        self.assertTrue(any("app/main.py" in task["write_paths"] for task in old["tasks"]))
        with self.assertRaises(InvalidState):
            self.workspace.plans.require_compatible_tasks(review,old["tasks"])
        with patch.object(self.steward,"_spawn"):
            job=self.steward.start(None,{"mode":"mock","gates":["plan"]},project_id=pid)
            self.steward._update(job["id"],plan_checkpoint={"spec_version":1,"tasks":old["tasks"],"feedback":""})
            self.steward._advance_stage(job["id"])
            self.steward._advance_stage(job["id"])
        self.assertEqual(self.db.get_plan(pid,old["id"],old["version"])["plan"],old)
        self.ensure_static([r for r in self.rows(pid) if r["plan_version"]>old["version"]])
        final=self.steward.public(job["id"])
        self.assertEqual((final["gate"],final["run_id"]),("plan",None))
        self.assertTrue(any("检查点不兼容" in e["title"] for e in final["events"]))

    def test_actual_backend_preserves_routes_and_entry_health_check(self):
        review=self.create_review("做一个实验室预约网站，需要启动本地服务器供多人共享预约。提供 REST API。",
                                  "以本地 HTTP 服务提供共享预约和 REST API，预约保存在数据库。")
        plan=self.workspace.plans.generate(review,1)["plan"]
        paths={p for task in plan["tasks"] for p in task["write_paths"]}
        self.assertIn("app/main.py",paths)
        self.assertIn("db/schema.sql",paths)
        self.assertTrue(any("web_health" in (o.get("validation") or {}).get("checks",[])
                            for task in plan["tasks"] for o in task["outputs"]))
