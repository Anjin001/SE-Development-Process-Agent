"""No listener, model, or on-disk SQLite; normal Workbench handlers in memory."""
import json
from copy import deepcopy
from email.message import Message
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

import test_decomposition_evidence as seed
from se_agent.api_v2 import Router
from se_agent.contracts import InvalidState
from se_agent.workbench import Handler


class AmendmentTests(seed.FreshPlanEntryTests):
    def prepare_amendment(self, mutate=None):
        old,job=self.prepared([seed.triple()],text=seed.WEB)
        key=job["id"]; pid=job["project_id"]
        self.step._update(key,stage="start")
        self.step._gate(self.step._read(key),"plan")
        self.assertEqual(self.db.db.execute("PRAGMA database_list").fetchone()[2],"")
        spec=self.ws.reviews.snapshot(self.ws.reviews.get(pid))
        tasks=deepcopy(old["tasks"])
        tasks[0]["completion_condition"] += " 使用已经确认的成功与失败输入对照运行结果。"
        if mutate:
            mutate(tasks)
        draft=self.ws.plans.save(spec,old["version"],tasks,old["max_parallel"])["plan"]
        ref=lambda p:{k:p[k] for k in ("id","version")}
        request=dict(project_id=pid,spec_ref=ref(spec["specification"]),source_plan=ref(old),draft_plan=ref(draft))
        return key, old, draft, request

    def amendment_post(self, key, body, *, path="plan-amendment", origin="http://127.0.0.1:8123"):
        raw=json.dumps(body).encode()
        h=Handler.__new__(Handler)
        h.server=SimpleNamespace(steward=self.step,workspace=self.ws,router=Router(self.db),server_port=8123)
        h.path=f"/workspace/steward/{key}/{path}"; h.command="POST"
        h.headers=Message()
        h.headers["Content-Length"]=str(len(raw)); h.headers["Content-Type"]="application/json"
        h.headers["Origin"]=origin
        h.rfile=BytesIO(raw)
        results=[]
        h.respond=lambda status,payload:results.append((status,payload))
        h.steward_route(h.path)
        return results[0]

    def assert_zero(self):
        for table in ("runs","attempts","dispatch_queue"):
            self.assertEqual(self.db.db.execute("SELECT count(*) FROM "+table).fetchone()[0],0)

    def both_blocked(self,pid,draft,tag):
        for route in ("workspace","api/v2"):
            result=self.post_runs(pid,draft,route,key=tag)
            self.assertEqual(result[0],409,result)
        self.assert_zero()

    def approve_review(self, agent, stage, context):
        self.assertEqual(stage,"steward_review")
        self.assertEqual(context["review_mode"],"completion_only")
        self.assertEqual(len(context["changes"]),1)
        change=context["changes"][0]
        self.assertNotEqual(change["before"],change["after"])
        self.assertTrue(context["decisions"])
        return dict(approved=True,reason="以确认业务决定复核新旧行为。",amendment_checks=[
            dict(task_id=change["task_id"],consistent=True,reason="仅细化现有验收，不增输入。",
                 decision_ids=change["decision_ids"][:1])])

    def test_amend_actual_route_accepts_exact_draft_without_opening_or_repeat(self):
        key, old, draft, request=self.prepare_amendment()
        before=self.step.public(key)
        self.assertEqual(before["plan_amendment"]["state"],"ready")
        self.both_blocked(request["project_id"],draft,"unreviewed")
        for origin_status in ("https://example.invalid",):
            code,_=self.amendment_post(key,request,origin=origin_status)
            self.assertNotEqual(code,200)
        with patch.object(self.step,"agent",return_value=object()),patch.object(self.step,"_spawn") as spawn,              patch.object(self.step,"_agent_stage",side_effect=self.approve_review) as review:
            code,queued=self.amendment_post(key,request)
            self.assertEqual(code,200,queued)
            self.assertEqual(queued["plan_amendment"]["state"],"reviewing")
            self.assertEqual(self.amendment_post(key,request)[0],200)
            spawn.assert_called_once_with(key)
            self.both_blocked(request["project_id"],draft,"while-reviewing")
            self.step._advance_stage(key)
            saved=self.step._read(key)
            self.assertEqual((saved["status"],saved["stage"],saved["gate"]),("gate","start","plan"))
            self.assertNotIn("plan",saved["accepted"])
            self.assertNotIn("plan",saved["confirmed_versions"])
            self.assertEqual(saved["reviewed_plan"],request["draft_plan"])
            self.assertEqual(saved["decomposition_gate"]["verified_plan"],request["draft_plan"])
            self.assertEqual(self.amendment_post(key,request)[0],200)
            spawn.assert_called_once_with(key); review.assert_called_once()
            self.assertEqual(self.db.get_plan(request["project_id"],old["id"],old["version"])["plan"],old)
            self.assertEqual(self.db.get_plan(request["project_id"],draft["id"],draft["version"])["plan"],draft)
            self.assert_zero()

    def test_amend_semantic_rejection_keeps_old_and_blocks_existing_routes(self):
        key, old, draft, request=self.prepare_amendment()
        with patch.object(self.step,"agent",return_value=object()),patch.object(self.step,"_spawn") as spawn,              patch.object(self.step,"_agent_stage",return_value={"approved":True,"reason":"只有笼统赞同，没有逐任务证据"}) as review:
            self.assertEqual(self.amendment_post(key,request)[0],200)
            self.step._advance_stage(key)
            row=self.step._read(key)
            self.assertEqual(row["reviewed_plan"],request["source_plan"])
            self.assertEqual(row["decomposition_gate"]["verified_plan"],request["source_plan"])
            self.assertEqual(self.step.public(key)["plan_amendment"]["state"],"rejected")
            self.assertEqual(self.amendment_post(key,request)[0],200)
            review.assert_called_once(); spawn.assert_called_once()
            self.both_blocked(request["project_id"],draft,"rejected")
            code,_=self.amendment_post(key,{"command":"continue","message":"继续","confirmation":self.step.public(key)["confirmation"]},path="chat")
            self.assertEqual(code,409)
            self.assert_zero()

    def test_amend_stale_project_bad_refs_and_changed_dag_are_denied_without_call(self):
        key,old,draft,req=self.prepare_amendment(mutate=lambda tasks:tasks[1]["depends_on"].append(tasks[0]["id"]))
        with patch.object(self.step,"agent",return_value=object()),patch.object(self.step,"_spawn") as spawn:
            for b in ({**req,"project_id":"different-project"},{**req,"draft_plan":{**req["draft_plan"],"version":99}},req):
                self.assertEqual(self.amendment_post(key,b)[0],409)
            self.assertEqual(self.step.public(key)["plan_amendment"]["state"],"blocked")
            spawn.assert_not_called()
            self.assert_zero()

    def test_amend_exact_snapshot_compare_on_commit(self):
        key,old,draft,req=self.prepare_amendment()
        def race(*args):
            self.ws.plans.save(self.spec,draft["version"],draft["tasks"],draft["max_parallel"])
            return self.approve_review(*args)
        with patch.object(self.step,"agent",return_value=object()),patch.object(self.step,"_spawn"),              patch.object(self.step,"_agent_stage",side_effect=race):
            self.assertEqual(self.amendment_post(key,req)[0],200)
            self.step._advance_stage(key)
            row=self.step._read(key)
            self.assertEqual(row["reviewed_plan"],req["source_plan"])
            self.assertEqual(row["plan_amendment"]["state"],"rejected")
            self.assertEqual(self.amendment_post(key,req)[0],409)
            self.assert_zero()

    def test_amend_default_and_null_approval_are_accepted_by_actual_agent_dispatch(self):
        for supplied in (False,True):
            with self.subTest(return_to_supplied=supplied):
                key,old,draft,request=self.prepare_amendment()
                calls=[]
                def provider(stage,context):
                    calls.append(stage)
                    honest=self.approve_review(None,stage,context)
                    if supplied:
                        honest["return_to"]=None
                    return honest
                with patch.object(self.step,"agent",return_value=provider),patch.object(self.step,"_spawn") as spawn:
                    self.assertEqual(self.amendment_post(key,request)[0],200)
                    self.step._advance_stage(key)
                    self.assertEqual(self.amendment_post(key,request)[0],200)
                    row=self.step._read(key)
                    self.assertEqual(row["reviewed_plan"],request["draft_plan"])
                    self.assertEqual(row["decomposition_gate"]["verified_plan"],request["draft_plan"])
                    self.assertEqual((row["status"],row["stage"],row["gate"]),("gate","start","plan"))
                    self.assertNotIn("plan",row["accepted"])
                    self.assertEqual(calls,["steward_review"])
                    spawn.assert_called_once_with(key)
                    self.assert_zero()

    def test_amend_contradictory_approval_is_never_promoted_or_resent(self):
        for value in ("tasks","specification"," tasks ","tasks (check again)","",False):
            with self.subTest(return_to=value):
                key,old,draft,request=self.prepare_amendment()
                calls=[]
                def provider(stage,context):
                    calls.append(stage)
                    otherwise_valid=self.approve_review(None,stage,context)
                    return {**otherwise_valid,"return_to":value}
                with patch.object(self.step,"agent",return_value=provider),patch.object(self.step,"_spawn") as spawn:
                    self.assertEqual(self.amendment_post(key,request)[0],200)
                    self.step._advance_stage(key)
                    row=self.step._read(key)
                    self.assertEqual(row["reviewed_plan"],request["source_plan"])
                    self.assertEqual(row["decomposition_gate"]["verified_plan"],request["source_plan"])
                    self.assertEqual(self.step.public(key)["plan_amendment"]["state"],"rejected")
                    self.assertEqual(self.db.get_plan(request["project_id"],draft["id"],draft["version"])["plan"],draft)
                    self.both_blocked(request["project_id"],draft,"contradictory-approval")
                    self.assertEqual(self.amendment_post(key,request)[0],200)
                    self.step._advance_stage(key)
                    self.assertEqual(calls,["steward_review"])
                    spawn.assert_called_once_with(key)
                    self.assert_zero()
