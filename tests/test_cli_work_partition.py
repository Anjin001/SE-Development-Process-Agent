"""Isolated R290 replay. No actual provider, project checkout or operator port."""
from copy import deepcopy
import json
from threading import RLock, Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest import TestCase
from unittest.mock import patch

from se_agent.cli_delivery_contract import cli_conditions, cli_contract, cli_plan_conflict
from se_agent.cli_work_partition import alternative_modules, partition_hint
from se_agent.intake import build_snapshot
from se_agent.steward_pipeline import StewardPipeline
from se_agent.store import Store
from se_agent.team_plan import fallback_modules, team_tasks, validate_modules
from se_agent.worker import Worker
from se_agent.workbench import make_server
from se_agent.workspace import ProjectReviews, Workspace

R09 = "我有两份 CSV，一份活动报名，一份实际签到。想要个命令行工具，分别找出这两张表里的重复和异常，再按活动核对报名没到的人和没报名却到了的人。别改原表，拿不准的先问我。"
R09_CHOICES = [
    "用户在命令行同时提供报名表路径和签到表路径运行工具，工具读取两份 CSV 后在终端标准输出打印中文文本报告，不生成或改写任何文件；需要留存报告时由用户自行重定向保存。验收：用样例 CSV 运行后终端出现完整报告，运行前后两份原表内容保持不变。",
    "两份输入按带表头的标准 CSV 读取，能正确处理逗号、转义引号和引号内换行；仅表头名称去除首尾空白后匹配准确的活动和学号两列；缺少所需表头则停止核对，不输出任何部分统计。",
    "工具全程以只读方式打开两份输入，不写回、不修复原表；运行前后校验两份原文件内容是否一致。",
    "剔除异常后，按活动分别比较两张表的学号文本集合，只在相同活动中匹配并保留前导零。",
]
R288_CHOICES = [
    "用户在终端运行命令行工具，并以唯一的 CSV 文件路径参数传入报名表；工具不接受标准输入作为数据入口。",
    "只读打开该文件，在标准输出显示按活动分组的人数及重复报名组。不生成报告文件。运行前后逐字节一致且 SHA-256 不变。",
]
ALT_CHOICES = [
    "用户在命令行同时传入发货清单路径和到仓清单路径，向标准输出给结果；不写入任何文件。",
    "只读打开输入文件并验证必填字段与表头，记录坏行。运行前后原文件内容不变。",
    "核对两份清单数量和批次集合的差异，只比较校验合格的批次。",
]

def fixture(choices=R09_CHOICES):
    req=build_snapshot(R09 if choices is not R288_CHOICES else "做一份 CSV 输入的舆情计数命令行工具。","REQ-fixture",1)
    refs=[r["id"] for r in req["items"]]
    dec=[dict(id=f"DEC-{i+1:02}",scope=f"规则 {i+1}",choice=choice,reason="已确认",requirement_ids=refs,draft_ids=[])
         for i,choice in enumerate(choices)]
    return {"requirement":req,"specification":dict(id="SPEC-fixture",version=1,status="confirmed",open_items=[],decisions=dec)}

def unit(slug, title="示例模块", scope="职责：实现本组业务。验收条件：从公开入口工作。测试用例：提供正常和异常样例。"):
    return dict(slug=slug,title=title,scope=scope,requirement_ids=["REQ-01"],kind="service",inputs_from={},
                file_paths=[f"app/{slug}.py",f"tests/test_{slug}.py"])

def split():
    m=[unit("reader"),unit("reconcile")]
    for module,mode in zip(m,("input","comparison")):
        module["scope"] += "\nCLI-HANDOFF "+mode+" group_key:str, identity:str, source_line:int"
    return {"modules":m}

