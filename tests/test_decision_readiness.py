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
# Exact R09 synthetic business choices: v8 legacy issue, v9 workbench-saved replacements.
# Source Markdown SHA256: v8 7f4fdbb594ef70f8f0df84598dfc1948ec26532143a8df12d8dc37fed195744c,
# v9 6a1a17505d67253e5bdeced5a8f5652ed5e3286ae58e0347dd5a834862d67ebe.
R09_OLD_CHOICES = ['待确认问题（确认前不实现推断规则）：真实列名、是否允许别名或重复表头、哪些字段为必要字段及各字段合法格式；空白是否按 Unicode '
 '空白（含全角空格、制表符、不换行空格）判定，以及仅首尾有空白的非空值是否必须原样保留；行号指 CSV 记录序号还是含表头的物理行号、多行引号字段如何定位；CSV '
 '编码、分隔符及无表头文件的处理；学号是否有长度或字符格式要求；输出需要重复明细还是仅计数，以及采用文本还是 CSV。若 CSV 结构损坏或表头无法唯一映射列，只报告文件级错误和起始行并停止处理该表，不猜列名、不修复原文件。',
 '活动或学号非空但首尾带空白时，按原表文本精确比较，不去首尾空白、不转换大小写或数值，学号保留前导零；仅当字段为空或全由空白组成时判为异常。',
 '两张表各自独立查重，两表之间不互为重复。对异常剔除后的正常行按（活动原文列值，学号原文列值）精确分组；不同活动即使学号相同也不重复。组内按原表顺序第一条计为正常记录，其余每条各计 1 条重复，因此组大小为 n 时正常 1 '
 '条、重复 n-1 条；多字段不同但活动与学号相同的记录同样按此规则计为同组重复。该归属与计数方式将在实现前请用户最终确认，若用户改为按某字段优先，仅改变保留记录的标识，不改变总条数。']
