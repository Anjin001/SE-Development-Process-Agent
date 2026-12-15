from contextlib import closing
from pathlib import Path
import tempfile
from io import BytesIO
import json
import unittest
from unittest.mock import patch

from se_agent.agent_client import AgentError, ChatAgent
from se_agent.limits import MODEL_TIMEOUT_SECONDS


class ChatAgentTest(unittest.TestCase):

    def test_planning_toolbox_reads_and_runs_inside_repo(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "package.json").write_text('{"name":"x"}', encoding="utf-8")
            agent = ChatAgent("https://api.deepseek.com", "deepseek-chat")
            self.assertIn("package.json", agent._tool(folder, {"tool": "list", "path": "."}))
            self.assertIn('"name"', agent._tool(folder, {"tool": "read", "path": "package.json"}))
            output = agent._tool(folder, {"tool": "run", "command": "python -c \"print('ok')\""})
            self.assertIn("exit=0", output)
            self.assertIn("ok", output)

    def test_planning_toolbox_rejects_escape(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = ChatAgent("https://api.deepseek.com", "deepseek-chat")
            with self.assertRaises(ValueError):
                agent._tool(folder, {"tool": "read", "path": "../outside.txt"})

    def test_deepseek_synthesis_requires_complete_stream(self):
        agent = ChatAgent("https://api.deepseek.com", "deepseek-flash")
        parts = ['{"markdown":', '"摘要"}']
        chunks = [
            {"choices": [{"delta": {"content": part}, "finish_reason": None}]}
            for part in parts
        ]
        chunks.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})
        wire = "".join("data: "+json.dumps(chunk)+"\n\n" for chunk in chunks).encode()
        with patch("se_agent.agent_client.urlopen", return_value=BytesIO(wire+b"data: [DONE]\n")) as transport:
            self.assertEqual(agent("synthesize", {}), {"markdown": "摘要"})
            self.assertTrue(json.loads(transport.call_args.args[0].data)["stream"])
            self.assertEqual(transport.call_args.kwargs["timeout"], MODEL_TIMEOUT_SECONDS)
        with patch("se_agent.agent_client.sleep"), patch(
                "se_agent.agent_client.urlopen", side_effect=lambda *a, **k: BytesIO(wire)) as transport:
            with self.assertRaisesRegex(AgentError, "未返回有效 JSON"):
                agent("synthesize", {})
            self.assertEqual(transport.call_count, 2)
            self.assertFalse(json.loads(transport.call_args.args[0].data)["stream"])

    def test_dropped_stream_retries_once_without_streaming(self):
        agent = ChatAgent("https://api.deepseek.com", "deepseek-flash")
        streaming = (b"data: " + json.dumps(
            {"choices": [{"delta": {"content": "{"}, "finish_reason": None}]}).encode() + b"\n\n")
        content = json.dumps({"markdown": "修复后"})
        plain = json.dumps({"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}).encode()
        calls = []

        def transport(request, timeout):
            body = json.loads(request.data)
            calls.append(body)
            return BytesIO(streaming if body["stream"] else plain)

        with patch("se_agent.agent_client.sleep"), patch("se_agent.agent_client.urlopen", side_effect=transport):
            self.assertEqual(agent("synthesize", {}), {"markdown": "修复后"})
        self.assertEqual([body["stream"] for body in calls], [True, False])

    def test_each_stage_sends_its_own_context_and_parses_json(self):
        agent = ChatAgent("http://127.0.0.1:11434/v1", "test-model")
        calls = []

        def transport(request, timeout):
            calls.append((request.full_url, json.loads(request.data)))
            response = {"choices": [{"message": {"content": json.dumps({"question": "缺少啥？"})}}]}
            return closing(BytesIO(json.dumps(response).encode()))

        with patch("se_agent.providers.urllib.request.build_opener") as opener:
            opener.return_value.open.side_effect = transport
            actual = agent("challenge", {"group_id": "C", "group_prompt": "核对迁移成本"})
        self.assertEqual(opener.call_args.args[0].proxies, {})
        self.assertEqual(actual, "缺少啥？")
        url, body = calls[0]
        self.assertTrue(url.endswith("/v1/chat/completions"))
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(json.loads(body["messages"][1]["content"]),
                         {"group_id": "C", "group_prompt": "核对迁移成本"})
