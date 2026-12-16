"""Opt-in acceptance of a complete Git and Docker delivery, using a deterministic model fixture."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from textwrap import dedent
from threading import RLock
from unittest.mock import patch
from zipfile import ZipFile

from se_agent import synthesis
from se_agent.intake import _mock_agent as intake_model
from se_agent.providers import LLMResult
from se_agent.steward_pipeline import StewardPipeline
from se_agent.store import Store
from se_agent.worker import Worker
from se_agent.workspace import ProjectReviews, Workspace


REQUIREMENT = """# 小学加法练习命令行工具

- 通过命令行生成一道加法练习，默认使用一位数的操作数。
- 试题文字以题号 1 开头，等号后给出正确答案。
"""


def project_model(stage, context):
    if stage == "steward_groups":
        return {"groups":[{"focus":"简洁入口", "prompt":"明确默认位数和输入约束。"},
                          {"focus":"实跑检查", "prompt":"明确题号、答案以及错误参数的验收。"}]}
    if stage in ("idea", "challenge", "draft"):
        return intake_model(stage, context)
    if stage in ("evaluate", "synthesize"):
        return synthesis.mock_agent(stage, context)
    if stage == "steward_decisions":
        return {"decisions":[{"id":item["id"], "choice":"保留需求中已给出的默认值。",
                              "reason":"按已明确的要求交付。"} for item in context["issues"]]}
    if stage == "steward_plan":
        return {"modules": [
            {"slug": f"feature_{number}", "title": item["title"],
             "scope": item["text"] + (" 验证两个操作数满足选定的默认位数。" if number == 1
                                     else " 验证题号从 1 开始，等号后给出正确的和。"),
             "file_paths": [f"app/features/feature_{number}.py", f"tests/test_feature_feature_{number}.py"],
             "requirement_ids": [item["id"]], "kind": "service"}
            for number, item in enumerate(context["requirements"], 1)
        ]}
    if stage == "spec_repair":
        decision = next(item for item in context["specification"]["decisions"]
                        if item["requirement_ids"] == ["REQ-01"])
        return {"changes":[{"id":decision["id"], "choice":"默认使用两位数。",
                            "reason":"用户只调整操作数的默认位数。"}]}
    if stage == "steward_review":
        return {"approved":True, "reason":"按已确认任务及外部检查结果推进。"}
    raise AssertionError(stage)


class WorksheetExecutor:
    def run_step(self, request, task, step, provider):
        path = task["outputs"][0]["path"]
        choices = [item["choice"] for item in request["spec_context"]["decisions"]]
        digits = 2 if "默认使用两位数。" in choices else 1
        operands = (1, 2) if digits == 1 else (11, 12)
        answer = f"1. {operands[0]} + {operands[1]} = {sum(operands)}"
        sources = {
            "app/features/feature_1.py": f"""
                def operands():
                    return {operands!r}
            """,
            "app/features/feature_2.py": """
                def format_answer(left, right):
                    return f"1. {left} + {right} = {left + right}"
            """,
            "tests/test_feature_feature_1.py": f"""
                import unittest
                from app.features.feature_1 import operands

                class OperandTests(unittest.TestCase):
                    def test_default_operands(self):
                        self.assertEqual(operands(), {operands!r})
            """,
            "tests/test_feature_feature_2.py": """
                import unittest
                from app.features.feature_2 import format_answer

                class AnswerTests(unittest.TestCase):
                    def test_number_and_total(self):
                        self.assertEqual(format_answer(2, 4), "1. 2 + 4 = 6")
            """,
            "app/cli.py": """
                import argparse
                from app.features.feature_1 import operands
                from app.features.feature_2 import format_answer

                def main():
                    parser = argparse.ArgumentParser(description="生成加法练习")
                    parser.parse_args()
                    print(format_answer(*operands()))

                if __name__ == "__main__":
                    main()
            """,
            "tests/test_cli.py": f"""
                import subprocess
                import sys
                import unittest

                class CommandTests(unittest.TestCase):
                    def test_normal_output(self):
                        result = subprocess.run([sys.executable, "-m", "app.cli"], capture_output=True, text=True)
                        self.assertEqual(result.returncode, 0)
                        self.assertEqual(result.stdout.strip(), {answer!r})

                    def test_invalid_option(self):
                        result = subprocess.run([sys.executable, "-m", "app.cli", "--invalid"], capture_output=True)
                        self.assertEqual(result.returncode, 2)
            """,
            "README.md": "# 加法练习\n\n运行 `python -m app.cli` 生成一道带答案的加法练习。",
        }
        if path == "app/features/feature_1.py" and digits == 1 and not request.get("retry_feedback"):
            # Make Docker catch the first implementation defect before the automatic repair.
            return LLMResult("def operands():\n    return (0, 0)\n", 1, 1)
        return LLMResult(dedent(sources[path]).strip() + "\n", 1, 1)


@unittest.skipUnless(os.environ.get("SE_AGENT_RUN_DOCKER_E2E") == "1", "explicit Docker acceptance")
class LiveDeliveryTest(unittest.TestCase):
    def test_docker_failure_repair_delivery_and_incremental_revision(self):
        with (tempfile.TemporaryDirectory(prefix="se-agent-e2e-") as temporary,
              patch.dict(os.environ, {"SE_AGENT_SKIP_CONTAINER_TESTS":"0"})):
            root = Path(temporary)
            store = Store(str(root / "workbench.sqlite3"))
            workspace = Workspace(store, ProjectReviews(store, project_model),
                                  Worker(provider=object(), executor=WorksheetExecutor()))
            try:
                self.run_scenario(root, workspace, store)
            finally:
                workspace.dispatch.close()
                store.close()

    def run_scenario(self, root, workspace, store):
        pipeline = StewardPipeline(workspace, lambda:project_model, RLock(), output_root=root)
        job = pipeline.start(REQUIREMENT, {"directory":str(root / "product"), "mode":"real",
                                          "gates":["spec", "plan"], "discussion_mode":"classic"})

        def wait_for(status, gate=None):
            deadline = time.monotonic() + 125
            while time.monotonic() < deadline:
                current = pipeline.public(job["id"])
                if current["status"] == "failed":
                    self.fail(current["error"])
                if current["status"] == status and (gate is None or current["gate"] == gate):
                    return current
                time.sleep(.1)
            self.fail(f"等待 {status}/{gate} 超时：{current['stage']} · {current['activity']}")

        def accept():
            for gate in ("spec", "plan"):
                current = wait_for("gate", gate)
                pipeline.chat(job["id"], "继续", "continue", confirmation=current["confirmation"])
            return wait_for("completed")

        def read_release(delivered):
            data = delivered["delivery"]
            manifest = Path(data["directory"], f"release-{data['release_id']}.json")
            return workspace.run(delivered["project_id"], delivered["run_id"]), json.loads(manifest.read_text(encoding="utf8"))

        first = accept()
        old_run, old_release = read_release(first)
        self.assertTrue(first["delivery"]["git_branch"].startswith("se-agent/releases/"))
        operand_attempts = old_run["tasks"]["T1"]["attempts"]
        self.assertEqual([attempt["state"] for attempt in operand_attempts], ["failed", "succeeded"])
        self.assertTrue(any(check["status"] == "failed" and check["kind"] == "unit_tests"
                            for check in operand_attempts[0]["validation_checks"]))
        self.assertTrue(any(check["status"] == "passed" and check["kind"] == "unit_tests" and check["image"].startswith("sha256:")
                            for check in operand_attempts[1]["validation_checks"]))
        pipeline.chat(job["id"], "把默认操作数改为两位数。", "revise")
        second = accept()
        new_run, new_release = read_release(second)
        self.assertEqual(new_release["baseline"], old_release["integrated_commit"])
        integration = new_run["tasks"]["T3"]["attempts"][-1]["validation_checks"]
        self.assertEqual({check["path"] for check in integration if check["kind"] == "unit_tests"},
                         {"tests/test_feature_feature_1.py", "tests/test_feature_feature_2.py"})
        self.assertEqual(new_run["tasks"]["T2"]["reused_from"]["from_run"], old_run["id"])
        self.assertFalse(new_run["tasks"]["T2"]["attempts"])
        self.assertTrue(any(check["status"] == "passed" and check["kind"] == "unit_tests" and check["exit_code"] == 0
                            for check in new_run["tasks"]["T4"]["attempts"][-1]["validation_checks"]))
        checked = {check["path"] for check in new_run["tasks"]["T4"]["attempts"][-1]["validation_checks"]
                   if check["status"] == "passed" and check["kind"] == "unit_tests"}
        self.assertEqual(checked, {"tests/test_cli.py", "tests/test_feature_feature_1.py",
                                   "tests/test_feature_feature_2.py"})
        verifier = store.verifier_for(second["project_id"])
        self.assertEqual(verifier._git("rev-parse", second["delivery"]["git_branch"]).strip(),
                         new_release["integrated_commit"])
        self.assertEqual(set(new_release["verification"]["checks"]), checked)
        self.assertIn("return (1, 2)", verifier._git("show", old_release["integrated_commit"] + ":app/features/feature_1.py"))
        self.assertIn("return (11, 12)", verifier._git("show", new_release["integrated_commit"] + ":app/features/feature_1.py"))
        self.assertEqual([entry["run_id"] for entry in second["releases"]], [new_run["id"], old_run["id"]])
        for delivered, expected in ((first, "return (1, 2)"), (second, "return (11, 12)")):
            release = delivered["delivery"]
            with ZipFile(Path(release["release_directory"]) / release["source_archive"]) as source:
                self.assertIn(expected, source.read("app/features/feature_1.py").decode())
                self.assertIn("README.md", source.namelist())
