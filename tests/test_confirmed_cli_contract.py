"""CLI contract regressions for the actual CSV return-to-spec shape."""
from copy import deepcopy
from threading import RLock
from unittest import TestCase
from unittest.mock import patch

from se_agent.cli_delivery_contract import cli_conditions, cli_contract, cli_plan_conflict
from se_agent.contracts import InvalidState
from se_agent.intake import build_snapshot
from se_agent.steward_pipeline import StewardPipeline
from se_agent.store import Store
from se_agent.team_plan import fallback_modules, team_tasks, validate_modules
from se_agent.worker import Worker
from se_agent.workspace import ProjectReviews, Workspace


TEXT = "社团的报名表经常有人重复填，我想要个命令行小工具，输入一份 CSV 看哪些是重复报名，并按活动看看人数。别修改原表。"
V6 = ("用户在终端运行命令行工具并传入一份 CSV 文件路径；工具只读打开该文件，默认在终端直接显示按活动分组的"
      "去重报名人数和重复报名组（含原表行号）。本轮不生成、保存或提供下载报告文件，原表保持原样。")
V8 = ("用户在终端运行命令行工具，并以唯一的 CSV 文件路径参数传入报名表；工具不接受标准输入作为数据入口，"
      "也不从其他来源读取报名数据。工具以只读方式打开该文件，仅在标准输出（终端）中直接显示按活动分组的去重报名人数，"
      "以及包含原表行号的重复报名组；本轮不生成、保存或提供下载任何报告文件或其他输出文件。")
READONLY = ("工具仅以只读方式打开输入 CSV，不写回、不覆盖，也不在输入文件旁生成替换文件。"
            "验收时以实际读取的文件为准，运行前后逐字节一致且 SHA-256 与文件大小不变。")
ROWS = ("活动或学号为空或可定位到原表行号的格式不合规记录，均跳过并单独列为异常，标明原表行号，不计入人数和重复组。"
        "整体解码失败时不输出部分统计。")


def fixture(choice=V6, extra=True):
    req = build_snapshot(TEXT,"REQ-fixture",1)
    refs = [r["id"] for r in req["items"]]
    s = {"id":"SPEC-fixture", "version":1, "status":"confirmed", "open_items":[], "decisions":[
        dict(id=f"DEC-{i+1:02}", scope=x, choice=y, reason="明确确认", requirement_ids=refs, draft_ids=[])
        for i,(x,y) in enumerate([("交付形态",choice)] + ([("原表只读保护",READONLY),("坏行处理",ROWS)] if extra else []))]}
    return {"requirement":req,"specification":s}


def stale_tasks(review):
    tasks = team_tasks(review,fallback_modules(review["requirement"]["items"]))
    next(t for t in tasks if t["phase"]=="integration")["completion_condition"] = (
        "通过参数或标准输入执行业务，将结果写到标准输出或约定文件，错误输入返回非零退出码。")
    next(t for t in tasks if t["phase"]=="verification")["completion_condition"] = (
        "用 unittest 以子进程运行 python -m app.cli，检查有效示例的输出、错误参数的退出码和要求的输出文件。")
    return tasks


