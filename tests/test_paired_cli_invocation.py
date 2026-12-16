"""Validate a concrete CLI shape without executing a binary or confirming a run."""
from copy import deepcopy
import json
from unittest import TestCase
from threading import RLock
from unittest.mock import patch

from se_agent.contracts import InvalidState
from se_agent.intake import build_snapshot
from se_agent.steward_pipeline import StewardPipeline
from se_agent.store import Store
from se_agent.worker import Worker
from se_agent.workspace import ProjectReviews, Workspace

from se_agent.cli_invocation import paired_cli_invocation_issue, paired_cli_review_context
from se_agent.team_plan import fallback_modules, team_tasks

ROLE_PAIR = ("报名表","签到表")
DELIVERY = ("用户在命令行同时提供报名表路径和签到表路径运行工具，读取两份 CSV 后在终端标准输出打印中文文本报告，"
            "不生成或改写任何文件。")
ENCODE = "默认按 UTF-8（可带 BOM）读取，其他编码由用户显式指定，解码失败不自动猜编码。"
TEXT="我有两份 CSV，一份活动报名，一份实际签到。需要命令行工具核对，不改原表。"


def spec(choice=DELIVERY, *, encode=ENCODE, draft=False, extra=""):
    decisions=[dict(id="DEC-01",scope="交付形态",choice=choice,requirement_ids=["REQ-01"])]
    if encode:
        decisions.append(dict(id="DEC-02",scope="输入读取",choice=encode,requirement_ids=["REQ-01"]))
    if extra:
        decisions.append(dict(id="DEC-03",scope="调用边界",choice=extra,requirement_ids=["REQ-01"]))
    return dict(id="SPEC-paired",version=9,status="draft" if draft else "confirmed",decisions=decisions,open_items=[])


def tasks(s):
    req={"markdown":TEXT,"items":[{"id":"REQ-01","title":TEXT,"text":TEXT}]}
    return team_tasks(dict(requirement=req,specification=s),fallback_modules(req["items"]))


def annotate(rows, *, positions=None, options=None, encoding=None, expected_help=True, help_record=None):
    shape=dict(positions=positions or [],options=options or {},encoding=encoding or {})
    annotation=json.dumps(shape,ensure_ascii=False,sort_keys=True)
    for task in rows:
        if task["phase"] in ("integration","verification"):
            task["completion_condition"]+="\nCLI-INVOCATION "+annotation
        if task["phase"]=="verification" and expected_help:
            tested=json.dumps(shape if help_record is None else help_record,ensure_ascii=False,sort_keys=True)
            task["completion_condition"]+="\nCLI-HELP "+tested
            task["completion_condition"]+="\n断言 python -m app.cli --help 的 stdout 文本包含角色实际顺序或标志，并验证已指定的编码选项。"
    return rows