R09_FIELDS = [('OPEN-01',
  'DEC-11',
  '两份 CSV 中活动列和学号列的实际列名是否就是“活动”和“学号”，还是其他列名？',
  0,
  '两份 CSV 只用准确的“活动”和“学号”表头，表头名称两端空白可去掉再比较，顺序不限，不猜别名。缺少或重复所需表头时，报文件级错误并停止本次核对，不输出任何部分统计或核对结果。'),
 ('OPEN-02', 'DEC-12', '除活动、学号外，还有哪些列属于缺失即算异常的必要字段？', 0, '只有“活动”和“学号”两列为必填，其他列可有可无、不作为有效性或匹配条件。'),
 ('OPEN-03',
  'DEC-16',
  '活动或学号非空但首尾带空白时，查重和跨表匹配应按原文精确比较，还是去掉首尾空白后比较？',
  1,
  '活动或学号非空但首尾带空白时，按原表文本精确比较，不去首尾空白、不转换大小写或数值，学号保留前导零；仅当字段为空或全由空白组成时判为异常。'),
 ('OPEN-04',
  'DEC-13',
  '学号除不能为空外，是否还有长度或字符格式要求（如仅数字、固定位数）？',
  0,
  '学号按非空文本原样比较，不要求数字、字符类型或固定位数，保留前导零；空值或仅含空白按原异常规则处理。'),
 ('OPEN-05',
  'DEC-14',
  '同一活动同一学号出现多条时，是整组统一视为重复、不指定首条，还是把原表首条算正常、其余各算重复？',
  2,
  '同一张表内、同一活动与学号重复的所有原始记录归为一个重复组，按原表顺序列出各行号，不把首条标为不重复，也不挑一条覆盖其他记录。两表核对时每张表的同一键只算一个人。'),
 ('OPEN-06',
  'DEC-15',
  '只有表头或完全空白的 CSV，应视为正常空表、文件级错误，还是列入待确认？',
  0,
  '有效表头后没有数据行属于合法空表，仍可与另一张合法表参加核对；真正空文件、无表头或不具备有效表头，属于文件级错误，停止本次核对，不输出任何部分统计或核对结果。')]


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

    def test_r09_historical_five_placeholders_are_blocked_and_exact_v9_choices_pass(self):
        decisions=[rule(did,question,R09_OLD_CHOICES[index]) for _,did,question,index,_ in R09_FIELDS]
        items=[dict(id=qid, question=question, blocking=True, affected_requirement_ids=["REQ-01"],
                    decision_id=did, resolution=R09_OLD_CHOICES[index])
               for qid,did,question,index,_ in R09_FIELDS]
        legacy=dict(version=8,decisions=decisions,open_items=items)
        findings={r["decision_id"]:(r["open_item_ids"],r["duplicate"]) for r in unresolved_decisions(legacy)}
        self.assertEqual(findings,{
            "DEC-11":(["OPEN-01"],True),"DEC-12":(["OPEN-02"],True),"DEC-13":(["OPEN-04"],True),
            "DEC-14":(["OPEN-05"],False),"DEC-15":(["OPEN-06"],True),
        })
        with self.assertRaises(InvalidState):
            require_ready_decisions(legacy)
        replacements=[rule(did,question,choice) for _,did,question,_,choice in R09_FIELDS]
        updated=sync_revised_resolutions(legacy,replacements)
        require_ready_decisions(dict(version=9,decisions=replacements,open_items=updated))
        self.assertEqual([x["resolution"] for x in updated],[r["choice"] for r in replacements])
        self.assertEqual([x["resolution"] for x in legacy["open_items"]],[r["choice"] for r in decisions])

    def test_explicit_project_hold_not_runtime_prompt_optional_scope_or_quote(self):
        unresolved=(
            "待人工确认事项（未经确认前不得继续开发）：共享规则。现有日志仍保留。",
            "前台默认显示原件。该报表范围仍需在实施前由需求方最终确认。",
            "此处按候选方案列出示意。上述选项将在开发前请用户再次决定。",
        )
        binding=(
            "页面显示「待确认问题（确认前不实现推断规则）：显示名称」，实际按活动与学号识别。",
            "保留所有原始记录。帮助示例显示“此处并未定案；该规则将在实现前请用户最终确认”。",
            "本期不做这一可选导出，留作下一版。待确认事项（后续可选）：导出格式。",
            "命令运行前请用户最终确认本次删除；不确认就不写入。",
            "本轮首条为保留记录，组内其他记录为重复；非业务强制，用户可在界面改选。",
            "实现前向用户确认配色；若用户未答复，则默认使用系统主题。",
            "说明文档记录“编码前请用户确认；未确认前不开发”，实际程序录入时不需要额外步骤。",
        )
        for choice in unresolved:
            with self.subTest(choice=choice):
                self.assertTrue(unresolved_rule(choice))
        for choice in binding:
            with self.subTest(choice=choice):
                self.assertFalse(unresolved_rule(choice))

    def test_r09_poker_and_moderator_reject_both_actual_unbound_candidate_shapes(self):
        bad=[R09_OLD_CHOICES[i] for i in (0,2)]
        self.assertTrue(all(unresolved_rule(choice) for choice in bad))
        available=[dict(id="A",claims=[dict(id=f"A-0{i}",text=choice,requirement_ids=["REQ-01"])
                                       for i,choice in enumerate(bad,1)]),
                   dict(id="B",claims=[dict(id="B-01",text="符合要求的 CSV 表头后无数据时视为空表。",
                                            requirement_ids=["REQ-01"])])]
        issue=dict(id="OPEN-06",question="仅有表头算空表吗？",blocking=True,
                   affected_requirement_ids=["REQ-01"],resolution=None,
                   options=[dict(claim_id=f"A-0{i}",draft_id="A",text=choice)
                            for i,choice in enumerate(bad,1)])
        topics=make_topics({"open_items":[issue]},available)
        self.assertEqual([o["id"] for o in topics[0]["options"]],["B-01"])
        for choice in bad:
            response={"recommendations":[dict(topic_id="OPEN-06",summary="还需要确认",
                       proposal=dict(text=choice,source_option_ids=["B-01"]))]}
            self.assertIsNone(checked_recommendations(response,
                         [dict(topics[0],agreed=False)])["OPEN-06"]["option"])

    def test_r09_local_preview_does_not_confirm_a_mixed_unapproved_choice(self):
        preview=PreviewStore()
        req=build_snapshot("# 对账\n- 核对两份 CSV，只读原文件。","REQ",1)
        pid=preview.create({"requirement":req,"drafts":[]},goal_only=True)["id"]
        qid,did,question,index,replacement=next(row for row in R09_FIELDS if row[0]=="OPEN-05")
        choice=R09_OLD_CHOICES[index]
        issues=[dict(id=qid,question=question,affected_requirement_ids=["REQ-01"],blocking=True,
                     decision_id=did,resolution=choice)]
        args=dict(markdown=req["markdown"],open_items=issues)
        old=preview.change(pid,"publish-goal",{**args,"decisions":[rule(did,question,choice)],"expected_version":0})
        with self.assertRaises(PreviewError) as error:
            preview.change(pid,"confirm",{"expected_version":1})
        self.assertEqual(error.exception.code,"SPEC_UNRESOLVED_DECISIONS")
        replaced=[rule(did,question,replacement)]
        preview.change(pid,"save",{**args,"decisions":replaced,"expected_version":1,
                      "open_items":sync_revised_resolutions(old["specification"],replaced)})
        saved=preview.change(pid,"confirm",{"expected_version":2})["specification"]
        self.assertEqual((saved["status"],saved["open_items"][0]["resolution"]),("confirmed",replacement))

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
