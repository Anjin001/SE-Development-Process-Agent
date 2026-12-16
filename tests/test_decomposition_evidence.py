"""R298 independent pure fixtures and real planner entry with fake transport."""
from copy import deepcopy
from io import BytesIO
import json
from threading import RLock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from se_agent.api_v2 import Router
from se_agent.contracts import InvalidState
from se_agent.decomposition_evidence import plan_proof, preserve_proof, validate_dynamic
from se_agent.intake import build_snapshot
from se_agent.steward_pipeline import StewardPipeline
from se_agent.store import Store
from se_agent.team_plan import team_tasks, validate_modules
from se_agent.worker import Worker
from se_agent.workbench import Handler
from se_agent.workspace import ProjectReviews, Workspace

CLI="做一个离线命令行工具，导入原始清单，另可查询已经保存的状态。"
WEB="做个 HTTP 网站，能发布校内活动、记录报名，并浏览审核状态。"
STATIC="做个纯离线单文件网页，只有一个 index.html，双击打开，不安装、不启动服务、不联网。"
SMALL="给现有离线命令行工具修一个金额字段校验问题，正常数据仍照旧。"


def review(text=CLI):
    req=build_snapshot(text,"REQ-fixture",1)
    refs=[x["id"] for x in req["items"]]
    dec=[dict(id=f"DEC-{i:02}",scope=f"责任{i}",choice=label,reason="fixture",requirement_ids=refs,
              draft_ids=[]) for i,label in enumerate(("按输入契约导入","查询读取已有状态","其它已确认功能"),1)]
    return dict(requirement=req,specification=dict(id="SPEC-fixture",status="confirmed",version=1,decisions=dec,
                                                   open_items=[]))


def role(slug,path,*,who=1,inputs=None,kind="service"):
    return dict(slug=slug,title=slug,scope="职责：使用实际产物。验收：用一个成功样例和一个失败样例验证结果。",
                file_paths=[path],kind=kind,requirement_ids=["REQ-01"],decision_ids=[f"DEC-{who:02}"],
                inputs_from=inputs or {})


def paired():
    return {"modules":[role("collect","source/scan.py"),
                       role("status_view","source/view.py",who=2,
                            inputs={"collect":"source/scan.py :: 消费已验证且保存的状态结果"})]}


def triple():
    return {"modules":[role("post","back/activities.py"),
                       role("enroll","back/registration.py",who=2),
                       role("admin","web/queue.js",who=3,kind="web",
                            inputs={"post":"back/activities.py :: 读取待审核活动的数据接口",
                                    "enroll":"back/registration.py :: 查看合法报名及活动引用"})]}


def checked(rv,payload,*,cli=True):
    return validate_dynamic(payload,lambda modules: validate_modules(modules,rv["requirement"]["items"],1,cli=cli),
                            rv["specification"])


