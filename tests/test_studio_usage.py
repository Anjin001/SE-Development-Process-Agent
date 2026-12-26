import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from se_agent.codebuddy_runtime import CodeBuddy, cli_node
from se_agent.codex_runtime import Codex
from se_agent.contracts import InvalidReference
from se_agent.outcome.protocol import Blocked
from se_agent.store import Store
from se_agent.studio import usage


class Usage(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.store = Store()
        self.addCleanup(self.store.close)
        self.path = self.home / "events.sqlite3"
        self.index = usage.UsageIndex({"codebuddy": self.path, "codex": self.home / "codex.sqlite3"})

    def test_missing_data_are_estimates_and_incremental(self):
        cli = CodeBuddy(self.path, sys.executable)
        target = "workflow", "job", "race:B"
        cli._record(target, "prompt", "中文ABCD")
        cli._record(target, "cli", {"type": "assistant", "message": "多次出现"})
        row = usage.report(self.store, self.index, "job")
        self.assertEqual(0, row["providers"]["codebuddy"]["completed"])
        self.assertEqual(3, row["calls"][0]["estimated"]["input"])
        cli._record(target, "cli", {"type": "result", "result": "回答"})
        cli._record(target, "cli", {"type": "result", "result": "重复"})
        cli._record(("workflow", "other", "race:B"), "prompt", "other")
        row = usage.report(self.store, self.index, "job")
        self.assertEqual(1, len(row["calls"]))
        group = row["providers"]["codebuddy"]
        self.assertEqual(1, group["estimated_calls"])
        self.assertEqual(0, group["reported_calls"])
        self.assertEqual(2, group["estimated"]["output"])
        self.assertIsNone(group["price_on_estimated"])
        self.assertIsNone(group["credits"])
        self.assertEqual([], usage.report(self.store, self.index, "different")["calls"])

    def test_visible_tool_traffic_is_estimated_once_and_never_overrides_reported_usage(self):
        from types import SimpleNamespace

        from se_agent.studio.portal import drafting, transcript

        cli = CodeBuddy(self.path, sys.executable)
        target = ("workflow", "job", "confirm:product")
        row = dict(
            status="running",
            stage="confirm",
            execution_policy="outcome-v1",
            id="job",
            outcome_provider="codebuddy",
        )

        def item(role, **part):
            cli._record(target, "cli", dict(type=role, message=dict(role=role, content=[part])))

        cli._record(target, "prompt", "已中断")
        cli._record(target, "failure", dict(message="超时"))
        cli._record(target, "prompt", "写企划")
        item("assistant", type="text", text="测试")
        item("assistant", type="text", text="草稿")
        item("assistant", type="tool_use", id="abc", name="Edit", input={"file_path": "README.md"})
        before = usage.report(self.store, self.index, "job")
        self.assertEqual(1, before["providers"]["codebuddy"]["failed"])
        self.assertEqual("测试草稿", drafting(self.index, row, dict(documents={}))["content"])
        self.assertIsNone(drafting(self.index, dict(row, status="gate"), dict(documents={})))
        item(
            "user",
            type="tool_result",
            tool_use_id="abc",
            is_error=False,
            content='{"status":"failed","exit_code":2}',
        )
        cli._record(target, "cli", dict(type="result", result="测试草稿"))
        report = usage.report(self.store, self.index, "job")
        call = report["calls"][-1]
        self.assertEqual(call["estimated"]["output"], call["tool_output"] + 4)
        self.assertEqual(call["estimated"]["input"], call["tool_input"] + 3)
        self.assertGreater(call["tool_input"], 0)
        self.assertGreater(call["tool_output"], 0)
        self.assertEqual(report["providers"], usage.report(self.store, self.index, "job")["providers"])
        entries = transcript(SimpleNamespace(usage_index=self.index), row, {"stream": "tools"})["events"]
        self.assertEqual(entries[-1]["kind"], "error")
        self.assertIn("README.md", entries[-1]["title"])
        self.assertIn("退出码 2", entries[-1]["title"])
        last = transcript(
            SimpleNamespace(usage_index=self.index), row, {"stream": "tools", "after": entries[0]["seq"]}
        )["events"]
        self.assertEqual(last[0], entries[-1])
        self.assertEqual(
            transcript(SimpleNamespace(usage_index=self.index), row, {})["events"][1]["kind"], "error"
        )

    def test_real_cli_events_cached_input_prices_and_no_silent_model_selection(self):
        with patch.dict(os.environ, {"SE_AGENT_CODEX_MODEL": "gpt-6.2-sol"}):
            cli = Codex(self.home / "codex.sqlite3", sys.executable)
        args, _ = cli._arguments(mode="craft")
        self.assertEqual("gpt-6.2-sol", args[args.index("--model") + 1])
        target = "workflow", "job", "confirm:product"
        cli._record(target, "prompt", "写企划")
        raw = [
            dict(type="item.completed", item=dict(type="agent_message", text="已完成")),
            dict(
                type="turn.completed", usage=dict(input_tokens=100, cached_input_tokens=20, output_tokens=10)
            ),
        ]
        for event in cli._events([json.dumps(v) for v in raw]):
            cli._record(target, "cli", json.loads(event))
        usage.rates(self.store, dict(currency="USD", provider="codex", input="1", cached=".1", output="3"))
        album = usage.report(self.store, self.index, "job")
        group = album["providers"]["codex"]
        self.assertEqual(1, group["reported_calls"])
        self.assertEqual(0, group["estimated_calls"])
        self.assertEqual(110, sum(group["actual"].values()))
        self.assertEqual(0.000112, group["price_on_reported"])
        self.assertIsNone(group["usd"])

    def test_debit_is_idempotent_and_does_not_override_report(self):
        cli = CodeBuddy(self.path, sys.executable)
        t = "workflow", "job", "plan"
        cli._record(t, "prompt", "需求")
        cli._record(
            t,
            "cli",
            dict(
                type="result",
                result="done",
                credits_used=2.5,
                total_cost_usd=0.01,
                usage=dict(
                    input_tokens=10, cache_read_input_tokens=8, cache_creation_input_tokens=7, output_tokens=3
                ),
            ),
        )
        body = dict(request_id="one", provider="codebuddy", note="控制台 12 月", amount="4.4")
        self.assertFalse(usage.record_debit(self.store, "job", body)["duplicate"])
        self.assertTrue(usage.record_debit(self.store, "job", body)["duplicate"])
        with self.assertRaises(InvalidReference):
            usage.record_debit(self.store, "job", {**body, "amount": 6})
        usage.record_debit(self.store, "job", {**body, "amount": -1, "request_id": "two"})
        row = usage.report(self.store, self.index, "job")
        self.assertEqual(2, len(row["ledger"]))
        group = row["providers"]["codebuddy"]
        self.assertEqual(3.4, group["manual_credits"])
        self.assertEqual(2.5, group["credits"])
        self.assertEqual(0.01, group["usd"])
        self.assertEqual(28, sum(group["actual"].values()))
        for bad in ("NaN", "Infinity", "-5", "1E128", "--", True):
            with self.assertRaises(InvalidReference):
                usage.rates(self.store, dict(provider="codex", currency="USD", output=bad))

    def test_adopted_art_tracks_revisions_and_only_current_public_feedback(self):
        from se_agent.studio.documents import pending
        from se_agent.studio.portal import drafting

        row = dict(
            id="book",
            stage="confirm",
            status="running",
            execution_policy="outcome-v1",
            outcome_provider="codex",
            design=dict(step="selected", binding="now", replan=dict(product=1, technology=2)),
            interface_request=dict(binding="now", replace=4, wanted=True),
        )
        saved = {kind: dict(revision=n) for kind, n in (("product", 1), ("technology", 2), ("interface", 4))}
        self.assertEqual(pending(row, saved), ["product", "technology", "interface"])
        saved["product"]["revision"] = 5
        self.assertEqual(pending(row, saved), ["technology", "interface"])
        data = dict(documents=saved)
        cli = Codex(self.index.paths["codex"], sys.executable)
        target = ("workflow", row["id"], "confirm:technology")
        cli._record(target, "prompt", "旧的执行")
        cli._record(target, "cli", dict(type="item.completed", item=dict(
            type="agent_message", phase="commentary", text="旧的进度")))
        cli._record(target, "prompt", "重新修订")
        for item in (
            dict(type="agent_message", phase="commentary", text="核对原技术规划"),
            dict(type="reasoning", text="不属于公开进度"),
            dict(type="mcp_tool_call", result="大段无关内容"),
        ):
            cli._record(target, "cli", dict(type="item.completed", item=item))
        cli._record(("workflow", "other", target[2]), "cli", dict(type="turn.failed"))
        live = drafting(self.index, row, data)
        self.assertEqual(live["kind"], "technology")
        self.assertEqual(live["event"], "tool_done")
        self.assertEqual(live["note"], "核对原技术规划")
        self.assertEqual(live["content"], "")
        self.assertNotIn("无关内容", json.dumps(live, ensure_ascii=False))
        self.assertIsNone(drafting(self.index, dict(row, activity_at=live["started"] + 10), data))
        self.assertIsNone(drafting(self.index, dict(row, status="paused"), data))
        saved["technology"]["revision"] = 6
        self.assertEqual(pending(row, saved), ["interface"])
        self.assertIsNone(drafting(self.index, row, data))
        self.assertEqual(pending(dict(row, interface_request=dict(binding="stale", replace=4)), saved), [])
        saved["interface"]["revision"] = 7
        self.assertEqual(pending(row, saved), [])
        self.assertIsNone(drafting(self.index, row, data))

    def test_busy_calls_continue_but_stop_at_total_budget(self):
        cli = CodeBuddy(self.path, sys.executable)
        script = (
            "import sys,time,json\nsys.stdin.readline()\n"
            'for _ in range(7):\n print(json.dumps({"type":"assistant"}),flush=True)\n time.sleep(.13)\n'
            'print(json.dumps({"type":"result","result":"done"}),flush=True)'
        )
        with (
            patch.object(
                cli, "_arguments", return_value=([sys.executable, "-u", "-c", script], sys.executable)
            ),
            patch("se_agent.codebuddy_runtime.CLI_TIMEOUT_SECONDS", 0.65),
        ):
            with cli_node("task", "RUN-A", "T1", remaining=10):
                self.assertEqual("done", cli.run("test"))
            with cli_node("task", "RUN-A", "T2", remaining=0.45):
                with self.assertRaisesRegex(Blocked, "时间预算"):
                    cli.run("test")
