"""Replanning and local UI models, over real temporary SQLite/Git workspaces."""

import json
import unittest
from pathlib import Path

import test_outcome_flow as flow

from se_agent.contracts import InvalidReference, InvalidState
from se_agent.outcome.changes import amend
from se_agent.outcome.operations import dispatch
from se_agent.studio import documents, portal, reconsider


class Design(unittest.TestCase):
    setUp = flow.RealFlow.setUp
    close_server = flow.RealFlow.close_server
    wait = flow.RealFlow.wait
    begin = flow.RealFlow.begin

    def test_leading_review_decisions_are_not_sent_back_as_repair_instructions(self):
        from se_agent.outcome.execution import accepted
        from se_agent.outcome.questions import boundary_reply

        for value in [
            "OK\r\n\r\n独立审查完成，本次提交通过。\r\n历史失败已修复。",
            "OK\n\n按当前阶段核对后通过。\n- 后续可以改进提示文案。",
            "**OK**\n\n实现、回归与入口检查均已核过。",
        ]:
            self.assertTrue(accepted(value))
            self.assertFalse(boundary_reply(value))
        for rejection in [
            "OK\n还有一个问题",
            "OK\n\n是否需要修改？",
            "OK\n\n最终结论：不通过",
            "OK\n\n" + '{"approved":false}',
            "Example OK",
            '{"ok":true,"question":"仍有冲突？"}',
        ]:
            self.assertFalse(accepted(rejection))

    def test_per_file_test_explanations_survive_the_protocol(self):
        from se_agent.outcome.evidence import rationale

        notes = {
            "tests/app.test.js": {
                "basis": "补充边界条件",
                "equivalent_verification": "保留原断言并跑 10 项测试",
            }
        }
        self.assertEqual(notes, json.loads(rationale(notes)))
        self.assertEqual([notes], json.loads(rationale([notes])))
        for invalid in ({}, [], False, {"reason": " "}, {"x": [None, True]}):
            self.assertEqual("", rationale(invalid))

    def test_technical_discussion_automatically_keeps_upstream_work_and_changes_design(self):
        original = self.cli.run

        def ask(prompt, workdir=None, mode="ask", **kwargs):
            if prompt.startswith(documents.OVERVIEW):
                return "# 企划书" if "正式立项企划书" in prompt else "# 技术规划\n\n沿用现有预约地址"
            if prompt.startswith(reconsider.ADVISE):
                return "接口实现已经存在，避免重新实现整个服务。"
            if prompt.startswith(reconsider.DECIDE):
                self.assertIn("接口实现已经存在", prompt)
                return {
                    "agreement": "前端改用现有预约服务地址",
                    "strategy": "核对路由和实际返回",
                    "role": "steward",
                }
            return original(prompt, workdir=workdir, mode=mode, **kwargs)

        def stuck(tid, p, data):
            if tid == "T3" and data["role"] != "steward":
                return {"summary": "接口冲突", "repair": {"target": "T3", "reason": "需要统一接口地址"}}
            if tid == "T3":
                self.assertIn("前端改用现有预约服务地址", data["implementation_plan"])
                self.assertIn("核对路由和实际返回", data["instructions"][0])
                (p / "page.py").write_text("path='/booking'\n")
                (p / "flow.py").write_text(
                    "import page,service\nassert service.routes[page.path]=='ok'\nprint('booked')"
                )
                return {"summary": "路由验证", "checks": [["python", "flow.py"]]}

        self.cli.fail = stuck
        self.cli.diagnosis = lambda _: dict(review="哪个路由应该调整？")
        self.cli.run = ask
        job = self.wait(self.begin(studio=True), "completed")
        key, run = job["id"], job["run_id"]
        snap = self.store.snapshot(run)
        self.assertEqual(1, len(snap["tasks"]["T1"]["attempts"]))
        self.assertEqual(1, len(snap["tasks"]["T2"]["attempts"]))
        self.assertEqual(2, len(snap["tasks"]["T3"]["attempts"]))
        view = portal.workflow(self.pipeline, key)
        self.assertEqual("applied", view["reviews"][0]["state"])
        self.assertTrue(view["reviews"][0]["automatic"])
        self.assertEqual("technology.revised", view["changes"][0]["kind"])
        self.assertEqual("主理人", documents.listing(self.pipeline, key)["history"][0]["author"])
        release = Path(job["delivery"]["release_directory"])
        self.assertIn("核对路由和实际返回", (release / "implementation-plan.md").read_text("utf8"))
        self.assertNotIn("核对路由和实际返回", (release / "product-brief.md").read_text("utf8"))

    def test_delegated_repair_uses_the_failed_candidate_without_claiming_it_passed(self):
        def handoff(tid, p, ctx):
            case = "assert open('page.py').read().startswith('path=')"
            if tid == "T1" and not ctx["inputs"]:
                self.cli.barrier.wait()
                (p / "page.py").write_text("path='/draft'\n")
                (p / "check-page").write_text(case)
                return {"repair": {"reason": "请另一个分支处理接口冲突"}}
            if tid == "T5":
                self.assertEqual("path='/draft'\n", (p / "page.py").read_text())
                self.assertEqual([], ctx["inputs"])
                (p / "page.py").write_text("path='/booking'\n")
                return {"summary": "已修正候选", "checks": [["python", "check-page"]]}
            if tid == "T1":
                self.assertEqual("T5", ctx["inputs"][0]["task_id"])
                self.assertEqual("path='/booking'\n", (p / "page.py").read_text())
                return {"summary": "原分支复验", "checks": [["python", "check-page"]]}

        self.cli.fail = handoff

        def diagnose(prompt):
            if "上次建议尚未应用" not in prompt:
                return dict(target="T100", strategy="复用当前原型，提交给不存在的节点")
            self.assertIn("目标不是当前运行中的节点", prompt)
            return dict(target="T1", strategy="复用当前原型并修正地址", repair="纠正接口地址")

        self.cli.diagnosis = diagnose
        result = self.wait(self.begin(), "completed")
        run = result["run_id"]
        self.assertEqual(2, self.store.snapshot(run)["plan_ref"]["version"])
        seed = next(r["body"] for r in self.store.board.journal(run, "T5") if r["kind"] == "repair_seed")
        self.assertEqual(seed["task"], "T1")
        self.assertNotEqual(seed["sha"], result["delivery"]["git_commit"])
        self.assertEqual(1, len(self.store.snapshot(run)["tasks"]["T2"]["attempts"]))

    def test_preview_is_read_only_graph_changes_preserve_an_unaffected_branch(self):
        job = self.wait(self.begin(max_calls=3), "failed")
        key, pid, run = job["id"], job["project_id"], job["run_id"]

        def update(**data):
            return portal.write(self.server, dict(job=key, run=run, task="T2", **data))

        update(action="project", title="预约中心", pinned=True)
        self.assertEqual("预约中心", portal.library(self.pipeline)[0]["title"])
        self.assertEqual({"T1": [20, 40]}, update(action="layout", positions={"T1": [20, 40]}))
        with self.assertRaises(InvalidReference):
            update(action="layout", positions={"T2": [20, float("nan")]})
        with self.assertRaises(ValueError):
            update(action="preview", version=1, depends_on=["T2"])
        change = dict(version=1, depends_on=["T1"], fields=dict(title="联调预约接口", role="integrate"))
        preview = update(action="preview", **change)
        self.assertEqual(["T1"], preview["retained"])
        self.assertEqual({"T2", "T3", "T4"}, set(preview["affected"]))
        self.assertEqual(1, self.store.snapshot(run)["plan_ref"]["version"])
        item = reconsider._save(
            self.store,
            dict(
                project=pid,
                run=run,
                task="T2",
                uid="prior",
                plan=self.store.snapshot(run)["plan_ref"],
                documents=None,
                state="proposed",
            ),
        )
        dispatch(
            self.pipeline,
            pid,
            run,
            "T2",
            dict(intent="amend", request_id="edit", text="先检查入口", **change),
        )
        with self.assertRaises(InvalidState):
            reconsider.apply(self.pipeline, pid, run, item["uid"])
        self.assertEqual([2, 1], [p["version"] for p in portal.workflow(self.pipeline, key)["versions"]])
        old = portal.read(self.server, dict(view="history", job=key, version=1))
        new = portal.read(self.server, dict(view="history", job=key, version=2))
        self.assertNotEqual(old["tasks"][1]["title"], new["tasks"][1]["title"])
        self.assertEqual("联调预约接口", new["tasks"][1]["title"])
        self.assertEqual("integrate", new["tasks"][1]["role"])
        self.assertEqual(["T1"], new["tasks"][1]["depends_on"])
        self.assertEqual("plan.adjusted", portal.workflow(self.pipeline, key)["changes"][0]["kind"])
        with self.assertRaises(InvalidState):
            update(action="preview", **change)
        scope = amend(self.store, run, "T3", reason="添加独立分支", depends_on=[], repair="单独完成兼容验证")
        self.assertEqual("T5", scope["new_task"])
        tasks = {t["id"]: t for t in self.store.plan_tasks(pid, new["id"], 3)}
        self.assertEqual([], tasks["T5"]["depends_on"])
        self.assertEqual({"T2", "T5"}, set(tasks["T3"]["depends_on"]))
        self.assertEqual(["T3"], tasks["T4"]["depends_on"])

    def test_steward_can_split_a_repair_and_rewire_dependents_in_one_revision(self):
        job = self.wait(self.begin(max_calls=3), "failed")
        pid, run = job["project_id"], job["run_id"]
        first = amend(self.store, run, "T1", reason="先修复验证声明", repair="核实测试")
        self.assertEqual("T5", first["new_task"])
        with self.assertRaises(ValueError):
            amend(
                self.store,
                run,
                "T5",
                reason="循环输入",
                repair="拆分任务",
                depends_on={"T6": ["T5"], "T5": ["T6"]},
            )
        self.assertEqual(2, self.store.snapshot(run)["plan_ref"]["version"])
        second = amend(
            self.store,
            run,
            "T5",
            reason="拆开检查与生成",
            repair="验证产物",
            depends_on={"T6": ["T5"], "T1": ["T6"]},
        )
        self.assertEqual(3, second["version"])
        self.assertEqual(["T2"], second["retained"])
        plan = self.store.snapshot(run)["plan_ref"]
        current = {t["id"]: t["depends_on"] for t in self.store.plan_tasks(pid, plan["id"], 3)}
        self.assertEqual([], current["T5"])
        self.assertEqual(["T5"], current["T6"])
        self.assertEqual(["T6"], current["T1"])
        self.assertEqual(["T3"], current["T4"])

    def test_fix_bad_output_declaration_without_changing_the_source_or_the_assertion(self):
        original = self.cli.run

        def ask(prompt, workdir=None, mode="ask", **kwargs):
            if "哪些文件只是已有的输入" in prompt:
                self.assertEqual(mode, "ask")
                self.assertTrue((Path(workdir) / "check-page").is_file())
                return json.dumps(
                    dict(sources=["check-page"], reason="文件是本次执行的测试脚本，未生成下载文件。")
                )
            return original(prompt, workdir=workdir, mode=mode, **kwargs)

        def stale(tid, p, info):
            if tid != "T1":
                return
            self.assertEqual("implement", info["action"])
            self.cli.barrier.wait()
            (p / "page.py").write_text("path='/reserve'\n")
            (p / "check-page").write_text("import page\nassert page.path.startswith('/')\nprint('page ok')")
            return dict(
                checks=[dict(argv=["python", "check-page"], produces=["check-page"], expect="page ok")]
            )

        self.cli.run = ask
        self.cli.fail = stale
        result = self.wait(self.begin(), "completed")
        records = [
            r["body"] for r in self.store.board.journal(result["run_id"], "T1") if r["kind"] == "check"
        ]
        self.assertEqual(["failed", "passed"], [r["status"] for r in records])
        self.assertEqual(records[0]["commit_sha"], records[1]["commit_sha"])
        self.assertEqual("page ok", records[-1]["spec"]["expect"])
        self.assertEqual([], records[-1]["spec"]["produces"])
