import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

from se_agent.harness import AgentHarness, HarnessError, parse_action
from se_agent.providers import LLMResult


class ScriptedProvider:
    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def complete(self, model, prompt, system=None, max_output_tokens=None):
        self.prompts.append(prompt)
        return LLMResult(text=self.replies.pop(0), input_tokens=10, output_tokens=5)


def task(path="src/a.txt"):
    return {"id": "T1", "title": "测试任务", "phase": "development", "role": "develop",
            "write_paths": [path], "outputs": [{"id": "OUT-1", "kind": "git_commit", "path": path}],
            "completion_condition": "写出文件并运行命令。"}


class HarnessTest(unittest.TestCase):
    @unittest.skipUnless(find_spec("autogen_agentchat") and find_spec("autogen_ext"), "AutoGen runtime")
    def test_agentchat_invokes_the_real_workspace_tool(self):
        from autogen_core import FunctionCall
        from autogen_core.models import CreateResult, RequestUsage
        from autogen_ext.models.replay import ReplayChatCompletionClient
        from se_agent.framework_agents import run_agentchat

        call = CreateResult(
            finish_reason="function_calls",
            content=[FunctionCall(id="tool-1", name="workspace_action",
                                  arguments='{"action_json":"{\\"tool\\":\\"write\\",\\"path\\":\\"readme.txt\\",\\"content\\":\\"accepted\\"}"}')],
            usage=RequestUsage(prompt_tokens=8, completion_tokens=6), cached=False,
        )
        with tempfile.TemporaryDirectory() as folder:
            harness = AgentHarness(folder, None, "replay")
            result = run_agentchat(None, "replay", "worker", "Use the workspace tool.", "Write a file.",
                                   harness.workspace_action, 3,
                                   client=ReplayChatCompletionClient([call, "Written."],
                                       model_info={**ReplayChatCompletionClient(["fixture"]).model_info,
                                                   "function_calling": True}))
            self.assertEqual(Path(folder, "readme.txt").read_text(encoding="utf-8"), "accepted")
            self.assertTrue(harness.steps[0].ok)
            self.assertEqual(result.messages[-1].content, "Written.")

    def test_agent_writes_runs_and_finishes(self):
        with tempfile.TemporaryDirectory() as folder:
            provider = ScriptedProvider([
                '{"tool":"write","path":"src/a.txt","content":"hello"}',
                '{"tool":"run","command":"python -c \\"print(42)\\""}',
                '{"tool":"done","summary":"wrote and ran"}',
            ])
            result = AgentHarness(folder, provider, "fake", max_steps=5).run(task())
            self.assertEqual((Path(folder) / "src/a.txt").read_text(encoding="utf-8"), "hello")
            self.assertEqual(result.summary, "wrote and ran")
            self.assertEqual([step.tool for step in result.steps], ["write", "run", "done"])
            self.assertIn("exit=0", result.steps[1].observation)
            self.assertIn("42", result.steps[1].observation)

    def test_done_is_rejected_until_outputs_exist(self):
        with tempfile.TemporaryDirectory() as folder:
            provider = ScriptedProvider([
                '{"tool":"done","summary":"too early"}',
                '{"tool":"write","path":"src/a.txt","content":"ok"}',
                '{"tool":"done","summary":"done"}',
            ])
            result = AgentHarness(folder, provider, "fake", max_steps=5).run(task())
            self.assertEqual(result.steps[0].ok, False)
            self.assertIn("src/a.txt", result.steps[0].observation)
            self.assertEqual(result.steps[-1].tool, "done")

    def test_documentation_retry_includes_handoff_and_measured_results(self):
        with tempfile.TemporaryDirectory() as folder:
            provider = ScriptedProvider([
                '{"tool":"write","path":"README.md","content":"启动方法"}',
                '{"tool":"done","summary":"done"}',
            ])
            docs = dict(task("README.md"), phase="documentation", role="docs")
            AgentHarness(folder, provider, "fake", max_steps=3).run(docs, {
                "retry_feedback": "根据已完成的 EXE 验收写说明",
                "acceptance_evidence": [{"path": "tests/test_desktop.py", "summary": "23 passed"}],
            })
            self.assertIn("根据已完成的 EXE 验收写说明", provider.prompts[0])
            self.assertIn("23 passed", provider.prompts[0])

    def test_nonzero_command_is_logged_as_a_failed_tool_step(self):
        with tempfile.TemporaryDirectory() as folder:
            provider = ScriptedProvider([
                '{"tool":"write","path":"src/a.txt","content":"ok"}',
                '{"tool":"run","command":"python -c \\"raise SystemExit(4)\\""}',
                '{"tool":"done","summary":"done"}',
            ])
            result = AgentHarness(folder, provider, "fake", max_steps=3).run(task())
            self.assertFalse(result.steps[1].ok)
            self.assertIn("exit=4", result.steps[1].observation)

    def test_write_cannot_silently_truncate_existing_file(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder, "src", "a.txt")
            target.parent.mkdir(parents=True)
            target.write_text("long content", encoding="utf-8")
            provider = ScriptedProvider([
                '{"tool":"write","path":"src/a.txt","content":"short"}',
                '{"tool":"write","path":"src/a.txt","content":"new content","replace":true}',
                '{"tool":"done","summary":"done"}',
            ])
            result = AgentHarness(folder, provider, "fake", max_steps=5).run(task())
            self.assertFalse(result.steps[0].ok)
            self.assertIn("append", result.steps[0].observation)
            self.assertEqual(target.read_text(encoding="utf-8"), "new content")

    def test_path_traversal_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            provider = ScriptedProvider([
                '{"tool":"read","path":"../outside.txt"}',
                '{"tool":"done","summary":"done"}',
            ])
            result = AgentHarness(folder, provider, "fake", max_steps=5).run(
                {"id": "T1", "title": "x", "phase": "development", "role": "develop",
                 "write_paths": [], "outputs": []})
            self.assertFalse(result.steps[0].ok)
            self.assertIn("越出工作区", result.steps[0].observation)

    def test_action_parser_accepts_fences_and_prose(self):
        action = parse_action('说明如下：\n```json\n{"tool":"list","path":"."}\n```\n')
        self.assertEqual(action["tool"], "list")

    def test_action_parser_takes_first_object_from_many(self):
        action = parse_action('先写文件\n{"tool":"write","path":"a.txt","content":"x"}\n{"tool":"run","command":"dir"}')
        self.assertEqual(action["tool"], "write")

    def test_action_parser_accepts_deepseek_dsml(self):
        text = ('<｜｜DSML｜｜ calls>\n'
                '<｜｜DSML｜｜ invoke name="write">\n'
                '<｜｜DSML｜｜ parameter name="path" string="true">a.txt</｜｜DSML｜｜ parameter>\n'
                '<｜｜DSML｜｜ parameter name="content" string="true">hello</｜｜DSML｜｜ parameter>\n'
                '</｜｜DSML｜｜ invoke>\n</｜｜DSML｜｜ calls>')
        action = parse_action(text)
        self.assertEqual(action["tool"], "write")
        self.assertEqual(action["path"], "a.txt")
        self.assertEqual(action["content"], "hello")

    def test_action_parser_accepts_xml_tool(self):
        action = parse_action('<tool>run</tool>\n<parameter name="command" string="true">node --version</parameter>')
        self.assertEqual(action["tool"], "run")
        self.assertEqual(action["command"], "node --version")

    def test_action_parser_rejects_non_json(self):
        with self.assertRaises(HarnessError):
            parse_action("我先看看仓库")


if __name__ == "__main__":
    unittest.main()