class ToolAgnosticEvidenceTests(TestCase):
    def test_two_model_decided_cli_roles_follow_direct_artifact(self):
        rv=review()
        modules=checked(rv,paired(),cli=False)
        # For real CLI the existing stack rules admit Python under app/,
        # so use another valid proposed layout without imposing per-node tests.
        bundle=paired()
        for m in bundle["modules"]:
            m["file_paths"]=[x.replace("source/","app/operations/") for x in m["file_paths"]]
        bundle["modules"][1]["inputs_from"]["collect"]= "app/operations/scan.py :: 消费本地状态记录"
        modules=checked(rv,bundle)
        tasks=team_tasks(rv,modules)
        proof=plan_proof(tasks,modules)
        preserve_proof(proof,tasks)
        a,b,entry,verify,_=tasks
        self.assertEqual(a["write_paths"],["app/operations/scan.py"])
        self.assertEqual(b["write_paths"],["app/operations/view.py"])
        self.assertEqual(a["decision_ids"],["DEC-01"])
        self.assertEqual(proof["owners"][1]["handoff"],[dict(producer=a["id"],output_id=a["outputs"][0]["id"],
                                     path="app/operations/scan.py",purpose="消费本地状态记录")])
        self.assertEqual(b["decision_ids"],["DEC-02"])
        self.assertEqual(b["depends_on"],[a["id"]])
        self.assertIn("app/operations/scan.py :: 消费本地状态记录",b["completion_condition"])
        self.assertEqual(entry["depends_on"],[a["id"],b["id"]])
        self.assertIn(entry["id"],verify["depends_on"])

    def test_three_model_decided_web_roles_and_independent_first_two(self):
        rv=review(WEB)
        modules=checked(rv,triple(),cli=False)
        tasks=team_tasks(rv,modules)
        proof=plan_proof(tasks,modules)
        preserve_proof(proof,tasks)
        t1,t2,t3=[t for t in tasks if t["phase"]=="development"]
        self.assertEqual(t1["depends_on"],t2["depends_on"])
        self.assertTrue({t1["id"],t2["id"]}.issubset(t3["depends_on"]))
        self.assertIn("back/registration.py :: 查看合法报名及活动引用",t3["completion_condition"])
        self.assertEqual(len(proof["owners"]),3)
        self.assertEqual([t["decision_ids"] for t in (t1,t2,t3)],[["DEC-01"],["DEC-02"],["DEC-03"]])

    def test_one_model_decided_business_fix_does_not_add_product_owner_or_tests(self):
        rv=review(SMALL)
        modules=checked(rv,{"modules":[role("amount_validation","app/money.py")]})
        tasks=team_tasks(rv,modules)
        proof=plan_proof(tasks,modules)
        self.assertEqual(len(proof["owners"]),1)
        self.assertEqual(tasks[0]["write_paths"],["app/money.py"])
        self.assertEqual(tasks[0]["depends_on"],[])
        self.assertFalse(any("test_" in p for p in tasks[0]["write_paths"]))

    def test_static_single_entry_keeps_a_one_writer_and_real_verification(self):
        rv=review(STATIC)
        modules=validate_modules([dict(role("layout","index.html",kind="web"),file_paths=[]),
                                  dict(role("behavior","index.html",kind="web"),file_paths=[])],
                                 rv["requirement"]["items"],1,static_only=True)
        tasks=team_tasks(rv,modules)
        self.assertEqual([t["write_paths"] for t in tasks if t["phase"]=="development"],[["index.html"]])
        self.assertEqual(len([t for t in tasks if t["phase"]=="verification"]),1)
        self.assertEqual([t["depends_on"] for t in tasks],[[],["T1"],["T2"]])

    def test_reject_unowned_artifact_test_only_made_up_decision_and_fake_roles(self):
        controls=(
            lambda p: p["modules"][0].update(file_paths=["tests/test_main.py"]),
            lambda p: p["modules"][0].update(file_paths=["docs/check.md"]),
            lambda p: p["modules"][0].update(file_paths=[]),
            lambda p: p["modules"][1].update(file_paths=["back/ACTIVITIES.py"]),
            lambda p: p["modules"][1].update(decision_ids=["DEC-NOT-APPROVED"]),
            lambda p: p["modules"][2]["inputs_from"].update(post="back/fiction.py :: 虚构使用"),
            lambda p: p["modules"][2]["inputs_from"].update(post="back/activities.py"),
            lambda p: p["modules"][2]["inputs_from"].update(post="back/activities.py :: 后续再定"),
            lambda p: p["modules"][0].update(inputs_from={"admin":"web/queue.js :: 不应反向读取"}),
            lambda p: p["modules"][0].update(scope="只给建议，无用户结果。"),
            lambda p: p["modules"][0].update(scope="不提供任何验收，不运行任何验证。"),
            lambda p: p["modules"][0].update(scope="Do not run any verification; tests are deferred."),
        )
        for no,mutate in enumerate(controls,1):
            with self.subTest(no=no):
                payload=triple()
                mutate(payload)
                with self.assertRaises(ValueError):
                    checked(review(WEB),payload,cli=False)

    def test_review_accepts_new_owned_output_and_protects_it(self):
        from se_agent.decomposition_evidence import extend_review_outputs
        from se_agent.team_plan import repair_tasks
        rv=review(WEB); modules=checked(rv,triple(),cli=False); tasks=team_tasks(rv,modules)
        proof=plan_proof(tasks,modules)
        change = {"id":proof["owners"][0]["id"],"add_output_paths":["deps.txt"]}
        revised = repair_tasks(tasks, {"changes":[change]})
        extended = extend_review_outputs(proof,revised)
        preserve_proof(extended,revised)
        with self.assertRaises(ValueError):
            extend_review_outputs(extended,tasks)
        preserve_proof(proof,tasks)

    def test_review_does_not_silently_destroy_real_edges_or_independent_acceptance(self):
        rv=review(WEB); modules=checked(rv,triple(),cli=False); tasks=team_tasks(rv,modules)
        proof=plan_proof(tasks,modules)
        for mutation in ("paths","edge","purpose","acceptance","requirements","output_id",
                         "development_role","promise_file","deferred_acceptance"):
            with self.subTest(mutation=mutation):
                t=deepcopy(tasks)
                last = next(x for x in t if x["title"]=="admin")
                if mutation=="paths":
                    last["write_paths"].clear()
                if mutation=="edge":
                    last["depends_on"].pop()
                if mutation=="purpose":
                    last["completion_condition"]="朴素显示待办。"
                if mutation=="acceptance":
                    next(x for x in t if x["phase"]=="verification")["depends_on"]=[]
                if mutation=="requirements":
                    last["requirement_ids"]=["REQ-some-other-item"]
                if mutation=="output_id":
                    next(x for x in t if x["title"]=="post")["outputs"][0]["id"]="OUT-other"
                if mutation=="development_role":
                    last["role"]="docs"
                if mutation=="promise_file":
                    v=next(x for x in t if x["phase"]=="verification")
                    v["outputs"]=[{"kind":"git_commit","path":"docs/promise.md","id":"OUT-01"}]
                    v["write_paths"]=["docs/promise.md"]
                if mutation=="deferred_acceptance":
                    next(x for x in t if x["phase"]=="verification")["completion_condition"]="以后再测；不执行验收。"
                with self.assertRaises(ValueError):
                    preserve_proof(proof,t)

    def test_english_and_direct_verification_of_one_existing_product(self):
        rv=review(SMALL)
        item=role("amount_validation","app/money.py")
        item["scope"]="Keep normal amounts as before. A malformed value now returns a row diagnostic."
        modules=checked(rv,{"modules":[item]})
        tasks=team_tasks(rv,modules)
        # Same owner, with an ordinary direct consumer of this single product.
        dev, _, verification, _=tasks
        verification["depends_on"]=[dev["id"]]
        verification["outputs"].insert(0,{"path":None,"kind":"text","id":"receipt"})
        proof=plan_proof([dev,verification],modules)
        self.assertEqual(proof["acceptance"],[dict(test=verification["id"],through=[])])
        preserve_proof(proof,[dev,verification])
        verification["outputs"]=[{"path":None,"kind":"text","id":"receipt"}]
        with self.assertRaises(ValueError):
            preserve_proof(proof,[dev,verification])

    def test_cannot_claim_template_owned_entry_as_business_output(self):
        rv=review(SMALL)
        with self.assertRaises(ValueError):
            checked(rv,{"modules":[role("fake","app/cli.py")]})