class ExactPairedInvocationTests(TestCase):
    def setUp(self):
        self.enc={"报名表":"--registration-encoding","签到表":"--attendance-encoding"}

    def test_late_bound_style_requires_concrete_plan_but_not_a_new_spec_choice(self):
        s=spec(); before=deepcopy(s)
        t=tasks(s)
        self.assertIn("位置",paired_cli_invocation_issue(s,t))
        context=paired_cli_review_context(s)
        self.assertTrue(context["encoding_selection_required"])
        self.assertEqual(context["required_role_order"],[])
        self.assertEqual(context["required_named_options"],{})
        self.assertFalse(paired_cli_invocation_issue(s,annotate(t,positions=list(ROLE_PAIR),encoding=self.enc)))
        self.assertFalse(paired_cli_invocation_issue(s,annotate(tasks(s),
                         options={"报名表":"--registered","签到表":"--attended"},encoding=self.enc)))
        self.assertEqual(s,before)

    def test_fixed_position_order_and_fixed_named_style_keep_confirmed_values(self):
        s=spec(extra="只接受两个位置参数，报名表路径在前、签到表路径在后。")
        self.assertEqual(paired_cli_review_context(s)["required_role_order"],list(ROLE_PAIR))
        self.assertFalse(paired_cli_invocation_issue(s,annotate(tasks(s),positions=list(ROLE_PAIR),encoding=self.enc)))
        self.assertIn("顺序",paired_cli_invocation_issue(s,annotate(tasks(s),positions=list(reversed(ROLE_PAIR)),encoding=self.enc)))
        named="仅用具名参数：--registered 为报名表路径，--attended 为签到表路径。"
        s=spec(extra=named)
        self.assertEqual(paired_cli_review_context(s)["required_named_options"],{"报名表":"--registered","签到表":"--attended"})
        self.assertFalse(paired_cli_invocation_issue(s,annotate(tasks(s),
            options={"报名表":"--registered","签到表":"--attended"},encoding=self.enc)))
        self.assertIn("具名",paired_cli_invocation_issue(s,annotate(tasks(s),
            options={"报名表":"--other","签到表":"--attended"},encoding=self.enc)))

    def test_genuinely_flexible_spec_allows_both_forms_and_unmentioned_does_not(self):
        names={"报名表":"--registered","签到表":"--attended"}
        s=spec(extra="同时支持具名选项和位置参数，两种调用形式均可。")
        self.assertTrue(paired_cli_review_context(s)["both_forms_confirmed"])
        self.assertFalse(paired_cli_invocation_issue(s,annotate(tasks(s),positions=list(ROLE_PAIR),
                                                                options=names,encoding=self.enc)))
        s=spec()
        self.assertIn("只选一种",paired_cli_invocation_issue(s,annotate(tasks(s),
                                                       positions=list(ROLE_PAIR),options=names,encoding=self.enc)))

    def test_encoding_option_and_help_must_be_independently_bound(self):
        s=spec()
        self.assertIn("编码",paired_cli_invocation_issue(s,annotate(tasks(s),positions=list(ROLE_PAIR))))
        t=annotate(tasks(s),positions=list(ROLE_PAIR),encoding=self.enc,expected_help=False)
        self.assertIn("CLI-HELP",paired_cli_invocation_issue(s,t))
        t=annotate(tasks(s),positions=list(ROLE_PAIR),encoding=self.enc)
        v=next(r for r in t if r["phase"]=="verification")
        v["completion_condition"]=v["completion_condition"].replace("--attendance-encoding","--different-encoding",1)
        self.assertIn("同一条",paired_cli_invocation_issue(s,t))
        s=spec(encode="",extra="程序不提供 --help。")
        t=annotate(tasks(s),positions=list(ROLE_PAIR),expected_help=False)
        self.assertFalse(paired_cli_invocation_issue(s,t))

    def test_wrong_help_roles_order_or_flags_rejected_independently_of_prose(self):
        s=spec()
        for help_record in (
            dict(positions=["秋季表","春季表"],options={},encoding=self.enc),
            dict(positions=list(reversed(ROLE_PAIR)),options={},encoding=self.enc),
            dict(positions=list(ROLE_PAIR),options={},encoding={"报名表":"--wrong","签到表":self.enc["签到表"]}),
            dict(positions=[],options={"报名表":"--north","签到表":"--south"},encoding=self.enc),
        ):
            t=annotate(tasks(s),positions=list(ROLE_PAIR),encoding=self.enc,help_record=help_record)
            self.assertIn("CLI-HELP",paired_cli_invocation_issue(s,t))
        paths={"报名表":"--registered","签到表":"--attended"}
        t=annotate(tasks(s),options=paths,encoding=self.enc,
                   help_record=dict(positions=[],options=dict(zip(ROLE_PAIR,reversed(tuple(paths.values())))),encoding=self.enc))
        self.assertIn("CLI-HELP",paired_cli_invocation_issue(s,t))
        t=annotate(tasks(s),options=paths,encoding=self.enc)
        v=next(r for r in t if r["phase"]=="verification")
        v["completion_condition"]+="\n另测 --north、--south 为未知选项，不应被接受。"
        self.assertFalse(paired_cli_invocation_issue(s,t))
        v["completion_condition"]=v["completion_condition"].replace("的 stdout 文本包含角色实际顺序或标志","仅退出码为 0")
        self.assertIn("stdout",paired_cli_invocation_issue(s,t))

    def test_duplicate_roles_flags_markers_and_bad_dependencies_do_not_admit(self):
        s=spec()
        for t in (
            annotate(tasks(s),positions=["报名表","报名表"],encoding=self.enc),
            annotate(tasks(s),options={"报名表":"--same","签到表":"--same"},encoding=self.enc),
            annotate(tasks(s),options={"报名表":"--help","签到表":"--attended"},encoding=self.enc),
            annotate(tasks(s),options={"报名表":"--registration-encoding","签到表":"--attended"},encoding=self.enc),
        ):
            self.assertTrue(paired_cli_invocation_issue(s,t))
        t=annotate(tasks(s),positions=list(ROLE_PAIR),encoding=self.enc)
        next(r for r in t if r["phase"]=="verification")["depends_on"]=[]
        self.assertIn("直接依赖",paired_cli_invocation_issue(s,t))

    def test_nonpaired_or_unconfirmed_is_unaffected(self):
        s=spec("传入一份 CSV 文件路径，仅向标准输出写结果。")
        self.assertIsNone(paired_cli_review_context(s))
        self.assertFalse(paired_cli_invocation_issue(s,tasks(s)))
        s=spec(draft=True)
        self.assertIsNone(paired_cli_review_context(s))


