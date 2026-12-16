"""R293: strict issue evidence, and no requests to a live model or real project."""
from copy import deepcopy
from threading import RLock
from unittest import TestCase
from unittest.mock import patch

from se_agent.clarification_intake import ASK_FIRST
from se_agent.contracts import InvalidState
from se_agent.discussion_workflow import _new
from se_agent.intake import build_snapshot
from se_agent.issue_grounding import eligible, legacy_unbound_rows, local_options, read_issue_choices, reopen_payload
from se_agent.planning_poker import checked_ballot, compare, make_topics
from se_agent.steward_pipeline import StewardPipeline, decisions_for
from se_agent.store import Store
from se_agent.synthesis_preview import PreviewError
from se_agent.worker import Worker
from se_agent.workspace import ProjectReviews, Workspace

# Exact decision choices and OPEN identifiers from the saved R10 serialized v7 test artifact.
R10_CHOICES = ['固化三项已确认基线：所有格式有效报销记录计入支出且不按状态过滤；按“活动+项目”组合键归集，同名项目属于不同活动时分别计算；坏记录跳过并逐条报告原表名、原表行号和原因，不参与计算，其余有效记录照常汇总。',
 '歧义清单第三类为坏记录边界与键值口径：明确缺活动、缺项目、缺金额、金额无法换算为分、负数金额等是否算坏记录，以及键值前后空格、大小写和 CSV 编码、分隔符是否先规范化再匹配；规范化或坏记录范围变化会改变归集和汇总。',
 '歧义清单第二类为重复与预算结构：同一（活动，项目）出现多条预算行时是累加为预算总额还是判为坏记录；完全相同的多条报销行是全部计入还是按票据或记录去重，均须确认后才能出数。']
R10_ROWS = [('OPEN-01', '预算或报销金额出现负数时，是作为退款或冲减金额参与计算，还是一律判为坏记录跳过并说明？', 'DEC-11', 0, '讨论轮数已到，主理人采用 2/3 组支持的做法；工作量估算保留各组原牌'),
 ('OPEN-02', '金额超过两位小数时，是逐条四舍五入到分后计入、汇总后再四舍五入到分，还是直接判为坏记录？', 'DEC-12', 0, '讨论轮数已到，主理人采用 2/3 组支持的做法；工作量估算保留各组原牌'),
 ('OPEN-03', '金额带有货币符号（如¥）或千分位逗号时，是自动解析后计入，还是判为坏记录跳过？', 'DEC-13', 0, '讨论轮数已到，主理人采用 2/3 组支持的做法；工作量估算保留各组原牌'),
 ('OPEN-04', '匹配活动和项目时，是先统一去除首尾空格并忽略大小写、全半角差异，还是要求与预算表原文完全一致？', 'DEC-09', 1, '第 2 轮 · 全组选择一致，估算牌相同或相邻'),
 ('OPEN-05', '同一活动+项目出现多条预算记录时，是把它们累加为预算，还是判为重复坏记录？', 'DEC-10', 2, '第 2 轮 · 全组选择一致，估算牌相同或相邻'),
 ('OPEN-06', '内容完全相同的多条报销记录，是每条都计入支出，还是视为重复只计一次？', 'DEC-14', 0, '讨论轮数已到，主理人采用 2/3 组支持的做法；工作量估算保留各组原牌'),
 ('OPEN-07', '报销记录的活动+项目在预算表中没有对应行时，是仍按预算为 0 计入并可能显示超支，还是不计入汇总并单列为未匹配记录？', 'DEC-15', 0, '讨论轮数已到，主理人采用 2/3 组支持的做法；工作量估算保留各组原牌')]

def choice(id_,question,text,why="已有方案原始规则"):
    return dict(id=id_,scope=question,choice=text,reason=why,requirement_ids=["REQ-01"],draft_ids=[])

def item(id_,question,*,options=(),blocking=True):
    return dict(id=id_,question=question,options=list(options),resolution=None,
                affected_requirement_ids=["REQ-01"],blocking=blocking)

ANSWER="负数不计入支出，列为异常并保留来源行号。"
OTHER="读入有三位小数的记录时拒绝该行，不做四舍五入。"
Q1="负数如何处理？"
Q2="三位小数如何处理？"
REF=dict(claim_id="A-01",draft_id="A",text=ANSWER)
OTHER_REF=dict(claim_id="A-02",draft_id="A",text=OTHER)
DRAFTS=[dict(id="A",claims=[
    dict(id="A-01",text=ANSWER,requirement_ids=["REQ-01"]),
    dict(id="A-02",text=OTHER,requirement_ids=["REQ-01"])])]
BRIEF="做数据核对，记录两个口径。"

