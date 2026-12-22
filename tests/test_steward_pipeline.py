import json
from copy import deepcopy
import tempfile
import time
from pathlib import Path
from threading import Barrier, Event, Lock, RLock
import unittest
from unittest.mock import ANY, patch

from se_agent import synthesis
from se_agent.agent_client import AgentError
from se_agent.contracts import InvalidReference, InvalidState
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
    def test_unattended_goal_rounds_run_to_delivery_without_confirmation(self):
        settings = {"mode":"mock","goal_only":True,"delivery_strategy":"minimum",
                    "auto_iterations":1,"feedback_seconds":30}
        with patch.object(self.pipeline,"_schedule_iteration") as schedule:
            first = self.wait(self.pipeline.start("制作待办清单。",settings))
            self.assertIsNotNone(first["next_iteration_at"])
            self.assertEqual(first["runs"][0]["state"],"completed")
            self.pipeline.chat(first["id"],"支持按状态筛选待办",command="revise")
            self.pipeline._suggest_iteration(first["id"],first["next_iteration_at"])
            second = self.wait(first)
        self.assertEqual(second["phase"],2)
        self.assertEqual(second["runs"][0]["product_version"]["goal"],"支持按状态筛选待办")
        self.assertEqual(second["runs"][0]["parent_run"],first["run_id"])
        self.assertIsNone(second["next_iteration_at"])
        schedule.assert_called_once()

    def test_feedback_window_uses_steward_goal_when_no_user_goal_arrives(self):
        settings = {"mode":"mock","goal_only":True,"delivery_strategy":"minimum",
                    "auto_iterations":1,"feedback_seconds":30}
        with patch.object(self.pipeline,"_schedule_iteration"):
            first = self.wait(self.pipeline.start("制作待办清单。",settings))
            deadline = first["next_iteration_at"]

            def agent(stage, payload):
                if stage == "next_iteration":
                    return {"goal":"筛选已完成待办"}
                if stage == "steward_review":
                    return {"approved":True,"reason":"模拟验收证据已核对。"}
                return {}

            self.agent = agent
            self.pipeline._suggest_iteration(first["id"], deadline)
            second = self.wait(first)
        self.assertEqual(second["phase"],2)
        self.assertEqual(second["runs"][0]["product_version"]["goal"],"筛选已完成待办")
        self.assertEqual(second["runs"][0]["parent_run"],first["run_id"])

    def test_goal_card_starts_without_racing_and_records_iteration_parent(self):
        first = self.wait(self.pipeline.start("制作待办清单。", {
            "mode":"mock", "goal_only":True, "delivery_strategy":"minimum", "gates":["plan"]
        }), "gate")
        self.assertEqual(first["gate"], "plan")
        spec = self.workspace.project(first["project_id"])["review"]
        self.assertEqual(spec["drafts"], [])
        self.assertEqual(spec["specification"]["selection"], "goal")
        first = self.wait(self.pipeline.chat(first["id"], "开工", command="continue"))
        self.assertEqual(first["runs"][0]["product_version"]["number"], 1)
        second = self.wait(self.pipeline.chat(first["id"], "可以按状态筛选待办", command="revise"), "gate")
        if second["gate"] == "spec":
            second = self.wait(self.pipeline.chat(first["id"], "确认目标", command="continue"), "gate")
        second = self.wait(self.pipeline.chat(first["id"], "开工", command="continue"))
        self.assertEqual(second["runs"][0]["parent_run"], first["run_id"])
        self.assertEqual(second["runs"][0]["product_version"]["goal"], "可以按状态筛选待办")

    def test_task_repair_resumes_the_original_failed_automatic_run(self):
        original = self.wait(self.pipeline.start("制作待办清单。", {"mode":"mock", "gates":["plan"]}), "gate")
        self.assertEqual(original["gate"], "plan")
        project_id = original["project_id"]
        plan = self.workspace.plans.latest(project_id)["plan"]
        with self.store.tx():
            run_id = self.store.create_run(project_id, plan["id"], plan["version"], "auto")["id"]
            request = self.store.claim(run_id, "repair-test")[0]
            task_id = request["task"]["id"]
            self.store.report(run_id, request["attempt_id"], "repair-test", "failed",
                              error={"message":"初次校验失败"})
            self.store.set_dispatch(run_id, True)
            self.pipeline._update(original["id"], stage="develop", status="failed", run_id=run_id,
                                  gate=None, error="初次校验失败", retries={task_id: 5})
        body = dict(run_id=run_id, expected_revision=self.store.snapshot(run_id)["revision"],
                    task_id=task_id, attempt_id=request["attempt_id"], note="检查输入为空的情况")
        with self.assertRaisesRegex(InvalidState, "最新失败记录"):
            self.pipeline.repair_task(original["id"], {**body, "attempt_id":"outdated"})
        self.assertEqual(self.store.snapshot(run_id)["dispatch"], "paused")
        self.assertEqual(self.pipeline.public(original["id"])["status"], "failed")
        agent = lambda stage, context: {"intent":"task_repair", "handoff":{
            "source_task_id":task_id, "note":body["note"]}}
        with patch.object(self.pipeline, "agent", return_value=agent), patch.object(self.pipeline, "_spawn"):
            job = self.pipeline.chat(original["id"], f"为什么没通过？请把这个发给 {task_id} 修复")
        self.assertEqual(job["run_id"], run_id)
        self.assertIn(body["note"], job["messages"][-1]["text"])
        self.assertEqual(self.store.snapshot(run_id)["dispatch"], "active")
        self.pipeline._spawn(original["id"])
        completed = self.wait(job)
        self.assertEqual(completed["run_id"], run_id)
        self.assertEqual(len(self.store.snapshot(run_id)["tasks"][task_id]["attempts"]), 2)

    def test_fresh_chat_exposes_discussion_before_first_draft(self):
        with patch.object(self.pipeline, "_spawn"):
            fresh = self.pipeline.start("生成小学算术试卷。", {})
            classic = self.pipeline.start("生成小学算术试卷。", {"discussion_mode": "classic"})
        self.assertEqual(fresh["discussion"]["step"], "preparing")
        self.assertEqual(fresh["discussion"]["version_marks"], [])
        self.assertIsNone(classic.get("discussion"))


    def test_classic_proposal_room_exposes_live_materials_scores_and_private_group_chat(self):
        with patch.object(self.pipeline, "_spawn"):
            job = self.pipeline.start("生成小学算术试卷。", {"discussion_mode":"classic"})
        key = job["id"]
        self.pipeline._update(key, stage="race", groups=[
            {"id":"A","focus":"出题","prompt":"负责出题"},
            {"id":"B","focus":"版式","prompt":"负责版式"}])
        self.pipeline.discussions.material(key, "A", "idea",
            {"role":"出题 Agent","proposal":"按运算和位数出题","risk":"注意除零"})
        live = self.pipeline.public(key)
        self.assertFalse(live["proposal_room"]["drafts"])
        self.assertEqual(live["proposal_room"]["materials"]["A"]["ideas"][0]["risk"], "注意除零")
        with patch.object(self.pipeline, "agent", return_value=lambda stage, ctx: {"answer":ctx["group_id"]+" 组收到"}):
            reply = self.pipeline.discussions.command(key, {"action":"group_chat","group_id":"A","text":"检查除法"})
        turn, = reply["proposal_room"]["turns"]
        self.assertEqual((turn["group_id"],turn["state"],turn["answer"]), ("A","answered","A 组收到"))
        finished = self.wait(self.pipeline.start("生成口算试卷。", {"discussion_mode":"classic","mode":"mock","gates":["spec"]}), "gate")
        room = finished["proposal_room"]
        self.assertGreater(len(room["drafts"]), 0)
        self.assertEqual(len(room["drafts"]),len(room["evaluations"]))
        self.assertTrue(room["versions"])
        latest = room["versions"][-1]
        selected = self.reviews.version_handoff(finished["project_id"],latest["id"],latest["version"])
        self.assertEqual(len(selected["evaluations"]), len(room["evaluations"]))

    def test_plan_rejection_reaches_spec_editor_and_resumes_same_project(self):
        project = self.reviews.create(handoff())
        pid = project["id"]
        self.reviews.change(pid, "evaluate", {})
        original = self.reviews.change(pid, "propose", {"selection":"merge","expected_version":0})["specification"]
        issue = original["open_items"][0]
        decision = original["decisions"][0]
        decision["requirement_ids"] = sorted(set(decision["requirement_ids"]) | set(issue["affected_requirement_ids"]))
        issue.update(resolution=decision["choice"], decision_id=decision["id"])
        original = self.reviews.change(pid, "save", {**original, "expected_version":original["version"]})["specification"]
        self.reviews.change(pid, "confirm", {"expected_version":original["version"]})
        reason = "T3 要求未登录可预约，但接口规则要求先登录，无法编写验收用例。"
        task = {"id":"T3","title":"设备预约","completion_condition":"预约前验证身份"}
        with patch.object(self.pipeline, "_spawn"):
            job = self.pipeline.start("设备预约", {})
            key = job["id"]
            self.pipeline._update(key, project_id=pid, stage="plan")
            versions = []
            def plan(job_key, project_id, config, agent):
                version = self.workspace.project(project_id)["review"]["specification"]["version"]
                versions.append(version)
                if len(versions) == 1:
                    self.pipeline._return_spec(job_key, project_id, version, reason, [task])
                else:
                    self.assertEqual(self.pipeline._read(key)["spec_return"]["reason"], reason)
                    review = self.workspace.project(project_id)["review"]
                    self.workspace.plans.generate(review, version)
            decision = original["decisions"][0]["id"]
            def editor(stage, context):
                self.assertEqual(stage, "spec_repair")
                self.assertEqual(context["review_feedback"], reason)
                self.assertEqual(context["tasks"], [task])
                return {"changes":[{"id":decision,"choice":"访客可查设备；提交预约前须登录。","reason":"统一预约入口与接口权限。"}]}
            self.agent = editor
            self.pipeline.set_gates(key, ["plan"])
            with patch.object(self.pipeline, "_prepare_plan", side_effect=plan):
                self.pipeline._advance(key)
            revised = self.workspace.project(pid)["review"]["specification"]
            self.assertEqual(versions,[original["version"],original["version"] + 2])
            self.assertIn(reason, revised["notes_markdown"])
            self.assertIn("提交预约前须登录", revised["markdown"])
            self.assertEqual(revised["open_items"][0]["resolution"], revised["decisions"][0]["choice"])
            self.assertEqual(revised["open_items"][0]["decision_id"], decision)
            self.assertEqual(revised["decisions"][1:],original["decisions"][1:])
            self.assertEqual(self.pipeline.public(key)["gate"], "plan")

    def test_returned_spec_reuses_the_workflow_and_repairs_only_the_affected_task(self):
        job = self.wait(self.pipeline.start("# 做一个待办应用，可以新增待办。", {"gates":["plan"]}), "gate")
        key, project_id = job["id"], job["project_id"]
        with tempfile.TemporaryDirectory() as tmp:
            project = self.workspace.configure_target(project_id, str(Path(tmp)/"output"), real=True)
            spec = project["review"]["specification"]
            decision = spec["decisions"][0]
            plan = project["planning"]["plan"]
            tasks = plan["tasks"]
            target = next(task for task in tasks if task["phase"] == "development")
            unaffected = tasks[-1]
            unaffected["title"] = "人工调整的交付任务"
            base = self.workspace.plans.save(project["review"], plan["version"], tasks, 1)["plan"]
            feedback = f"{target['id']} 绑定的 {decision['id']} 与验收规则不一致。"
            fixed = "验收新规则：名称必须非空，空名称不保存。"
            contexts = []

            def model(stage, context):
                if stage == "spec_repair":
                    self.assertEqual(context["review_feedback"], feedback)
                    return {"changes":[{"id":decision["id"], "choice":"待办名称必须非空。", "reason":"统一验收条件。"}]}
                if stage == "steward_plan_repair":
                    self.assertEqual(context["review_feedback"], "开发任务的验收需覆盖空名称。")
                    return {"changes":[{"id":target["id"], "completion_condition":fixed}]}
                self.assertEqual(stage, "steward_review")
                contexts.append(context)
                if len(contexts) == 1:
                    return {"approved":False, "return_to":"specification", "reason":feedback}
                if len(contexts) == 2:
                    self.assertIn("retained_workflow", context)
                    return {"approved":False, "reason":"开发任务的验收需覆盖空名称。"}
                return {"approved":True, "reason":"用例覆盖空名称，交付任务保持原样。"}

            self.agent = model
            ref = self.pipeline.public(key)["confirmation"]
            result = self.wait(self.pipeline.chat(key, "继续", "continue", confirmation=ref), "gate")
            self.assertEqual(result["gate"], "plan")
            self.assertIsNone(result["run_id"])
            latest = self.workspace.plans.latest(project_id)["plan"]
            self.assertGreater(latest["spec_ref"]["version"], base["spec_ref"]["version"])
            self.assertEqual(latest["max_parallel"], 1)
            self.assertEqual([task["id"] for task in latest["tasks"]], [task["id"] for task in tasks])
            self.assertEqual(next(task for task in latest["tasks"] if task["id"] == target["id"])["completion_condition"], fixed)
            self.assertEqual(latest["tasks"][-1], base["tasks"][-1])
            self.assertTrue(any(event["title"] == "沿用上一版任务和依赖，核对新版方案" for event in result["events"]))
            self.assertEqual(self.store.get_plan(project_id, base["id"], base["version"])["plan"], base)
            entry, = result["spec_handoffs"]
            self.assertEqual(entry["reason"], feedback)
            self.assertEqual(entry["source_version"], base["spec_ref"]["version"])
            self.assertEqual(entry["source_plan"], {"id":base["id"], "version":base["version"]})
            self.assertEqual(entry["revised_version"], latest["spec_ref"]["version"])
            self.assertEqual(entry["confirmed_version"], latest["spec_ref"]["version"])
            self.assertEqual(entry["result_plan"], {"id":latest["id"], "version":latest["version"]})
            self.assertEqual(self.pipeline.public(key)["spec_handoffs"][0]["handoff_id"], entry["handoff_id"])

    def test_opening_spec_editor_keeps_progress_until_changes_are_applied(self):
        job = self.wait(self.pipeline.start("做一个图文笔记应用，用户可以发布笔记。",
                                             {"mode":"mock","gates":["plan"]}), "gate")
        project_id = job["project_id"]
        old = self.workspace.project(project_id)
        version = old["review"]["specification"]["version"]
        opened = self.pipeline.chat(job["id"], "编辑当前方案", "edit_spec", {"project_id":project_id})
        self.assertEqual((opened["stage"], opened["gate"]), (job["stage"], job["gate"]))
        self.assertEqual(opened["project_id"], project_id)
        self.assertEqual(opened.get("spec_handoffs"), job.get("spec_handoffs"))
        latest = self.workspace.project(project_id)
        self.assertEqual(latest["review"]["specification"], old["review"]["specification"])
        self.assertEqual(latest["review"]["drafts"], old["review"]["drafts"])
        self.assertEqual(latest["planning"], old["planning"])
        old_plan = old["planning"]["plan"]
        unchanged = self.pipeline.chat(job["id"], "应用修改", "apply_spec_edit",
                                       {"project_id":project_id, "expected_version":version})
        self.assertEqual((unchanged["stage"], unchanged["gate"]), (job["stage"], job["gate"]))
        with self.assertRaisesRegex(InvalidState, "方案版本已变化"):
            self.pipeline.chat(job["id"], "应用修改", "apply_spec_edit",
                               {"project_id":project_id, "expected_version":version - 1,
                                "notes_markdown":"不应写入"})
        planned = self.wait(self.pipeline.chat(job["id"], "应用修改", "apply_spec_edit",
            {"project_id":project_id, "expected_version":version, "notes_markdown":"补充说明"}), "gate")
        self.assertEqual(planned["gate"], "plan")
        self.assertEqual(planned["spec_handoffs"][-1]["kind"], "manual_revision")
        self.assertEqual(planned["spec_handoffs"][-1]["source_version"], version)
        new_plan = self.workspace.plans.latest(project_id)["plan"]
        self.assertEqual(new_plan["spec_ref"]["version"], version + 1)
        self.assertEqual(planned["spec_handoffs"][-1]["result_plan"],
                         {"id":new_plan["id"], "version":new_plan["version"]})
        self.assertEqual(new_plan["tasks"], old_plan["tasks"])
        self.assertEqual(new_plan["max_parallel"], old_plan["max_parallel"])

    def test_conflicting_repository_can_be_replaced_without_redoing_the_spec(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            other = self.reviews.create(handoff())["id"]
            existing = root / "other-project"
            self.workspace.configure_target(other, str(existing), real=True)
            job = self.wait(self.pipeline.start("做一个待办应用。", {"gates":["spec","plan"],
                "directory":str(existing)}), "gate")
            key, project = job["id"], job["project_id"]
            self.agent = lambda *_: self.fail("仓库选择失败时无需调用模型")
            failed = self.pipeline.chat(key, "继续", "continue", confirmation=job["confirmation"])
            deadline = time.monotonic() + 8
            while failed["status"] != "failed" and time.monotonic() < deadline:
                time.sleep(.03)
                failed = self.pipeline.public(key)
            self.assertEqual(failed["failure"]["failure_code"], "PROJECT_REPOSITORY_CONFLICT")
            self.assertIsNone(failed["target"]["repo"])
            version = self.workspace.project(project)["review"]["specification"]["version"]
            repository, delivery = root / "chosen-repo", root / "chosen-delivery"
            self.workspace.configure_target(project, str(repository), real=True, intent="new",
                                            delivery_path=str(delivery))
            self.agent = None
            continued = self.wait(self.pipeline.chat(key, "重试", "retry"), "gate")
            self.assertEqual(continued["gate"], "plan")
            self.assertEqual(continued["project_id"], project)
            self.assertEqual(continued["target"]["repo"], str(repository))
            self.assertEqual(Path(continued["target"]["delivery_directory"]).parent, delivery)
            self.assertEqual(continued["summary"]["version"], version)
            self.assertEqual(self.workspace.delivery.target(other)["repo"], str(existing))

    def test_switch_from_takeover_to_new_repository_at_plan_checkpoint(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            repo, output = root / "code", root / "output"
            job = self.wait(self.pipeline.start("做一个待办应用。", {
                "gates":["spec","plan"], "goal_only":True, "directory":str(repo),
                "delivery_directory":str(output), "repository_intent":"existing"}), "gate")
            key, project = job["id"], job["project_id"]
            version = job["confirmation"]["version"]
            self.agent = lambda *_: self.fail("仓库不存在时无需调用模型")
            self.pipeline.chat(key, "继续", "continue", confirmation=job["confirmation"])
            deadline = time.monotonic() + 8
            failed = self.pipeline.public(key)
            while failed["status"] != "failed" and time.monotonic() < deadline:
                time.sleep(.03)
                failed = self.pipeline.public(key)
            self.assertEqual(failed["failure"]["failure_code"], "EXISTING_REPOSITORY_REQUIRED")
            fixed = self.pipeline.chat(key, "不接手，改成新建项目")
            self.assertEqual((fixed["stage"], fixed["status"]), ("plan", "paused"))
            self.assertEqual(fixed["settings"]["repository_intent"], "new")
            self.assertEqual(fixed["target"]["repo"], str(repo))
            self.assertEqual(Path(fixed["target"]["delivery_directory"]).parent, output)
            self.assertTrue((repo / ".git").exists())
            self.assertFalse((output / ".git").exists())
            self.assertIsNone(fixed["target"].get("takeover"))
            self.agent = None
            planned = self.wait(self.pipeline.chat(key, "继续", "continue"), "gate")
            self.assertEqual(planned["gate"], "plan")
            self.assertEqual(planned["project_id"], project)
            self.assertEqual(self.workspace.project(project)["review"]["specification"]["version"], version)

    def test_existing_delivery_folder_is_not_used_as_a_code_repository(self):
        with tempfile.TemporaryDirectory() as folder:
            job = self.wait(self.pipeline.start("做一个待办应用。", {"gates":["spec","plan"]}), "gate")
            self.workspace.configure_target(job["project_id"], folder)
            self.agent = lambda *_: self.fail("等待选择仓库时无需调用模型")
            pending = self.pipeline.chat(job["id"], "继续", "continue", confirmation=job["confirmation"])
            deadline = time.monotonic() + 8
            while pending["status"] != "failed" and time.monotonic() < deadline:
                time.sleep(.03)
                pending = self.pipeline.public(job["id"])
            self.assertEqual(pending["failure"]["failure_code"], "PROJECT_LOCATION_REQUIRED")
            self.assertIsNone(pending["target"]["repo"])
            self.assertFalse((Path(folder) / ".git").exists())

    def test_plan_repair_replaces_python_entry_with_node_without_losing_health_check(self):
        from se_agent.candidate_checks import entry_check
        from se_agent.team_plan import fallback_modules
        modules = fallback_modules([{"id":"REQ-01","title":"试卷","text":"在浏览器生成试卷网页"}])
        self.assertNotIn("feed", [m["slug"] for m in modules])
        original = dict(id="T4", title="集成", phase="integration", depends_on=[], completion_condition="运行服务",
                        write_paths=["app/main.py","src/server/index.js"],
                        outputs=[dict(id="OUT-01",kind="git_commit",path="app/main.py",
                                      validation={"profile":"web","checks":["web_health"]}),
                                 dict(id="OUT-02",kind="git_commit",path="src/server/index.js")])
        change = {"id":"T4","title":"启动 Node 服务","remove_output_paths":["app/main.py"]}
        with self.assertRaises(ValueError):
            repair_tasks([original], {"changes":[change]})
        change["validation_path"] = "src/server/index.js"
        task, = repair_tasks([original], {"changes":[change]})
        self.assertEqual(task["write_paths"], ["src/server/index.js"])
        self.assertEqual([o["path"] for o in task["outputs"]],task["write_paths"])
        self.assertEqual(task["outputs"][0]["id"],"OUT-02")
        path, command = entry_check("web_health", task["outputs"])
        self.assertEqual((path, command[0]), ("src/server/index.js","node"))
        self.assertEqual(original["outputs"][0]["path"], "app/main.py")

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

    def test_restart_options_preserve_project_and_require_confirmation(self):
        job = self.wait(self.pipeline.start("制作待办清单。",{
            "mode":"mock","discussion_mode":"classic"}))
        pid = job["project_id"]
        old_run = job["run_id"]
        old_spec = self.workspace.project(pid)["review"]["specification"]
        checkpoint = job["restart"]
        replanned = self.wait(self.pipeline.chat(job["id"],"确认重新编排",command="replan",
                                                confirmation={"restart":checkpoint}),"gate")
        self.assertEqual(replanned["gate"],"plan")
        self.assertEqual(replanned["project_id"],pid)
        self.assertEqual(self.workspace.project(pid)["review"]["specification"]["version"],old_spec["version"])
        self.assertIn(old_run,[run["id"] for run in replanned["runs"]])
        with self.assertRaisesRegex(InvalidReference,"确认"):
            self.pipeline.chat(job["id"],"重新出案",command="rerace")
        reraced = self.wait(self.pipeline.chat(job["id"],"确认重新出案",command="rerace",
                                             confirmation={"restart":replanned["restart"]}),"gate")
        self.assertEqual((reraced["project_id"],reraced["gate"]),(pid,"spec"))
        self.assertIn(old_run,[run["id"] for run in reraced["runs"]])
        self.assertGreater(self.workspace.project(pid)["review"]["specification"]["version"],old_spec["version"])
        self.assertEqual(self.reviews.version_handoff(pid,old_spec["id"],old_spec["version"])["specification"],old_spec)
        reraced_spec = self.workspace.project(pid)["review"]["specification"]
        message = "我要的不是重新开始，是继承之前的继续迭代，重新出方案"
        inherited = self.pipeline.chat(job["id"], message)
        self.assertEqual((inherited["gate"], inherited["run_id"]), ("spec", None))
        self.assertEqual(inherited["spec_return"]["source_run"], old_run)
        self.assertEqual(inherited["spec_return"]["source_version"], old_spec["version"])
        new_spec = self.workspace.project(pid)["review"]["specification"]
        self.assertEqual(new_spec["version"], reraced_spec["version"] + 1)
        self.assertEqual((new_spec["status"], new_spec["decisions"]), ("draft", old_spec["decisions"]))
        self.assertEqual(self.reviews.version(pid, reraced_spec["id"], reraced_spec["version"]), reraced_spec)
        retried = self.pipeline.chat(job["id"], message)
        self.assertEqual(retried["confirmation"], inherited["confirmation"])
        approved = self.wait(self.pipeline.chat(job["id"],"确认方案",command="continue",
                                                confirmation=inherited["confirmation"]),"gate")
        self.assertEqual(approved["gate"],"plan")
        self.assertEqual(self.workspace.plans.latest(pid)["plan"]["spec_ref"]["version"], new_spec["version"])
        goals = self.pipeline.chat(job["id"], "精简方案")
        self.assertEqual(goals["gate"], "spec")
        lightweight = self.workspace.project(pid)["review"]
        self.assertEqual(lightweight["specification"]["selection"], "goal")
        self.assertEqual([item["choice"] for item in lightweight["specification"]["decisions"]],
                         [item["text"] for item in lightweight["requirement"]["items"]])
        self.assertIn(old_run, [run["id"] for run in goals["runs"]])

    def test_minimum_web_path_has_real_entry_and_test_before_independent_acceptance(self):
        settings = {"mode":"mock","goal_only":True,"delivery_strategy":"minimum","gates":["plan"]}
        job = self.wait(self.pipeline.start("做一个浏览器网页，选择运算后下载可打印的 A4 PDF 试卷。",settings), "gate")
        plan = self.workspace.plans.latest(job["project_id"])["plan"]
        build, verify, delivery = plan["tasks"]
        self.assertEqual(build["depends_on"],[])
        self.assertIn("app/main.py",build["write_paths"])
        self.assertIn("tests/test_entry_smoke.py",build["write_paths"])
        self.assertIn("web_health",build["outputs"][0]["validation"]["checks"])
        self.assertEqual(verify["depends_on"],[build["id"]])
        self.assertEqual(delivery["depends_on"],[verify["id"]])
        self.assertEqual(plan["max_parallel"],1)

    def test_repeated_defect_waits_for_arbitration_in_the_same_run(self):
        with patch.object(self.pipeline, "_spawn"):
            job = self.pipeline.start("制作待办清单。", {})
        row = self.pipeline._update(job["id"], project_id="test", run_id="RUN-TEST", stage="develop")
        failed = {"task_id": "T1", "state": "failed", "attempts": [{
            "id": "T1.3", "error": json.dumps({"message": "保存失败"})}]}
        other = {"task_id": "T2", "state": "ready"}
        run = dict(state="active", mode="auto", dispatch="active", plan_ref={"id":"P","version":1},
                   tasks={"T1":failed,"T2":other})
        plan = {"spec_ref":{"version":1}, "base_commit":"a"*40,
                "tasks":[{"id":"T1","phase":"development"}]}
        with (patch.object(self.workspace,"run",return_value=run),
              patch.object(self.store,"get_plan",return_value={"plan":plan}),
              patch.object(self.store,"repeated_repair",return_value={"consecutive_failures":3}),
              patch.object(self.store,"retry") as retry,
              patch.object(self.store,"snapshot",return_value=run),
              patch.object(self.store,"stop_run") as stop,
              patch.object(self.store.arbitration,"report") as report):
            self.assertFalse(self.pipeline._development(row,None))
            report.assert_not_called()
            other["state"] = "done"
            with self.assertRaises(InvalidState) as failure:
                self.pipeline._development(row,None)
            self.assertEqual(failure.exception.details["failure_code"],"ARBITRATION_REQUIRED")
            report.assert_called_once_with("RUN-TEST",{"source":"T1","owner":None,"attempt_id":"T1.3",
                                                       "evidence":"保存失败"},actor="主理人",deduplicate=True)
            retry.assert_not_called()
            stop.assert_not_called()
        updated = self.pipeline._read(job["id"])
        self.assertEqual((updated["stage"],updated["run_id"]),("develop","RUN-TEST"))

    def test_arbitration_amendment_resumes_only_reporting_task(self):
        self._check_arbitration_resume(automatic=False)

    def test_automatic_arbitration_is_not_counted_as_a_manual_resume(self):
        self._check_arbitration_resume(automatic=True)

    def _check_arbitration_resume(self, *, automatic):
        with patch.object(self.pipeline,"_spawn"):
            job = self.pipeline.start("制作待办清单。", {})
        self.pipeline._update(job["id"],project_id="test",run_id="RUN-TEST",stage="develop",
                              status="running" if automatic else "failed",
                              failure=None if automatic else {"failure_code":"ARBITRATION_REQUIRED"})
        run = {"state":"active","mode":"auto","dispatch":"active" if automatic else "paused","tasks":{
            "T1":{"state":"done"},"T2":{"state":"failed","attempts":[{"id":"T2.3"}]}}}
        issue = {"source":"T2","attempt_id":"T2.3","decision":{"outcome":"amend","version":2,"clause":"返回日期。"}}
        with (patch.object(self.store,"snapshot",return_value=run),
              patch.object(self.store,"retry") as retry,
              patch.object(self.store,"set_dispatch") as resume,
              patch.object(self.pipeline,"_spawn") as spawn):
            self.pipeline.continue_after_arbitration("test","RUN-TEST",issue,automatic=automatic)
            retry.assert_called_once_with("RUN-TEST","T2",note="返回日期。")
            if automatic:
                # The running worker owns the retry. Do not record a resume
                # or start a second scheduling loop.
                resume.assert_not_called()
                spawn.assert_not_called()
            else:
                resume.assert_called_once_with("RUN-TEST",False,origin="operator")
                spawn.assert_called_once_with(job["id"])
        updated = self.pipeline._read(job["id"])
        if automatic:
            self.assertEqual(updated["retries"], {"T2": 1})
        self.assertEqual((updated["stage"],updated["run_id"],updated["status"]),("develop","RUN-TEST","running"))

    def test_desktop_spec_reports_conflicting_toolkit(self):
        from se_agent.project_profile import desktop_toolkit_conflict
        self.assertIn("DEC-01 选择了 PyQt6", desktop_toolkit_conflict([
            {"id": "DEC-01", "choice": "PyQt6（支持大按钮交互与原生窗口）"}]))
        self.assertEqual(desktop_toolkit_conflict([
            {"id": "DEC-02", "choice": "不使用 PyQt6，采用 Tkinter"}]), "")
    def test_integration_preflight_reports_gui_owner_to_arbitration(self):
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
            patch.object(self.store, "snapshot", return_value=run),
            patch.object(self.store.arbitration, "report") as report,
            patch.object(self.store, "retry") as retry,
        ):
            with self.assertRaises(InvalidState) as failure:
                self.pipeline._development(row, None)
        self.assertEqual(failure.exception.details["failure_code"],"ARBITRATION_REQUIRED")
        report.assert_called_once_with("RUN-TEST",{"source":"ENTRY","owner":"GUI","attempt_id":None,
                                                   "evidence":"窗口初始化失败"},actor="主理人",deduplicate=True)
        reopen.assert_not_called()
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
                                            "MathExamGenerator", export_format=None, progress=ANY)
            self.assertEqual(self.pipeline._read(job["id"])["windows_build_signature"], signature)

    def test_desktop_source_failure_opens_an_arbitration_issue(self):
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
                  patch.object(self.store, "get_plan", return_value={"plan": {"spec_ref": {"version": 1}}}),
                  patch.object(self.store, "plan_tasks", return_value=plan),
                  patch.object(self.store, "return_from_verification") as reopen,
                  patch.object(self.store.arbitration, "report") as report):
                with self.assertRaises(InvalidState) as failure:
                    self.pipeline._build_desktop_candidate(row, drafts, signature, verification_id="T6")
                self.assertEqual(failure.exception.details["failure_code"],"ARBITRATION_REQUIRED")
                report.assert_called_once()
                self.assertEqual(report.call_args.args[1]["source"],"T6")
                self.assertEqual(report.call_args.args[1]["owner"],"T4")
                self.assertIn("desktop_main.py:1", report.call_args.args[1]["evidence"])
                reopen.assert_not_called()
                self.assertEqual(self.pipeline._read(job["id"])["windows_repair_count"], 4)

                reopen.reset_mock()
                builder.side_effect = BuildStepError("build.log", 1, "No module named PyInstaller", source)
                with self.assertRaisesRegex(InvalidState, "No module named PyInstaller"):
                    self.pipeline._build_desktop_candidate(row, drafts, signature, verification_id="T6")
                reopen.assert_not_called()

    def test_native_acceptance_failure_hands_off_assertion_once(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(self.pipeline, "_spawn"):
            job = self.pipeline.start("交付 Windows Tkinter 桌面程序 MathExamGenerator.exe。", {})
            row = self.pipeline._update(job["id"], project_id="desktop-test", run_id="RUN-TEST")
            target = {"repo": folder, "path": folder}
            path = "tests/test_desktop.py"
            failure = BuildStepError("windows-acceptance-1.log", 1,
                                     "E   AssertionError: [] is not true\nFAILED test_case",
                                     Path(folder), acceptance_test=path)
            run = {"plan_ref": {"id": "P", "version": 1}}
            drafts = [{"kind": "git_commit", "commit_sha": "a" * 40, "output_id": "OUT-01", "version": 1}]
            signature = [["attempt", "OUT-01", 1]]
            with (patch.object(self.workspace.delivery, "target", return_value=target),
                  patch("se_agent.steward_pipeline.build_commit", side_effect=failure),
                  patch.object(self.store, "snapshot", return_value=run),
                  patch.object(self.store, "get_plan", return_value={"plan": {"spec_ref": {"version": 1}}}),
                  patch.object(self.store, "validation_checks", return_value=[]),
                  patch.object(self.store, "review") as review,
                  patch.object(self.store, "retry") as retry):
                self.pipeline._build_desktop_candidate(row, drafts, signature, verification_id="T5")
                review.assert_called_once()
                retry.assert_called_once()
                note = retry.call_args.kwargs["note"]
                self.assertIn(path, note)
                self.assertIn("AssertionError: [] is not true", note)
                with self.assertRaisesRegex(InvalidState, "AssertionError"):
                    self.pipeline._build_desktop_candidate(row, drafts, signature, verification_id="T5")
                retry.assert_called_once()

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

    def test_steward_answers_simple_status_question_from_the_current_checkpoint(self):
        with patch.object(self.pipeline, "_spawn"):
            job = self.pipeline.start("制作设备预约应用。", {})
            self.pipeline._update(job["id"], stage="discussion", activity="正在汇总第 2 轮讨论")
            self.agent = lambda *_: self.fail("查询当前进度只需要运行记录")
            result = self.pipeline.chat(job["id"], "目前到哪一步了？")
        self.assertIn("正在汇总第 2 轮讨论", result["messages"][-1]["text"])
        self.assertEqual(result["stage"], "discussion")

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
                                                      "gates":["plan"],"mode":"mock","discussion_mode":"classic"})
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
            {"discussion_mode":"poker", "discussion_rounds":1, "discussion_pause":True,
             "mode":"mock", "gates":["plan"]}), "gate")
        key = initial["id"]
        drafts = initial["discussion"]["drafts"]
        self.assertEqual(len(drafts), 2)
        self.assertTrue(initial["discussion"]["materials"]["A"]["ideas"])
        checkpoint = self.wait(self.pipeline.chat(key, "继续"), "gate")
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

    def test_plan_confirmation_does_not_follow_a_changed_version(self):
        job = self.wait(self.pipeline.start("# 做一个待办应用", {"gates":["plan"]}), "gate")
        project_id = job["project_id"]
        ref = job["confirmation"]
        project = self.workspace.project(project_id)
        tasks = project["planning"]["plan"]["tasks"]
        tasks[0]["title"] = "第一次人工调整"
        revised = self.workspace.plans.save(project["review"], ref["version"], tasks)["plan"]
        with self.assertRaisesRegex(InvalidState, "待确认版本已变化"):
            self.pipeline.chat(job["id"], "继续", "continue", confirmation=ref)
        with self.assertRaisesRegex(InvalidState, "待确认版本已变化"):
            self.pipeline.chat(job["id"], "继续", "continue", confirmation={})
        job = self.pipeline.public(job["id"])
        self.assertEqual(job["confirmation"]["version"], revised["version"])
        with patch.object(self.pipeline, "_spawn"):
            self.pipeline.chat(job["id"], "继续", "continue", confirmation=job["confirmation"])
        tasks[0]["title"] = "确认后又修改的任务"
        latest = self.workspace.plans.save(project["review"], revised["version"], tasks)["plan"]
        self.pipeline._advance(job["id"])
        job = self.pipeline.public(job["id"])
        self.assertEqual(job["status"], "gate")
        self.assertEqual(job["confirmation"]["version"], latest["version"])
        self.assertIsNone(job["run_id"])
        done = self.wait(self.pipeline.chat(job["id"], "继续", "continue", confirmation=job["confirmation"]))
        run = self.workspace.run(project_id, done["run_id"])
        self.assertEqual(run["plan_ref"], {"id":latest["id"], "version":latest["version"]})

    def test_edited_workflow_is_reviewed_and_fixed_before_start(self):
        job = self.wait(self.pipeline.start("# 做一个待办应用", {"gates":["plan"]}), "gate")
        key, project_id = job["id"], job["project_id"]
        with tempfile.TemporaryDirectory() as tmp:
            project = self.workspace.configure_target(project_id, str(Path(tmp)/"output"), real=True)
            plan = project["planning"]["plan"]
            tasks = plan["tasks"]
            task = next(task for task in tasks if task["phase"] == "development")
            task["completion_condition"] = "待办名称必填。"
            edited = self.workspace.plans.save(project["review"], plan["version"], tasks, 1)["plan"]
            reviewed = []
            feedback = f"{task['id']} 尚无空名称的验收条件。"
            fixed = "验证空名称返回明确错误并且不会写入待办。"

            def model(stage, context):
                relevant = next(item for item in context["tasks"] if item["id"] == task["id"])
                self.assertEqual(context["plan_version"], {"id":edited["id"], "version":edited["version"]})
                if stage == "steward_plan_repair":
                    self.assertEqual(context["review_feedback"], feedback)
                    return {"changes":[{"id":task["id"], "completion_condition":fixed}]}
                self.assertEqual(stage, "steward_review")
                reviewed.append(relevant["completion_condition"])
                return {"approved":relevant["completion_condition"] == fixed, "reason":feedback}

            self.agent = model
            self.pipeline._update(key, manual_debug=True)
            ref = self.pipeline.public(key)["confirmation"]
            result = self.wait(self.pipeline.chat(key, "继续", "continue", confirmation=ref), "gate")
            self.assertEqual(reviewed, ["待办名称必填。", fixed])
            self.assertEqual(result["confirmation"]["version"], edited["version"] + 1)
            self.assertIsNone(result["run_id"])
            self.assertTrue(any(event.get("detail") == feedback for event in result["events"]))
            saved = self.workspace.plans.latest(project_id)["plan"]
            self.assertEqual(saved["max_parallel"], 1)
            self.assertEqual([item["id"] for item in saved["tasks"]], [item["id"] for item in tasks])

            with patch.object(self.pipeline, "_spawn"):
                self.pipeline.chat(key, "继续", "continue", confirmation=result["confirmation"])
            def stop_after_start(row, agent):
                self.pipeline._update(key, status="paused")
                return False
            with patch.object(self.pipeline, "_development", side_effect=stop_after_start):
                self.pipeline._advance(key)
            started = self.pipeline.public(key)
            self.assertEqual(len(reviewed), 2)
            self.assertEqual(self.workspace.run(project_id, started["run_id"])["plan_ref"],
                             {"id":saved["id"], "version":saved["version"]})

    def test_old_plan_review_cannot_return_a_newer_workflow_to_spec(self):
        job = self.wait(self.pipeline.start("# 做一个待办应用", {"gates":["plan"]}), "gate")
        key, project_id = job["id"], job["project_id"]
        with tempfile.TemporaryDirectory() as tmp:
            project = self.workspace.configure_target(project_id, str(Path(tmp)/"output"), real=True)
            plan = project["planning"]["plan"]
            observed = []

            def model(stage, context):
                self.assertEqual(stage, "steward_review")
                observed.append(context["plan_version"])
                tasks = project["planning"]["plan"]["tasks"]
                tasks[0]["title"] = "用户在复审期间更新任务"
                self.workspace.plans.save(project["review"], plan["version"], tasks)
                return {"approved":False, "return_to":"specification", "reason":"旧版的意见。"}

            self.agent = model
            ref = self.pipeline.public(key)["confirmation"]
            result = self.wait(self.pipeline.chat(key, "继续", "continue", confirmation=ref), "gate")
            self.assertEqual(observed, [{"id":plan["id"], "version":plan["version"]}])
            self.assertEqual(result["gate"], "plan")
            self.assertEqual(result["confirmation"]["version"], plan["version"] + 1)
            self.assertIsNone(result.get("spec_return"))
            self.assertIsNone(result["run_id"])
            self.assertEqual(self.workspace.plans.latest(project_id)["plan"]["tasks"][0]["title"],
                             "用户在复审期间更新任务")

    def test_updated_spec_invalidates_the_plan_at_start(self):
        job = self.wait(self.pipeline.start("# 做一个待办应用", {"gates":["spec", "plan"]}), "gate")
        self.assertEqual(job["gate"], "spec")
        job = self.wait(self.pipeline.chat(job["id"], "继续", "continue", confirmation=job["confirmation"]), "gate")
        self.assertEqual(job["gate"], "plan")
        spec = self.workspace.project(job["project_id"])["review"]["specification"]
        self.reviews.change(job["project_id"], "save", {**spec, "expected_version":spec["version"],
                                                       "notes_markdown":"需要随项目提供一段使用示例。"})
        with patch.object(self.pipeline, "_spawn"):
            self.pipeline.chat(job["id"], "继续", "continue", confirmation=job["confirmation"])
        self.pipeline._advance(job["id"])
        job = self.pipeline.public(job["id"])
        self.assertEqual(job["status"], "gate")
        self.assertEqual(job["gate"], "spec")
        self.assertGreater(job["confirmation"]["version"], spec["version"])
        self.assertIsNone(job["run_id"])
        new_spec = job["confirmation"]
        job = self.wait(self.pipeline.chat(job["id"], "继续", "continue", confirmation=new_spec), "gate")
        self.assertEqual(job["gate"], "plan")
        plan = self.workspace.plans.latest(job["project_id"])["plan"]
        self.assertEqual(plan["spec_ref"], {"id":new_spec["id"], "version":new_spec["version"]})
        done = self.wait(self.pipeline.chat(job["id"], "继续", "continue", confirmation=job["confirmation"]))
        run = self.workspace.run(job["project_id"], done["run_id"])
        self.assertEqual(run["plan_ref"], {"id":plan["id"], "version":plan["version"]})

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

    def test_revision_follows_user_gates(self):
        first = self.wait(self.pipeline.start("做一个待办应用。", {"mode":"mock", "gates":[]}))

        def editor(stage, context):
            self.assertEqual(stage, "spec_repair")
            self.agent = None
            return {"changes":[{"scope":"截止日期", "choice":"任务可设截止日期。",
                                "reason":"本轮改进", "requirement_ids":[context["requirement"]["items"][0]["id"]]}]}

        self.agent = editor
        second = self.wait(self.pipeline.chat(first["id"], "增加截止日期", "revise",
                                              settings={"follow_gates":True}))
        self.assertEqual(second["settings"]["gates"], [])
        self.assertEqual(second["phase"], 2)
        self.assertNotEqual(first["run_id"], second["run_id"])

    def test_chat_revises_project_without_replacing_existing_artifacts(self):
        first = self.wait(self.pipeline.start("做一个待办应用，可以新增任务。", {"mode":"mock"}))
        project = self.workspace.project(first["project_id"])
        spec = project["review"]["specification"]

        def editor(stage, context):
            self.assertEqual(stage, "spec_repair")
            self.assertEqual(context["request_kind"], "user_revision")
            self.assertIn("加上任务截止日期", context["review_feedback"])
            return {"changes":[{"scope":"任务截止日期", "choice":"每条任务可记录一个截止日期。",
                                "reason":"满足本轮新增规则。", "requirement_ids":[spec["decisions"][0]["requirement_ids"][0]]}]}

        self.agent = editor
        revised = self.wait(self.pipeline.chat(first["id"], "加上任务截止日期。", "revise"), "gate")
        self.assertEqual((revised["id"], revised["project_id"]), (first["id"], first["project_id"]))
        self.assertEqual(revised["gate"], "spec")
        self.assertEqual(revised["phase"], first["phase"] + 1)
        self.assertEqual(revised["discussion"]["latest"]["version"], revised["confirmation"]["version"])
        self.assertEqual(revised["discussion"]["version_marks"][-1]["status"], "draft")
        self.assertIn(first["discussion"]["latest"]["version"],
                      [mark["version"] for mark in revised["discussion"]["version_marks"]])
        self.assertIn("截止日期", revised["summary"]["markdown"])
        self.assertEqual(self.store.snapshot(first["run_id"])["state"], "completed")
        self.assertEqual(self.workspace.project(first["project_id"])["review"]["drafts"], project["review"]["drafts"])
        self.agent = None
        planned = self.wait(self.pipeline.chat(first["id"], "继续", "continue"), "gate")
        self.assertEqual(planned["gate"], "plan")
        self.assertEqual(planned["discussion"]["version_marks"][-1]["status"], "confirmed")
        delivered = self.wait(self.pipeline.chat(first["id"], "继续", "continue"))
        self.assertEqual(delivered["project_id"], first["project_id"])
        self.assertNotEqual(delivered["run_id"], first["run_id"])
        self.assertEqual(self.store.snapshot(delivered["run_id"])["state"], "completed")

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
                from se_agent.team_plan import fallback_modules
                return {"modules": fallback_modules(context["requirements"])}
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
        first_delivery = True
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
                    if module["name"] == "follows" and first_delivery:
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
              patch("se_agent.worker.run_check", side_effect=run_check),
              # This executor implements the legacy sliced API contract. The dynamic
              # route has no contract node and is covered by test_decomposition_evidence.
              patch("se_agent.steward_pipeline.linux_qa_active", return_value=True)):
            repo = Path(tmp)/"real-project"
            job = self.pipeline.start("做一个图文笔记应用，用户可以发布笔记，关注点赞作者",
                                      {"directory":str(repo), "mode":"real", "gates":["verification"],
                                       "discussion_mode":"classic"})
            def wait_for_verification(after_attempts=0):
                deadline = time.monotonic() + 90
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
                self.fail(f"未进入人工验收：{result['stage']} / {result['status']} / "
                          f"{result['activity']} / {result.get('execution')}")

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
            opened = self.pipeline.chat(done["id"], "编辑当前方案", "edit_spec",
                                        {"project_id":done["project_id"]})
            self.assertEqual((opened["status"], opened["run_id"], opened["delivery"]),
                             ("completed", done["run_id"], done["delivery"]))
            self.pipeline.set_gates(done["id"], ["spec", "plan", "verification"])
            current_spec = data["review"]["specification"]
            first_delivery = False
            revised = self.wait(self.pipeline.chat(done["id"], "应用修改", "apply_spec_edit",
                {"project_id":done["project_id"], "expected_version":current_spec["version"],
                 "notes_markdown":(current_spec.get("notes_markdown") or "") + "\n请保留现有模块。"}), "gate")
            self.assertEqual(revised["gate"], "plan")
            after_edit = self.workspace.plans.latest(done["project_id"])["plan"]
            self.assertEqual(after_edit["base_commit"], final_commit)
            self.assertEqual(after_edit["tasks"], plan["tasks"])
            self.pipeline.chat(done["id"], "继续", "continue", confirmation=revised["confirmation"])
            checkpoint, fresh = wait_for_verification()
            rerun = self.workspace.run(done["project_id"], checkpoint["run_id"])
            self.assertNotEqual(rerun["id"], run["id"])
            for task in modules:
                reread = rerun["tasks"][task["id"]]
                self.assertNotIn("reused_from", reread)
                self.assertTrue(reread["attempts"])
            self.assertTrue(rerun["tasks"][integration["id"]]["attempts"])
            self.assertTrue(fresh["attempts"][-1]["validation_checks"])
            self.workspace.action(done["project_id"], rerun["id"], "review", {
                "expected_revision":rerun["revision"], "task_id":fresh["task_id"], "decision":"approve",
                "expected_versions":{a["output_id"]:a["version"] for a in fresh["artifacts"] if a["status"]=="draft"},
                "note":"新一轮已重新执行验收。"})
            second = self.wait(job)
            release = Path(second["delivery"]["directory"], f"release-{second['delivery']['release_id']}.json")
            manifest = json.loads(release.read_text(encoding="utf-8"))
            self.assertEqual(manifest["run_id"], rerun["id"])
            self.assertEqual(manifest["baseline"], final_commit)
            rebuilt = self.wait(self.pipeline.chat(done["id"],"按模块重新拆分"),"gate")
            self.assertEqual(rebuilt["project_id"],done["project_id"])
            self.assertEqual(rebuilt["gate"],"plan")
            self.assertIsNone(rebuilt["run_id"])
            self.assertTrue(verifier.exists(final_commit))
            self.assertEqual(self.workspace.project(done["project_id"])["planning"]["plan"]["base_commit"],
                             second["delivery"]["git_commit"])
            self.assertTrue(Path(done["delivery"]["directory"],"workflow.json").is_file())
            self.assertTrue({"steward_groups","idea","evaluate","synthesize","steward_decisions",
                             "steward_plan","steward_review"}.issubset(calls), calls)
