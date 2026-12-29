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

    def test_only_covered_inherited_commands_are_deduplicated(self):
        from se_agent.outcome.execution import regression_checks

        base = dict(kind="test", argv=["python", "build.py"])
        strict = dict(base, expect="构建成功", produces=["成品.zip", "说明.txt"])
        subset = dict(base, produces=["成品.zip"])
        others = [
            dict(base, expect="核对目标"),
            dict(base, produces=["另一个包.zip"]),
            dict(base, cwd="second"),
            dict(base, timeout_seconds=25),
            dict(base, kind="entry"),
            dict(base, kind="browser", steps=[dict(action="reload")]),
        ]
        self.assertEqual(regression_checks([strict], [base, subset, strict, *others]), [strict, *others])
        self.assertEqual(regression_checks([base], [strict]), [base, strict])
        self.assertEqual(regression_checks([strict, base], []), [strict, base])

    def test_natural_explanation_of_changed_check_keeps_the_original_command_and_shows_diff(self):
        seen = []
        note = "独立检出不含报告，先根据实际接口生成，再核实返回值，没有改变成功条件。"

        def repair(tid, folder, payload):
            if tid != "T3":
                return
            seen.append(payload["action"])
            (folder / "page.py").write_text("path='/booking'\n")
            verify = (
                "from pathlib import Path\nimport page,service\n"
                "assert Path('report').read_text() == service.routes[page.path] == 'ok'\n"
                "print('booked')\n"
            )
            if len(seen) == 1:
                (folder / "flow.py").write_text(verify)
                return dict(checks=[["python", "flow.py"]], summary="检查报告及页面路由")
            (folder / "flow.py").write_text(
                "import page,service\nopen('report','w').write(service.routes[page.path])\n" + verify
            )
            # Natural explanation and a new check, with no field authorizing removal of flow.py.
            return dict(
                summary=note,
                checks=[["python", "-c", "import page; assert page.path=='/booking'"]],
            )

        self.cli.fail = repair
        job = self.wait(self.begin(), "completed")
        self.assertEqual(seen, ["implement", "repair"])
        journal = self.store.board.journal(job["run_id"], "T3")
        item = next(r["body"] for r in journal if r["kind"] == "test_change")
        self.assertEqual(item["explanation_source"], "reply")
        self.assertEqual(item["reason"], note)
        self.assertIn("+open('report'", item["patch"])
        results = [
            e["body"]["status"]
            for e in journal
            if e["kind"] == "check" and e["body"]["command"] == ["python", "flow.py"]
        ]
        self.assertEqual(results, ["failed", "passed"])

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

    def test_delegating_acceptance_uses_its_draft_on_top_of_verified_integration(self):
        starts = []

        def handoff(tid, folder, payload):
            draft = folder / "acceptance-case"
            if tid == "T4" and not starts:
                draft.write_text("import flow\nprint('accepted')\n")
                return {"repair": {"reason": "联调后发现验收页面需要一起修复"}}
            if tid == "T5":
                starts.append((draft.exists(), (folder / "flow.py").exists()))
                if starts[-1] == (True, True):
                    (folder / "fixed").write_text("ready")
                    return dict(summary="保留联调和验收用例", checks=[["python", "acceptance-case"]])
                return {"blocked": "没有收到联调和验收用例"}

        self.cli.fail = handoff
        self.cli.diagnosis = lambda p: dict(target="T4", repair="修复主流程", strategy="在已核实的联调结果上修复")
        result = self.wait(self.begin(), "completed", "failed")
        self.assertEqual([(True, True)], starts)
        self.assertEqual("completed", result["status"])
        run = result["run_id"]
        seed = next(r["body"] for r in self.store.board.journal(run, "T5") if r["kind"] == "repair_seed")
        self.assertEqual(("T4", "T3"), (seed["task"], seed["integration"]["task"]))
        self.assertNotEqual(seed["sha"], result["delivery"]["git_commit"])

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

    def test_retract_temporary_work_via_preview_preserves_record_and_ids(self):
        job = self.wait(self.begin(max_calls=3), "failed")
        pid, rid = job["project_id"], job["run_id"]
        amend(self.store, rid, "T1", reason="先检查数据", repair="数据校验")
        current = self.store.snapshot(rid)
        self.assertIn("T5", current["tasks"])
        with self.assertRaises(InvalidReference):
            amend(self.store, rid, "T2", withdraw="T1", reason="不能删原任务")
        with self.assertRaises(InvalidReference):
            amend(self.store, rid, "T2", withdraw="T5", depends_on={"T1": ["T0"]}, reason="不存在的上游")
        change = dict(
            task="T1", version=2, withdraw="T5", text="已有相同验证", request_id="cancel", owner="mine"
        )
        preview = portal.write(self.server, dict(job=job["id"], run=rid, action="preview", **change))
        self.assertEqual(["T2"], preview["retained"])
        self.assertEqual("T5", preview["withdrawn"])
        self.assertEqual(current["plan_ref"], self.store.snapshot(rid)["plan_ref"])
        target = change.pop("task")
        for duplicate in (False, True):
            result = dispatch(self.pipeline, pid, rid, target, dict(intent="amend", **change))
            self.assertEqual(duplicate, result["duplicate"])
        self.assertNotIn("T5", self.store.snapshot(rid)["tasks"])
        self.assertEqual(
            "retired",
            self.store.db.execute(
                "SELECT state FROM run_tasks WHERE run_id=? AND task_id='T5'", (rid,)
            ).fetchone()[0],
        )
        self.assertEqual("T6", amend(self.store, rid, "T1", reason="另一件事", repair="新任务")["new_task"])

    def test_steward_retracts_a_stalled_repair_and_revalidates_the_original_branch(self):
        calls = []

        def handoff(tid, p, ctx):
            if tid == "T1":
                if not calls:
                    self.cli.barrier.wait()
                    (p / "page.py").write_text("path='/draft'\n")
                    return {"repair": {"reason": "请同伴核实数据"}}
                self.assertEqual((p / "page.py").read_text(), "path='/draft'\n")
                (p / "page.py").write_text("path='/booking'\n")
                (p / "check-page").write_text("import page;assert page.path=='/booking'")
                return {"summary": "复核原工作", "checks": [["python", "check-page"]]}
            if tid == "T5":
                (p / "suggestion").write_text("partial")
                return {"repair": {"reason": "已有验证，由原任务承接"}}

        def diagnose(prompt):
            calls.append(prompt)
            if len(calls) == 1:
                return dict(target="T1", strategy="增派校验任务", repair="校验端点")
            self.assertIn('"temporary":true', prompt)
            return dict(
                target="T1",
                strategy="合并多余校验，原任务自行核实",
                withdraw="T5",
                depends_on={"T1": [], "T3": ["T1", "T2"], "T4": ["T3"]},
            )

        self.cli.fail = handoff
        self.cli.diagnosis = diagnose
        result = self.wait(self.begin(), "completed")
        rid = result["run_id"]
        state = self.store.snapshot(rid)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("T5", state["tasks"])
        self.assertEqual(state["plan_ref"]["version"], 3)
        self.assertEqual(len(state["tasks"]["T2"]["attempts"]), 1)
        self.assertTrue(any(r["kind"] == "prompt" for r in self.store.board.journal(rid, "T5")))
        self.assertTrue((self.cli.roots["T5"] / "suggestion").exists())
        self.assertFalse((self.cli.roots["T4"] / "suggestion").exists())

    def test_misplaced_output_gets_new_path_without_stopping_other_workers(self):
        requested = []

        def exporter(tid, folder, instruction):
            if tid != "T1":
                return
            if not requested:
                self.cli.barrier.wait()
                (folder / "page.py").write_text("path='/reserve'\n")
                (folder / "export.py").write_text(
                    "from pathlib import Path\nimport sys, page\n"
                    "assert page.path.startswith('/')\n"
                    "Path(sys.argv[1]).write_text(page.path)\nprint('verified export')\n"
                )
                target = ".se-local/product.txt"
            else:
                self.assertTrue((folder / "export.py").is_file())
                target = "product.txt"
            requested.append(target)
            return dict(checks=[dict(argv=["python", "export.py", target],
                                     produces=[target], expect="verified export")])

        self.cli.fail = exporter
        result = self.wait(self.begin(), "completed")
        self.assertEqual(requested, [".se-local/product.txt", "product.txt"])
        journal = self.store.board.journal(result["run_id"], "T1")
        self.assertFalse(any(r["kind"] == "blocked" for r in journal))
        self.assertTrue(any("临时缓存" in str(r["body"]) for r in journal if r["kind"] == "diagnosis"))
        rows = [r["body"] for r in journal if r["kind"] == "check"]
        self.assertEqual([(r["status"], r["spec"]["produces"]) for r in rows],
                         [("passed", ["product.txt"])])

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

    def test_ambiguous_review_is_confirmed_without_approval_by_substring(self):
        from se_agent.outcome.execution import accepted, confirm_unclear_review

        calls = []
        text = "读完文件并核对了记录。\n\n**OK**\n\n核对结论与依据如下。"

        def clarify(guide, context, **kw):
            self.assertFalse(kw["write"])
            self.assertEqual(context["commit"], "saved")
            self.assertEqual(context["previous_review"], text)
            self.assertEqual(kw["folder"], "tree")
            calls.append(context)
            return "OK" if len(calls) == 1 else "不通过，实际入口缺失"

        def ask(what):
            return confirm_unclear_review(clarify, what, sha="saved", folder="tree", checks=[], paths=[])

        self.assertFalse(accepted(text))
        self.assertTrue(accepted(ask(text)))
        self.assertFalse(accepted(ask(text)))
        for plain in ("OK", "缺少入口", "拒绝", "代码里有 OK", '{"ok":false}'):
            self.assertEqual(plain, ask(plain))
        self.assertEqual(len(calls), 2)

    def test_review_with_item_in_heading_requires_an_independent_answer(self):
        from se_agent.outcome.execution import accepted, confirm_unclear_review
        from se_agent.outcome.protocol import unclear_review

        mixed = "**资料包核验通过。**\n\n保留未测试的条件。"
        self.assertFalse(accepted(mixed))
        self.assertTrue(unclear_review(mixed))
        def clarify(guide, context, **options):
            self.assertFalse(options["write"])
            self.assertEqual(context["previous_review"], mixed)
            return "未通过，账号切换后仍可见旧资料。"

        result = confirm_unclear_review(clarify, mixed, sha="abc", checks=[], paths=[], folder="tree")
        self.assertFalse(accepted(result))
        for text in ("**资料包核验未通过**", "**导入核验通过。**\n整体不通过", "> 核验通过", "示例核验通过",
                     "**尚未复核通过**", "界面验收通过\nVerdict: rejected", "甲项复核通过\n**FAIL**",
                     "局部已通过，仍有阻塞", '标记 "核验通过"', '{"approved": false}'):
            self.assertFalse(unclear_review(text), text)
            self.assertEqual(confirm_unclear_review(clarify, text, sha="abc", checks=[], paths=[], folder="tree"), text)

    def test_unicode_filename_survives_real_branch_review_merge_and_delivery(self):
        from zipfile import ZipFile

        from se_agent.outcome.branches import git

        name = "目录 空格/云汐拼落.html"

        def write_page(tid, p, ctx):
            if tid == "T2" and ctx["action"] == "implement":
                git(p, "config", "core.quotePath", "true")
                (p / name).parent.mkdir(exist_ok=True)
                (p / name).write_text("<p>已交付</p>", encoding="utf8")

        self.cli.fail = write_page
        done = self.wait(self.begin(), "completed")
        run = self.server.workspace.run(done["project_id"], done["run_id"])
        task = run["tasks"]["T2"]
        self.assertEqual(len(task["attempts"]), 1)
        self.assertIn(name, task["artifacts"][0]["changed_paths"])
        with ZipFile(Path(done["delivery"]["release_directory"]) / "source.zip") as archive:
            self.assertEqual(archive.read(name).decode("utf8"), "<p>已交付</p>")

    def test_generated_check_input_is_evidence_not_a_deleted_test(self):
        def make_report(tid, p, ctx):
            if tid != "T1" or ctx["action"] != "implement":
                return None
            self.cli.barrier.wait()
            (p / "shared").write_text("T1")
            (p / "page.py").write_text("path='/booking'\n")
            (p / "emit.py").write_text(
                "from pathlib import Path\nimport page\nPath('transient').write_text(page.path)"
            )
            (p / "verify").write_text(
                "import sys\nfrom pathlib import Path\nassert Path(sys.argv[1]).read_text()=='/booking'"
            )
            return {
                "summary": "检查实际写入的中间数据",
                "checks": [
                    {"argv": ["python", "emit.py"], "produces": ["transient"]},
                    {"argv": ["python", "verify", "transient"]},
                ],
            }

        self.cli.fail = make_report
        key = self.begin()
        done = self.wait(key, "completed")
        for tid in ("T1", "T3", "T4"):
            checks = self.store.board.journal(done["run_id"], tid)
            check = next(
                r["body"] for r in checks if r["kind"] == "check" and "verify" in r["body"]["command"]
            )
            self.assertIn("transient", check["runtime_inputs"])
            self.assertNotIn("transient", check["test_inputs"])
            self.assertIn("verify", check["test_inputs"])
            self.assertEqual(check["status"], "passed")
        self.assertNotIn(("T3", "repair"), self.cli.events)
        self.assertNotIn(("T4", "repair"), self.cli.events)

    def test_planner_does_not_rewrite_a_feasible_plan_due_to_format(self):
        from se_agent.outcome.protocol import unclear_review

        for mixed in ("OK（可行，可以开工）。\n\n审查依据", "## 结论：通过\n\n说明", "**OK** 本轮可交付"):
            self.assertTrue(unclear_review(mixed))
        for clear in (
            "OK",
            "缺少用户要求的手册。",
            "**结论：不通过**\n\nOK\n\n依据",
            "> OK\n引用",
            '{"approved":false}',
        ):
            self.assertFalse(unclear_review(clear))
        calls = []
        old = self.cli.run

        def review(prompt, **kw):
            if "按可独立验证" in prompt:
                calls.append("plan")
                self.assertIn("tracked_files", prompt)
            if prompt.startswith("你是独立可行性审查人"):
                calls.append("review")
                return "OK（可行，可以开工）。\n\n审查依据：不缺少用户入口。"
            if prompt.startswith("上次评审同时写了结论词"):
                self.assertIn("不缺少用户入口", prompt)
                calls.append("confirm")
                return "OK"
            return old(prompt, **kw)

        self.cli.run = review
        self.wait(self.begin(), "completed")
        self.assertEqual(["plan", "review", "confirm"], calls)