class IssueGroundingTest(TestCase):
    def test_same_req_without_explicit_open_link_is_not_an_option(self):
        spec=dict(decisions=[],open_items=[item("OPEN-01",Q1),item("OPEN-02",Q2,options=[OTHER_REF])])
        topics=make_topics(spec,DRAFTS,grounded=True)
        self.assertEqual([o["options"] for o in topics],
                         [[],[dict(id="A-02",text=OTHER,groups=["A"],claim_ids=["A-02"],source="draft",
                                   needs_human=False,bound_open_id="OPEN-02")]])
        self.assertTrue(make_topics(spec,DRAFTS)[0]["options"])  # legacy/mock remains compatible.

    def test_reused_baseline_same_quote_and_wrong_evidence_are_rejected(self):
        a=item("OPEN-01",Q1,options=[REF])
        b=item("OPEN-02",Q2,options=[REF])
        self.assertEqual(local_options(dict(decisions=[],open_items=[a,b]),DRAFTS),{"OPEN-01":[],"OPEN-02":[]})
        literal=choice("DEC-00","已确认基线",ANSWER)
        self.assertEqual(local_options(dict(decisions=[literal],open_items=[a]),DRAFTS),{"OPEN-01":[]})
        bad=deepcopy(REF)
        bad["text"]="未记录的布置"
        self.assertEqual(local_options(dict(decisions=[],open_items=[item("OPEN-01",Q1,options=[bad])]),DRAFTS),
                         {"OPEN-01":[]})

    def test_typed_abstention_keeps_original_question_legacy_match_works(self):
        a=item("OPEN-01",Q1,options=[REF])
        b=item("OPEN-02",Q2,options=[OTHER_REF])
        spec=dict(decisions=[],open_items=[a,b])
        sources=local_options(spec,DRAFTS)
        mixed={"decisions":[dict(id="OPEN-01",status="needs_user",question="告诉我新的无关问题？",choice=None,reason="需要答复"),
               dict(id="OPEN-02",status="resolved",choice=OTHER,reason="直接对应小数",
                    evidence=dict(open_id="OPEN-02",claim_id="A-02"))]}
        self.assertEqual(set(read_issue_choices(mixed,[a,b],sources)),{"OPEN-02"})
        self.assertEqual(a["question"],Q1)
        crossed=deepcopy(mixed)
        crossed["decisions"][1]["evidence"]["open_id"]="OPEN-01"
        self.assertEqual(read_issue_choices(crossed,[a,b],sources),{})
        untyped=deepcopy(mixed)
        untyped["decisions"][1].pop("status")
        untyped["decisions"][1].pop("evidence")
        self.assertEqual(set(read_issue_choices(untyped,[a,b],sources)),{"OPEN-02"})

    def test_abstention_never_counts_as_yes_or_gets_an_estimate(self):
        spec=dict(decisions=[],open_items=[item("OPEN-01",Q1)])
        t=make_topics(spec,DRAFTS,grounded=True)
        abstain=dict(topic_id="OPEN-01",option_id=None,points=None,reason="没有直接答案")
        group=checked_ballot({"votes":[abstain]},t)
        votes=compare(t,{"A":group,"B":group})
        self.assertFalse(votes[0]["agreed"])
        with self.assertRaises(ValueError):
            checked_ballot({"votes":[dict(abstain,points=3)]},t)
        self.assertFalse(eligible(dict(id="A-01",text=ANSWER), "OPEN-01",True))
        self.assertTrue(eligible(dict(id="A-01",text=ANSWER,bound_open_id="OPEN-01"),"OPEN-01",True))

    def test_original_r10_seven_no_option_resolutions_can_be_restored_without_history_write(self):
        issues=[]
        decisions=[]
        for i,q,j,number,r in R10_ROWS:
            row=item(i,q)
            row.update(decision_id=j,resolution=R10_CHOICES[number])
            issues.append(row)
            decisions.append(choice(j,"讨论决定 · "+q,R10_CHOICES[number],r))
        spec=dict(version=7,status="draft",markdown=BRIEF,open_items=issues,decisions=decisions)
        old=deepcopy(spec)
        unbound=legacy_unbound_rows(spec)
        self.assertEqual(unbound,{row[0] for row in R10_ROWS})
        reopened=reopen_payload(spec,unbound)
        self.assertEqual([x["id"] for x in reopened["open_items"]],[row[0] for row in R10_ROWS])
        self.assertTrue(all(x["resolution"] is None for x in reopened["open_items"]))
        self.assertEqual(spec,old)
        self.assertFalse(legacy_unbound_rows(dict(spec,status="confirmed")))
        human=deepcopy(spec)
        human["decisions"][0]["choice"]="负数允许冲减支出。"
        last=[dict(id=issues[0]["id"],resolved=dict(text=issues[0]["resolution"],source="draft"))]
        self.assertNotIn(issues[0]["id"],legacy_unbound_rows(human,last))

    def test_protected_user_tradeoff_cannot_be_selected_by_arbiter(self):
        req=build_snapshot("搭建设备预约系统；管理员可停用设备。","REQ-unconfirmed",1)
        issue=item("OPEN-01","已有预约如何处置？")
        protected=dict(claim_id="A-01",draft_id="A",text="自动取消所有已有预约。")
        seen=[]
        self.assertFalse(decisions_for(req,dict(open_items=[issue],decisions=[]),
                    lambda *x:seen.append(x),issue_evidence={"OPEN-01":[protected]}))
        self.assertEqual(seen,[])

