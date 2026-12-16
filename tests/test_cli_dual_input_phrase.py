"""Natural two-CSV product wording without inventing invocation syntax."""
from copy import deepcopy
import json
from unittest import TestCase

from se_agent.cli_delivery_contract import cli_conditions, cli_contract, cli_plan_conflict
from se_agent.cli_invocation import paired_cli_invocation_issue, paired_cli_review_context
from se_agent.intake import build_snapshot
from se_agent.project_profile import planning_profile_requirement, project_profile
from se_agent.team_plan import fallback_modules, team_tasks


R10_OPENING = ("交付只读命令行工具：用户在终端运行命令并传入预算 CSV 和报销 CSV，"
               "查看按活动汇总的预算、报销、余额及按“活动+项目”列出的超支清单，并查看坏记录说明。"
               "结果直接显示在终端；工具本身不生成、下载或保存结果数据文件，也不改写、重命名或覆盖两张原表；"
               "最终交付物是命令行程序本身。")
R10_FATAL = ("不符合经确认的金额或键值规则，以及活动、项目或金额为空的记录，判为坏记录且不参与任何汇总；"
             "其余有效记录照常汇总。每条坏记录必须说明原表文件名、原表物理行号（含表头，从 1 开始；多行记录取起始行）、"
             "原因、涉及字段和原值，让用户能直接定位原表。若整张表无法读取或缺少活动、项目、金额等必需列，"
             "则报告文件级错误并停止，不输出不完整汇总。")
R10_LOCATED = "坏记录跳过并告诉我是哪张原表、原表行号和原因。其余有效记录照常汇总，坏记录不参与计算。"


def spec(*choices, confirmed=True, reason="", markdown=""):
    return dict(id="SPEC-dual", version=8, status="confirmed" if confirmed else "draft", markdown=markdown, open_items=[],
                decisions=[dict(id=f"DEC-{index:02}", choice=choice, reason=reason, draft_ids=[],
                                requirement_ids=["REQ-01"])
                           for index,choice in enumerate(choices,1)])


def plan(s):
    req=build_snapshot("我想要两份 CSV 输入的命令行工具，只读处理并查看结果。","REQ-fixture",1)
    return team_tasks(dict(requirement=req,specification=s), fallback_modules(req["items"]))


