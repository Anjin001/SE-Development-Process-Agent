"""Regressions at the boundaries between the independently developed modules."""
from copy import deepcopy
import json
import os
import subprocess
import time
import sqlite3
import sys
import unittest
from unittest.mock import Mock, patch
import tempfile
import threading
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import ZipFile

from se_agent.providers import LLMResult, ProviderTimeout
from se_agent.workspace_experience import Progress, ProjectDelivery, help_answer, steward_question
from se_agent.windows_build import (BuildEnvironmentError, BuildStepError, DesktopWiringError, ExportVerificationError,
                                    build, build_python, check_desktop_wiring, run_source_gui_test, verify_exam_export)
from se_agent.windows_build_env import build_process_env

from se_agent.contracts import DomainError, InvalidState
from se_agent.store import Store
from se_agent.workspace import ProjectReviews, Workspace
from se_agent.worker import Worker
from se_agent.workbench import make_server
from test_synthesis import handoff


class WorkspaceTest(unittest.TestCase):
    def test_a_late_worker_cannot_submit_a_second_failure_after_lease_expiry(self):
        from contextlib import nullcontext
        from unittest.mock import Mock, patch

        from se_agent.contracts import StaleAttempt
        from se_agent.workspace import Dispatch

        dispatch, worker = Mock(), Mock()
        worker.execute.side_effect = StaleAttempt()
        with patch("se_agent.workspace.observe_requests", return_value=nullcontext()), patch("logging.exception") as log:
            Dispatch._execute(dispatch, "run", {"attempt_id": "T1.1"}, worker)
        worker.execute.assert_called_once()
        dispatch.database.submit.assert_not_called()
        log.assert_not_called()

    def test_local_workbench_downloads_only_registered_release_files(self):
        with tempfile.TemporaryDirectory() as folder, make_server(0, ":memory:") as app:
            project = app.store.create(handoff())["id"]
            release_id = "1" * 16
            root = Path(folder).resolve() / "releases" / release_id
            root.mkdir(parents=True)
            with ZipFile(root / "source.zip", "w") as source:
                source.writestr("README.md", "Release package")
            (root / "hidden.txt").write_text("Unlisted file", encoding="utf8")
            app.workspace.delivery.remember_release(project, "RUN-01", {
                "release_id":release_id, "release_directory":str(root), "release_files":["source.zip"]})
            thread = threading.Thread(target=app.serve_forever)
            thread.start()
            base = f"http://127.0.0.1:{app.server_port}/workspace/projects/{project}/releases/{release_id}/files/"
            try:
                with urlopen(base + "source.zip", timeout=5) as response:
                    self.assertEqual(response.headers["Content-Disposition"], 'attachment; filename="source.zip"')
                    self.assertEqual(response.read(), (root / "source.zip").read_bytes())
                contents = base.removesuffix("files/") + "contents"
                with urlopen(contents, timeout=5) as response:
                    self.assertEqual(json.load(response), {
                        "count":1, "files":["README.md"], "readme":"Release package", "pdf_example":None})
                for request, code in (
                    (base + "hidden.txt", 404),
                    (Request(base + "source.zip", headers={"Sec-Fetch-Site":"cross-site"}), 403),
                    (Request(contents, headers={"Sec-Fetch-Site":"cross-site"}), 403),
                ):
                    with self.assertRaises(HTTPError) as rejected:
                        urlopen(request, timeout=5)
                    self.assertEqual(rejected.exception.code, code)
                    rejected.exception.close()
            finally:
                app.shutdown()
                thread.join()
                app.workspace.dispatch.close()
                app.workspace.database.close()

    @unittest.skipUnless(os.name == "nt", "Windows build environment")
    def test_missing_windows_tools_prepare_a_managed_environment(self):
        with (patch.dict(os.environ, {"SE_AGENT_BUILD_PYTHON":""}),
              patch("se_agent.windows_build.has_imports", side_effect=lambda exe, modules: modules == ["venv"]),
              patch("se_agent.windows_build.prepare_build_python", return_value="managed-python.exe") as provision):
            self.assertEqual(build_python(Path.cwd(), needs_pdf=True), "managed-python.exe")
        provision.assert_called_once_with(Path(sys.executable), ["PyInstaller","reportlab"], None)

    def test_respects_explicit_windows_interpreter_and_keeps_model_secrets_out_of_build(self):
        with (patch.dict(os.environ, {"SE_AGENT_BUILD_PYTHON":"configured-python.exe",
                                     "SE_AGENT_API_KEY":"test-only", "DEEPSEEK_API_KEY":"test-only"}),
              patch("se_agent.windows_build.has_imports", return_value=False),
              patch("se_agent.windows_build.prepare_build_python") as provision):
            with self.assertRaisesRegex(BuildEnvironmentError, "SE_AGENT_BUILD_PYTHON"):
                build_python(Path.cwd())
            env = build_process_env()
            self.assertNotIn("SE_AGENT_API_KEY", env)
            self.assertNotIn("DEEPSEEK_API_KEY", env)
        provision.assert_not_called()

    def test_takeover_checks_only_committed_source_and_persists_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            def git(*args):
                return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()
            git("init", "--quiet")
            test = repo / "tests/test_existing.py"
            test.parent.mkdir()
            test.write_text("# original", encoding="utf8")
            git("add", ".")
            git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "baseline")
            test.write_text("# unfinished local change", encoding="utf8")
            service = self.workspace.delivery
            target = service.configure(self.id, str(repo), True, "existing")
            def check(tree, image, kind, name, command):
                self.assertEqual((tree / "tests/test_existing.py").read_text(), "# original")
                return dict(path=name, status="passed", detail="1 test")
            with patch("se_agent.workspace_experience.inspect_image", return_value=("test-image", "")), \
                 patch("se_agent.workspace_experience.run_check", side_effect=check) as probe:
                service.measure_baseline(self.id, target)
                service.measure_baseline(self.id, service.target(self.id))
            probe.assert_called_once()
            baseline = service.target(self.id)["takeover"]
            self.assertEqual(baseline["commit"], git("rev-parse", "HEAD"))
            self.assertEqual(baseline["checks"][0]["status"], "passed")
            self.assertEqual(test.read_text(), "# unfinished local change")

    def test_release_manifest_survives_next_delivery_and_restores_exact_commit(self):
        import json
        with tempfile.TemporaryDirectory() as folder:
            service = self.workspace.delivery
            service.configure(self.id, folder, True, "new")
            head = service.verifier(self.id).head()
            project = self.workspace.project(self.id)
            spec = project["review"]["specification"]
            project["planning"] = dict(task_markdown="tasks", plan=dict(id="P", version=1,
                                                                        spec_ref={"id":spec["id"], "version":spec["version"]},
                                                                        base_commit=head))
            project["run"] = dict(id="R1", plan_ref={"id":"P","version":1}, state="completed",
                                  tasks={"T1":dict(task_id="T1", artifacts=[
                dict(kind="git_commit", status="approved", output_id="O", version=1, commit_sha=head, changed_paths=[])])})
            first = service.export(project)
            service.remember_release(self.id, "R1", {"release_id":"legacy", "directory":folder})
            self.assertEqual(service.releases(self.id), [first])
            root = Path(first["directory"])
            name = next(n for n in first["files"] if n.startswith("release-"))
            original = (root / name).read_bytes()
            manifest = json.loads(original)
            self.assertEqual(manifest["integrated_commit"], head)
            self.assertEqual(first["git_commit"], manifest["integrated_commit"])
            self.assertEqual(name, f"release-{first['release_id']}.json")
            self.assertIn(head, manifest["restore_source"])
            project["run"]["id"] = "R2"
            project["planning"]["task_markdown"] = "next tasks"
            second = service.export(project)
            self.assertEqual((Path(first["release_directory"]) / "task.md").read_text(encoding="utf8"), "tasks")
            self.assertEqual((Path(second["release_directory"]) / "task.md").read_text(encoding="utf8"), "next tasks")
            self.assertTrue((Path(first["release_directory"]) / "source.zip").is_file())
            self.assertEqual([item["run_id"] for item in service.releases(self.id)], ["R2","R1"])
            self.assertEqual((root / name).read_bytes(), original)
            self.assertEqual(len(list(root.glob("release-*.json"))), 2)
            project["run"]["tasks"]["T1"]["artifacts"][0]["commit_sha"] = "f" * 40
            with self.assertRaisesRegex(InvalidState, "重新集成"):
                service.export(project, require_delivery_evidence=True)
            self.assertEqual(len(list(root.glob("release-*.json"))), 2)

    def test_build_error_prioritizes_interpreter_diagnostic_over_usage_hint(self):
        failure = BuildStepError("source-self-test.log", 1, "Self-test failed: Exit code 2\n"
                                 "unknown option --gui-test\nusage: python [option]\n"
                                 "Try 'python -h' for more information.\nexit_code=1", Path.cwd())
        self.assertIn("退出码 1：unknown option --gui-test", str(failure))
        self.assertNotIn("python -h", str(failure))
        self.assertFalse(failure.repair_paths)

    def test_exam_gui_must_link_to_exporter_even_if_entry_calls_it(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            app = source / "app"
            app.mkdir()
            for name in ("engine", "export_pdf"):
                (app / f"{name}.py").touch()
            (app / "gui.py").write_text("from .engine import generate\ndef create_ui(root): return generate()\n",
                                        encoding="utf-8")
            (source / "desktop_main.py").write_text(
                "from app.gui import create_ui\nfrom app.export_pdf import save\ncreate_ui(None)\nsave()\n",
                encoding="utf-8")
            with self.assertRaises(DesktopWiringError) as raised:
                check_desktop_wiring(source, "pdf")
            self.assertEqual(raised.exception.repair_path, "app/gui.py")

    @unittest.skipUnless(os.name == "nt", "Windows build runner")
    def test_windows_timeout_keeps_output_without_guessing_repair_owner(self):
        with tempfile.TemporaryDirectory() as folder:
            source, delivery = Path(folder), Path(folder) / "delivery"
            entry = source / "desktop_main.py"
            entry.write_text("def run_self_test():\n    return 0\n", encoding="utf-8")

            def timeout(command, *, stdout, env, **_):
                self.assertEqual(env["PYTHONIOENCODING"], "utf-8")
                self.assertEqual(env["PYTHONUNBUFFERED"], "1")
                stdout.write(f'  File "{entry}", line 1, in run_self_test\n开始自测\n'.encode("utf-8"))
                raise subprocess.TimeoutExpired(command, 60)

            with (patch("se_agent.windows_build.build_python", return_value="python.exe"),
                  patch("se_agent.windows_build.subprocess.run", side_effect=timeout),
                  self.assertRaisesRegex(BuildStepError, "source-self-test.log 运行超过 60 秒.*开始自测") as raised):
                build(source, delivery, "DeskApp")
            self.assertFalse(raised.exception.repair_paths)
            self.assertIn("timeout_seconds=60", (delivery / "source-self-test.log").read_text(encoding="utf-8"))

    @unittest.skipUnless(os.name == "nt", "Windows build runner")
    def test_windows_checks_source_gui_before_starting_pyinstaller(self):
        with tempfile.TemporaryDirectory() as folder:
            source, delivery = Path(folder), Path(folder) / "delivery"
            entry = source / "desktop_main.py"
            entry.write_text("def run_self_test():\n    return 0\n", encoding="utf-8")
            flags = []

            def run(command, *, stdout, cwd, env, **_):
                flag = command[-1]
                flags.append(flag)
                if flag == "--self-test":
                    return subprocess.CompletedProcess(command, 0)
                self.assertEqual(flag, "--gui-test")
                self.assertEqual(command[-2], str(entry))
                self.assertEqual(Path(env["SE_AGENT_TEST_OUTPUT_DIR"]).parent, cwd)
                self.assertNotEqual(cwd, source)
                stdout.write((f'  File "{entry}", line 2, in run_gui_test\n'
                              "UnboundLocalError: app_instance is undefined\n").encode("utf-8"))
                return subprocess.CompletedProcess(command, 1)

            with (patch("se_agent.windows_build.build_python", return_value="python.exe"),
                  patch("se_agent.windows_build.subprocess.run", side_effect=run),
                  self.assertRaisesRegex(BuildStepError, "source-gui-test.log.*UnboundLocalError") as raised):
                build(source, delivery, "DeskApp", gui_test=True)
            self.assertEqual(flags, ["--self-test", "--gui-test"])
            self.assertEqual(raised.exception.repair_paths, ["desktop_main.py"])
            self.assertFalse((delivery / "build.log").exists())

    def test_source_gui_requires_export_in_requested_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            entry = source / "desktop_main.py"
            entry.write_text("from pathlib import Path\nPath('exam.txt').write_text('sample')\n", encoding="utf-8")
            scratch = source / "preflight"
            scratch.mkdir()
            with self.assertRaisesRegex(ExportVerificationError, "没有实际保存 exam.txt"):
                run_source_gui_test(source, sys.executable, scratch, scratch / "gui.log", export_format="txt")
            self.assertTrue((scratch / "exam.txt").is_file())

    def test_steward_resumes_evaluation_at_invalid_group(self):
        from se_agent.synthesis import SynthesisError, mock_agent
        project_id = self.reviews.create(handoff())["id"]
        groups = [draft["id"] for draft in self.reviews.get(project_id)["drafts"]]
        calls = []
        broken = True

        def agent(stage, context):
            group = context["draft"]["id"]
            calls.append(group)
            result = mock_agent(stage, context)
            if broken and group == groups[1]:
                result["criteria"][0]["claim_ids"] = []
                if calls.count(group) > 1:
                    self.assertEqual(context["validation_error"]["path"], "evaluation.criteria[0].claim_ids")
            return result

        self.reviews.agent = {"agent": agent}
        with self.assertRaisesRegex(SynthesisError, f"{groups[1]} 组"):
            self.reviews.change(project_id, "evaluate", {}, actor="steward")
        reopened = ProjectReviews(self.db, agent)
        self.assertEqual(reopened.get(project_id)["evaluations"], [])
        self.assertEqual([e["draft_id"] for e in reopened.get(project_id)["evaluation_checkpoint"]], groups[:1])
        broken = False
        calls.clear()
        reopened.change(project_id, "evaluate", {}, actor="steward")
        self.assertEqual(calls, groups[1:])

    def test_build_error_keeps_font_api_failures_and_source_frames(self):
        source = Path.cwd()
        tail = (
            f'  File "{source / "app/export_pdf.py"}", line 64, in find_chinese_fonts\n'
            "RuntimeError: No fonts registered\n"
            "Warning: Could not load font simsun.ttc: TTFont got an unexpected keyword argument 'charMap'\n"
            "Warning: Could not load font simhei.ttf: TTFont got an unexpected keyword argument 'charMap'\n"
            "Warning: Could not load SimHei directly: 'TTFont' object has no attribute 'fontName'\n"
            "FAIL: No fonts registered\nexit_code=1\n"
        )
        error = BuildStepError("source-self-test.log", 1, tail, source)
        self.assertEqual(error.frames, [("app/export_pdf.py", "64", "find_chinese_fonts")])
        self.assertEqual(str(error).count("charMap"), 1)
        self.assertIn("fontName", str(error))
        self.assertIn("source-self-test.log 退出码 1", str(error))

    def test_exam_wiring_rejects_unused_imports_and_accepts_gui_delegation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "app").mkdir()
            for name in ("engine", "gui", "export_pdf"):
                (root / f"app/{name}.py").touch()
            (root / "desktop_main.py").write_text("from app.gui import start\nstart()\n", encoding="utf-8")
            (root / "app/gui.py").write_text("from .engine import generate\nfrom . import export_pdf\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "app.engine"):
                check_desktop_wiring(root, "pdf")
            with (root / "app/gui.py").open("a", encoding="utf-8") as file:
                file.write("export_pdf.save(generate())\n")
            check_desktop_wiring(root, "pdf")

    def test_exam_export_requires_real_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with self.assertRaisesRegex(ValueError, "没有实际保存"):
                verify_exam_export(root, "pdf")
            (root / "exam.pdf").write_text("假装生成成功", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "完整的 PDF"):
                verify_exam_export(root, "pdf")
            (root / "exam.txt").write_text("计算题\n1 + 2 = ____", encoding="utf-8")
            self.assertEqual(len(verify_exam_export(root, "txt")), 64)
            (root / "exam.txt").rename(root / "口算试卷.txt")
            self.assertEqual(len(verify_exam_export(root, "txt")), 64)
            (root / "另一份.txt").write_text("2 + 2 = ____", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "没有实际保存"):
                verify_exam_export(root, "txt")

    def test_windows_delivery_blocks_missing_executable_and_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            requirement = "最终交付 MathExamGenerator.exe"
            with self.assertRaisesRegex(DomainError, "缺少实际构建的 EXE") as missing:
                ProjectDelivery._check_windows_delivery(root, requirement)
            self.assertEqual(missing.exception.details["responsible_stage"], "build")
            (root / "MathExamGenerator.exe").write_bytes(b"MZ")
            with self.assertRaisesRegex(DomainError, "acceptance.json") as evidence:
                ProjectDelivery._check_windows_delivery(root, requirement)
            self.assertEqual(evidence.exception.details["responsible_stage"], "verification")

    def setUp(self):
        self.db = Store()
        self.reviews = ProjectReviews(self.db)
        self.workspace = Workspace(self.db, self.reviews, Worker(mode="mock"))
        self.project = self.reviews.create(handoff())
        self.id = self.project["id"]
        self.reviews.change(self.id, "evaluate", {})
        self.reviews.change(self.id, "propose", {"selection": "merge", "expected_version": 0})
        self.confirmed = self.reviews.change(self.id, "confirm", {"expected_version": 1})

    def tearDown(self):
        self.workspace.dispatch.close()
        self.db.close()

    def wait_idle(self, run_id, workspace=None):
        workspace = workspace or self.workspace
        # Windows may take several seconds to create a real Git checkout and
        # verify the commit. Synchronize with _finish_batch before reading results.
        deadline = time.monotonic() + 20
        while True:
            with workspace.dispatch.lock:
                active = workspace.dispatch.active_batches.get(run_id, 0)
                busy = run_id in workspace.dispatch.busy
            if not busy:
                return workspace.run(self.id, run_id)
            if time.monotonic() >= deadline:
                self.fail(f"{run_id} still has {active} active worker batches after 20s")
            time.sleep(0.02)

    def test_choose_delivery_folder_rebind_plan_and_keep_old_run(self):
        original = self.workspace.plans.generate(self.confirmed, 1)["plan"]
        old = self.db.create_run(self.id, original["id"], original["version"])
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "chosen"
            project = self.workspace.configure_target(self.id, str(target), real=True)
            newer = project["planning"]["plan"]
            self.assertEqual(newer["version"], original["version"] + 1)
            self.assertEqual(newer["tasks"], original["tasks"])
            self.assertEqual(project["run"]["plan_ref"]["version"], original["version"])
            self.assertTrue(self.workspace.delivery.verifier(self.id).exists(newer["base_commit"]))
            self.assertTrue((target / ".git").is_dir())
            self.workspace.action(self.id, old["id"], "stop", {"expected_revision": old["revision"]})
            class FakeExecutor:
                def run_step(self, request, task, stage, provider):
                    return LLMResult("def delivered():\n    return True\n", 1, 2)
            self.workspace.dispatch.worker = Worker(mode="mock", provider=object(), executor=FakeExecutor())
            new = self.db.create_run(self.id, newer["id"], newer["version"])
            for task in new["tasks"].values():
                if task["missing_input_ids"]:
                    self.db.supply_input(new["id"], task["task_id"],
                                         {id_: "保留已有预约。" for id_ in task["missing_input_ids"]})
            self.assertEqual(self.db.snapshot(old["id"])["state"], "stopped")
            self.assertEqual(new["plan_ref"]["version"], newer["version"])
            commits = []
            for _ in range(8):
                self.workspace.dispatch.advance(new["id"])
                snapshot = self.wait_idle(new["id"])
                commits = [artifact for task in snapshot["tasks"].values() for artifact in task["artifacts"]
                           if artifact["kind"] == "git_commit"]
                if commits:
                    break
            self.assertTrue(commits, snapshot)
            verifier = self.workspace.delivery.verifier(self.id)
            self.assertTrue(verifier.exists(commits[0]["commit_sha"]))
            self.assertTrue(commits[0]["changed_paths"])
            self.assertIn("def delivered", verifier._git("show", commits[0]["commit_sha"] + ":" + commits[0]["changed_paths"][0]))
            result = self.workspace.delivery.export(self.workspace.project(self.id))
            location = Path(result["directory"])
            self.assertEqual(location.parent, target.resolve())
            self.assertTrue((location / "specification.md").is_file())
            self.assertIn(newer["base_commit"], (location / "workflow.json").read_text(encoding="utf8"))

    def test_group_mention_records_the_agent_reply_in_the_same_run(self):
        plan = self.workspace.plans.generate(self.confirmed, 1)["plan"]
        run = self.db.create_run(self.id, plan["id"], plan["version"])
        task_id = plan["tasks"][0]["id"]
        agent = Mock(return_value={"answer":"我会核对失败样例。"})
        result = self.workspace.coordinate(self.id, run["id"], {
            "action":"message", "recipient":task_id, "request_reply":True, "message":"请核对失败样例。"
        }, agent)
        human, bot = result["messages"]
        self.assertEqual(bot["reply_to"], human["id"])
        self.assertEqual(bot["author"], task_id)
        self.assertEqual(bot["message"], "我会核对失败样例。")
        self.assertEqual(self.db.arbitration.context(run["id"],task_id)["room_messages"], [human["message"]])

    def test_task_conversation_lists_approved_files_without_a_model(self):
        plan = self.workspace.plans.generate(self.confirmed, 1)["plan"]
        run = self.db.create_run(self.id, plan["id"], plan["version"])
        self.workspace.action(self.id, run["id"], "advance", {"expected_revision":run["revision"], "single":True})
        completed = self.wait_idle(run["id"])
        task_id, task = next((id_, task) for id_, task in completed["tasks"].items() if task["artifacts"])
        if task["state"] == "review":
            self.db.review(run["id"], task_id, "approve",
                           {item["output_id"]:item["version"] for item in task["artifacts"]})
        result = self.workspace.task_conversation(self.id, run["id"], task_id, "这项任务交付了什么？", None)
        answer = result["items"][-1]["answer"]
        definition = next(item for item in plan["tasks"] if item["id"] == task_id)
        for item in definition["outputs"]:
            self.assertIn(item["path"] or item["id"], answer)
        self.assertIn("已批准", answer)

    def test_task_conversation_persists_and_requested_repair_reaches_next_attempt(self):
        plan = self.workspace.plans.generate(self.confirmed, 1)["plan"]
        run = self.db.create_run(self.id, plan["id"], plan["version"])
        run_id = run["id"]
        self.db.step(run_id)
        attempt = self.db.claim(run_id, "node-test")[0]
        task_id = attempt["task"]["id"]
        self.db.report(run_id, attempt["attempt_id"], "node-test", "failed",
                       error={"message": "日期格式校验失败"})

        def diagnose(stage, context):
            self.assertEqual(stage, "task_diagnosis")
            self.assertEqual(context["failure"]["message"], "日期格式校验失败")
            return {"answer":"日期解析不接受空值。", "repair_note":"补充空值校验并复跑用例。"}

        result = self.workspace.task_conversation(self.id, run_id, task_id, "失败原因是什么？", diagnose)
        turn = result["items"][-1]
        self.assertEqual(result, self.workspace.task_conversation(self.id, run_id, task_id, None, None))
        self.assertEqual(self.db.snapshot(run_id)["tasks"][task_id]["state"], "failed")
        self.workspace.action(self.id, run_id, "retry", {
            "expected_revision":self.db.snapshot(run_id)["revision"], "task_id":task_id,
            "attempt_id":turn["attempt_id"], "note":turn["repair_note"]})
        self.db.step(run_id)
        retry = self.db.claim(run_id, "node-test")[0]
        self.assertIn("日期格式校验失败", retry["retry_feedback"])
        self.assertIn(turn["repair_note"], retry["retry_feedback"])

    def test_steward_preserves_product_decision_and_applies_single_answer(self):
        plan = self.workspace.plans.generate(self.confirmed, 1)["plan"]
        run = self.db.create_run(self.id, plan["id"], plan["version"])
        questions = self.workspace.steward_questions(self.id, run["id"])
        first = questions[0]
        self.assertIn("预约", first["question"])
        self.assertIsNone(first["default"])
        run = self.workspace.action(self.id, run["id"], "steward-defaults", {"expected_revision": run["revision"]})
        self.assertEqual(self.workspace.steward_questions(self.id, run["id"]), questions)
        run = self.workspace.action(self.id, run["id"], "steward-answer",
                                    {"expected_revision": run["revision"], "item_id": first["id"],
                                     "answer": "保留已有预约。"})
        self.assertTrue(all(first["id"] not in run["tasks"][id_]["missing_input_ids"] for id_ in first["tasks"]))
        self.assertIsNotNone(steward_question("OPEN-99", {"question": "请选择单元测试框架。"},
                                              ["T1"], {"items": []})["default"])
        self.assertIsNone(steward_question("OPEN-99", {"question": "选择数据库和权限规则。"},
                                           ["T1"], {"items": []})["default"])

    def test_progress_exposes_milestones_and_help_prefers_workbench_guide(self):
        tracker = Progress()
        tracker.record("RUN-02.T1.1", "生成任务产物", 60)
        self.assertEqual(tracker.read("RUN-02.T1.1")[0]["timeout_seconds"], 60)
        self.assertEqual(help_answer("源码文件保存到哪里？")["source"], "guide")
        result = help_answer("这里能同时打开多少视图？",
                             lambda stage, context: {"answer": "未提供这个信息。"})
        self.assertEqual(result["source"], "model")

    def test_confirmed_spec_to_plan_schedule_and_partial_input(self):
        response = self.workspace.plans.generate(self.confirmed, 1)
        self.assertEqual(len(response["schedule"]), len(response["plan"]["tasks"]))
        affected = [t for t in response["plan"]["tasks"] if t["open_item_ids"]]
        self.assertEqual([t["requirement_ids"] for t in affected], [["REQ-02"]])
        plan = response["plan"]
        run = self.db.create_run(self.id, plan["id"], plan["version"])
        task_id = affected[0]["id"]
        self.assertIn("OPEN-01", run["tasks"][task_id]["missing_input_ids"])
        self.workspace.dispatch.advance(run["id"])
        run = self.wait_idle(run["id"])
        self.assertEqual(run["tasks"]["T1"]["state"], "done")
        request = self.db._spec_context(self.id, 1, affected[0])
        self.assertEqual([item["id"] for item in request["requirements"]], ["REQ-02"])

    def test_edit_plan_roundtrip_and_cycle_rollback(self):
        response = self.workspace.plans.generate(self.confirmed, 1)
        tasks = deepcopy(response["plan"]["tasks"])
        tasks[0]["title"] = "人工核对任务"
        tasks[0]["estimate_seconds"] = 421
        changed = self.workspace.plans.save(self.confirmed, 1, tasks, 1)
        self.assertEqual(changed["plan"]["version"], 2)
        self.assertEqual(changed["plan"]["max_parallel"], 1)
        self.assertEqual(changed["plan"]["tasks"][0]["estimate_seconds"], 421)
        self.assertNotIn("estimate_seconds", changed["task_markdown"])
        tasks[0]["depends_on"] = [tasks[-1]["id"]]
        with self.assertRaises(DomainError):
            self.workspace.plans.save(self.confirmed, 2, tasks)
        self.assertEqual(changed, self.workspace.plans.latest(self.id))

    def test_plan_node_changes_keep_project_history_and_required_phases(self):
        initial = self.workspace.plans.generate(self.confirmed, 1)["plan"]
        tasks = deepcopy(initial["tasks"])
        example = next(task for task in tasks if task["phase"] == "development")
        added = {key: value for key, value in example.items()
                 if key not in ("outputs", "write_paths")}
        added.update(id="T99", title="补充回归记录")
        tasks.append(added)
        saved = self.workspace.plans.save(self.confirmed, 1, tasks)["plan"]
        self.assertIn("T99", {task["id"] for task in saved["tasks"]})
        removed = self.workspace.plans.save(self.confirmed, 2, initial["tasks"])["plan"]
        self.assertNotIn("T99", {task["id"] for task in removed["tasks"]})
        self.assertIn("T99", {task["id"] for task in self.db.get_plan(self.id, saved["id"], 2)["plan"]["tasks"]})
        with self.assertRaisesRegex(DomainError, "缺少必要阶段"):
            self.workspace.plans.save(self.confirmed, 3, [task for task in removed["tasks"]
                                                          if task["phase"] != "integration"])
        with self.assertRaisesRegex(DomainError, "指定开发任务"):
            self.workspace.plans.save(self.confirmed, 3, [task for task in removed["tasks"]
                                                          if task["id"] != example["id"]])
        self.assertEqual(self.workspace.plans.latest(self.id)["plan"]["version"], 3)

    def test_complete_manual_flow_with_human_revised_artifact(self):
        plan = self.workspace.plans.generate(self.confirmed, 1)["plan"]
        plan["tasks"][0]["review_required"] = True
        saved = self.workspace.plans.save(self.confirmed, 1, plan["tasks"])["plan"]
        run = self.db.create_run(self.id, saved["id"], saved["version"])
        run_id = run["id"]
        self.workspace.dispatch.advance(run_id)
        run = self.wait_idle(run_id)
        self.assertEqual(run["tasks"]["T1"]["state"], "review")
        artifact = run["tasks"]["T1"]["artifacts"][0]
        self.db.review(run_id, "T1", "revise", {artifact["output_id"]: artifact["version"]},
                       {artifact["output_id"]: {"content": "人工补充的接口约束"}})
        for _ in range(20):
            run = self.workspace.run(self.id, run_id)
            if run["state"] == "completed":
                break
            for task in run["tasks"].values():
                if task["missing_input_ids"]:
                    self.db.supply_input(run_id, task["task_id"],
                                         {key: "人工明确的处置" for key in task["missing_input_ids"]})
                if task["state"] == "review":
                    self.db.review(run_id, task["task_id"], "approve",
                                   {a["output_id"]: a["version"] for a in task["artifacts"] if a["status"] == "draft"})
            if self.workspace.run(self.id, run_id)["state"] == "completed":
                break
            self.workspace.dispatch.advance(run_id)
            self.wait_idle(run_id)
        self.assertEqual(self.workspace.run(self.id, run_id)["state"], "completed")
        versions = self.workspace.run(self.id, run_id)["tasks"]["T1"]["artifacts"]
        self.assertTrue(any(a["origin"] == "human" and a["content"] == "人工补充的接口约束" for a in versions))

    def test_multiple_projects_can_execute_without_identifier_collisions(self):
        plan1 = self.workspace.plans.generate(self.confirmed, 1)["plan"]
        run1 = self.db.create_run(self.id, plan1["id"], plan1["version"])
        self.workspace.dispatch.advance(run1["id"])
        self.wait_idle(run1["id"])
        other = self.reviews.create(handoff())
        self.reviews.change(other["id"], "evaluate", {})
        self.reviews.change(other["id"], "propose", {"selection": "merge", "expected_version": 0})
        confirmed = self.reviews.change(other["id"], "confirm", {"expected_version": 1})
        plan2 = self.workspace.plans.generate(confirmed, 1)["plan"]
        run2 = self.db.create_run(other["id"], plan2["id"], plan2["version"])
        self.assertNotEqual(run1["id"], run2["id"])
        self.workspace.dispatch.advance(run2["id"])
        for _ in range(100):
            if run2["id"] not in self.workspace.dispatch.busy:
                break
            time.sleep(0.02)
        self.assertEqual(self.workspace.run(other["id"], run2["id"])["tasks"]["T1"]["state"], "done")

    def test_worker_context_stays_on_the_confirmed_requirement_version(self):
        plan = self.workspace.plans.generate(self.confirmed, 1)["plan"]
        db = self.db.db
        db.execute("INSERT INTO requirements VALUES (?,?,?,?)", (self.id, 2, "新需求", "now"))
        db.execute("INSERT INTO requirement_items VALUES (?,?,?,?,?,?,?,?)",
                   (self.id, 2, "REQ-01", "新条目", "新内容", "正文", 1, 1))
        context = self.db._spec_context(self.id, 1, plan["tasks"][0])
        self.assertNotEqual(context["requirements"][0]["text"], "新内容")
        invalid = deepcopy(plan["tasks"])
        invalid[0]["requirement_ids"] = ["REQ-999"]
        with self.assertRaises(DomainError):
            self.workspace.plans.save(self.confirmed, 1, invalid)

    def test_every_approved_output_is_supplied_to_the_next_worker(self):
        plan = self.workspace.plans.generate(self.confirmed, 1)["plan"]
        first = plan["tasks"][0]
        first["outputs"].append(dict(id="OUT-02", kind="text", path="docs/second.md"))
        first["write_paths"].append("docs/second.md")
        saved = self.workspace.plans.save(self.confirmed, 1, plan["tasks"])["plan"]
        run = self.db.create_run(self.id, saved["id"], saved["version"])
        self.workspace.dispatch.advance(run["id"])
        self.wait_idle(run["id"])
        self.db.step(run["id"])
        request = self.db.claim(run["id"], "boundary-check")[0]
        self.assertEqual({a["output_id"] for a in request["inputs"]}, {"OUT-01", "OUT-02"})
        self.assertTrue(all(a["task_id"] == "T1" and a["content"] for a in request["inputs"]))

    def test_project_and_plan_survive_a_process_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "workspace.db"
            first = Store(path)
            reviews = ProjectReviews(first)
            imported = reviews.create(handoff())
            reviews.change(imported["id"], "evaluate", {})
            reviews.change(imported["id"], "propose", {"selection": "merge", "expected_version": 0})
            confirmed = reviews.change(imported["id"], "confirm", {"expected_version": 1})
            from se_agent.workspace import ProjectPlans
            saved = ProjectPlans(first).generate(confirmed, 1)
            first.close()
            second = Store(path)
            try:
                restored = ProjectReviews(second)
                self.assertEqual(restored.snapshot(restored.get(imported["id"])), confirmed)
                self.assertEqual(ProjectPlans(second).latest(imported["id"]), saved)
                self.assertEqual(restored.version_handoff(imported["id"], confirmed["specification"]["id"], 1)["requirement"],
                                 confirmed["requirement"])
            finally:
                second.close()

    def test_expensive_boundary_result_reaches_per_output_implementation(self):
        calls = []
        class Executor:
            def run_step(self, request, task, step, provider):
                calls.append((step["stage"], request.get("boundary_guidance"), task["outputs"]))
                return LLMResult("确定的实现约束" if step["stage"] == "boundary" else task["outputs"][0]["id"], 1, 1)
        worker = Worker(mode="real", provider=object(), executor=Executor())
        task = dict(role="integrate", outputs=[dict(id="OUT-01"), dict(id="OUT-02")])
        result = worker._run_steps({}, task, worker.router.plan(task), {})
        self.assertEqual(result, {"OUT-01": "OUT-01", "OUT-02": "OUT-02"})
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(call[1] == "确定的实现约束" and len(call[2]) == 1 for call in calls[1:]))

    def test_automatic_dispatch_reaches_completion(self):
        plan = self.workspace.plans.generate(self.confirmed, 1)["plan"]
        for task in plan["tasks"]:
            task["review_required"] = False
        saved = self.workspace.plans.save(self.confirmed, 1, plan["tasks"])["plan"]
        run = self.db.create_run(self.id, saved["id"], saved["version"], mode="auto")
        for task in run["tasks"].values():
            if task["missing_input_ids"]:
                self.db.supply_input(run["id"], task["task_id"],
                                     {key: "人工补齐的规则" for key in task["missing_input_ids"]})
        for _ in range(150):
            with self.db._lock:
                completed = self.db.snapshot(run["id"])["state"] == "completed"
            if completed:
                break
            time.sleep(0.03)
        self.assertTrue(completed, self.db.snapshot(run["id"]))

    def test_workbench_cards_publish_atomically_and_keep_versioned_evidence(self):
        content = dict(domain="编排", problem="并发覆盖", cause="写路径相同",
                       trigger="同时写入", correction="分批派发", pass_condition="两项任务分批领取",
                       evidence="首次执行记录", tags=["写冲突"], counter_example="任务仅读取",
                       evidence_state="walkthrough")
        with self.assertRaises(DomainError):
            self.workspace.publish_cards(self.id, [{"content": content}, {"content": {}}])
        self.assertFalse([r for r in self.workspace.experiences(self.id) if r["project"] == self.id])
        [first] = self.workspace.publish_cards(self.id, [{"content": content}])
        self.workspace.refresh_baseline(self.id)
        second_content = dict(content, evidence="第二次执行记录", evidence_state="production")
        [second] = self.workspace.publish_cards(self.id, [{"ref": first, "content": second_content}])
        self.assertEqual(first["id"], second["id"])
        self.assertGreater(second["version"], first["version"])
        [record] = [r for r in self.workspace.experiences(self.id) if r["project"] == self.id]
        self.assertEqual(record["body"]["evidence"], "第二次执行记录")
        self.assertEqual(record["body"]["evidence_state"], "production")
        self.assertIn(first, self.workspace.experience_baseline(self.id))
        self.assertNotIn(second, self.workspace.experience_baseline(self.id))
        [recall] = self.workspace.execution_context(self.id, "develop", "解决写冲突", "execution")["experiences"]
        self.assertEqual((recall["id"], recall["version"]), (first["id"], first["version"]))
        self.assertEqual(self.workspace.execution_context(self.id, "develop", "其他任务", "execution")["experiences"], [])
        self.db.memory.revoke(self.id, "lead-local", first["id"], "来源失效")
        self.assertEqual(self.workspace.execution_context(self.id, "develop", "写冲突", "execution")["experiences"], [])

    def test_runtime_memory_upgrades_only_after_approved_recovery(self):
        other_project = self.reviews.create(handoff())["id"]
        role_profiles = self.workspace.profiles(other_project)
        self.assertEqual({p["task_role"] for p in role_profiles}, {"plan", "develop", "integrate", "review", "docs"})
        card_id = "EXP-AUTO-PYTHON"

        def python_card(project_id):
            return next(c for c in self.workspace.execution_context(project_id, None, "修复 module.py", "execution")["experiences"]
                        if c["id"] == card_id)

        baseline = python_card(other_project)["version"]
        self.workspace.plans.generate(self.confirmed, 1)
        broken = True

        class Executor:
            def run_step(self, request, task, step, provider):
                return LLMResult("def invalid(" if broken else "def validated_result():\n    return True\n", 1, 2)

        with tempfile.TemporaryDirectory() as folder:
            plan = self.workspace.configure_target(self.id, str(Path(folder) / "repo"), real=True)["planning"]["plan"]
            task = plan["tasks"][0]
            task.update(write_paths=["module.py"], outputs=[dict(id="OUT-01", kind="git_commit", path="module.py")],
                        role="develop", review_required=True)
            saved = self.workspace.plans.save(self.confirmed, plan["version"], plan["tasks"])["plan"]
            self.workspace.dispatch.worker = Worker(mode="real", provider=object(), executor=Executor())
            run = self.db.create_run(self.id, saved["id"], saved["version"])
            for id_, item in run["tasks"].items():
                if item["missing_input_ids"]:
                    self.db.supply_input(run["id"], id_, {ref: "已确认" for ref in item["missing_input_ids"]})
            self.workspace.dispatch.advance(run["id"], single=True, task_id=task["id"])
            failed = self.wait_idle(run["id"])["tasks"][task["id"]]
            self.assertEqual(failed["state"], "failed", failed)
            self.assertEqual(python_card(other_project)["version"], baseline)
            self.db.retry(run["id"], task["id"])
            broken = False
            self.workspace.dispatch.advance(run["id"], single=True, task_id=task["id"])
            ready = self.wait_idle(run["id"])["tasks"][task["id"]]
            self.assertEqual(ready["state"], "review")
            self.assertEqual(python_card(other_project)["version"], baseline)
            self.db.review(run["id"], task["id"], "approve",
                           {a["output_id"]: a["version"] for a in ready["artifacts"] if a["status"] == "draft"})
            self.assertGreater(python_card(other_project)["version"], baseline)
            version = python_card(other_project)["version"]
            self.workspace.runtime_memory.observe_attempt(ready["attempts"][-1]["id"])
            self.assertEqual(python_card(other_project)["version"], version)
            self.assertEqual(self.workspace.memory_observations(other_project), [])
            self.assertEqual({o["state"] for o in self.workspace.memory_observations(self.id)}, {"failed", "passed"})
            profile = next(p for p in self.workspace.profiles(self.id) if p["task_role"] == "develop")
            self.assertEqual(profile["observations"]["passed"], 1)
            self.assertGreater(profile["worker_calls"], 1)
            [lesson] = profile["lessons"]
            self.assertEqual((lesson["card_id"], lesson["recoveries"]), (card_id, 1))
            next_context = self.workspace.execution_context(self.id, "develop", "修改 followup.py", "execution")
            self.assertEqual(next_context["profile"]["applied_lessons"][0]["id"], card_id)
            unrelated = self.workspace.execution_context(self.id, "develop", "整理交付", "execution")
            self.assertFalse(unrelated["profile"].get("applied_lessons"))
            other = self.workspace.execution_context(other_project, "develop", "修改 followup.py", "execution")
            self.assertFalse(other["profile"].get("applied_lessons"))

    def test_worker_recovers_validated_file_and_traces_used_context(self):
        self.workspace.plans.generate(self.confirmed, 1)
        profile = self.workspace.save_profile(self.id, {})
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "repo"
            plan = self.workspace.configure_target(self.id, str(target), real=True)["planning"]["plan"]
            task = plan["tasks"][0]
            task.update(title="写冲突诊断", write_paths=["first.md", "second.md"], outputs=[
                {"id": "OUT-01", "kind": "git_commit", "path": "first.md"},
                {"id": "OUT-02", "kind": "git_commit", "path": "second.md"},
            ])
            profile = self.workspace.save_profile(self.id, dict(id=profile["id"], field="task_role", value=task["role"]))
            [card] = self.workspace.publish_cards(self.id, [{"content": dict(
                domain="编排", problem="写冲突", cause="路径重叠", trigger="同时写入",
                correction="分批派发", pass_condition="两项任务分批领取", evidence="执行记录",
                tags=["写冲突"], evidence_state="pilot")}])
            self.workspace.refresh_baseline(self.id)
            calls = []
            interrupted = True

            class Executor:
                name = "test-executor"
                def run_step(self, request, definition, stage, provider):
                    output = definition["outputs"][0]["path"]
                    calls.append((stage["stage"], output))
                    if stage["stage"] == "implement" and output == "second.md" and interrupted:
                        raise ProviderTimeout("测试中断")
                    assert request["profile"]["id"] == profile["id"]
                    assert request["experiences"][0]["id"] == card["id"]
                    return LLMResult("已校验的内容 " + output, 1, 2)

            self.workspace.dispatch.worker = Worker(mode="real", provider=object(), executor=Executor())
            saved = self.workspace.plans.save(self.confirmed, plan["version"], plan["tasks"])["plan"]
            run = self.db.create_run(self.id, saved["id"], saved["version"])
            for id_, row in run["tasks"].items():
                if row["missing_input_ids"]:
                    self.db.supply_input(run["id"], id_, {item: "已确认" for item in row["missing_input_ids"]})
            with patch("se_agent.worker.sleep"):
                self.workspace.dispatch.advance(run["id"], single=True, task_id=task["id"])
                first = self.wait_idle(run["id"])["tasks"][task["id"]]
            self.assertEqual(first["state"], "failed", first)
            interrupted = False
            calls.clear()
            db_path = Path(folder) / "workbench.sqlite3"
            with sqlite3.connect(db_path) as disk:
                self.db.db.backup(disk)
            disk.close()
            reopened = Store(db_path)
            restored_workspace = Workspace(reopened, ProjectReviews(reopened),
                                           Worker(mode="real", provider=object(), executor=Executor()))
            try:
                reopened.retry(run["id"], task["id"])
                restored_workspace.dispatch.advance(run["id"], single=True, task_id=task["id"])
                latest = self.wait_idle(run["id"], restored_workspace)["tasks"][task["id"]]
            finally:
                restored_workspace.dispatch.close()
                reopened.close()
            self.assertIn(latest["state"], ("review", "done"), latest)
            self.assertEqual(calls, [("implement", "second.md")])
            trace = latest["attempts"][-1]["execution_trace"]
            restored = [item for item in trace if item["type"] == "worker.checkpoint_restored"]
            self.assertIn("first.md", [item["path"] for item in restored])
            self.assertTrue(all(item["from_attempt"] == first["attempts"][-1]["id"] for item in restored))
            requested = next(item for item in trace if item["type"] == "worker.model_requested")
            self.assertEqual(requested["profile"]["version"], profile["version"])
            self.assertEqual(requested["experiences"][0]["version"], card["version"])
            self.assertIn(requested["tier"], ("high_capability", "low_cost"))

    def test_specific_experience_requires_evidence_and_independent_publication(self):
        body = dict(domain="编排", problem="同名文件被两个任务覆盖", cause="未检查写入路径",
                    trigger="两个任务修改同一目录", correction="串行派发冲突任务",
                    pass_condition="两项任务分批领取", evidence="本次运行的并发领取记录", tags=["写冲突"])
        ref = self.workspace.record_experience(self.id, body)
        record = self.db.memory.read(ref["id"], ref["version"], self.id, "lead-local", "retrospective")
        self.assertEqual(record["body"]["evidence_state"], "pending")
        published = self.workspace.publish_experience(self.id, ref, ref["version"], "已复核复现记录")
        record = self.db.memory.read(published["id"], published["version"], self.id, "lead-local", "retrospective")
        self.assertEqual(record["visibility"], "published")
        self.assertEqual(record["body"]["evidence_state"], "pending")