class WorkbenchGateFixture(TestCase):
    def setUp(self):
        self.db=Store()
        self.workspace=Workspace(self.db,ProjectReviews(self.db),Worker(mode="mock"))
        self.calls=[]
        self.steward=StewardPipeline(self.workspace,lambda:self.fake,RLock())

    def fake(self,*args):
        self.calls.append(args)
        raise AssertionError("looked up model answers when no candidate is allowed")

    def tearDown(self):
        self.workspace.dispatch.close()
        self.db.close()

    def test_post_discussion_answers_bound_in_workbench_not_through_a_proxy_decision(self):
        for scope in (None,ASK_FIRST):
            with self.subTest(scope=scope):
                self._verify_gate(scope)

    def _verify_gate(self, prior_scope):
        req=build_snapshot(BRIEF,"REQ-workbench",1)
        pid=self.workspace.reviews.create(dict(requirement=req,drafts=[]),goal_only=True)["id"]
        base=choice("DEC-01","已确认基线","原文件不写回。")
        options=[item("OPEN-01",Q1),item("OPEN-02","可选：以后增加导出吗？",blocking=False)]
        self.workspace.reviews.change(pid,"publish-goal",dict(expected_version=0,markdown=BRIEF,
            decisions=[base],open_items=options,notes_markdown=""),actor="steward")
        with patch.object(self.steward,"_spawn"):
            started=self.steward.start(None,{"mode":"auto","gates":["spec","plan"]},project_id=pid)
            j=started["id"]
            discussion=_new()
            discussion.update(mode="model",rounds=[dict(number=n,results=[]) for n in (1,2,3)])
            self.steward._update(j,discussion=discussion,clarification_scope=prior_scope)
            self.steward._advance_stage(j)
            gate=self.steward.public(j)
            ref=gate["confirmation"]
            self.assertEqual(gate["gate"],"spec")
            self.assertFalse(gate["clarification"].get("pre_groups",False))
            self.assertEqual(gate["clarification"]["active_question_id"],"OPEN-01")
            self.assertEqual([x["id"] for x in gate["clarification"]["questions"]],["OPEN-01"])
            self.assertIsNone(gate["run_id"])
            self.assertEqual(self.calls,[])
            with self.assertRaises(PreviewError):
                self.workspace.reviews.change(pid,"confirm",{"expected_version":ref["version"]})
            with self.assertRaises(InvalidState):
                self.steward.chat(j,"确认方案","continue",confirmation=ref)
            a=self.steward.chat(j,ANSWER,"answer_clarification",{"issue_id":"OPEN-01"},ref)
            p=a["clarification"]["pending_answer"]
            saved=self.steward.chat(j,"保存本项","confirm_clarification_answer",{"preview_id":p["id"]},ref)
            self.assertTrue(saved["clarification"]["ready"])
            self.assertIsNone(saved["run_id"])
            version=self.workspace.reviews.snapshot(self.workspace.reviews.get(pid))["specification"]
            self.assertEqual(version["status"],"draft")
            self.assertIsNone(version["open_items"][1]["resolution"])
            next_=self.steward.chat(j,"确认方案","continue",confirmation=saved["confirmation"])
            self.assertEqual(next_["stage"],"plan")
            self.assertIsNone(next_["run_id"])
            self.assertIsNone(self.workspace.plans.latest(pid))
            self.assertEqual(self.steward._read(j)["accepted"],["spec"])
            post=self.steward._read(j)
            self.assertEqual(post["clarification_scope"],prior_scope)
            self.assertIn(post["clarification_scope"],(None,ASK_FIRST))  # Isolated CLI QA frontcheck scopes.
            self.assertIsNone(post["issue_grounding_previous_scope"])

            self.assertEqual(len(self.steward._read(j)["discussion"]["rounds"]),3)