class CliPartitionContractTests(TestCase):
    def test_pair_keeps_two_real_roles_source_hashes_and_directories(self):
        r=fixture()
        policy=cli_contract(r["specification"])
        self.assertEqual(policy.path_roles,("报名表","签到表"))
        self.assertEqual(policy.inputs,("paired_file_paths",))
        entry,verify=cli_conditions(policy)
        for text in (entry,verify):
            self.assertNotIn("一个位置参数",text)
            self.assertIn("报名表",text)
            self.assertIn("签到表",text)
        self.assertIn("两个",entry)
        self.assertIn("分别",verify)
        self.assertIn("SHA-256",verify)
        self.assertIn("运行目录",verify)
        self.assertFalse(cli_plan_conflict(r["specification"],team_tasks(r,fallback_modules(r["requirement"]["items"]))))

    def test_two_role_paths_allow_either_explicit_positional_or_named_mapping(self):
        r=fixture()
        for command in (
            "使用两个位置参数：第一个报名表路径，第二个签到表路径；不读取标准输入。",
            "通过 --checkin 指定签到表路径，通过 --registered 指定报名表路径；不读取标准输入。",
        ):
            with self.subTest(command=command):
                tasks=team_tasks(r,fallback_modules(r["requirement"]["items"]))
                next(t for t in tasks if t["phase"]=="integration")["completion_condition"]=command
                self.assertFalse(cli_plan_conflict(r["specification"],tasks))

    def test_workbench_public_start_rejects_existing_unsolicited_exe_plan_without_writes(self):
        server=make_server(0,db=":memory:",worker=Worker(mode="mock"))
        loop=Thread(target=server.serve_forever,daemon=True)
        loop.start()
        try:
            r=fixture()
            w=server.workspace
            review=w.reviews.create(dict(requirement=r["requirement"],drafts=[]),goal_only=True)
            pid=review["id"]
            w.reviews.change(pid,"publish-goal",dict(expected_version=0,markdown=r["requirement"]["markdown"],
                decisions=r["specification"]["decisions"],open_items=[],notes_markdown=""),actor="steward")
            review=w.reviews.change(pid,"confirm",{"expected_version":1})
            spec=review["specification"]
            tasks=team_tasks(review,fallback_modules(review["requirement"]["items"]))
            tasks[0]["completion_condition"] += "进入验收时由 SE_AGENT_TEST_EXE 读取候选二进制。"
            # Construct legacy DB state before the current Workbench’s check.
            old=w.database.create_plan(pid,spec,None,1,tasks)
            plan_ref={"id":old["id"],"version":old["version"]}
            link=f"http://127.0.0.1:{server.server_port}"
            payload=json.dumps(dict(mode="manual",plan_ref=plan_ref)).encode()
            with self.assertRaises(HTTPError) as rc:
                urlopen(Request(link+"/workspace/projects/"+pid+"/runs", payload,
                          {"Content-Type":"application/json","Origin":link,"Idempotency-Key":"R290-denied-exe"}),timeout=5)
            body=json.loads(rc.exception.read())
            self.assertEqual(rc.exception.code,409,body)
            self.assertEqual(body["error"]["details"]["failure_code"],"CLI_REPLAN_REQUIRED")
            self.assertEqual(w.database.get_plan(pid,old["id"],old["version"])["plan"],old)
            self.assertIsNone(w.database.db.execute("SELECT id FROM runs WHERE project_id=?",(pid,)).fetchone())
        finally:
            server.shutdown()
            loop.join(timeout=5)
            server.workspace.dispatch.close()
            server.server_close()
            server.workspace.database.close()

    def test_partition_is_confirmed_and_independent_not_every_cli(self):
        r=fixture(ALT_CHOICES)
        c=cli_contract(r["specification"])
        self.assertEqual(c.path_roles,("发货清单","到仓清单"))
        self.assertTrue(partition_hint(r["specification"],c))
        r=fixture(R288_CHOICES)
        self.assertIsNone(partition_hint(r["specification"],cli_contract(r["specification"])))
        self.assertEqual(cli_contract(r["specification"]).inputs,("csv_path",))
        r=fixture(R09_CHOICES[:3])
        self.assertIsNone(partition_hint(r["specification"],cli_contract(r["specification"])))
        r=fixture()
        r["specification"]["status"]="draft"
        self.assertEqual(cli_contract(r["specification"]).path_roles,())
        r=fixture(list(R09_CHOICES)+["第二份数据也必须通过标准输入读入。"])
        self.assertEqual(cli_contract(r["specification"]).path_roles,())
        r=fixture(["不要在命令行同时提供报名表路径和签到表路径。"])
        self.assertEqual(cli_contract(r["specification"]).path_roles,())

    def test_old_exe_hook_or_missing_each_input_is_not_admitted_but_confirmed_exe_is_not_changed(self):
        def mutate(review):
            tasks=team_tasks(review,fallback_modules(review["requirement"]["items"]))
            tasks[0]["completion_condition"] += "打包为 Windows EXE 时从 SE_AGENT_TEST_EXE 取二进制。"
            return tasks
        r=fixture()
        self.assertIn("EXE",cli_plan_conflict(r["specification"],mutate(r)))
        r=fixture(list(R09_CHOICES)+["本轮另行打包为 Windows EXE。"])
        self.assertTrue(cli_contract(r["specification"]).windows_exe)
        self.assertFalse(cli_plan_conflict(r["specification"],mutate(r)))
        r=fixture()
        tasks=team_tasks(r,fallback_modules(r["requirement"]["items"]))
        check=next(t for t in tasks if t["phase"]=="verification")
        check["completion_condition"]=check["completion_condition"].replace("签到表","另一份")
        self.assertIn("两个输入角色",cli_plan_conflict(r["specification"],tasks))
        check["completion_condition"]+=" 签到表。"
        check["completion_condition"]=check["completion_condition"].replace("SHA-256","摘要")
        self.assertIn("SHA-256",cli_plan_conflict(r["specification"],tasks))
        tasks=team_tasks(r,fallback_modules(r["requirement"]["items"]))
        check=next(t for t in tasks if t["phase"]=="verification")
        baseline=check["completion_condition"]
        check["completion_condition"]=baseline.replace("分别对比","合并比较")
        self.assertIn("合并摘要",cli_plan_conflict(r["specification"],tasks))
        check["completion_condition"]=baseline.replace("两个输入所在目录及运行目录","运行目录")
        self.assertIn("输入所在目录",cli_plan_conflict(r["specification"],tasks))

    def test_reject_duplicate_owners_serial_or_test_only_proposals(self):
        r=fixture()
        c=cli_contract(r["specification"])
        evaluate=lambda raw:alternative_modules(raw,lambda m:validate_modules(m,r["requirement"]["items"],1,cli=True),
                                               partition_hint(r["specification"],c))
        self.assertEqual(len(evaluate(split())),2)
        for key in ["duplicate","serial","test_only","untyped","different_shape","wrong_owner","injected","ambiguous_marker"]:
            candidate=split()
            if key=="duplicate": candidate["modules"][1]["file_paths"][0]="app/reader.py"
            if key=="serial": candidate["modules"][1]["inputs_from"]={"reader":"调用输入模块"}
            if key=="test_only": candidate["modules"][1]["file_paths"]=["tests/test_reconcile.py"]
            if key=="untyped": candidate["modules"][1]["scope"]=unit("reconcile")["scope"]
            if key=="different_shape":
                candidate["modules"][1]["scope"]=candidate["modules"][1]["scope"].replace("source_line:int","source_line:str")
            if key=="wrong_owner":
                candidate["modules"][1]["scope"]=candidate["modules"][1]["scope"].replace("comparison ","input ")
            if key=="injected":
                candidate["modules"][1]["scope"] += ", command:exec"
            if key=="ambiguous_marker":
                candidate["modules"][1]["scope"] += "\nCLI-HANDOFF comparison group_key:str, identity:str, source_line:int"
            with self.subTest(key=key),self.assertRaises(ValueError):
                evaluate(candidate)

