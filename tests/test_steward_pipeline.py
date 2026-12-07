import json
from copy import deepcopy
import tempfile
import time
from pathlib import Path
from threading import Barrier, Event, Lock, RLock
import unittest
from unittest.mock import patch

from se_agent import synthesis
from se_agent.agent_client import AgentError
from se_agent.contracts import InvalidState
from se_agent.intake import _mock_agent as intake_model
from se_agent.providers import LLMResult
from se_agent.steward_pipeline import StewardPipeline
from se_agent.store import Store
from se_agent.team_plan import bundled_font_decisions, repair_tasks, validate_modules
from se_agent.worker import Worker
from se_agent.windows_build import BuildStepError
from se_agent.workspace import ProjectReviews, Workspace
from test_synthesis import handoff


class StewardPipelineTest(unittest.TestCase):
    def test_confirmed_spec_can_reopen_as_a_draft_without_repeating_the_race(self):
        job = self.wait(self.pipeline.start("做一个图文笔记应用，用户可以发布笔记。",
                                             {"mode":"mock","gates":["plan"]}), "gate")
        project_id = job["project_id"]
        old = self.workspace.project(project_id)
        version = old["review"]["specification"]["version"]
        opened = self.pipeline.chat(job["id"], "编辑当前方案", "edit_spec", {"project_id":project_id})
        self.assertEqual((opened["stage"], opened["gate"]), ("confirm", "spec"))
        self.assertEqual(opened["project_id"], project_id)
        latest = self.workspace.project(project_id)
        self.assertEqual(latest["review"]["specification"]["status"], "draft")
        self.assertEqual(latest["review"]["specification"]["version"], version + 1)
        self.assertEqual(latest["review"]["drafts"], old["review"]["drafts"])
        self.assertEqual(latest["planning"], old["planning"])

    def test_plan_repair_adds_a_declared_deliverable_without_reassigning_files(self):
        tasks = [
            dict(id="T1", phase="development", depends_on=[], completion_condition="实现配置",
                 write_paths=["app/config.py"], outputs=[dict(id="OUT-01", kind="git_commit", path="app/config.py")]),
            dict(id="T8", phase="integration", depends_on=["T1"], completion_condition="注册命令行入口",
                 write_paths=["app/main.py"], outputs=[dict(id="OUT-01", kind="git_commit", path="app/main.py")]),
        ]
        repaired = repair_tasks(tasks, {"changes":[{"id":"T8","add_output_paths":["pyproject.toml"]}]})
        self.assertEqual(repaired[1]["write_paths"], ["app/main.py", "pyproject.toml"])
        self.assertEqual(repaired[1]["outputs"][-1], dict(id="OUT-02", kind="git_commit", path="pyproject.toml"))
        self.assertEqual(tasks[1]["write_paths"], ["app/main.py"])
        self.assertEqual(repaired[1]["depends_on"], ["T1"])
        only_output = dict(tasks[1], outputs=repaired[1]["outputs"])
        fixed = repair_tasks([tasks[0], only_output], {"changes":[{"id":"T8","add_output_paths":["pyproject.toml"]}]})
        self.assertEqual(fixed[1]["write_paths"], repaired[1]["write_paths"])
        self.assertEqual(fixed[1]["outputs"], only_output["outputs"])
        for invalid in ("APP/CONFIG.py", "assets/fonts/**", "assets/fonts/chinese.ttf", "../config.toml"):
            with self.subTest(path=invalid), self.assertRaises(ValueError):
                repair_tasks(tasks, {"changes":[{"id":"T8","add_output_paths":[invalid]}]})

    def test_font_system_command_keeps_race_and_replans(self):
        project = self.reviews.create(handoff())
        self.reviews.change(project["id"], "evaluate", {})
        self.reviews.change(project["id"], "propose", {"selection": "merge", "expected_version": 0})
        spec = self.reviews.snapshot(self.reviews.get(project["id"]))["specification"]
        decisions = deepcopy(spec["decisions"])
        decisions[0]["choice"] = "中文字体随项目 assets/fonts 分发并以 TTF 嵌入。"
        content = dict(markdown=spec["markdown"], decisions=decisions,
                       open_items=deepcopy(spec["open_items"]), notes_markdown=spec.get("notes_markdown", ""),
                       expected_version=spec["version"])
        saved = self.reviews.change(project["id"], "save", content, actor="steward")
        self.reviews.change(project["id"], "confirm",
                            {"expected_version": saved["specification"]["version"]}, actor="steward")
        with patch.object(self.pipeline, "_spawn"):
            job = self.pipeline.start("做一个工具。", {})
            self.pipeline._update(job["id"], project_id=project["id"], stage="plan", status="failed",
                                  error="缺少字体", failure={"failure_code": "REQUIRED_FONT_ASSETS_MISSING"})
            result = self.pipeline.chat(job["id"], "改为系统字体", "font_system")
        self.assertEqual(result["status"], "running")
        latest = self.reviews.snapshot(self.reviews.get(project["id"]))["specification"]
        self.assertEqual(bundled_font_decisions(latest["decisions"]), [])
        self.assertIsNone(self.pipeline._read(job["id"])["plan_checkpoint"])

    def test_plan_distinguishes_repo_fonts_from_system_fonts(self):
        decisions = [
            dict(id="DEC-08", choice="中文字体随项目 assets/fonts 分发并以 TTF 子集嵌入。"),
            dict(id="DEC-09", choice="使用 Windows 系统字体，不随项目分发 assets/fonts 下的字体。"),
        ]
        self.assertEqual(bundled_font_decisions(decisions), ["DEC-08"])
        module = dict(slug="exam", title="出题", scope="实现运算", requirement_ids=["REQ-01"],
                      extra_output_paths=["pyproject.toml"])
        result = validate_modules([module], [{"id":"REQ-01"}], 1)
        self.assertEqual(result[0]["extra_output_paths"], ["pyproject.toml"])

    def test_repeated_defect_replans_automatically_after_other_work_finishes(self):
        with patch.object(self.pipeline, "_spawn"):
            job = self.pipeline.start("制作待办清单。", {})
        row = self.pipeline._update(job["id"], project_id="test", run_id="RUN-TEST")
        failed = {"task_id": "T1", "state": "failed", "attempts": [{
            "id": "T1.3", "error": json.dumps({"message": "保存失败"})}]}
        other = {"task_id": "T2", "state": "ready"}
        run = dict(state="active", mode="auto", dispatch="active", plan_ref={"id": "P", "version": 1},
                   tasks={"T1": failed, "T2": other})
        plan = {"spec_ref": {"version": 1}, "base_commit": "a" * 40,
                "tasks": [{"id": "T1", "phase": "development"}]}
        with (patch.object(self.workspace, "run", return_value=run),
              patch.object(self.store, "get_plan", return_value={"plan": plan}),
              patch.object(self.store, "repeated_repair", return_value={"consecutive_failures": 3}),
              patch.object(self.store, "retry") as retry,
              patch.object(self.store, "snapshot", return_value=run),
              patch.object(self.store, "stop_run") as stop):
            self.assertFalse(self.pipeline._development(row, None))
            stop.assert_not_called()
            other["state"] = "done"
            self.assertFalse(self.pipeline._development(row, None))
            retry.assert_not_called()
            stop.assert_called_once_with("RUN-TEST")
            updated = self.pipeline._read(job["id"])
            self.assertEqual((updated["stage"], updated["status"], updated["run_id"]), ("plan", "running", None))
            self.assertIn("保存失败", updated["plan_checkpoint"]["feedback"])
            self.assertTrue(updated["plan_checkpoint"]["require_change"])

    def test_desktop_spec_reports_conflicting_toolkit(self):
        from se_agent.project_profile import desktop_toolkit_conflict
        self.assertIn("DEC-01 选择了 PyQt6", desktop_toolkit_conflict([
            {"id": "DEC-01", "choice": "PyQt6（支持大按钮交互与原生窗口）"}]))
        self.assertEqual(desktop_toolkit_conflict([
            {"id": "DEC-02", "choice": "不使用 PyQt6，采用 Tkinter"}]), "")
    def test_integration_preflight_routes_failure_to_gui_owner(self):
        with patch.object(self.pipeline, "_spawn"):
            job = self.pipeline.start("交付 Windows Tkinter 桌面程序 MathExamGenerator.exe。", {})
        row = self.pipeline._update(job["id"], project_id="desktop-test", run_id="RUN-TEST")
        tasks = [
            {"id": "GUI", "phase": "development", "write_paths": ["app/gui.py"], "depends_on": []},
            {"id": "ENTRY", "phase": "integration", "write_paths": ["desktop_main.py"], "depends_on": ["GUI"]},
        ]
        run = {
            "state": "active", "mode": "auto", "dispatch": "active",
            "plan_ref": {"id": "P", "version": 1},
            "tasks": {
                "GUI": {"task_id": "GUI", "state": "done"},
                "ENTRY": {"task_id": "ENTRY", "state": "failed", "attempts": [{
                    "error": json.dumps({"message": "窗口初始化失败",
                                         "details": {"upstream_repair_path": "app/gui.py"}}),
                }]},
            },
        }
        with (
            patch.object(self.workspace, "run", return_value=run),
            patch.object(self.store, "get_plan", return_value={"plan": {"tasks": tasks}}),
            patch.object(self.store, "return_from_integration") as reopen,
            patch.object(self.store, "retry") as retry,
        ):
            self.assertFalse(self.pipeline._development(row, None))
        reopen.assert_called_once_with("RUN-TEST", "ENTRY", "GUI", "窗口初始化失败")
        retry.assert_not_called()

    def test_desktop_build_uses_reviewed_commit_and_records_candidate(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(self.pipeline, "_spawn"):
            job = self.pipeline.start("交付 Windows Tkinter 桌面程序 MathExamGenerator.exe。", {})
            row = self.pipeline._update(job["id"], project_id="desktop-test")
            signature = [["attempt", "OUT-01", 1]]
            target = {"repo": folder, "path": folder}
            with patch.object(self.workspace.delivery, "target", return_value=target), \
                    patch("se_agent.steward_pipeline.build_commit") as builder:
                self.pipeline._build_desktop_candidate(row, [{"kind": "git_commit", "commit_sha": "a" * 40}], signature)
            builder.assert_called_once_with(folder, "a" * 40, Path(folder) /
                                            self.workspace.delivery.delivery_name("desktop-test"),
                                            "MathExamGenerator", export_format=None)
            self.assertEqual(self.pipeline._read(job["id"])["windows_build_signature"], signature)

    def test_desktop_source_failure_returns_to_its_owner_after_previous_repairs(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(self.pipeline, "_spawn"):
            job = self.pipeline.start("交付 Windows Tkinter 桌面程序 MathExamGenerator.exe。", {})
            row = self.pipeline._update(job["id"], project_id="desktop-test", run_id="RUN-TEST",
                                        windows_repair_count=3)
            target = {"repo": folder, "path": folder}
            source = Path(folder)
            failure = BuildStepError("source-self-test.log", 1,
                                     f'  File "{source / "desktop_main.py"}", line 1, in <module>\n'
                                     "NameError: name 'desktop_main' is not defined", source)
            plan = [
                {"id": "T4", "write_paths": ["desktop_main.py"], "depends_on": []},
                {"id": "T5", "write_paths": ["build.md"], "depends_on": ["T4"]},
                {"id": "T6", "write_paths": ["tests/test_desktop.py"], "depends_on": ["T5"]},
            ]
            run = {"plan_ref": {"id": "P", "version": 1},
                   "tasks": {"T4": {"state": "done"}, "T5": {"state": "done"}, "T6": {"state": "review"}}}
            drafts = [{"kind": "git_commit", "commit_sha": "a" * 40}]
            signature = [["attempt", "OUT-01", 1]]
            with (patch.object(self.workspace.delivery, "target", return_value=target),
                  patch("se_agent.steward_pipeline.build_commit", side_effect=failure) as builder,
                  patch.object(self.store, "snapshot", return_value=run),
                  patch.object(self.store, "plan_tasks", return_value=plan),
                  patch.object(self.store, "return_from_verification") as reopen):
                self.pipeline._build_desktop_candidate(row, drafts, signature, verification_id="T6")
                reopen.assert_called_once()
                self.assertEqual(reopen.call_args.args[:3], ("RUN-TEST", "T6", "T4"))
                self.assertIn("desktop_main.py:1", reopen.call_args.args[3])
                self.assertEqual(self.pipeline._read(job["id"])["windows_repair_count"], 4)

                reopen.reset_mock()
                builder.side_effect = BuildStepError("build.log", 1, "No module named PyInstaller", source)
                with self.assertRaisesRegex(InvalidState, "No module named PyInstaller"):
                    self.pipeline._build_desktop_candidate(row, drafts, signature, verification_id="T6")
                reopen.assert_not_called()

    def test_continue_unfinished_tasks_during_pause_bypasses_model(self):
        with patch.object(self.pipeline, "_spawn"):
            job = self.pipeline.start("制作待办清单。", {})
            self.pipeline._update(job["id"], status="pausing", activity="正在复核", timeout=600)
            self.agent = lambda *_: self.fail("继续指令无需调用模型")
            resumed = self.pipeline.chat(job["id"], "继续未完成的任务")
        self.assertEqual(resumed["status"], "running")
        self.assertEqual(resumed["activity"], "正在复核")
        self.assertEqual(resumed["timeout"], 600)

    def test_why_question_uses_model_and_cannot_trigger_retry(self):
        evidence = [{"task": "T3", "title": "集成验收", "attempts": 2,
                     "reason": "请设置 SE_AGENT_TEST_IMAGE。"}]
        with (patch.object(self.pipeline, "_spawn") as spawn,
              patch.object(self.pipeline, "_evidence", return_value=evidence)):
            job = self.pipeline.start("制作小学试卷。", {})
            key = job["id"]
            self.pipeline._update(key, stage="develop", status="failed", error=evidence[0]["reason"])
            self.pipeline._message(key, "steward", "集成测试的环境没有就绪。")
            def model(stage, context):
                self.assertEqual(stage, "steward_chat")
                self.assertTrue(context["question_only"])
                self.assertEqual(context["failure_evidence"], evidence)
                self.assertEqual(context["conversation"][-1]["role"], "steward")
                return {"intent": "retry", "reply": "镜像为集成测试提供隔离的运行环境和项目依赖。"}
            self.agent = model
            spawn.reset_mock()
            result = self.pipeline.chat(key, "为什么要设置镜像，有什么意义")
            self.assertEqual(result["messages"][-1]["text"], "镜像为集成测试提供隔离的运行环境和项目依赖。")
            self.assertEqual(result["status"], "failed")
            spawn.assert_not_called()

            self.agent = None
            fallback = self.pipeline.chat(key, "为什么要我配置")
            self.assertIn("集成测试还没有运行", fallback["messages"][-1]["text"])

    def test_explicit_workflow_request_can_be_interpreted_by_model(self):
        with patch.object(self.pipeline, "_spawn"):
            job = self.pipeline.start("制作小学试卷。", {})
            self.agent = lambda *_: {"intent": "pause", "reply": "我已经停止全部任务。"}
            result = self.pipeline.chat(job["id"], "先别再分派新的工作")
        self.assertEqual(result["status"], "pausing")
        self.assertIn("已发出的调用会收尾", result["messages"][-1]["text"])

    def setUp(self):
        self.store = Store()
        self.reviews = ProjectReviews(self.store)
        self.workspace = Workspace(self.store, self.reviews, Worker(mode="mock"))
        self.agent = None
        self.pipeline = StewardPipeline(self.workspace, lambda: self.agent, RLock())

    def tearDown(self):
        for _ in range(80):
            if not self.pipeline.threads:
                break
            time.sleep(.03)
        self.workspace.dispatch.close()
        self.store.close()

    def wait(self, job, expected="completed", timeout=18):
        end = time.monotonic()+timeout
        while time.monotonic()<end:
            result = self.pipeline.public(job["id"])
            if result["status"] == expected:
                return result
            if result["status"] == "failed":
                self.fail(result["error"])
            time.sleep(.05)
        self.fail(result)

    def test_stage_retries_stop_after_the_configured_limit(self):
        from se_agent.steward_pipeline import MAX_STAGE_RETRIES

        calls = []

        def model(stage, context):
            calls.append(stage)
            raise AgentError("模型持续失败")

        self.agent = model
        with patch("se_agent.steward_pipeline.STEP_RETRY_DELAY_SECONDS", 0), \
                patch.object(self.pipeline, "_pause_run"):
            job = self.pipeline.start("做一个待办清单。", {})
            deadline = time.monotonic() + 20
            result = self.pipeline.public(job["id"])
            while time.monotonic() < deadline and result["status"] == "running":
                time.sleep(.05)
                result = self.pipeline.public(job["id"])
        self.assertEqual(result["status"], "failed")
        self.assertIn("自动重试", result["error"])
        record = self.pipeline._read(job["id"])
        self.assertEqual(record["stage_retries"]["groups"], MAX_STAGE_RETRIES + 1)
        self.assertEqual(calls.count("steward_groups"), MAX_STAGE_RETRIES + 1)

    def test_race_overlaps_groups_honors_limit_and_retries_only_failed_group(self):
        meet = Barrier(2)
        lock = Lock()
        active = peak = 0
        first_ideas = {}
        built = []

        def model(stage, context):
            nonlocal active, peak
            if stage == "steward_groups":
                return {"groups":[{"focus":str(i),"prompt":f"从角度 {i} 独立设计。"} for i in range(4)]}
            if stage == "idea":
                group = context["group_id"]
                with lock:
                    active += 1
                    peak = max(peak, active)
                    first_ideas[group] = first_ideas.get(group, 0) + 1
                    number = first_ideas[group]
                try:
                    if group in {"A","B"} and number == 1:
                        meet.wait(timeout=3)
                    if group == "B" and number <= 3:
                        raise AgentError("测试限流")
                    return intake_model(stage,context)
                finally:
                    with lock:
                        active -= 1
            if stage == "draft":
                with lock:
                    built.append(context["group_id"])
                return intake_model(stage,context)
            if stage == "challenge":
                return intake_model(stage,context)
            if stage == "steward_decisions":
                return {"decisions":[{"id":item["id"],"choice":"允许创建并完成任务。",
                    "reason":"满足首版明确范围。"} for item in context["issues"]]}
            if stage == "steward_plan":
                return {"modules": []}
            raise AssertionError(stage)

        self.agent = model
        job = self.pipeline.start("制作待办清单。", {"race_parallel":2,"group_count":4,
                                                      "gates":["plan"],"mode":"mock"})
        ready = self.wait(job, "gate", timeout=45)
        self.assertEqual(peak, 2)
        self.assertTrue(all(g["finished"] for g in ready["groups"]))
        self.assertCountEqual(built, ["A","B","C","D"])
        self.assertEqual(first_ideas, {"A":2,"B":5,"C":2,"D":2})

    def test_poker_reveals_together_and_keeps_resolution_versions(self):
        project = self.reviews.create(handoff("cly-handoff"))
        pid = project["id"]
        self.reviews.change(pid, "evaluate", {})
        self.reviews.change(pid, "propose", {"selection":"merge","expected_version":0})
        slow = Event()
        calls = []

        def model(stage, context):
            if stage == "discussion_deliberate":
                self.assertTrue(context["other_claims"])
                return {"reviews":[dict(topic_id=topic["id"], summary="对照对方做法后保留管理员处理入口。",
                    source_option_ids=[option["id"] for option in topic["options"][:1]]) for topic in context["topics"]]}
            if stage == "discussion_vote":
                first = context["round"] == 1
                group = context["group"]["id"]
                if first and group == "B" and not slow.wait(6):
                    raise AgentError("fixture waited too long")
                calls.append((context["round"], group, context["suggestions"], context["previous_reveal"]))
                votes = []
                for topic in context["topics"]:
                    if first:
                        option = next((o for o in topic["options"] if group in o["groups"]), None)
                    else:
                        option = next(o for o in topic["options"] if not o.get("needs_human"))
                    votes.append(dict(topic_id=topic["id"], option_id=option["id"] if option else None,
                        points=(2 if group=="A" else 13) if first and option else 3 if option else None,
                        reason="小组公开说明"))
                if first and group == "A":
                    votes[0]["ask"] = {"to":"B","text":"已有预约怎么处理？"}
                return {"votes":votes}
            if stage == "discussion_reply":
                self.assertEqual(context["group"]["id"], "B")
                self.assertEqual(context["questions"][0]["sender"], "A")
                return {"answers":[{"id":q["id"],"text":"保留已有预约。" * 160} for q in context["questions"]]}
            if stage == "discussion_moderate":
                return {"recommendations":[]}
            if stage == "steward_plan":
                return {"modules":[]}
            raise AssertionError(stage)

        self.agent = model
        initial = self.wait(self.pipeline.start(None, {"discussion_mode":"poker", "discussion_pause":True,
            "mode":"mock", "gates":["plan"]}, pid), "gate")
        self.assertEqual(initial["gate"], "discussion")
        self.assertEqual(initial["discussion"]["latest"]["version"], 1)
        self.assertEqual(initial["discussion"]["version_marks"][0]["version"], 1)
        key = initial["id"]
        try:
            self.pipeline.discussions.command(key, {"action":"advance"})
            end = time.monotonic()+4
            while time.monotonic()<end:
                inflight = self.pipeline.public(key)["discussion"]["active"]
                if inflight and inflight["submitted"] == ["A"]:
                    break
                time.sleep(.03)
            self.assertEqual(inflight["submitted"], ["A"])
            self.assertNotIn("results", inflight)
            self.assertNotIn("ballots", inflight)
            self.pipeline.discussions.command(key, {"action":"suggest","group_id":"B",
                                                     "text":"已确认已有预约保留，请在下轮核对。"})
        finally:
            slow.set()
        first = self.wait(initial, "gate")
        round1 = first["discussion"]["rounds"][0]
        self.assertEqual(round1["version"], 1)
        self.assertTrue(all(len(entry["votes"]) == 2 for entry in round1["results"]))
        self.assertFalse(any(entry["agreed"] for entry in round1["results"]))
        self.assertFalse(round1["notes"])
        self.assertEqual(list(round1["answers"].values()), ["保留已有预约。" * 160])
        topic = first["discussion"]["topics"][0]
        self.pipeline.discussions.command(key, {"action":"add_option","topic_id":topic["id"],"text":"保留已确认的预约。"})
        self.pipeline.discussions.command(key, {"action":"advance"})
        second = self.wait(initial, "gate")
        round2 = second["discussion"]["rounds"][1]
        self.assertEqual(round2["version"], 2)
        self.assertEqual(round2["notes"][0]["from_round"], 2)
        self.assertTrue(all(entry["agreed"] for entry in round2["results"]))
        self.assertTrue(all(prior and bool(notes) == (group == "B") for number, group, notes, prior in calls if number == 2))
        self.assertEqual(set(round2["deliberations"]), {"A", "B"})
        self.assertEqual(first["discussion"]["rounds"][0], second["discussion"]["rounds"][0])
        self.pipeline.chat(key, "继续")
        handed = self.wait(initial, "gate")
        self.assertEqual(handed["gate"], "plan")
        published = self.reviews.snapshot(self.reviews.get(pid))["specification"]
        self.assertEqual(published["status"], "confirmed")
        self.assertTrue(all(item["resolution"] is not None for item in published["open_items"]))

    def test_poker_human_change_does_not_bypass_round_limit(self):
        initial = self.wait(self.pipeline.start(
            "做一个实验室设备预约系统。列出设备，管理员可以停用设备并处理预约。",
            {"discussion_mode":"poker", "discussion_rounds":1, "mode":"mock", "gates":["plan"]}), "gate")
        key = initial["id"]
        drafts = initial["discussion"]["drafts"]
        self.assertEqual(len(drafts), 2)
        self.assertTrue(initial["discussion"]["materials"]["A"]["ideas"])
        checkpoint = initial
        self.assertEqual(len(checkpoint["discussion"]["rounds"]), 1)
        pending = [topic for topic in checkpoint["discussion"]["topics"] if not topic["resolved"]]
        self.assertTrue(pending)
        with self.assertRaisesRegex(ValueError, "还有议题未收敛"):
            self.pipeline.chat(key, "继续")
        with self.assertRaisesRegex(ValueError, "讨论已更新"):
            self.pipeline.discussions.command(key, {"action":"suggest","text":"重复提交","expected_revision":-1})
        for topic in pending:
            edit = self.pipeline.discussions.command(key, {"action":"resolve","topic_id":topic["id"],
                "text":"停用后禁止新增预约，保留已确认的预约。","reason":"已有预约需要另行协商。"})
        self.assertTrue(all(topic["resolved"] for topic in edit["discussion"]["topics"]))
        self.assertTrue(any("人工决定" in item["reason"] for item in edit["discussion"]["latest"]["decisions"]))
        self.assertEqual(edit["discussion"]["version_marks"][-1]["version"], edit["discussion"]["latest"]["version"])
        pid = initial["project_id"]
        spec = self.reviews.snapshot(self.reviews.get(pid))["specification"]
        saved = self.reviews.change(pid, "save", {**spec, "expected_version":spec["version"],
                                                 "notes_markdown":"评审补充了交接备注。"})
        with self.assertRaisesRegex(ValueError, "评审页已有变更"):
            self.pipeline.chat(key, "继续")
        synced = self.pipeline.discussions.command(key, {"action":"sync_spec"})
        self.assertEqual(synced["discussion"]["latest"]["version"], saved["latest_version"])
        self.assertEqual(synced["discussion"]["rounds"], checkpoint["discussion"]["rounds"])
        self.pipeline.chat(key, "继续")
        self.assertEqual(self.wait(initial, "gate")["gate"], "plan")

    def test_open_poker_on_a_project_with_an_existing_plan(self):
        original = self.wait(self.pipeline.start("做一个预约系统。用户可以查看时段并提交预约。",
            {"mode":"mock","gates":["plan"]}), "gate")
        parent_id = original["project_id"]
        saved_project = self.workspace.project(parent_id)
        self.assertEqual(saved_project["review"]["specification"]["status"], "confirmed")
        self.assertIsNotNone(saved_project["planning"])

        round_job = self.wait(self.pipeline.start(None, {"discussion_pause":True, "gates":["plan"]},
            source_project_id=parent_id), "gate")
        self.assertEqual(round_job["gate"], "discussion")
        self.assertEqual(round_job["settings"]["discussion_mode"], "poker")
        self.assertNotEqual(round_job["project_id"], parent_id)
        self.assertEqual(round_job["discussion"]["drafts"], saved_project["review"]["drafts"])
        self.assertEqual(self.workspace.project(parent_id), saved_project)

    def test_poker_forks_snapshot_and_merges_selected_decision(self):
        main = self.wait(self.pipeline.start("管理员可以停用设备并处理已有预约。",
            {"discussion_mode":"poker","discussion_pause":True,"mode":"mock"}), "gate")
        command = self.pipeline.discussions.command
        main_id = main["id"]
        topic = main["discussion"]["topics"][0]["id"]
        updated = command(main_id, {"action":"fork","version":1,"text":"探索管理员逐条处理预约。"})
        child_id = updated["discussion"]["branches"][0]["job_id"]
        child = self.pipeline.public(child_id)
        self.assertNotEqual(child["project_id"], main["project_id"])
        command(child_id, {"action":"resolve","topic_id":topic,"text":"由管理员逐条处理未开始的预约。",
                           "reason":"保留处理例外的能力。"})
        preview = command(main_id, {"action":"compare_branch","branch_id":child_id})
        self.assertEqual(preview["main_version"],1)
        self.assertEqual([row["id"] for row in preview["changes"]],[topic])
        merged = command(main_id, {"action":"merge_branch","branch_id":child_id,"selected":[topic],
                       "main_version":preview["main_version"],"branch_version":preview["branch_version"]})
        self.assertEqual(merged["discussion"]["latest"]["version"],2)
        self.assertEqual(merged["discussion"]["version_marks"][-1]["branch_id"],child_id)

    def test_one_requirement_message_completes_without_human_confirmation(self):
        job = self.pipeline.start("# 团队图文分享\n\n- 用户可以创建并浏览图文笔记。", {})
        done = self.wait(job)
        review = self.reviews.get(done["project_id"])
        spec = review["versions"][-1]
        self.assertEqual(spec["confirmed_by"], "steward")
        self.assertTrue(all(o["resolution"] for o in spec["open_items"]))
        self.assertEqual(done["execution"]["done"], done["execution"]["total"])
        self.assertEqual([m["role"] for m in done["messages"]].count("user"), 1)
        self.assertNotIn("drafts", done)
        self.assertEqual(len(done["groups"]), 2)
        self.assertEqual(done["summary"]["mode"], "mock")
        with self.store._lock:
            origins = list(self.store.db.execute("SELECT actor_id FROM review_records"))
        self.assertTrue(origins)
        self.assertTrue(all(row["actor_id"] == "steward" for row in origins))

    def test_development_task_recovers_after_more_than_ten_retries(self):
        class OneFailingModule(Worker):
            failures = 0

            def execute(self, request):
                result = super().execute(request)
                if request["task"]["title"] == "图文笔记发布" and self.failures < 11:
                    self.failures += 1
                    result.update(status="failed", artifacts=[], error={
                        "code": "OUTPUT_INVALID", "message": "笔记模块语法校验失败",
                        "retryable": False, "details": {},
                    })
                return result

        self.workspace.dispatch.worker = OneFailingModule(mode="mock")
        job = self.pipeline.start("做一个图文笔记应用，用户可以发布笔记，关注点赞作者",
                                  {"mode": "mock", "parallel": 1})
        result = self.wait(job, "completed", timeout=45)
        run = self.workspace.run(result["project_id"], result["run_id"])
        self.assertEqual(run["tasks"]["T2"]["state"], "done")
        self.assertEqual(len(run["tasks"]["T2"]["attempts"]), 12)
        self.assertEqual([run["tasks"][key]["state"] for key in ("T3", "T4", "T5")], ["done"]*3)
        self.assertEqual(run["tasks"]["T6"]["state"], "done")

    def test_optional_confirmation_can_be_removed_without_restarting(self):
        job = self.pipeline.start("# 做一个待办应用", {"gates":["plan"], "group_count":3,
            "prompts":["A：先做清单与排序"]})
        paused = self.wait(job, "gate")
        self.assertEqual(paused["gate"], "plan")
        self.assertEqual(paused["groups"][0]["prompt"], "A：先做清单与排序")
        self.assertEqual(len(paused["groups"]), 3)
        self.assertIsNone(paused["run_id"])
        project = self.workspace.project(paused["project_id"])
        plan = project["planning"]["plan"]
        plan["tasks"][0]["title"] = "人工调整后的第一项"
        saved = self.workspace.plans.save(project["review"], plan["version"], plan["tasks"])
        self.pipeline.set_gates(job["id"], [])
        done = self.wait(job)
        actual = self.workspace.project(done["project_id"])["run"]
        self.assertEqual(actual["plan_ref"]["version"], saved["plan"]["version"])
        self.assertEqual(self.workspace.plans.latest(done["project_id"])["plan"]["tasks"][0]["title"],
                         "人工调整后的第一项")
        replan = self.pipeline.chat(done["id"], "重新开始任务编排，让我单步调试")
        checkpoint = self.wait(replan, "gate")
        self.assertEqual(checkpoint["id"], done["id"])
        self.assertEqual(checkpoint["project_id"], done["project_id"])
        self.assertEqual(checkpoint["gate"], "plan")
        self.pipeline.chat(checkpoint["id"], "继续", "continue")
        for _ in range(100):
            debug = self.pipeline.public(checkpoint["id"])
            if debug["run_id"]:
                break
            time.sleep(.05)
        run = self.workspace.run(debug["project_id"], debug["run_id"])
        self.assertEqual(run["mode"], "manual")
        self.assertTrue(all(not task["attempts"] for task in run["tasks"].values()))
        self.workspace.action(debug["project_id"], run["id"], "advance",
                              {"expected_revision":run["revision"], "single":True})
        for _ in range(100):
            run = self.workspace.run(debug["project_id"], run["id"])
            if run["tasks"]["T1"]["state"] == "review":
                break
            time.sleep(.05)
        self.assertEqual(run["tasks"]["T1"]["state"], "review")
        self.assertEqual(sum(len(task["attempts"]) for task in run["tasks"].values()), 1)
        self.wait(self.pipeline.chat(debug["id"], "暂停", "pause"), "paused")

    def test_existing_draft_uses_model_to_resolve_conflicts_without_handoff_forms(self):
        project = self.reviews.create(handoff())
        id_ = project["id"]
        self.reviews.change(id_, "evaluate", {})
        self.reviews.change(id_, "propose", {"selection":"merge","expected_version":0})
        calls = []

        def model(stage, context):
            calls.append(stage)
            if stage == "steward_decisions":
                return {"decisions": [{"id":item["id"],"choice":"停用后拒绝新预约，已有预约保留。",
                    "reason":"不改变已经受理的预约。"} for item in context["issues"]]}
            if stage == "steward_plan":
                return {"modules": []}
            if stage == "steward_review":
                return {"approved":True,"reason":"产物与当前任务对应。"}
            raise AssertionError(stage)

        self.agent = model
        done = self.wait(self.pipeline.start(None, {"mode":"mock"}, id_))
        self.assertEqual(done["project_id"], id_)
        self.assertIn("steward_decisions", calls)
        self.assertIn("steward_review", calls)
        self.assertTrue(all(o["resolution"] for o in self.reviews.get(id_)["versions"][-1]["open_items"]))

    def test_chat_revises_project_without_replacing_existing_artifacts(self):
        first = self.wait(self.pipeline.start("做一个待办应用，可以新增任务。", {}))
        second = self.wait(self.pipeline.chat(first["id"], "加上任务截止日期。"))
        self.assertEqual(second["phase"], 2)
        self.assertNotEqual(second["project_id"], first["project_id"])
        self.assertIn("加上任务截止日期", second["markdown"])
        self.assertEqual(self.pipeline.public(first["id"])["status"], "completed")
        third = self.wait(self.pipeline.chat(second["id"], "把分组改成三组，并发上限设为二。"))
        self.assertEqual(len(third["groups"]), 3)
        self.assertEqual(third["settings"]["parallel"], 2)
        self.assertEqual(third["markdown"], second["markdown"])

    def test_models_design_groups_and_create_git_output(self):
        calls = []
        verification_reviews = []
        verification_feedback = "验收代码需要补充失败场景。"

        def model(stage, context):
            calls.append(stage)
            if stage == "steward_groups":
                return {"groups":[{"focus": "快速交付", "prompt": "选最小足够实现"},
                                  {"focus": "易于维护", "prompt": "梳理边界与长期维护"}]}
            if stage in ("idea", "challenge", "draft"):
                return intake_model(stage, context)
            if stage in ("evaluate", "synthesize"):
                return synthesis.mock_agent(stage, context)
            if stage == "steward_decisions":
                return {"decisions":[{"id":i["id"],"choice":"允许发布公开笔记。","reason":"按首版要求实现。"} for i in context["issues"]]}
            if stage == "steward_plan":
                return {"modules": []}
            if stage == "steward_review":
                if "tasks" in context and not any("测试修复条件" in t["completion_condition"] for t in context["tasks"]):
                    return {"approved":False,"reason":"T2 缺少异常场景的条件。"}
                if context.get("task", {}).get("phase") == "verification":
                    verification_reviews.append(context["task"]["id"])
                    if len(verification_reviews) == 1:
                        return {"approved": False, "reason": verification_feedback, "findings": [{
                            "requirement_id": context["task"]["requirement_ids"][0],
                            "path": "tests/test_integration.py", "observed": "def publish():",
                            "expected": "覆盖失败场景",
                        }]}
                return {"approved":True,"reason":"示例代码与任务对应。"}
            if stage == "steward_plan_repair":
                self.assertIn("T2 缺少异常场景", context["review_feedback"])
                task = next(t for t in context["tasks"] if t["id"]=="T2")
                return {"changes":[{"id":"T2","completion_condition":task["completion_condition"]+"测试修复条件"}]}
            raise AssertionError(stage)

        slices = []
        class Executor:
            def run_step(self, request, task, stage, provider):
                outputs = task["outputs"]
                path = outputs[0]["path"]
                if path=="docs/api-contract.json":
                    module = request.get("contract_slice")
                    self_check.assertIsNotNone(module,"A monolithic contract would hit the observed 4096-token cap")
                    self_check.assertLessEqual(stage["max_output_tokens"],2048)
                    slices.append(module["name"])
                    route = "/api/admin/notes" if module["name"] == "notes" else "/api/"+module["name"]
                    text = json.dumps({"endpoints":[{"method":"POST","path":route,
                        "handler":"create_"+module["name"],"request":["title"],"response":["id"]}]})
                    if module["name"] == "follows":
                        attempt = slices.count("follows")
                        if attempt == 1:
                            text = text.replace(route, "/api/admin/notes")
                        elif attempt == 2:
                            self_check.assertIn("路由重复", request["contract_correction"])
                            text = '{"endpoints":['
                        else:
                            self_check.assertEqual(request["contract_previous_output"], '{"endpoints":[')
                elif path=="docs/technical-handoff.md":
                    self_check.assertIn("docs/api-contract.json",request["generated_files"])
                    text = "接口以 docs/api-contract.json 为准。"
                elif path.startswith("app/") and path.endswith("routes.py"):
                    self_check.assertIn("docs/api-contract.json",request["upstream_files"])
                    text = "def routes():\n    return []\n"
                else:
                    text = "def publish():\n    return True\n"
                return LLMResult(text, 1, 1)
        self_check = self

        self.agent = model
        self.reviews.agent = {"agent":model}
        self.workspace.dispatch.worker = Worker(mode="mock", executor=Executor(), provider=object())
        from se_agent.candidate_checks import evidence
        def run_check(workspace, image, kind, path, command):
            return evidence(kind, path, "passed", "测试夹具", exit_code=0)

        with (tempfile.TemporaryDirectory() as tmp,
              patch("se_agent.worker.inspect_image", return_value=("test-image", "")),
              patch("se_agent.worker.run_check", side_effect=run_check)):
            repo = Path(tmp)/"real-project"
            job = self.pipeline.start("做一个图文笔记应用，用户可以发布笔记，关注点赞作者",
                                      {"directory":str(repo), "mode":"real", "gates":["verification"]})
            def wait_for_verification(after_attempts=0):
                deadline = time.monotonic() + 35
                while time.monotonic() < deadline:
                    result = self.pipeline.public(job["id"])
                    if result["status"] == "failed":
                        self.fail(result["error"])
                    task_id = result.get("waiting_for_verification")
                    if task_id:
                        task = self.workspace.run(result["project_id"], result["run_id"])["tasks"][task_id]
                        if len(task["attempts"]) > after_attempts and task["state"] == "review":
                            return result, task
                    time.sleep(.08)
                self.fail("未进入人工验收")

            gate, pending = wait_for_verification()
            self.assertEqual(len(pending["attempts"]), 2)
            self.assertEqual(len(verification_reviews), 2)
            self.assertTrue(any(verification_feedback in event.get("detail", "") for event in gate["events"]))
            running = self.workspace.project(gate["project_id"])
            feedback = "发布失败场景缺少响应断言，补充验证后再交付。"
            run = running["run"]
            before_return = run["latest_event_seq"]
            untouched = run["tasks"]["T3"]["artifacts"]
            run = self.workspace.action(gate["project_id"], run["id"], "verification-return",
                {"expected_revision":run["revision"], "task_id":pending["task_id"],
                 "target_task_id":"T2", "note":feedback})
            self.assertEqual(run["mode"], "auto")
            self.assertEqual(run["tasks"]["T3"]["artifacts"], untouched)
            previously_pending = {a["attempt_id"] for a in pending["artifacts"] if a["status"] == "draft"}
            self.assertTrue(previously_pending)
            self.assertTrue(all(a["status"] == "superseded" for a in run["tasks"][pending["task_id"]]["artifacts"]
                                if a["attempt_id"] in previously_pending))
            self.assertTrue(any(feedback in str(event["payload"])
                                for event in self.store.events(run["id"], after=before_return)["items"]))
            _, task = wait_for_verification(len(pending["attempts"]))
            run = self.workspace.run(gate["project_id"], run["id"])
            self.workspace.action(gate["project_id"], run["id"], "review", {
                "expected_revision":run["revision"], "task_id":task["task_id"], "decision":"approve",
                "expected_versions":{a["output_id"]:a["version"] for a in task["artifacts"] if a["status"]=="draft"},
                "note":"测试夹具确认返工与下游依赖已重新放行。"})
            done = self.wait(job)
            data = self.workspace.project(done["project_id"])
            commits = [a for t in data["run"]["tasks"].values() for a in t["artifacts"] if a["kind"]=="git_commit"]
            self.assertTrue(commits)
            plan = data["planning"]["plan"]
            modules = [t for t in plan["tasks"] if t["phase"]=="development"]
            integration = next(t for t in plan["tasks"] if t["phase"] == "integration")
            verification = next(t for t in plan["tasks"] if t["phase"] == "verification")
            delivery = next(t for t in plan["tasks"] if t["phase"] == "documentation")
            self.assertTrue(set(t["id"] for t in modules) <= set(integration["depends_on"]))
            self.assertEqual(verification["depends_on"], [integration["id"]])
            self.assertEqual(delivery["depends_on"], [verification["id"]])
            self.assertGreaterEqual(len(modules),4)
            self.assertCountEqual(slices,["notes","follows","follows","follows","reactions"])
            self.assertTrue(all(t["depends_on"]==["T1"] and len(t["outputs"])>=3 for t in modules))
            self.assertEqual([t["id"] for t in modules if "测试修复条件" in t["completion_condition"]], ["T2"])
            self.assertEqual(calls.count("steward_plan_repair"), 1)
            verifier = self.store.verifier_for(done["project_id"])
            final_commit = done["delivery"]["git_commit"]
            for t in modules:
                self.assertTrue(all(verifier.is_ancestor(a["commit_sha"],final_commit)
                                    for a in data["run"]["tasks"][t["id"]]["artifacts"] if a["status"]=="approved"))
            for expected in ("docs/technical-handoff.md","app/main.py","db/schema.sql"):
                self.assertTrue(verifier._git("show",final_commit+":"+expected).strip())
            contract = json.loads(verifier._git("show",final_commit+":docs/api-contract.json"))
            self.assertEqual(set(contract["modules"]),{"notes","follows","reactions"})
            self.assertEqual(contract["modules"]["notes"]["endpoints"][0]["path"], "/api/admin/notes")
            rebuilt = self.wait(self.pipeline.chat(done["id"],"按模块重新拆分"),"gate")
            self.assertEqual(rebuilt["project_id"],done["project_id"])
            self.assertEqual(rebuilt["gate"],"plan")
            self.assertIsNone(rebuilt["run_id"])
            self.assertTrue(verifier.exists(final_commit))
            self.assertTrue(Path(done["delivery"]["directory"],"workflow.json").is_file())
            self.assertTrue({"steward_groups","idea","evaluate","synthesize","steward_decisions",
                             "steward_plan","steward_review"}.issubset(calls), calls)