class FreshPlanEntryTests(TestCase):
    def setUp(self):
        self.db=Store()
        self.ws=Workspace(self.db,ProjectReviews(self.db),Worker(mode="mock"))
        self.step=StewardPipeline(self.ws,lambda:None,RLock())
        self.calls=[]

    def tearDown(self):
        self.ws.dispatch.close()
        self.db.close()

    def prepared(self,sequence,*,text=CLI,old=False,existing=False,probe=False):
        r=review(text)
        pid=self.ws.reviews.create(dict(requirement=r["requirement"],drafts=[]),goal_only=True)["id"]
        self.ws.reviews.change(pid,"publish-goal",dict(expected_version=0,markdown=text,
            decisions=r["specification"]["decisions"],open_items=[],notes_markdown=""),actor="steward")
        spec=self.ws.reviews.change(pid,"confirm",{"expected_version":1})
        with patch.object(self.step,"_spawn"):
            started=self.step.start(None,{"mode":"auto","gates":["plan"]},project_id=pid)
        key=started["id"]
        cfg=self.step._read(key)["settings"]
        if old:
            self.step._update(key,revision_base_run="RUN-02",spec_return={"kind":"revision"})
        self.pid=pid
        self.spec=spec
        self.key=key
        if existing:
            self.ws.plans.generate(spec,1)
        data=self.ws.project(pid)
        data["target"]["repo"]="in-memory-fixture-only"
        values=iter(sequence)
        def fake(_,stage,context):
            if probe and not self.calls:
                protected=self.step._read(key)["decomposition_gate"]
                before=self.ws.plans.latest(pid)["plan"]
                self.assertEqual(protected["baseline"],{k:before[k] for k in ("id","version")})
                self.assertEqual(protected["plan_id"],before["id"])
                self.assertIsNone(protected["verified_plan"])
                for entry in ("workspace","api/v2"):
                    code,result=self.post_runs(pid,before,entry,key="pending-first")
                    self.assertEqual((code,result["error"]["details"]["failure_code"]),
                                     (409,"DECOMPOSITION_REVIEW_REQUIRED"))
                self.assertEqual(self.db.db.execute("SELECT COUNT(*) FROM runs WHERE project_id=?",(pid,)).fetchone()[0],0)
            self.calls.append((stage,deepcopy(context)))
            if stage=="steward_review":
                return {"approved":True,"reason":"fake independent reviewer"}
            self.assertEqual(stage,"steward_plan")
            return next(values)
        with patch.object(self.ws,"project",return_value=data), \
             patch.object(self.step,"_plan_baseline",side_effect=lambda *a,**k:([],self.ws.plans.generate(spec,1)["plan"])), \
             patch.object(self.step,"_agent_stage",side_effect=fake), \
             patch.object(self.step,"_repo_brief",return_value={"source":"fixture"}), \
             patch.object(self.step,"_project_guidance",return_value={}):
            self.step._prepare_plan(key,pid,cfg,object())
        return self.ws.plans.latest(pid)["plan"],self.step._read(key)

    def post_runs(self,pid,plan,entry,key):
        # Actual Handler.workspace_route -> actual Router or ordinary start
        # through Store; replace only socket I/O with an in-memory stream.
        request=Handler.__new__(Handler)
        request.server=SimpleNamespace(workspace=self.ws,router=Router(self.db),steward=self.step)
        request.path=f"/{entry}/projects/{pid}/runs"
        request.command="POST"
        body=json.dumps(dict(plan_ref={k:plan[k] for k in ("id","version")},mode="manual")).encode()
        request.headers={"Content-Length":str(len(body)),"Idempotency-Key":key}
        request.rfile=BytesIO(body)
        result=[]
        request.respond=lambda status,payload:result.append((status,payload))
        request.workspace_route(request.path)
        self.assertEqual(len(result),1)
        return result[0]

    def test_real_entry_one_bounded_repair_then_keeps_unapproved_three_role_graph(self):
        bad=triple();bad["modules"][2]["inputs_from"]["post"]="不存在的产物"
        plan,job=self.prepared([bad,triple()],text=WEB)
        self.assertEqual([k for k,_ in self.calls],["steward_plan","steward_plan","steward_review"])
        self.assertIn("精确的生产产物路径",self.calls[1][1]["review_feedback"])
        self.assertEqual(len([t for t in plan["tasks"] if t["phase"]=="development"]),3)
        self.assertEqual(job["decomposition_gate"]["verified_plan"],{k:plan[k] for k in ("id","version")})
        actual_paths=[p for t in plan["tasks"] for p in t["write_paths"]]
        self.assertFalse(any(p in actual_paths for p in ("db/schema.sql","app/shared.py","app/main.py","web/index.html")))
        self.assertFalse(any("/health" in t["completion_condition"] for t in plan["tasks"]))
        self.assertIsNone(job["run_id"])
        self.assertNotIn("plan",job["accepted"])

    def test_real_entry_does_not_publish_fixed_template_after_failed_repair(self):
        b={"modules":[role("missing","tests/test_main.py")]}
        with self.assertRaisesRegex(InvalidState,"未补足"):
            self.prepared([b,b])
        self.assertEqual([k for k,_ in self.calls],["steward_plan","steward_plan"])

    def test_real_entry_keeps_an_old_revision_or_one_legitimate_owner(self):
        for old, existing in ((False,False),(True,False),(False,True)):
            with self.subTest(older=old,existing=existing):
                self.calls.clear()
                plan,job=self.prepared([{"modules":[role("amount_validation","app/money.py")]}],
                                       text=SMALL,old=old,existing=existing)
                self.assertEqual("decomposition_gate" in job,not (old or existing))
                self.assertEqual([k for k,_ in self.calls],["steward_plan","steward_review"])
                self.assertEqual(len([t for t in plan["tasks"] if t["phase"]=="development"]),1)
                self.assertNotIn("plan",job["accepted"])
                self.assertIsNone(job["run_id"])



    def test_normal_and_v2_routes_deny_baseline_allow_only_exact_verified_version(self):
        for route in ("workspace","api/v2"):
            with self.subTest(route=route):
                # Independent fixtures for the real route responses.
                self.calls.clear()
                plan,job=self.prepared([triple()],text=WEB,probe=True)
                pid=job["project_id"]
                old=self.db.get_plan(pid,plan["id"],job["decomposition_gate"]["baseline"]["version"])["plan"]
                status,_=self.post_runs(pid,old,route,key="stale")
                self.assertEqual(status,409)
                status,receipt=self.post_runs(pid,plan,route,key="exact")
                self.assertEqual(status,201,receipt)
                self.assertEqual(receipt["plan_ref"],{k:plan[k] for k in ("id","version")})

    def test_new_draft_or_confirmed_spec_blocks_the_old_exact_plan_before_new_planning(self):
        plan,job=self.prepared([triple()],text=WEB)
        pid=job["project_id"]
        previous=self.spec["specification"]
        revision=self.ws.reviews.change(pid,"save",dict(expected_version=1,markdown=WEB,
            decisions=previous["decisions"],open_items=[],notes_markdown="只修改已有目标说明。"),actor="steward")
        self.assertEqual((revision["latest_version"],revision["specification"]["status"]),(2,"draft"))
        for status in ("draft","confirmed"):
            if status=="confirmed":
                revised=self.ws.reviews.change(pid,"confirm",{"expected_version":2})
                self.assertEqual(revised["specification"]["status"],"confirmed")
            for route in ("workspace","api/v2"):
                code,res=self.post_runs(pid,plan,route,key=status)
                self.assertEqual(code,409,res)
                if route=="api/v2":
                    self.assertEqual(res["error"]["details"]["failure_code"],"DECOMPOSITION_REVIEW_REQUIRED")
        self.assertEqual(self.ws.plans.latest(pid)["plan"],plan)
        self.assertEqual(self.db.db.execute("SELECT COUNT(*) FROM runs").fetchone()[0],0)

    def test_archived_guard_keeps_its_exact_family_blocked(self):
        plan,job=self.prepared([triple()],text=WEB)
        pid=job["project_id"]
        self.step._update(job["id"],decomposition_gate=None,
                          decomposition_gate_history=[job["decomposition_gate"]])
        for route in ("workspace","api/v2"):
            status,result=self.post_runs(pid,plan,route,key="historical")
            self.assertEqual((status,result["error"]["details"]["failure_code"]),
                             (409,"DECOMPOSITION_REVIEW_REQUIRED"))

    def test_failed_dynamic_family_not_executable_but_other_same_spec_manual_family_is(self):
        b={"modules":[role("missing","tests/test_main.py")]}
        with self.assertRaises(InvalidState):
            self.prepared([b,b],probe=True)
        old=self.ws.plans.latest(self.pid)["plan"]
        spec=self.spec["specification"]
        for route in ("workspace","api/v2"):
            status,result=self.post_runs(self.pid,old,route,key="after-failed")
            self.assertEqual((status,result["error"]["details"]["failure_code"]),
                             (409,"DECOMPOSITION_REVIEW_REQUIRED"))
        self.assertEqual(self.db.db.execute("SELECT COUNT(*) FROM runs").fetchone()[0],0)
        manual=self.db.create_plan(self.pid,spec,None,1,old["tasks"])
        self.assertNotEqual(manual["id"],old["id"])
        status, receipt = self.post_runs(self.pid,manual,"workspace",key="manual")
        self.assertEqual(status,201,receipt)
        self.assertEqual(receipt["plan_ref"]["id"],manual["id"])