class CliPartitionPlanningEntryTests(TestCase):
    def setUp(self):
        self.db=Store()
        self.workspace=Workspace(self.db,ProjectReviews(self.db),Worker(mode="mock"))
        self.steward=StewardPipeline(self.workspace,lambda:self.agent,RLock())
        self.calls=[]
        self.agent=None

    def tearDown(self):
        self.workspace.dispatch.close()
        self.db.close()

    def prepare(self, review, alternative, *, parallel=0):
        def fake(stage, context):
            self.assertEqual(stage,"steward_plan")
            self.calls.append(deepcopy(context))
            return {"modules":[unit("checker")]} if len(self.calls)==1 else alternative
        self.agent=fake
        document=review["requirement"]["markdown"]
        pid=self.workspace.reviews.create(dict(requirement=review["requirement"],drafts=[]),goal_only=True)["id"]
        self.workspace.reviews.change(pid,"publish-goal",dict(expected_version=0,markdown=document,
            decisions=review["specification"]["decisions"],open_items=[],notes_markdown=""),actor="steward")
        self.workspace.reviews.change(pid,"confirm",{"expected_version":1})
        with patch.object(self.steward,"_spawn"):
            start=self.steward.start(None,{"mode":"mock","gates":["plan"],"parallel":parallel},project_id=pid)
            self.steward._advance_stage(start["id"])
            self.steward._advance_stage(start["id"])
        job=self.steward.public(start["id"])
        self.assertEqual((job["gate"],job["run_id"]),("plan",None))
        return self.workspace.plans.latest(pid)["plan"],job

    def test_real_steward_entry_tries_once_then_preserves_review_gate(self):
        plan,job=self.prepare(fixture(),split())
        self.assertEqual(len(self.calls),2)
        self.assertIn("cli_work_partition",self.calls[0])
        self.assertIn("CLI-HANDOFF",self.calls[1]["review_feedback"])
        dev=[x for x in plan["tasks"] if x["phase"]=="development"]
        integ=next(x for x in plan["tasks"] if x["phase"]=="integration")
        verify=next(x for x in plan["tasks"] if x["phase"]=="verification")
        self.assertEqual([x["write_paths"] for x in dev],[unit("reader")["file_paths"],unit("reconcile")["file_paths"]])
        self.assertEqual([x["depends_on"] for x in dev],[[],[]])
        self.assertEqual(integ["depends_on"],[x["id"] for x in dev])
        self.assertEqual(verify["depends_on"],[integ["id"]])
        self.assertIn("group_key: str",dev[0]["completion_condition"])
        self.assertIn("不打开文件",dev[1]["completion_condition"])
        self.assertTrue(all("CLI-HANDOFF" not in t["completion_condition"] for t in dev))
        self.assertEqual(plan["max_parallel"],2)
        self.assertNotIn("plan",self.steward._read(job["id"])["accepted"])

    def test_one_honest_owner_if_no_bounded_split_and_no_retry_for_single_file_or_serial(self):
        for r,count,parallel in ((fixture(),2,0),(fixture(R288_CHOICES),1,0),(fixture(),1,1)):
            self.calls=[]
            plan,job=self.prepare(r,{"modules":[unit("checker")]},parallel=parallel)
            self.assertEqual(len(self.calls),count)
            self.assertEqual(sum(t["phase"]=="development" for t in plan["tasks"]),1)
            if count==2:
                self.assertTrue(any("保留一个责任人" in e["title"] for e in job["events"]))