class ScopedPairedWorkflowTests(TestCase):
    def setUp(self):
        self.db=Store()
        self.workspace=Workspace(self.db,ProjectReviews(self.db),Worker(mode="mock"))
        self.steward=StewardPipeline(self.workspace,lambda:self.agent,RLock())
        self.calls=[]
        self.agent=None

    def tearDown(self):
        self.workspace.dispatch.close()
        self.db.close()

    def seed(self):
        wanted=spec()
        req=build_snapshot(TEXT,"REQ-fixture",1)
        pid=self.workspace.reviews.create(dict(requirement=req,drafts=[]),goal_only=True)["id"]
        self.workspace.reviews.change(pid,"publish-goal",dict(expected_version=0,markdown=TEXT,
            decisions=[dict(d,reason="Fixture confirmation",draft_ids=[]) for d in wanted["decisions"]],open_items=[],notes_markdown=""),actor="steward")
        review=self.workspace.reviews.change(pid,"confirm",{"expected_version":1})
        choices=[dict(slug="csv_reader",title="输入",scope="两表只读及数据验证",kind="service",requirement_ids=["REQ-01"],
                      file_paths=["app/csv_reader.py","tests/test_csv_reader.py"]),
                 dict(slug="reconcile",title="核对",scope="只按固定样例做集合差",kind="service",requirement_ids=["REQ-01"],
                      file_paths=["app/reconcile.py","tests/test_reconcile.py"])]
        self.workspace.plans.generate(review,review["specification"]["version"])
        original=self.db.create_plan(pid,review["specification"],"a"*40,2,team_tasks(review,choices))
        with patch.object(self.steward,"_spawn"):
            j=self.steward.start(None,{"mode":"real","gates":["plan"]},project_id=pid)
        self.steward._update(j["id"],stage="start",status="gate",gate="plan",reviewed_plan={k:original[k] for k in ("id","version")},
                             summary={"mode":"real","plan_version":original["version"]})
        return pid,j["id"],review,original

    def test_explicit_replan_repairs_only_existing_entry_and_test_then_returns_to_new_gate(self):
        pid,j,review,original=self.seed()
        verified=annotate(deepcopy(original["tasks"]),positions=list(ROLE_PAIR),
                          encoding={"报名表":"--reg-encoding","签到表":"--att-encoding"})
        changes=[{"id":t["id"],"completion_condition":t["completion_condition"]}
                 for t in verified if t["phase"] in ("integration","verification")]
        def fake(stage, payload):
            self.calls.append((stage,deepcopy(payload)))
            if stage=="steward_review":
                return {"approved":True}
            self.assertEqual(stage,"steward_plan_repair")
            if len(self.calls)==1:
                return {"changes":[{"id":"T1","completion_condition":"试图修改现有责任范围。"},*changes]}
            self.assertIn("不改变现有任务",payload["previous_repair_error"])
            return {"changes":changes}
        self.agent=fake
        real_project=self.workspace.project
        def project(*args,**kwargs):
            result=real_project(*args,**kwargs)
            return dict(result,target={**result["target"],"repo":"fixture-only-not-a-real-path"})
        with patch.object(self.workspace,"project",side_effect=project), \
             patch.object(self.steward,"_plan_baseline",return_value=([],original)), \
             patch.object(self.steward,"_spawn"):
            self.steward.chat(j,"重新编排",command="replan")
            cp=self.steward._read(j)["plan_checkpoint"]
            self.assertTrue(cp["paired_cli_only"])
            self.assertEqual(cp["source_plan"],{k:original[k] for k in ("id","version")})
            self.assertEqual(cp["tasks"],original["tasks"])
            self.steward._advance_stage(j)
            self.steward._advance_stage(j)
        final=self.steward.public(j)
        self.assertEqual((final["gate"],final["run_id"]),("plan",None))
        self.assertEqual([c[0] for c in self.calls],["steward_plan_repair","steward_plan_repair","steward_review"])
        self.assertEqual(self.workspace.reviews.get(pid)["versions"][-1],review["specification"])
        repaired=self.workspace.plans.latest(pid)["plan"]
        self.assertEqual((repaired["id"],repaired["version"]),(original["id"],original["version"]+1))
        self.assertEqual(repaired["spec_ref"],original["spec_ref"])
        self.assertEqual(self.db.get_plan(pid,original["id"],original["version"])["plan"],original)
        self.assertEqual(repaired["tasks"],verified)
        self.assertEqual(self.db.db.execute("select count(*) from runs where project_id=?",(pid,)).fetchone()[0],0)

    def fresh_development_recheck(self, *, resume_bound_checkpoint):
        pid,j,review,original=self.seed()
        original_tasks=deepcopy(original["tasks"])
        bad="验收用 python -m app.cli 子进程检查 stdout 和退出码，但 CLI 由下游集成任务实现。"
        good="验收只调用本模块公开接口，断言返回文本和成功或失败状态；正式 CLI 留给下游。"
        original_tasks[0]["completion_condition"]+=" "+bad
        enc={"报名表":"--reg-encoding","签到表":"--att-encoding"}
        bound=annotate(deepcopy(original_tasks),positions=list(ROLE_PAIR),encoding=enc)
        alternate=annotate(deepcopy(original_tasks),positions=list(reversed(ROLE_PAIR)),encoding=enc)
        desired=bound[0]["completion_condition"].replace(bad,good)
        spec=review["specification"]
        self.assertTrue(paired_cli_invocation_issue(spec,original_tasks))
        self.assertFalse(paired_cli_invocation_issue(spec,bound))
        self.assertFalse(paired_cli_invocation_issue(spec,alternate))
        checkpoint=dict(spec_version=spec["version"],source_plan=None,
            tasks=bound if resume_bound_checkpoint else original_tasks,
            feedback="T1 不应依赖下游提供的正式 CLI。" if resume_bound_checkpoint else "",
            require_change=False, paired_cli_only=resume_bound_checkpoint)
        self.steward._update(j,stage="plan",status="running",gate=None, reviewed_plan=None,
                             plan_checkpoint=checkpoint)
        def fake(stage,payload):
            self.calls.append((stage,deepcopy(payload)))
            if stage=="steward_review":
                current=payload["tasks"][0]["completion_condition"]
                return dict(approved=good in current,reason="T1 只能验收本模块接口。")
            self.assertEqual(stage,"steward_plan_repair")
            def entry_conditions(rows):
                return [{"id":row["id"],"completion_condition":row["completion_condition"]}
                        for row in rows if row["phase"] in ("integration","verification")]
            if not resume_bound_checkpoint and len(self.calls)==1:
                return {"changes":entry_conditions(bound)}
            if not payload.get("previous_repair_error"):
                if resume_bound_checkpoint:
                    return {"changes":[{"id":"T1","completion_condition":desired},*entry_conditions(alternate)]}
                return {"changes":[{"id":"T1","completion_condition":desired,
                                    "add_output_paths":["app/new_owner.py"]}]}
            self.assertIn("调用已核对",payload["previous_repair_error"])
            return {"changes":[{"id":"T1","completion_condition":desired}]}
        self.agent=fake
        real_project=self.workspace.project
        def project(*args,**kwargs):
            result=real_project(*args,**kwargs)
            return dict(result,target={**result["target"],"repo":"fixture-only-not-a-real-path"})
        with patch.object(self.workspace,"project",side_effect=project), \
             patch.object(self.steward,"_plan_baseline",return_value=([],original)), \
             patch.object(self.steward,"_spawn"):
            self.steward._advance_stage(j)
            self.steward._advance_stage(j)
        final=self.steward.public(j)
        self.assertEqual((final["gate"],final["run_id"]),("plan",None))
        wanted=["steward_plan_repair","steward_plan_repair","steward_review"]
        if not resume_bound_checkpoint:
            wanted=["steward_plan_repair","steward_review",*wanted]
        self.assertEqual([stage for stage,_ in self.calls],wanted)
        self.assertEqual(self.workspace.reviews.get(pid)["versions"][-1],spec)
        latest=self.workspace.plans.latest(pid)["plan"]
        self.assertEqual((latest["id"],latest["version"]),(original["id"],original["version"]+1))
        self.assertEqual(latest["spec_ref"],original["spec_ref"])
        bound[0]["completion_condition"]=desired
        self.assertEqual(latest["tasks"],bound)
        self.assertEqual(self.db.get_plan(pid,original["id"],original["version"])["plan"],original)
        self.assertEqual(self.db.db.execute("select count(*) from runs where project_id=?",(pid,)).fetchone()[0],0)

    def test_fresh_review_after_invocation_accepts_only_existing_development_conditions(self):
        self.fresh_development_recheck(resume_bound_checkpoint=False)

    def test_pre_fix_fresh_checkpoint_with_sticky_flag_resumes_without_rebinding_valid_invocation(self):
        self.fresh_development_recheck(resume_bound_checkpoint=True)

    def test_source_plan_bound_scope_never_unlocks_developer_even_after_invocation_is_valid(self):
        pid,j,review,original=self.seed()
        verified=annotate(deepcopy(original["tasks"]),positions=list(ROLE_PAIR),
                          encoding={"报名表":"--reg-encoding","签到表":"--att-encoding"})
        self.assertFalse(paired_cli_invocation_issue(review["specification"],verified))
        self.steward._update(j,stage="plan",status="running",gate=None,
            plan_checkpoint=dict(spec_version=review["specification"]["version"],
                source_plan={k:original[k] for k in ("id","version")}, tasks=verified,
                feedback="尝试修改业务模块完成条件。", require_change=False, paired_cli_only=True))
        def fake(stage,payload):
            self.calls.append((stage,payload))
            self.assertEqual(stage,"steward_plan_repair")
            return {"changes":[{"id":"T1","completion_condition":"不在已绑定计划修复授权内。"}]}
        self.agent=fake
        real_project=self.workspace.project
        def project(*args,**kwargs):
            result=real_project(*args,**kwargs)
            return dict(result,target={**result["target"],"repo":"fixture-only-not-a-real-path"})
        with patch.object(self.workspace,"project",side_effect=project), \
             patch.object(self.steward,"_plan_baseline",return_value=([],original)):
            with self.assertRaisesRegex(InvalidState,"本次只修正入口/验收命令"):
                self.steward._advance_stage(j)
        self.assertEqual(len(self.calls),4)
        self.assertEqual(self.workspace.plans.latest(pid)["plan"],original)
        self.assertIsNone(self.steward._read(j)["run_id"])

    def test_existing_start_attempt_is_routed_to_repair_before_creating_any_run(self):
        pid,j,review,original=self.seed()
        self.agent=lambda *unused: self.fail("No model should be called during this single guard step.")
        self.steward._update(j,status="running",accepted=["spec","plan"],
            confirmed_versions={"spec":{"id":review["specification"]["id"],"version":1},
                                "plan":{"id":original["id"],"version":original["version"]}})
        self.steward._advance_stage(j)
        pending=self.steward._read(j)
        self.assertEqual((pending["stage"],pending["run_id"]),("plan",None))
        self.assertNotIn("plan",pending["accepted"])
        self.assertNotIn("plan",pending["confirmed_versions"])
        self.assertEqual(pending["plan_checkpoint"]["tasks"],original["tasks"])
        self.assertEqual(self.db.db.execute("select count(*) from runs where project_id=?",(pid,)).fetchone()[0],0)
