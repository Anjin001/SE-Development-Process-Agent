"""v2 Worker 验收：模拟链路形状、缺输入、写入范围、真实 worktree 纳入上游与冲突。"""
import json
import os
import ssl
import sys
from types import ModuleType
from urllib.error import URLError
import subprocess
import tempfile
import unittest
from pathlib import Path

from se_agent.api_contract import HTTP_CONTRACT_FORMAT, parse_endpoints, view_for_file
from se_agent.candidate_checks import ENTRY_CHECKS, evidence, inspect_image, run_check
from se_agent.model_router import ModelRouter, load_config
from io import BytesIO
from unittest.mock import Mock, patch
from se_agent.providers import LLMResult, OpenAICompatibleProvider
from se_agent.runner import execute_task
from se_agent.windows_build import BuildStepError
from se_agent.worker import (DesktopEntryError, OutputContentError, UpstreamDesktopError, Worker,
                             build_prompt, checked_content, checked_worker_content, pdf_exam_test_hooks)

ROOT = Path(__file__).resolve().parent.parent
SCENARIO = json.loads((ROOT / "examples" / "v2" / "scenario.json").read_text(encoding="utf-8"))
CANDIDATE_FIELDS = ["changed_paths", "commit_sha", "content", "kind", "output_id"]


def task_by_id(task_id):
    for task in SCENARIO["plan_response"]["plan"]["tasks"]:
        if task["id"] == task_id:
            return json.loads(json.dumps(task))
    raise KeyError(task_id)


def make_request(task, **overrides):
    request = {"project_id": "PROJECT-01", "run_id": "RUN-01",
               "attempt_id": f'{task["id"]}.1', "task": task,
               "spec_ref": {"id": "SPEC-01", "version": 1},
               "spec_context": {"requirements": [], "decisions": [], "open_items": []},
               "base_commit": None, "workspace_id": "WS-01",
               "inputs": [], "supplied_inputs": {}}
    request.update(overrides)
    return request


def open_items():
    return SCENARIO["project_snapshot"]["specification"]["open_items"]



class EnvironmentRepairTest(unittest.TestCase):
    def test_missing_python_dependency_uses_the_project_environment_then_reruns(self):
        from se_agent.candidate_checks import check_with_environment_repair, evidence
        failed = evidence("unit_tests","tests/test_integration.py","failed","No module named 'flask'")
        passed = evidence("unit_tests","tests/test_integration.py","passed","Ran 21 tests")
        checks = []
        with patch("se_agent.candidate_checks.prepare_python_dependency_image",
                   return_value=("project-image","")) as prepare:
            with patch("se_agent.candidate_checks.run_check",side_effect=[failed,passed]) as run:
                result = check_with_environment_repair(Path("."),"base-image","unit_tests",
                    "tests/test_integration.py",["python","-m","unittest"],None,checks,check=run)
        prepare.assert_called_once_with(Path("."),"base-image",None)
        self.assertEqual(run.call_args.args[1],"project-image")
        self.assertEqual(result["status"],"passed")
        self.assertEqual([item["kind"] for item in checks],["test_environment_before_repair","test_environment"])

    def test_missing_cjk_font_retries_only_the_failed_check(self):
        from se_agent.candidate_checks import check_with_environment_repair, evidence
        missing = evidence("unit_tests", "tests/pdf.test.js", "failed", "系统中文字体缺失或缺字")
        passed = evidence("unit_tests", "tests/pdf.test.js", "passed", "测试通过")
        rows = []
        with patch("se_agent.candidate_checks.prepare_cjk_image",return_value=("updated-image","")) as setup:
            with patch("se_agent.candidate_checks.run_check",side_effect=[missing,passed]) as check:
                repaired = check_with_environment_repair(Path("."),"initial-image","unit_tests",
                    "tests/pdf.test.js",["node","--test"],None,rows,check=check)
        setup.assert_called_once_with("initial-image",None)
        self.assertEqual(repaired["status"],"passed")
        self.assertEqual(check.call_args.args[1],"updated-image")
        self.assertEqual([item["status"] for item in rows],["blocked","passed"])