class NaturalDualIoTests(TestCase):
    def test_exact_v8_choices_bind_roles_terminal_no_outputs_and_file_level_failure(self):
        s=spec(R10_OPENING, R10_FATAL, R10_LOCATED)
        prior=deepcopy(s)
        c=cli_contract(s)
        self.assertEqual(c.path_roles,("预算","报销"))
        self.assertEqual(c.inputs,("paired_file_paths",))
        self.assertEqual(c.outputs,("stdout",))
        self.assertTrue(c.forbid_output_files and c.readonly_source and c.bad_row_warning and c.no_partial_on_failure)
        self.assertTrue(c.unchanged_directory)
        self.assertFalse(c.hash_source or c.forbid_stdin)
        context=paired_cli_review_context(s)
        self.assertEqual(context["roles"],["预算","报销"])
        self.assertEqual(context["required_role_order"],[])
        self.assertEqual(context["required_named_options"],{})
        self.assertFalse(context["encoding_selection_required"])
        for phrase in ("不输出部分统计", "不提供 stdin", "实际 stdout", "「预算」与「报销」", "目录"):
            self.assertIn(phrase,cli_conditions(c)[1])
        self.assertIn("不生成、保存",cli_conditions(c)[0])
        self.assertEqual(s,prior)

    def test_planner_selects_exact_invocation_later_and_retains_distinct_failure_assertion(self):
        s=spec(R10_OPENING, R10_FATAL, R10_LOCATED)
        for shape in (
            {"positions":["报销","预算"],"options":{},"encoding":{}},
            {"positions":[],"options":{"预算":"--baseline","报销":"--entered"},"encoding":{}},
        ):
            with self.subTest(shape=shape):
                rows=plan(s)
                self.assertFalse(cli_plan_conflict(s,rows))
                self.assertTrue(paired_cli_invocation_issue(s,rows))
                line=json.dumps(shape,ensure_ascii=False)
                entry=next(t for t in rows if t["phase"]=="integration")
                verify=next(t for t in rows if t["phase"]=="verification")
                entry["completion_condition"]+="\nCLI-INVOCATION "+line
                verify["completion_condition"]+=("\nCLI-INVOCATION "+line+"\nCLI-HELP "+line+
                    "\n断言 python -m app.cli --help 的实际 stdout 含约定的角色、顺序或标志。")
                self.assertFalse(paired_cli_invocation_issue(s,rows))
                self.assertFalse(cli_plan_conflict(s,rows))
                verify["completion_condition"]=verify["completion_condition"].replace("不输出部分统计","输出部分统计")
                self.assertIn("不完整汇总",cli_plan_conflict(s,rows))

    def test_draft_reason_scope_questions_examples_denial_alternatives_and_third_path_are_not_two_roles(self):
        cases=[
            spec(R10_OPENING,confirmed=False),
            spec("只看结果，不指定读取入口。",reason=R10_OPENING,markdown=R10_OPENING),
            spec("示例：用户在终端运行命令并传入入库 CSV 和出库 CSV。"),
            spec("备选做法：用户在终端传入入库 CSV 和出库 CSV。"),
            spec("用户在终端传入入库 CSV 和出库 CSV？"),
            spec("不要在终端运行命令并传入入库 CSV 和出库 CSV。"),
            spec("交付只读工具：不在终端传入入库 CSV 和出库 CSV。"),
            spec("用户在终端运行命令并传入入库 CSV 或出库 CSV。"),
            spec("用户在终端传入入库 CSV 和入库 CSV。"),
            spec("用户在终端传入入库 CSV 和出库 CSV、盘点 CSV。"),
            spec("用户在终端传入入库 CSV 和出库 CSV，另须提供盘点 CSV。"),
            spec("用户在终端传入入库 CSV 和出库 CSV。","另外提供盘点 CSV。"),
            spec("用户在终端传入入库 CSV 和出库 CSV。","用户在终端传入入库 CSV 和盘点 CSV。"),
            spec("用户在终端查看入库 CSV 和出库 CSV 的统计。"),
            spec("用户在终端传入入库 CSV 和出库 CSV。","同时从标准输入读取额外数据。"),
        ]
        for source in cases:
            with self.subTest(source=source):
                self.assertFalse(cli_contract(source).path_roles)
                self.assertIsNone(paired_cli_review_context(source))

    def test_positive_file_stdin_and_backend_are_not_reinterpreted(self):
        real=spec("用命令行从标准输入读取明细。结果直接显示在控制台，同时保存结果数据文件。")
        c=cli_contract(real)
        self.assertEqual(c.inputs,("stdin",))
        self.assertEqual(c.outputs,("stdout","file"))
        self.assertFalse(c.forbid_output_files)
        actual=spec("通过 HTTP API 向服务提交两个 CSV，在浏览器查看结果。需要长期运行服务和数据库。")
        self.assertFalse(cli_contract(actual).path_roles)
        req={"markdown":"部署 HTTP 后端 API，持久化数据库和健康检查。"}
        self.assertIn(project_profile(planning_profile_requirement(req,actual)),("service","web"))
        s=spec("结果不显示在终端。把统计保存为结果数据文件。")
        self.assertEqual(cli_contract(s).outputs,("file",))

    def test_non_budget_typed_roles_and_legacy_controls(self):
        typed=spec("用户在终端执行程序并传入采购 CSV 与到货 CSV。结果显示在控制台。")
        c=cli_contract(typed)
        self.assertEqual((c.path_roles,c.outputs),(("采购","到货"),("stdout",)))
        r09=spec("在命令行同时提供报名表路径和签到表路径；在标准输出显示结果。"
                 "两份编码由用户显式指定。"
                 "只支持两个位置参数，报名表路径在前、签到表路径在后。")
        context=paired_cli_review_context(r09)
        self.assertEqual(context["required_role_order"],["报名表","签到表"])
        self.assertTrue(context["encoding_selection_required"])
        one=spec("以唯一的 CSV 文件路径参数传入，结果写到标准输出，不接受标准输入。")
        c=cli_contract(one)
        self.assertEqual((c.inputs,c.outputs),(("csv_path",),("stdout",)))
        self.assertIsNone(paired_cli_review_context(one))