class CliContractTests(TestCase):
    def test_v6_and_v8_order_use_identical_exact_input_and_no_extra_io(self):
        for choice in V6,V8:
            with self.subTest(choice=choice):
                r=fixture(choice)
                c=cli_contract(r["specification"])
                self.assertEqual((c.inputs,c.outputs),(("csv_path",),("stdout",)))
                self.assertTrue(c.forbid_output_files)
                self.assertEqual(c.forbid_stdin,choice==V8)
                for task in team_tasks(r,fallback_modules(r["requirement"]["items"])):
                    assert "stdout或" not in task["completion_condition"]
                entry,check=cli_conditions(c)
                self.assertIn("一个位置参数：CSV 文件路径",entry)
                self.assertIn("不读取标准输入",entry)
                self.assertIn("不生成、保存或下载报告文件",entry)
                for token in ("stdout","SHA-256","文件大小","目录清单","坏行","原表行号","不输出部分统计"):
                    self.assertIn(token,check)

    def test_true_stdin_and_file_output_and_explicit_no_help_still_supported(self):
        s=fixture("无参数启动，从标准输入读取一行；将统计结果写入报告文件。不提供 --help。",extra=False)
        c=cli_contract(s["specification"])
        self.assertEqual((c.inputs,c.outputs),(("stdin",),("file",)))
        self.assertTrue(c.deny_help)
        entry,check=cli_conditions(c)
        self.assertIn("标准输入",entry)
        self.assertNotIn("不读取标准输入",entry)
        self.assertIn("确认规格规定的输出文件",entry)
        self.assertNotIn("SHA-256",check)
        e=next(t for t in team_tasks(s,fallback_modules(s["requirement"]["items"])) if t["phase"]=="integration")
        self.assertNotIn("cli_help",e["outputs"][0]["validation"]["checks"])

    def test_not_using_unapproved_reasons_and_drafts_or_unknown_defaults(self):
        r=fixture("交付命令行工具。",extra=False)
        s=r["specification"]
        s["decisions"][0]["reason"]="建议从标准输入读取或输出报告文件，不提供 --help。"
        self.assertFalse(cli_contract(s).context())
        entry,check=cli_conditions(cli_contract(s))
        self.assertNotIn("或标准输入",entry)
        self.assertNotIn("要求的输出文件",check)
        self.assertFalse(cli_contract(dict(fixture()["specification"],status="draft")).context())

    def test_confirmed_argv_and_stdout_generic_not_csv_or_implicit_external_output(self):
        s=fixture("通过命令行位置参数传入数字，并将结果写到 stdout。",extra=False)["specification"]
        c=cli_contract(s)
        self.assertEqual((c.inputs,c.outputs),(("argv",),("stdout",)))
        self.assertFalse(c.forbid_output_files)
        self.assertNotIn("CSV",cli_conditions(c)[0])

    def test_scoped_expected_output_full_module_preserved_two_real_owners(self):
        r=fixture()
        req=r["requirement"]["items"]
        ids=[x["id"] for x in req]
        longscope=("职责文档："+"验收条件只使用公开接口。"*65+"终端错误语义和坏行校验。")
        parse=dict(slug="parse_csv",title="解析 CSV",scope=longscope,requirement_ids=ids,
                   kind="service",file_paths=["app/parse_csv.py","tests/test_parse_csv.py"])
        agg=dict(slug="aggregate",title="聚合",scope="用约定的 Row 样例独立测试按活动人数。",
                 requirement_ids=ids,kind="service",file_paths=["app/analysis.py","tests/test_analysis.py"])
        plan=team_tasks(r,validate_modules([parse,agg],req,1,cli=True))
        self.assertEqual([t["write_paths"] for t in plan[:2]],[parse["file_paths"],agg["file_paths"]])
        self.assertIn("终端错误语义和坏行校验",plan[0]["completion_condition"])
        self.assertEqual(plan[2]["depends_on"],["T1","T2"])
        self.assertEqual((plan[0]["depends_on"],plan[1]["depends_on"]),([],[]))
        for path in ("app/parse_csv.py","app/cli.py","tests/test_cli.py","web/unrelated.html","tests/test_not_python.mjs"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                validate_modules([parse,dict(agg,file_paths=[path,"tests/test_analysis.py"])],req,1,cli=True)

    def test_incompatible_baseline_and_missing_independent_evidence_are_not_admitted(self):
        r=fixture(V8)
        self.assertTrue(cli_plan_conflict(r["specification"],stale_tasks(r)))
        fresh=team_tasks(r,fallback_modules(r["requirement"]["items"]))
        self.assertFalse(cli_plan_conflict(r["specification"],fresh))
        check=next(t for t in fresh if t["phase"]=="verification")
        check["completion_condition"]=check["completion_condition"].replace("SHA-256","摘要")
        self.assertIn("SHA-256",cli_plan_conflict(r["specification"],fresh))
        fresh=team_tasks(r,fallback_modules(r["requirement"]["items"]))
        entry=next(t for t in fresh if t["phase"]=="integration")
        entry["completion_condition"] += "另外允许从 stdin 读取第二份 CSV。"
        self.assertIn("标准输入",cli_plan_conflict(r["specification"],fresh))
        fresh=team_tasks(r,fallback_modules(r["requirement"]["items"]))
        entry=next(t for t in fresh if t["phase"]=="integration")
        entry["completion_condition"] += "同时生成 report.csv。"
        self.assertIn("输出文件",cli_plan_conflict(r["specification"],fresh))


class CliWorkflowContractTests(TestCase):
    def setUp(self):
        self.db=Store()
        self.workspace=Workspace(self.db,ProjectReviews(self.db),Worker(mode="mock"))
        self.steward=StewardPipeline(self.workspace,lambda:None,RLock())

    def tearDown(self):
        self.workspace.dispatch.close()
        self.db.close()

    def test_returned_and_checkpoint_legacy_plans_are_rebuilt_without_mutating_history(self):
        for source in ("returned","checkpoint"):
            with self.subTest(source=source):
                r=fixture(V8)
                text=r["requirement"]["markdown"]
                pid=self.workspace.reviews.create(dict(requirement=r["requirement"],drafts=[]),goal_only=True)["id"]
                self.workspace.reviews.change(pid,"publish-goal",
                    dict(expected_version=0,markdown=text,decisions=r["specification"]["decisions"],open_items=[],notes_markdown=""),
                    actor="steward")
                current=self.workspace.reviews.change(pid,"confirm",{"expected_version":1})
                baseline=self.workspace.plans.generate(current,1)["plan"]
                stale=self.db.create_plan(pid,current["specification"],None,1,stale_tasks(current),plan_id=baseline["id"])
                with self.assertRaises(InvalidState):
                    self.workspace.plans.require_compatible_tasks(current,stale["tasks"])
                with patch.object(self.steward,"_spawn"):
                    job=self.steward.start(None,{"mode":"mock","gates":["plan"]},project_id=pid)
                    if source=="returned":
                        self.steward._update(job["id"],returned_plan=dict(spec_version=0,tasks=stale["tasks"],max_parallel=1))
                    else:
                        self.steward._update(job["id"],plan_checkpoint=dict(spec_version=1,tasks=stale["tasks"],feedback=""))
                    self.steward._advance_stage(job["id"])
                    self.steward._advance_stage(job["id"])
                final=self.steward.public(job["id"])
                self.assertEqual((final["gate"],final["run_id"]),("plan",None))
                self.assertEqual(self.db.get_plan(pid,stale["id"],stale["version"])["plan"],stale)
                proposed=self.workspace.plans.latest(pid)["plan"]
                self.assertNotEqual((proposed["id"],proposed["version"]),(stale["id"],stale["version"]))
                self.assertFalse(cli_plan_conflict(current["specification"],proposed["tasks"]))
                suffix="不沿用" if source=="returned" else "检查点不兼容"
                self.assertTrue(any(suffix in e["title"] for e in final["events"]))