class DesktopExportContractTest(unittest.TestCase):
    def test_pdf_gui_hook_uses_the_combined_generation_and_save_callback(self):
        sources = {
            "app/engine.py": "def generate_questions(count, num_digits, operations=None): pass",
            "app/export_pdf.py": "def create_pdf_file(filename, questions): pass",
            "app/gui.py": ("def _project_dir(): pass\n"
                           "class ExamWindow:\n"
                           "    def on_generate(self): pass\n"
                           "def create_ui(root): return ExamWindow()\n"),
        }
        hook = pdf_exam_test_hooks(sources)
        compile(hook, "desktop_main.py", "exec")
        self.assertIn('gui_module, "_project_dir", return_value=folder', hook)
        self.assertEqual(hook.count("app.on_generate()"), 1)
        self.assertNotIn("asksaveasfilename", hook)

    def test_returned_template_uses_previous_source_for_model_repair(self):
        task = dict(id="T4", role="develop", outputs=[
            dict(id="OUT-01", path="desktop_main.py", kind="git_commit")])
        executor = Mock()
        executor.run_step.return_value = LLMResult("REPAIRED = True\n", 1, 1)
        worker = Worker(mode="real", provider=object(), executor=executor)
        steps = worker.router.plan(task)
        with patch("se_agent.worker.pdf_exam_test_hooks", return_value="TEMPLATE = True\n"):
            self.assertIn("TEMPLATE", worker._run_steps({}, task, steps, {})["OUT-01"])
            executor.run_step.assert_not_called()
            request = {"retry_feedback": "保存回调失败", "rework_files": {"desktop_main.py": "LAST = True\n"}}
            self.assertIn("REPAIRED", worker._run_steps(request, task, steps, {})["OUT-01"])
            self.assertEqual(executor.run_step.call_args.args[0]["rework_files"]["desktop_main.py"], "LAST = True\n")

    def test_source_gui_failure_returns_to_the_file_owner(self):
        for path, function, exc in (("desktop_main.py", "run_gui_test", DesktopEntryError),
                                    ("app/gui.py", "save", UpstreamDesktopError)):
            checks = []
            failure = BuildStepError("source-gui-test.log", 1,
                                     f'  File "{ROOT / path}", line 27, in {function}\n'
                                     "UnboundLocalError: app_instance is undefined", ROOT)
            with (self.subTest(path=path),
                  patch("se_agent.worker.build_python", return_value="python.exe"),
                  patch("se_agent.worker.run_source_gui_test", side_effect=failure),
                  self.assertRaisesRegex(exc, "UnboundLocalError") as raised):
                Worker._check_desktop_entry(ROOT, Mock(), checks, {"app/gui.py": ""}, None)
            self.assertEqual(raised.exception.path, path)
            self.assertEqual(checks[0]["status"], "failed")
            self.assertEqual(checks[0]["path"], path)
            if path == "desktop_main.py":
                self.assertIn("入口传入的 app", str(raised.exception))

    def test_self_test_cannot_spawn_the_interactive_entry_or_itself(self):
        upstream = {"app/gui.py": "from tkinter import ttk\ndef create_ui(root):\n    return root\n"}
        header = ("import sys\nfrom pathlib import Path\nfrom subprocess import run as launch\n"
                  "def run_self_test():\n    entry_script = 'desktop_main.py'\n")
        for command in ("[sys.executable, entry_script]",
                        "[sys.executable, str(Path(__file__).resolve()), '--self-test']",
                        "[sys.executable, entry_script, '--gui-test']"):
            with self.subTest(command=command), self.assertRaisesRegex(OutputContentError, "自测启动了自身入口"):
                checked_worker_content(header + f"    return launch({command}).returncode\n",
                                       "desktop_main.py", "git_commit", upstream)
        with self.assertRaisesRegex(OutputContentError, "把 --gui-test 直接传给了 Python"):
            checked_worker_content(header + "    return launch([sys.executable, '-u', '--gui-test']).returncode\n",
                                   "desktop_main.py", "git_commit", upstream)
        safe = header + "    return launch([sys.executable, str(Path(__file__).with_name('test_helper.py'))]).returncode\n"
        hooks = "\ndef run_gui_test(root, app):\n    return 0\n"
        self.assertIn("test_helper.py", checked_worker_content(safe + hooks,
                                                              "desktop_main.py", "git_commit", upstream))
    def test_tk_desktop_entry_rejects_qt_import_before_dispatch(self):
        upstream = {"app/gui.py": "from tkinter import ttk\ndef create_ui(root):\n    return root\n"}
        candidate = ("from PyQt6.QtWidgets import QApplication\n"
                     "def run_self_test():\n    return 0\n"
                     "def run_gui_test(root, app):\n    return 0\n")
        with self.assertRaisesRegex(OutputContentError, "PyQt6.*Tkinter"):
            checked_worker_content(candidate, "desktop_main.py", "git_commit", upstream)
        self.assertIn("from app.gui import create_ui", checked_worker_content(
            candidate.partition("\n")[2], "desktop_main.py", "git_commit", upstream))
    def test_filename_heading_is_removed_from_plain_and_fenced_python(self):
        fence = chr(96) * 3
        for text in ("desktop_main.py\nVALUE = 1", f"{fence}python\napp/entry.py\nVALUE = 1\n{fence}",
                     f"entry.py\n\n{fence}python\nVALUE = 1\n{fence}"):
            path = "desktop_main.py" if text.startswith("desktop_main.py") else "app/entry.py"
            with self.subTest(text=text):
                self.assertEqual(checked_content(text, path, "git_commit"), "VALUE = 1")
        with self.assertRaisesRegex(OutputContentError, "Python 语法检查未通过"):
            checked_content("return 0\n", "desktop_main.py", "git_commit")

    def test_optional_desktop_gui_hook_gets_a_real_command_dispatcher(self):
        source = ("desktop_main.py\n"
                  "def run_self_test() -> int:\n    return 7\n"
                  "def run_gui_test(root, app=None) -> int:\n"
                  "    return 0 if app is root else 3\n")
        output = checked_worker_content(source, "desktop_main.py", "git_commit",
                                        {"app/gui.py": "def create_ui(root):\n    return root\n"})
        root = Mock()
        root.winfo_viewable.return_value = True
        tkinter = ModuleType("tkinter")
        tkinter.Tk = Mock(return_value=root)
        app = ModuleType("app")
        gui = ModuleType("app.gui")
        gui.create_ui = Mock(return_value=root)
        with patch.dict(sys.modules, {"app": app, "app.gui": gui, "tkinter": tkinter}):
            with patch.object(sys, "argv", ["desktop_main.py", "--self-test"]):
                with self.assertRaises(SystemExit) as exit_:
                    exec(output, {"__name__": "__main__"})
                self.assertEqual(exit_.exception.code, 7)
                tkinter.Tk.assert_not_called()
            with patch.object(sys, "argv", ["desktop_main.py", "--gui-test"]):
                with self.assertRaises(SystemExit) as exit_:
                    exec(output, {"__name__": "__main__"})
                self.assertEqual(exit_.exception.code, 0)
            with patch.object(sys, "argv", ["desktop_main.py"]):
                exec(output, {"__name__": "__main__"})
        self.assertEqual(gui.create_ui.call_count, 2)
        gui.create_ui.assert_called_with(root)
        root.update.assert_called_once()
        root.mainloop.assert_called_once()
        self.assertEqual(root.destroy.call_count, 2)

    def test_catches_mixed_font_apis_before_submitting_exporter(self):
        path = "app/export_pdf.py"
        source = ("from fontTools.ttLib import TTFont as Font\n"
                  "from reportlab.pdfbase import pdfmetrics\n"
                  "def create_pdf_file(filename, questions):\n"
                  "    pdfmetrics.registerFont(Font(filename, charMap='unicodes'))\n")
        with self.assertRaisesRegex(OutputContentError, "FontTools"):
            checked_worker_content(source, path, "git_commit", {})
        source = source.replace("fontTools.ttLib", "reportlab.pdfbase.ttfonts")
        with self.assertRaisesRegex(OutputContentError, "charMap"):
            checked_worker_content(source, path, "git_commit", {})
        valid = source.replace("Font(filename, charMap='unicodes')", "Font('Chinese', filename, subfontIndex=0)")
        self.assertEqual(checked_worker_content(valid, path, "git_commit", {}).strip(), valid.strip())

    def test_reportlab_glyph_lookup_uses_unicode_codepoints(self):
        source = (
            "from reportlab.pdfbase.ttfonts import TTFont\n"
            "REQUIRED = ('小', '学')\n"
            "def has_glyphs(path):\n"
            "    font = TTFont('CJK', path)\n"
            "    table = getattr(font.face, 'charToGlyph', {})\n"
            "    for char in REQUIRED:\n"
            "        if not table.get(char):\n"
            "            return False\n"
            "    return True\n"
        )
        with self.assertRaisesRegex(OutputContentError, r"ord\(char\)"):
            checked_worker_content(source, "printer/pdf.py", "git_commit", {})
        corrected = source.replace("table.get(char)", "table.get(ord(char))")
        self.assertEqual(checked_worker_content(corrected, "printer/pdf.py", "git_commit", {}), corrected)

    def test_reportlab_constructor_needs_filename_in_any_module(self):
        source = "from reportlab.pdfbase.ttfonts import TTFont as Font\nfont = Font(path, subfontIndex=0)\n"
        with self.assertRaisesRegex(OutputContentError, "缺少 filename"):
            checked_worker_content(source, "printer/fonts.py", "git_commit", {})
        valid = source.replace("Font(path,", "Font(name='CJK', filename=path,")
        self.assertEqual(checked_worker_content(valid, "printer/fonts.py", "git_commit", {}), valid)

    def test_non_exam_gui_prompt_uses_its_own_task_requirements(self):
        task = {"id": "T3", "title": "图片编辑窗口", "completion_condition": "打开图片并裁剪",
                "outputs": [{"id": "OUT-01", "path": "app/gui.py"}]}
        prompt = build_prompt({}, task, {"stage": "implement"})
        self.assertIn("打开图片并裁剪", prompt)
        self.assertNotIn("app.export_pdf", prompt)


