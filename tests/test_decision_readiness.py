"""R281: a request to ask before building cannot become a resolved business rule."""
from unittest import TestCase
from unittest.mock import patch

from se_agent.contracts import InvalidState
from se_agent.decision_readiness import require_ready_decisions, unresolved_decisions, unresolved_rule
from se_agent.intake import build_snapshot
from se_agent.planning_poker import checked_recommendations, make_topics
from se_agent.steward_pipeline import decisions_for, sync_revised_resolutions
from se_agent.store import Store
from se_agent.synthesis_preview import PreviewError, PreviewStore
from test_plan_validation import example_plan, example_spec

PROCEDURE=(
    "编码前先向用户确认界面语言、两间会议室的显示名称、可预约时间范围及是否允许跨天；"
    "未确认前不开始实现，以默认假设仅在用户明确授权时使用。"
)

def rule(id_,scope,choice=PROCEDURE):
    return dict(id=id_,scope=scope,choice=choice,reason="已记录",requirement_ids=["REQ-01"], draft_ids=[])


class DecisionReadinessTest(TestCase):
    def test_real_observed_placeholders_link_to_precise_issues(self):
        decisions=[rule("DEC-11","房间名称"),rule("DEC-12","取消确认"),rule("DEC-14","开放时间")]
        issues=[{"id":k,"decision_id":d["id"]} for k,d in zip(["OPEN-07","OPEN-01","OPEN-05"],decisions)]
        spec={"version":8,"decisions":decisions,"open_items":issues}
        findings=unresolved_decisions(spec)
        self.assertEqual([(x["decision_id"],x["open_item_ids"]) for x in findings],
                         [("DEC-11",["OPEN-07"]),("DEC-12",["OPEN-01"]),("DEC-14",["OPEN-05"])])
        self.assertTrue(all(row["duplicate"] for row in findings))
        with self.assertRaises(InvalidState) as blocked:
            require_ready_decisions(spec)
        self.assertEqual(blocked.exception.details["failure_code"],"SPEC_UNRESOLVED_DECISIONS")

    def test_preserves_optional_backlog_runtime_user_confirmation_and_exact_human_rules(self):
        choices=["本期不做数据导出，后续再确认导出格式。",
                 "用户点击取消后先显示确认框；没有确认前不执行取消。",
                 "命令执行前向用户确认删除，得到确认才删除，否则不写入。",
                 "可以取消任意一条已有预约，成功取消后立即释放时段。",
                 "原记录待确认状态展示在首页；首页刷新后恢复状态。",
                 "编码前先向用户确认配色；未回复时默认使用系统主题。",
                 "只存本地浏览器，不多端共享。"]
        spec={"version":9,"decisions":[rule("DEC-"+str(i),str(i),x) for i,x in enumerate(choices+choices[-1:])]}
        self.assertEqual(unresolved_decisions(spec),[])
        require_ready_decisions(spec)
        self.assertTrue(unresolved_rule("待用户确认"))
        self.assertTrue(unresolved_rule("实施前请业务方澄清具体数据来源"))
        self.assertFalse(unresolved_rule("预约未确认"))

    def test_loose_filler_only_blocks_when_reused_as_different_answers(self):
        one=rule("DEC-01","开始时间","以实际情况为准")
        two=rule("DEC-02","数据来源","以实际情况为准。")
        self.assertEqual(unresolved_decisions({"decisions":[one]}),[])
        self.assertEqual(len(unresolved_decisions({"decisions":[one,two]})),2)

    def test_draft_options_and_moderator_cannot_promote_process_into_a_rule(self):
        source=dict(claim_id="A-01",draft_id="A",text=PROCEDURE)
        drafts=[dict(id="A",claims=[dict(id="A-01",text=PROCEDURE,requirement_ids=["REQ-01"])]),
                dict(id="B",claims=[dict(id="B-01",text="取消前显示二次确认框。",requirement_ids=["REQ-01"])])]
        issue=dict(id="OPEN-01",question="取消方式？",blocking=True,affected_requirement_ids=["REQ-01"],
                   resolution=None,options=[source,source])
        topics=make_topics({"open_items":[issue]},drafts)
        self.assertEqual([x["id"] for x in topics[0]["options"]],["B-01"])
        recommendation=checked_recommendations({"recommendations":[dict(topic_id="OPEN-01",summary="已有不同意见",
            proposal=dict(text=PROCEDURE,source_option_ids=["B-01"]))]},[dict(topics[0],agreed=False)])
        self.assertIsNone(recommendation["OPEN-01"]["option"])

    def test_model_cannot_close_issue_by_repeating_the_hold(self):
        issue=dict(id="OPEN-01",question="取消前怎样确认？",affected_requirement_ids=["REQ-01"],resolution=None)
        called=[]
        def model(stage,ctx):
            called.append(dict(ctx))
            return {"decisions":[dict(id="OPEN-01",choice=PROCEDURE,reason="需要人工")]}
        with self.assertRaises(InvalidState) as blocked:
            decisions_for({"items":[]},{"open_items":[issue],"decisions":[]},model)
        self.assertEqual(blocked.exception.details["open_item_ids"],["OPEN-01"])
        self.assertEqual(len(called),2)
        self.assertIn("OPEN-01",called[-1]["validation"])

    def test_draft_can_be_inspected_but_not_confirmed_until_actual_linked_rule_is_written(self):
        preview=PreviewStore()
        req=build_snapshot("# 借阅\n- 实现离线借阅页面。","REQ",1)
        pid=preview.create({"requirement":req,"drafts":[]},goal_only=True)["id"]
        issue=dict(id="OPEN-01",question="是否二次确认？",affected_requirement_ids=["REQ-01"],blocking=True,
                   resolution=PROCEDURE,decision_id="DEC-01")
        old=preview.change(pid,"publish-goal",{"markdown":req["markdown"],"decisions":[rule("DEC-01","取消确认")],
              "expected_version":0,"open_items":[issue]})
        self.assertTrue(any(x["code"]=="SPEC_UNRESOLVED_DECISIONS" for x in old["findings"]))
        with self.assertRaises(PreviewError):
            preview.change(pid,"confirm",{"expected_version":1})
        self.assertEqual(preview.snapshot(preview.get(pid))["specification"]["status"],"draft")
        replacement=[rule("DEC-01","取消确认","点击取消后打开二次确认框，确认才取消。")]
        updated=sync_revised_resolutions(old["specification"],replacement)
        preview.change(pid,"save",{"markdown":req["markdown"],"decisions":replacement,
                  "expected_version":1,"open_items":updated})
        done=preview.change(pid,"confirm",{"expected_version":2})
        self.assertEqual(done["specification"]["status"],"confirmed")
        self.assertEqual(done["specification"]["open_items"][0]["resolution"],replacement[0]["choice"])
        self.assertEqual(preview.version(pid,done["specification"]["id"],1)["decisions"][0]["choice"],PROCEDURE)

    def test_imported_old_confirmed_spec_and_old_plan_do_not_open_work(self):
        db=Store()
        try:
            pid="decision-readiness"
            db.create_project(pid)
            spec=example_spec()
            spec["decisions"][0]["choice"]=PROCEDURE
            db.save_spec(pid,spec)
            plan=example_plan()
            with self.assertRaises(InvalidState):
                db.create_plan(pid,spec,None,2,plan["tasks"])
            # Construct a frozen historical case made before the guard existed.
            with patch("se_agent.store.require_ready_decisions"):
                old=db.create_plan(pid,spec,None,2,plan["tasks"])
            with self.assertRaises(InvalidState) as exc:
                db.create_run(pid,old["id"],old["version"])
            self.assertEqual(exc.exception.details["failure_code"],"SPEC_UNRESOLVED_DECISIONS")
            self.assertIsNone(db.db.execute("SELECT id FROM runs WHERE project_id=?",(pid,)).fetchone())
        finally:
            db.close()
