"""Planner/reviewer tool paths are read-only in both JSON and AgentChat flows."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from se_agent.agent_client import ChatAgent
from se_agent.harness import AgentHarness


class ReadOnlyReviewTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "notes.txt").write_text("paper boat", encoding="utf-8")
        self.agent = ChatAgent("http://127.0.0.1:1/v1", "offline")

    @patch.dict(os.environ, {"SE_AGENT_REVIEW_READ_ONLY": "1"})
    def test_packaged_inspection_allows_only_relative_list_and_read(self):
        self.assertIn("notes.txt", self.agent._tool(self.root, {"tool": "list"}))
        self.assertEqual("paper boat", self.agent._tool(self.root, {"tool": "read", "path": "notes.txt"}))
        with patch.object(AgentHarness, "execute", side_effect=AssertionError("unsafe dispatch")):
            for tool in ("run", "http", "write", "append", "unknown", None):
                with self.subTest(tool=tool), self.assertRaises(ValueError):
                    self.agent._tool(self.root, {"tool": tool})
            for path in ("../unrelated", "/absolute", "C:\\invalid", "\\\\invalid\\share", "x:y"):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    self.agent._tool(self.root, {"tool": "read", "path": path})

    @patch("se_agent.agent_client.agentchat_available", return_value=False)
    def test_json_planner_rejects_untrusted_actions_and_can_read(self, _available):
        actions = [{"tool": tool} for tool in ("run", "http", "write", "append")]
        actions.extend([{"tool": "read", "path": "notes.txt"}, {"modules": []}])
        with patch.object(self.agent, "_post_json", side_effect=actions) as send, \
                patch.object(AgentHarness, "_run", side_effect=AssertionError("command executed")), \
                patch.object(AgentHarness, "_http", side_effect=AssertionError("request executed")):
            self.assertEqual({"modules": []}, self.agent._inspect("steward_plan", {}, self.root, 6))
        history = send.call_args.args[2]
        responses = [item["content"] for item in history[1:] if item["role"] == "user"]
        self.assertTrue(all("只读" in result for result in responses[:4]))
        self.assertIn("paper boat", responses[-1])

    @patch("se_agent.agent_client.agentchat_available", return_value=True)
    def test_agentchat_review_guard_checks_action_before_dispatch(self, _available):
        def runner(provider, model, name, instructions, body, workspace_action, limit):
            self.assertNotIn('"tool":"run"', instructions)
            for tool in ("http", "run", "write", "append"):
                self.assertIn("只读", workspace_action(json.dumps({"tool": tool})))
            self.assertIn("paper boat", workspace_action('{"tool":"read","path":"notes.txt"}'))
            return SimpleNamespace(messages=[SimpleNamespace(content='{"approved":true}')])

        with patch("se_agent.agent_client.run_agentchat", side_effect=runner), \
                patch.object(AgentHarness, "_run", side_effect=AssertionError("command executed")), \
                patch.object(AgentHarness, "_http", side_effect=AssertionError("request executed")):
            self.assertTrue(self.agent._inspect("steward_review", {}, self.root, 6)["approved"])

    @patch.dict(os.environ, {"SE_AGENT_REVIEW_READ_ONLY": "1"})
    def test_relative_symlink_cannot_leave_the_review_snapshot(self):
        with tempfile.TemporaryDirectory() as other:
            target = Path(other, "outside.txt")
            target.write_text("outside", encoding="utf-8")
            link = self.root / "link.txt"
            try:
                link.symlink_to(target)
            except (NotImplementedError, OSError) as error:
                self.skipTest(f"symlinks unavailable on this host: {error}")
            for tool in ("read", "list"):
                with self.subTest(tool=tool), self.assertRaisesRegex(ValueError, "越出工作区"):
                    self.agent._tool(self.root, {"tool": tool, "path": "link.txt"})