class RuntimeEvidenceTest(unittest.TestCase):
    def test_windows_source_tests_run_with_the_current_python(self):
        result = Mock(returncode=0, stdout="Ran 1 test\n\nOK\n", stderr="")
        checks = []
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "test_unit.py").write_text("import unittest\n", encoding="utf-8")
            with patch("se_agent.worker.subprocess.run", return_value=result) as run:
                Worker._run_task_tests(root, [{"path": "test_unit.py"}], Mock(), checks, native_python=True)
        self.assertEqual(run.call_args.args[0][3], "unittest")
        self.assertEqual(checks[0]["status"], "passed")

    def test_windows_source_tests_select_pytest_and_its_environment(self):
        result = Mock(returncode=0, stdout="2 passed in 0.01s\n", stderr="")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "test_unit.py").write_text("import pytest\n", encoding="utf-8")
            with patch("se_agent.worker.subprocess.run", return_value=result) as run, \
                    patch("se_agent.worker.build_python", return_value="managed-python") as python:
                checks = Worker._run_task_tests(root, [{"path": "test_unit.py"}], Mock(), native_python=True)
        self.assertEqual(run.call_args.args[0][:4], ["managed-python", "-B", "-m", "pytest"])
        self.assertTrue(python.call_args.kwargs["needs_pytest"])
        self.assertEqual(checks[0]["status"], "passed")

    def test_downloads_only_the_known_official_image_when_the_runtime_is_missing(self):
        image_id = "sha256:" + "a" * 64
        progress = Mock()
        with patch.dict("os.environ", {"SE_AGENT_TEST_IMAGE":"", "SE_AGENT_TEST_IMAGE_PYTHON":""}), patch(
                "se_agent.candidate_checks.subprocess.run", side_effect=[
                    subprocess.CompletedProcess([], 0, "node:22-alpine\n", ""),
                    subprocess.CompletedProcess([], 0, "", ""),
                    subprocess.CompletedProcess([], 0, image_id + "\n", "")]) as docker:
            self.assertEqual(inspect_image(progress=progress), (image_id, ""))
        self.assertEqual(docker.call_args_list[1].args[0][-3:],
                         ["image", "pull", "docker.io/library/python:3.12-slim"])
        self.assertIn("测试容器", progress.call_args.args[0])

    def test_waits_for_docker_engine_and_uses_the_recovered_local_image(self):
        image_id = "sha256:" + "a" * 64
        with patch.dict("os.environ", {"SE_AGENT_TEST_IMAGE":"", "SE_AGENT_TEST_IMAGE_PYTHON":""}), patch(
                "se_agent.candidate_checks.sleep") as delay, patch("se_agent.candidate_checks.subprocess.run", side_effect=[
                    subprocess.CompletedProcess([], 1, "", "Cannot connect to the Docker daemon"),
                    subprocess.CompletedProcess([], 0, "python:3.12\n", ""),
                    subprocess.CompletedProcess([], 0, image_id + "\n", "")]):
            self.assertEqual(inspect_image(), (image_id, ""))
        delay.assert_called_once_with(2)

    def test_project_image_precedes_legacy_global_image(self):
        project_id = "a" * 32
        tag = f"se-agent-test-{project_id}-node:local"
        image_id = "sha256:" + "b" * 64
        with patch.dict("os.environ", {"SE_AGENT_TEST_IMAGE": "python:3.12", "SE_AGENT_TEST_IMAGE_NODE": ""}), patch(
                "se_agent.candidate_checks.subprocess.run", side_effect=[
                    subprocess.CompletedProcess([], 0, tag + "\n", ""),
                    subprocess.CompletedProcess([], 0, image_id + "\n", "")]) as docker:
            self.assertEqual(inspect_image(("node",), project_id=project_id), (image_id, ""))
        self.assertEqual(docker.call_args.args[0][-1], tag)

    def test_detects_local_runtime_without_an_environment_override(self):
        image_id = "sha256:" + "a" * 64
        with patch.dict("os.environ", {"SE_AGENT_TEST_IMAGE": ""}), patch(
                "se_agent.candidate_checks.subprocess.run", side_effect=[
                    subprocess.CompletedProcess([], 0, "python:3.12\nse-agent-test-node:local\n", ""),
                    subprocess.CompletedProcess([], 0, image_id + "\n", "")]) as docker:
            self.assertEqual(inspect_image(("node",)), (image_id, ""))
        self.assertEqual(docker.call_args.args[0][-1], "se-agent-test-node:local")

    def test_reports_unavailable_docker_before_running_any_code(self):
        with patch.dict("os.environ", {"SE_AGENT_TEST_IMAGE": ""}), patch(
                "se_agent.candidate_checks.subprocess.run", side_effect=FileNotFoundError):
            image, problem = inspect_image()
        self.assertIsNone(image)
        self.assertIn("找不到 Docker", problem)
        self.assertNotIn("SE_AGENT_TEST_IMAGE", problem)

    def test_probes_use_fixed_commands_and_observe_output(self):
        workspace = Path.cwd()
        for kind, stdout, expected in (("cli_help", "usage: cli", "passed"), ("cli_help", "", "failed"),
                                       ("library_import", "", "passed"), ("web_health", "GET /health 200", "passed")):
            path, command = ENTRY_CHECKS[kind]
            with self.subTest(kind=kind, stdout=stdout), patch("subprocess.run",
                    return_value=subprocess.CompletedProcess([], 0, stdout, "")) as launch:
                record = run_check(workspace, "image", kind, path, command)
                self.assertEqual(record["status"], expected)
                self.assertEqual(record["exit_code"], 0)
                self.assertIn("--read-only", launch.call_args.args[0])
                self.assertIn("none", launch.call_args.args[0])

    def test_empty_unittest_suite_and_unavailable_runtime_are_distinct(self):
        for code, output, expected in ((0, "Ran 0 tests", "failed"), (127, "python not found", "blocked"),
                                       (0, "Ran 3 tests in 0.001s\n\nOK (skipped=3)", "failed"),
                                       (0, "Ran 2 tests in 0.001s\n\nOK (skipped=1)", "passed"),
                                       (0, "Ran 1 test in 0.001s", "passed")):
            with self.subTest(code=code), patch("subprocess.run",
                    return_value=subprocess.CompletedProcess([], code, "", output)):
                record = run_check(Path.cwd(), "image", "unit_tests", "tests/test_api.py", ["python", "-V"])
                self.assertEqual(record["status"], expected)

    def test_cli_tests_identify_the_task_that_owns_the_missing_entry(self):
        from se_agent.candidate_checks import pending_python_test_input
        imports = "from app import cli\n"
        command = 'subprocess.run([sys.executable, "-m", "app.cli"])'
        owners = {"app/cli.py":"T4"}
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            self.assertEqual(pending_python_test_input(imports, owners, workspace), ("app/cli.py", "T4"))
            self.assertEqual(pending_python_test_input(command, owners, workspace), ("app/cli.py", "T4"))
            (workspace / "app").mkdir()
            (workspace / "app/cli.py").write_text("def main(): pass\n", encoding="utf-8")
            self.assertIsNone(pending_python_test_input(imports, owners, workspace))

    def test_node_test_summary_requires_a_passing_case(self):
        for passed, expected in ((0,"failed"), (1,"passed")):
            with self.subTest(passed=passed), patch("subprocess.run", return_value=subprocess.CompletedProcess(
                    [], 0, f"# tests 1\n# pass {passed}\n# skipped {1-passed}", "")):
                record = run_check(Path.cwd(), "image", "unit_tests", "tests/client.test.mjs", ["node", "--test"])
                self.assertEqual(record["status"], expected)

    def test_prompt_keeps_original_cause_and_legacy_export_interface(self):
        path = "app/export_pdf.py"
        source = "def export_pdf(output_path, questions):\n    pass\n"
        task = {"id": "T2", "title": "PDF", "completion_condition": "真实导出 PDF",
                "outputs": [{"id": "OUT-01", "path": path}]}
        request = {"upstream_rework": {"feedback": "实跑发现 charMap 无效"},
                   "retry_feedback": "上次语法无效", "rework_files": {path: source}}
        prompt = build_prompt(request, task, {"stage": "implement"})
        self.assertIn("实跑发现 charMap 无效", prompt)
        self.assertIn("上次语法无效", prompt)
        self.assertIn(source, prompt)
        self.assertEqual(checked_worker_content(source, path, "git_commit", {},
                                                require_pdf_contract=False).strip(), source.strip())
        with self.assertRaisesRegex(OutputContentError, "create_pdf_file"):
            checked_worker_content(source, path, "git_commit", {})

    def test_gui_rejects_an_import_from_the_wrong_approved_module(self):
        upstream = {"app/engine.py": "def generate():\n    return []\n",
                    "app/export_pdf.py": "def export_pdf(output_path, questions):\n    pass\n"}
        source = "from .engine import export_pdf\n"
        with self.assertRaisesRegex(OutputContentError, r"无法从 app\.engine 导入 export_pdf。可从 app\.export_pdf"):
            checked_worker_content(source, "app/gui.py", "git_commit", upstream)
        source = "from .export_pdf import export_pdf\n"
        self.assertEqual(checked_worker_content(source, "app/gui.py", "git_commit", upstream).strip(), source.strip())


class MockChainTest(unittest.TestCase):
    def test_scenario_request_returns_candidate_artifact(self):
        request = json.loads(json.dumps(SCENARIO["next_worker_request"]))
        result = execute_task(request, Worker(mode="mock"))

        self.assertEqual(sorted(result), ["artifacts", "attempt_id", "checkout_commit",
                                          "ended_at", "error", "model", "provider", "started_at",
                                          "status", "usage"])
        self.assertEqual(result["attempt_id"], "T4.1")
        self.assertEqual(result["status"], "succeeded")
        self.assertIsNone(result["error"])
        self.assertEqual(result["provider"], "mock")
        self.assertIsNone(result["model"])
        self.assertIsNone(result["usage"])
        self.assertIsNone(result["checkout_commit"])
        self.assertRegex(result["started_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

        self.assertEqual(len(result["artifacts"]), 1)
        artifact = result["artifacts"][0]
        self.assertEqual(sorted(artifact), CANDIDATE_FIELDS)
        self.assertEqual(artifact["output_id"], "OUT-01")
        self.assertEqual(artifact["kind"], "git_commit")
        self.assertEqual(artifact["changed_paths"], ["app/integration.py"])
        self.assertIsNone(artifact["content"])
        self.assertRegex(artifact["commit_sha"], r"^[0-9a-f]{40}$")

    def test_text_output_carries_content(self):
        result = execute_task(make_request(task_by_id("T3")), Worker(mode="mock"))
        artifact = result["artifacts"][0]
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(artifact["kind"], "text")
        self.assertEqual(artifact["changed_paths"], [])
        self.assertIsNone(artifact["commit_sha"])
        self.assertIn("整理使用说明", artifact["content"])

    def test_missing_input_then_supplied(self):
        request = make_request(task_by_id("T2"), spec_context={
            "requirements": [], "decisions": [], "open_items": open_items()})
        result = execute_task(request, Worker(mode="mock"))

        self.assertEqual(result["status"], "input_required")
        self.assertEqual(result["artifacts"], [])
        self.assertEqual(result["error"]["code"], "MISSING_INPUT")
        self.assertFalse(result["error"]["retryable"])
        self.assertEqual(result["error"]["details"]["item_ids"], ["OPEN-01"])
        self.assertIn("OPEN-01", result["error"]["details"]["questions"])

        request["supplied_inputs"] = {"OPEN-01": "LAB-DEMO-07"}
        self.assertEqual(execute_task(request, Worker(mode="mock"))["status"], "succeeded")

    def test_output_outside_write_paths_is_rejected(self):
        task = task_by_id("T1")
        task["outputs"] = [{"id": "OUT-01", "kind": "git_commit", "path": "app/other.py"}]
        result = execute_task(make_request(task), Worker(mode="mock"))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"]["code"], "OUTPUT_INVALID")
        self.assertEqual(result["error"]["details"]["paths"], ["app/other.py"])


class RouterTest(unittest.TestCase):
    def test_complex_task_runs_two_stages(self):
        router = ModelRouter(load_config())
        steps = router.plan({"role": "integrate"})
        self.assertEqual([s["stage"] for s in steps], ["boundary", "implement"])
        self.assertEqual([s["tier"] for s in steps], ["high_capability", "low_cost"])

    def test_simple_task_uses_low_cost(self):
        router = ModelRouter(load_config())
        steps = router.plan({"role": "docs"})
        self.assertEqual([s["stage"] for s in steps], ["implement"])
        self.assertEqual(steps[0]["tier"], "low_cost")


class StubExecutor:
    """替真实模型执行器，按步记录调用并返回固定内容。"""

    name = "stub"

    def __init__(self, text="integrated\n"):
        self.text = text
        self.steps = []

    def run_step(self, request, task, step, provider):
        self.steps.append(step["stage"])
        return LLMResult(self.text, 10, 5)


def git(cwd, *args):
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True)
    if proc.returncode:
        raise AssertionError(proc.stderr)
    return proc.stdout.strip()


def is_ancestor(cwd, ancestor, descendant):
    proc = subprocess.run(["git", "merge-base", "--is-ancestor", ancestor, descendant],
                          cwd=str(cwd), capture_output=True, text=True)
    return proc.returncode == 0


class ContractOwnershipTest(unittest.TestCase):
    def test_desktop_handoff_keeps_modules_and_shared_conventions(self):
        handoff = '{"modules":{"domain_contracts":{}},"data_structures":{"Settings":{}}}'
        for path in ("app/domain_contracts/service.py", "tests/test_domain_contracts.py"):
            with self.subTest(path=path):
                self.assertEqual(view_for_file(handoff,path),handoff)

    def test_compact_http_contract_selects_only_the_requested_service(self):
        contract = {"format":HTTP_CONTRACT_FORMAT,"modules":{"notes":{"endpoints":[]},"feed":{}}}
        result = view_for_file(json.dumps(contract), "app/notes/service.py")
        self.assertEqual(json.loads(result), {"format":HTTP_CONTRACT_FORMAT,"modules":{"notes":{"endpoints":[]}}})

    def test_route_validation_distinguishes_wrong_owner_and_normalized_conflict(self):
        with self.assertRaisesRegex(ValueError, "不属于本组路由前缀 /api/reactions"):
            parse_endpoints('{"endpoints":[{"method":"POST","path":"/api/notes/like","handler":"like"}]}',
                            set(),prefix="/api/reactions")
        with self.assertRaisesRegex(ValueError, "路由重复"):
            parse_endpoints('{"endpoints":[{"method":"GET","path":"/api/notes/{note_id}","handler":"read"}]}',
                            {("GET","/api/notes/{}")},prefix="/api/notes")


class RealWorktreeTest(unittest.TestCase):
    def test_windows_exe_verification_is_deferred_to_packaged_binary(self):
        from se_agent.project_profile import project_profile, requires_windows_exe
        request = self.request([])
        requirement = "把程序封装成exe，让我点开exe就可以使用"
        self.assertTrue(requires_windows_exe({"markdown":requirement}))
        self.assertEqual(project_profile({"markdown":requirement}), "desktop")
        self.assertFalse(requires_windows_exe({"markdown":"不需要封装成exe"}))
        request["task"].update(phase="verification", write_paths=["tests/test_exe.py"])
        request["task"]["outputs"][0].update(path="tests/test_exe.py",
                                             validation={"profile":"generic","checks":[]})
        request["spec_context"]["requirements"] = [{"text":requirement}]
        with patch("se_agent.worker.inspect_image") as inspect_runtime:
            result = execute_task(request, self.worker(StubExecutor("import unittest\n")))
        self.assertEqual(result["status"], "succeeded", result["error"])
        inspect_runtime.assert_not_called()
        checks = [x for x in result["validation_checks"] if x["kind"] == "windows_acceptance_pending"]
        self.assertEqual([x["path"] for x in checks], ["tests/test_exe.py"])
        self.assertEqual(checks[0]["commit_sha"], result["artifacts"][0]["commit_sha"])

    def test_missing_required_runtime_blocks_before_generation(self):
        request = self.request([])
        request["task"]["outputs"][0].update(path="app/cli.py",
                                            validation={"profile": "cli", "checks": ["cli_help"]})
        request["task"]["write_paths"] = ["app/cli.py"]
        executor = StubExecutor()
        with patch("se_agent.worker.inspect_image", return_value=(None, "SE_AGENT_TEST_IMAGE 未配置")):
            result = execute_task(request, self.worker(executor))
        self.assertEqual(executor.steps, [])
        self.assertTrue(result["error"]["details"]["environment_blocked"])
        self.assertEqual(result["validation_checks"][0]["status"], "blocked")
        self.assertEqual(result["artifacts"], [])

    def test_profile_check_binds_the_checkout_to_new_commit(self):
        request = self.request([])
        output = request["task"]["outputs"][0]
        output.update(path="app/cli.py", validation={"profile": "cli", "checks": ["cli_help"]})
        request["task"]["write_paths"] = [output["path"]]
        passed = evidence("cli_help", output["path"], "passed", "usage: convert", exit_code=0)
        with patch("se_agent.worker.inspect_image", return_value=("image-id", "")), \
                patch("se_agent.worker.run_check", return_value=passed) as check:
            result = execute_task(request, self.worker(StubExecutor("print('usage: convert')\n")))
        self.assertEqual(result["status"], "succeeded", result["error"])
        self.assertEqual(check.call_args.args[1:4], ("image-id", "cli_help", "app/cli.py"))
        sha = result["artifacts"][0]["commit_sha"]
        self.assertEqual([(c["kind"], c["commit_sha"]) for c in result["validation_checks"]],
                         [("python_compile", sha), ("cli_help", sha)])

    def test_failed_module_tests_reject_candidate_before_commit(self):
        outputs = [{"path": "tests/test_notes.py"}]
        result = subprocess.CompletedProcess([], 1, "", "AssertionError: expected status 201")
        with patch.dict("os.environ", {"SE_AGENT_TEST_IMAGE":"test-runtime"}), \
                patch("se_agent.worker.subprocess.run", return_value=result) as launch:
            with self.assertRaisesRegex(OutputContentError, "AssertionError: expected status 201"):
                Worker._run_task_tests(self.root, outputs, lambda *args: None)
        command = launch.call_args.args[0]
        self.assertIn("none", command)
        self.assertEqual(command[-1], "test_notes.py")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        git(self.root, "init", "-b", "main")
        git(self.root, "config", "user.email", "test@example.invalid")
        git(self.root, "config", "user.name", "test")
        (self.root / "app").mkdir()
        (self.root / "app" / "status.py").write_text("STATUS = {}\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-m", "base")
        self.base = git(self.root, "rev-parse", "HEAD")

    def tearDown(self):
        self.tmp.cleanup()

    def upstream(self, name, text):
        git(self.root, "checkout", "-b", name, self.base)
        (self.root / "app" / "reservations.py").write_text(text, encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-m", name)
        sha = git(self.root, "rev-parse", "HEAD")
        git(self.root, "checkout", "main")
        return sha

    def request(self, inputs, task=None):
        task = task or {"id": "T4", "title": "集成预约规则", "phase": "integration",
                        "requirement_ids": ["REQ-01"], "decision_ids": ["DEC-01"],
                        "open_item_ids": [], "depends_on": ["T2", "T3"], "role": "develop",
                        "write_paths": ["app/integration.py"],
                        "outputs": [{"id": "OUT-01", "kind": "git_commit",
                                     "path": "app/integration.py"}],
                        "estimate_seconds": 300, "review_required": False,
                        "completion_condition": "集成预约规则提交后可按输出路径读取。"}
        return make_request(task, attempt_id=f'{task["id"]}.1', base_commit=self.base,
                            inputs=inputs)

    def artifact(self, task_id, sha):
        return {"id": f"ART-{task_id}", "version": 1, "task_id": task_id,
                "attempt_id": f"{task_id}.1", "output_id": "OUT-01", "kind": "git_commit",
                "origin": "agent", "status": "approved", "based_on_version": None,
                "commit_sha": sha, "changed_paths": ["app/reservations.py"], "content": None}

    def worker(self, executor=None, router=None):
        return Worker(mode="real", repo_root=str(self.root),
                      worktree_root=str(self.root / ".worktrees"),
                      executor=executor or StubExecutor(), router=router)

    def test_rework_reads_the_failed_commit_without_merging_it(self):
        rejected = self.upstream("rejected", "RULES = 'broken'\n")
        request = self.request([])
        request["task"]["outputs"][0]["path"] = "app/reservations.py"
        request["task"]["write_paths"] = ["app/reservations.py"]
        request["upstream_rework"] = {"feedback": "运行失败", "commits": {"OUT-01": rejected}}
        contexts = []

        class RepairExecutor:
            def run_step(self, request, task, step, provider):
                contexts.append(request)
                return LLMResult("RULES = 'fixed'\n", 10, 5)

        result = execute_task(request, self.worker(RepairExecutor()))
        self.assertEqual(result["status"], "succeeded", result["error"])
        self.assertEqual(result["checkout_commit"], self.base)
        self.assertEqual(contexts[0]["rework_files"], {"app/reservations.py": "RULES = 'broken'"})
        self.assertEqual(contexts[0]["existing_files"], {})
        sha = result["artifacts"][0]["commit_sha"]
        self.assertEqual(git(self.root, "show", f"{sha}:app/reservations.py"), "RULES = 'fixed'")

    def test_includes_approved_upstream_and_reports_sha(self):
        upstream = self.upstream("upstream", "RULES = 1\n")
        executor = StubExecutor()
        result = execute_task(self.request([self.artifact("T2", upstream)]),
                              self.worker(executor))

        self.assertEqual(result["status"], "succeeded", result["error"])
        self.assertEqual(result["checkout_commit"], upstream)
        self.assertEqual(result["provider"], "openai_compatible")
        self.assertEqual(result["model"], "gpt-4o-mini")
        self.assertEqual(result["usage"], {"input_tokens": 10, "output_tokens": 5})

        artifact = result["artifacts"][0]
        self.assertEqual(sorted(artifact), CANDIDATE_FIELDS)
        self.assertEqual(artifact["changed_paths"], ["app/integration.py"])
        self.assertNotEqual(artifact["commit_sha"], upstream)
        self.assertTrue(is_ancestor(self.root, upstream, artifact["commit_sha"]))
        git(self.root, "cat-file", "-e", f'{artifact["commit_sha"]}:app/reservations.py')

    def test_deepseek_file_generation_reserves_body_and_reports_truncation(self):
        requests = []
        def respond(req, **kwargs):
            body = json.loads(req.data)
            requests.append(body)
            chunk = {"choices": [{"finish_reason": "length", "delta": {
                "reasoning_content": "not file content", "content": "partial source"}}],
                "usage": {"prompt_tokens": 260, "completion_tokens": body["max_tokens"]}}
            return BytesIO(("data: "+json.dumps(chunk)+"\n\ndata: [DONE]\n\n").encode())

        provider = OpenAICompatibleProvider("https://api.deepseek.com", api_key="fixture")
        router = ModelRouter({"tiers":{"low_cost":{"provider":"openai_compatible","model":"deepseek-flash",
                                  "max_output_tokens":2048}},
                              "routing":{"default_tier":"low_cost"}})
        worker = Worker(mode="real", repo_root=str(self.root),
                        worktree_root=str(self.root / ".worktrees"), provider=provider, router=router)
        request = self.request([])
        request["task"]["outputs"][0]["path"] = "web/client/view.js"
        request["task"]["write_paths"] = ["web/client/view.js"]
        with patch("se_agent.providers.urllib.request.urlopen", side_effect=respond):
            result = execute_task(request, worker)
        self.assertEqual(requests[0]["thinking"], {"type":"disabled"})
        self.assertTrue(all(body["stream"] for body in requests))
        self.assertEqual(result["error"]["details"]["path"],"web/client/view.js")
        self.assertEqual([b["max_tokens"] for b in requests],[16384,32768])
        self.assertEqual(result["error"]["details"]["max_tokens"],32768)
        self.assertEqual(result["usage"],{"input_tokens":520,"output_tokens":49152})
        self.assertEqual(result["artifacts"],[])
        self.assertNotIn("not file content",result["error"]["message"])

    def test_deepseek_short_file_retries_tls_eof_in_place(self):
        chunk = {"choices":[{"delta":{"content":"VALUE = 1\n"}, "finish_reason":"stop"}]}
        wire = ("data: "+json.dumps(chunk)+"\n\ndata: [DONE]\n").encode()
        provider = OpenAICompatibleProvider("https://api.deepseek.com", api_key="fixture")
        router = ModelRouter({"tiers":{"low_cost":{"provider":"openai_compatible","model":"deepseek-flash",
                                  "max_output_tokens":2048}}, "routing":{"default_tier":"low_cost"}})
        worker = Worker(mode="real", repo_root=str(self.root), provider=provider, router=router)
        with patch("se_agent.worker.sleep"), patch("se_agent.providers.urllib.request.urlopen",
                side_effect=[URLError(ssl.SSLEOFError(8, "unexpected EOF")), BytesIO(wire)]) as send:
            request = self.request([])
            request["task"]["outputs"][0]["path"] = "docs/example.md"
            request["task"]["write_paths"] = ["docs/example.md"]
            result = execute_task(request, worker)
        self.assertEqual(result["status"], "succeeded", result["error"])
        self.assertEqual(send.call_count, 2)
        for call in send.call_args_list:
            self.assertTrue(json.loads(call.args[0].data)["stream"])
        self.assertEqual(git(self.root, "show", result["artifacts"][0]["commit_sha"]+":docs/example.md"), "VALUE = 1")

    def test_retry_keeps_assertion_and_repairs_imported_source_from_failed_candidate(self):
        request = self.request([])
        source_path = request["task"]["outputs"][0]["path"]
        test_path = "tests/test_behavior.py"
        request["task"]["outputs"].append({"id":"OUT-02","kind":"git_commit","path":test_path})
        request["task"]["write_paths"].append(test_path)
        request.update(retry_feedback="核对原有断言", repair_note_event=9)
        test_body = "from app.integration import VALUE\n\ndef test_value():\n    assert VALUE == 2\n"
        session = Mock(executor="prompt")
        session.load.return_value = None
        session.failed_candidates.return_value = (
            {"OUT-01":"VALUE = 1\n", "OUT-02":test_body},
            {"candidate_attempt_id":"T4.0","details":{"path":test_path},"message":"AssertionError: 1 != 2"})

        class RepairExecutor:
            def run_step(self, context, task, step, provider):
                self_path = task["outputs"][0]["path"]
                assert self_path == source_path
                assert context["rework_files"][source_path] == "VALUE = 1\n"
                return LLMResult("VALUE = 2\n", 10, 5)

        with patch.dict(os.environ, {"SE_AGENT_SKIP_CONTAINER_TESTS":"1"}):
            result = self.worker(RepairExecutor()).execute(request, session=session)
        self.assertEqual(result["status"], "succeeded", result["error"])
        sha = result["artifacts"][0]["commit_sha"]
        self.assertEqual(git(self.root, "show", f"{sha}:{test_path}"), test_body.rstrip())
        session.repair_started.assert_called_once_with("T4.0", 9, [source_path, test_path])

    def test_runtime_trace_allows_repair_in_an_existing_file_outside_the_original_task(self):
        path = self.root / "app" / "extra.py"
        path.parent.mkdir(exist_ok=True)
        path.write_text("NUMBER = 1\n",encoding="utf-8")
        git(self.root,"add","app/extra.py")
        git(self.root,"commit","-m","Existing implementation")
        baseline = git(self.root,"rev-parse","HEAD")
        request = self.request([])
        request["base_commit"] = baseline
        request["task"]["phase"] = "development"
        request["task"]["review_required"] = True
        request["retry_feedback"] = 'File "/work/app/extra.py", line 1\nValueError: wrong constant'
        session = Mock(executor="prompt")
        session.load.return_value = None
        session.failed_candidates.return_value = ({}, {})
        result = self.worker(StubExecutor("NUMBER = 2\n")).execute(request,session=session)
        self.assertEqual(result["status"],"succeeded",result["error"])
        session.record_repair_scope.assert_called_once_with(["app/extra.py"])
        artifact, = result["artifacts"]
        self.assertIn("app/extra.py",artifact["changed_paths"])
        self.assertEqual(git(self.root,"show",artifact["commit_sha"]+":app/extra.py"),"NUMBER = 2")
        self.assertEqual(git(self.root,"rev-parse","HEAD"),baseline)

    def test_arbitrated_test_only_repair_preserves_the_implementation(self):
        request = self.request([])
        source_path = request["task"]["outputs"][0]["path"]
        test_path = "tests/test_behavior.py"
        request["task"]["outputs"].append({"id":"OUT-02","kind":"git_commit","path":test_path})
        request["task"]["write_paths"].append(test_path)
        request.update(retry_feedback="纠正测试输入保留原实现",repair_paths=[test_path])
        old_test = "from app.integration import VALUE\n\ndef test_value():\n    assert VALUE == 0\n"
        new_test = old_test.replace("VALUE == 0","VALUE == 1")
        session = Mock(executor="prompt")
        session.load.return_value = None
        session.failed_candidates.return_value = (
            {"OUT-01":"VALUE = 1\n","OUT-02":old_test},
            {"candidate_attempt_id":"T4.0","details":{"path":test_path},"message":"AssertionError: 1 != 0"})

        class RepairExecutor:
            def run_step(self, context, task, step, provider):
                assert task["outputs"][0]["path"] == test_path
                assert context["rework_files"][test_path] == old_test
                return LLMResult(new_test,10,5)

        with patch.dict(os.environ,{"SE_AGENT_SKIP_CONTAINER_TESTS":"1"}):
            result = self.worker(RepairExecutor()).execute(request,session=session)
        self.assertEqual(result["status"],"succeeded",result["error"])
        sha = result["artifacts"][0]["commit_sha"]
        self.assertEqual(git(self.root,"show",f"{sha}:{source_path}"),"VALUE = 1")
        self.assertEqual(git(self.root,"show",f"{sha}:{test_path}"),new_test.rstrip())

    def test_invalid_python_repairs_only_target_file_before_committing(self):
        request = self.request([])
        task = request["task"]
        task["outputs"].append({"id": "OUT-02", "kind": "git_commit", "path": "app/entry.py"})
        task["write_paths"].append("app/entry.py")
        calls = []

        class RepairExecutor:
            def run_step(self, request, task, step, provider):
                path = task["outputs"][0]["path"]
                correction = request.get("file_correction")
                calls.append((path, correction))
                if path == "app/integration.py":
                    return LLMResult("VALUE = 1\n", 10, 5)
                if correction:
                    return LLMResult("from app.integration import VALUE\n", 10, 5)
                return LLMResult("from app.integration import (\n", 10, 5)

        result = execute_task(request, self.worker(RepairExecutor()))
        self.assertEqual(result["status"], "succeeded", result["error"])
        self.assertEqual([path for path, _ in calls], [
            "app/integration.py", "app/entry.py", "app/entry.py",
        ])
        message, invalid = calls[-1][1]
        self.assertIn("第 1 行", message)
        self.assertEqual(invalid, "from app.integration import (\n")
        self.assertEqual(result["usage"], {"input_tokens": 30, "output_tokens": 15})
        sha = result["artifacts"][0]["commit_sha"]
        self.assertEqual(git(self.root, "show", f"{sha}:app/integration.py"), "VALUE = 1")
        self.assertEqual(git(self.root, "show", f"{sha}:app/entry.py"), "from app.integration import VALUE")

    def test_blank_output_is_rejected_before_writing_or_committing(self):
        result = execute_task(self.request([]), self.worker(StubExecutor("   \n")))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["artifacts"], [])
        self.assertEqual(result["error"]["code"], "OUTPUT_INVALID")
        self.assertIn("app/integration.py",result["error"]["message"])
        self.assertEqual(git(self.root,"rev-parse","attempt/RUN-01/T4.1"),self.base)
        self.assertFalse((self.root/".worktrees"/"RUN-01-T4.1"/"app"/"integration.py").exists())

    def test_merge_conflict_reports_paths(self):
        first = self.upstream("upstream-a", "RULES = 'a'\n")
        second = self.upstream("upstream-b", "RULES = 'b'\n")
        result = execute_task(self.request([self.artifact("T2", first),
                                            self.artifact("T3", second)]),
                              self.worker())

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["artifacts"], [])
        self.assertEqual(result["error"]["code"], "MERGE_CONFLICT")
        self.assertTrue(result["error"]["retryable"])
        self.assertEqual(result["error"]["details"]["paths"], ["app/reservations.py"])
        self.assertIsNone(result["checkout_commit"])

    def test_branch_workflow_resolves_conflict_and_discovers_merge_regression(self):
        tests = self.root / "tests"
        tests.mkdir()
        (tests / "test_legacy.py").write_text("import unittest\n", encoding="utf-8")
        git(self.root, "add", "tests")
        git(self.root, "commit", "-m", "existing tests")
        self.base = git(self.root, "rev-parse", "HEAD")
        first = self.upstream("upstream-a", "RULES = ['a']\n")
        second = self.upstream("upstream-b", "RULES = ['b']\n")
        request = self.request([self.artifact("T2", first), self.artifact("T3", second)])
        request["git_workflow"] = True

        class IntegrationExecutor(StubExecutor):
            def run_step(self, request, task, step, provider):
                if request.get("merge_sources"):
                    self.steps.append("resolve")
                    return LLMResult("RULES = ['a', 'b']\n", 1, 1)
                return super().run_step(request, task, step, provider)

        executor = IntegrationExecutor()
        passed = evidence("unit_tests", "tests/test_legacy.py", "passed", "Ran 1 test", exit_code=0)
        with patch.dict("os.environ", {"SE_AGENT_TEST_IMAGE":"image-id", "SE_AGENT_SKIP_CONTAINER_TESTS":"0"}), \
                patch("se_agent.worker.inspect_image", return_value=("image-id", "")), \
                patch("se_agent.worker.run_check", return_value=passed) as check:
            result = execute_task(request, self.worker(executor))

        self.assertEqual(result["status"], "succeeded", result["error"])
        self.assertIn("resolve", executor.steps)
        candidate = result["artifacts"][0]["commit_sha"]
        self.assertIn(first, git(self.root, "rev-list", candidate))
        self.assertIn(second, git(self.root, "rev-list", candidate))
        self.assertEqual(git(self.root, "show", candidate + ":app/reservations.py"), "RULES = ['a', 'b']")
        self.assertEqual(check.call_args.args[2:4], ("unit_tests", "tests/test_legacy.py"))
        regression = next(item for item in result["validation_checks"] if item["kind"] == "unit_tests")
        self.assertEqual(regression["commit_sha"], candidate)
        self.assertEqual(git(self.root, "rev-parse", "main"), self.base)

    def test_cost_cap_stops_attempt(self):
        config = load_config()
        config["routing"]["max_cost_usd_per_attempt"] = 0.000001
        result = execute_task(self.request([]), self.worker(router=ModelRouter(config)))

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"]["code"], "EXECUTION_FAILED")
        self.assertEqual(result["error"]["details"]["limit_usd"], 0.000001)


if __name__ == "__main__":
    unittest.main()
