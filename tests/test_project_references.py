"""Only the current call can opt into compact, fully retrievable project evidence."""

import json
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

from se_agent.codebuddy_runtime import CodeBuddy
from se_agent.codex_runtime import Codex
from se_agent.outcome import project_tools, references
from se_agent.outcome.protocol import dump, redact
from se_agent.studio.activity import describe
from se_agent.studio.briefing import Reading, extract


class ReadingList(unittest.TestCase):
    cli = SimpleNamespace(supports_references=True)

    def test_question_keeps_recent_receipts_and_retrievable_long_output(self):
        common = dict(action="question", task="T1", question="这一项为什么没有通过？")
        check = dict(check_id="local", command=["python", "numeric"], status="failed", detail="误差超限")
        short = Reading(self.cli)
        text, meta = short.task_prompt("read", common, dict(recent=[check]), {})
        self.assertEqual({}, meta)
        self.assertEqual([check], json.loads(text.splitlines()[-1])["recent"])
        full = [dict(check, check_id=str(n), detail=("很长的实测记录" * 300) + str(n)) for n in range(14)]
        reading = Reading(self.cli)
        text, meta = reading.task_prompt("read", common, dict(recent=full), {})
        self.assertLess(meta["inline_chars"], meta["full_chars"])
        data = json.loads(text.splitlines()[-1])
        self.assertEqual(common["question"], data["question"])
        self.assertEqual(len(full), len(data["recent"]))
        for n in (0, 7, 13):
            item = data["recent"][n]
            block = references.read(reading.sources, dict(source="recent", start=item["start"], length=12000))
            self.assertEqual(full[n], json.loads(block["text"].splitlines()[1]))

    def test_pinned_offsets_are_exact_across_cjk_emoji_wrapped_lines_and_redaction(self):
        doc = (
            "# 前言\r\n关键词是潮汐 🌊\r\n"
            + ("不是目标。\n" * 1600)
            + "## 特殊预约窗口\n仅末尾一段\napi_key=hidden_thing"
        )
        clipped = Reading(self.cli, "特殊预约窗口").document("product", doc, 2700)
        self.assertEqual(clipped["characters"], len(redact(doc)))
        self.assertIn("仅末尾一段", str(clipped))
        self.assertNotIn("hidden_thing", str(clipped))
        for part in clipped["excerpts"]:
            self.assertTrue(redact(doc)[part["start"] :].startswith(part["text"]))
        dense = "z" * 6108 + "\n## 新段落\n" + ("中文" * 2300)
        for part in extract(dense, "新段落", 14000)["excerpts"]:
            self.assertEqual(dense[part["start"] :][: len(part["text"])], part["text"])
        sources = {"product": doc}
        result = references.read(sources, dict(source="product", query="仅末尾"))
        self.assertEqual(result["match"], doc.index("仅末尾"))
        self.assertIn("仅末尾", result["text"])
        self.assertFalse(references.read(sources, dict(source="product", query="无此条款"))["found"])
        self.assertEqual(references.read(sources, {})["sources"][0]["characters"], len(doc))
        self.assertEqual(references.read(sources, dict(source="product", start=10**8))["text"], "")
        for bad in (
            dict(source="../other"),
            dict(source="product", start=True),
            dict(source="product", length=-1),
            dict(source="product", query=24),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                references.read(sources, bad)

    def test_exact_context_includes_all_confirmed_instructions_and_failed_proofs(self):
        long_doc = "## 执行记录\n" + "展示审查过程\n" * 6500
        docs = dict(product=long_doc, technology=long_doc + "设计")
        common = dict(
            action="review",
            role="验收",
            confirmed={"goal": "原始要求" * 3000, "decisions": ["保持离线"]},
            previous_instructions=["看旧页面"],
            instructions=["核对屏幕阅读器"],
        )
        checks = [
            dict(
                kind="browser",
                spec=dict(file="entry.html", steps=[dict(action="visible", selector="h1")] * 45),
                status="passed",
                detail="Passed" * 550,
                exit_code=0,
                check_id="abc" + str(i),
            )
            for i in range(29)
        ]
        checks.append(
            dict(kind="test", status="failed", exit_code=2, detail="原始错误信息", check_id="never-hide")
        )
        extra = dict(
            checks=checks,
            previous=[dict(checks=checks)],
            test_revisions=[dict(previous=checks, replacement=checks, reason="修复了错误的断言")],
        )
        for compact in [False, True]:
            reading = Reading(self.cli, topic="审查过程", compact=compact)
            message, info = reading.task_prompt("guide", common, extra, docs, include_product=True)
            data = json.loads(message.splitlines()[-1])
            self.assertEqual(info["inline_chars"], len(message))
            self.assertLess(len(message), info["full_chars"] * 0.25)
            self.assertIn("project_reference", message)
            for k, v in common.items():
                self.assertEqual(data[k], v)
            self.assertEqual(reading.sources["product"], docs["product"])
            self.assertEqual(reading.sources["technology"], docs["technology"])
            self.assertEqual(len(data["checks"]), len(checks))
            failed = data["checks"][-1]
            self.assertEqual(failed["detail"], "原始错误信息")
            self.assertEqual(failed["exit_code"], 2)
            self.assertEqual(failed["status"], "failed")
            self.assertEqual(data["test_revisions"][0]["reason"], "修复了错误的断言")
            for pos in (0, 8, -1):
                item = data["checks"][pos]
                body = references.read(
                    reading.sources, dict(source=item["reference"], start=item["start"], length=12000)
                )["text"]
                self.assertEqual(json.loads(body.splitlines()[1]), checks[pos])
            self.assertNotIn("reference", checks[0])
        reading = Reading(SimpleNamespace())
        original, info = reading.task_prompt("guide", common, extra, docs, include_product=True)
        self.assertEqual(
            original,
            "guide\n"
            + dump(
                {
                    **common,
                    **extra,
                    "product_proposal": docs["product"],
                    "implementation_plan": docs["technology"],
                }
            ),
        )
        self.assertFalse(info)
        self.assertFalse(reading.sources)
        mini = Reading(self.cli)
        message, info = mini.task_prompt("guide", {}, {}, {"technology": "短文"})
        self.assertEqual(message, 'guide\n{"implementation_plan":"短文"}')
        self.assertFalse(info)

    def test_references_are_call_local_in_parallel_nested_and_interrupted_work(self):
        barrier = Barrier(3)

        def worker(name):
            with references.attached({"product": name}):
                barrier.wait(timeout=4)
                self.assertEqual(references.current(), {"product": name})
                with self.assertRaises(ValueError), references.attached({"checks": "private"}):
                    self.assertEqual(references.current(), {"checks": "private"})
                    raise ValueError("interrupt")
                self.assertEqual(references.current(), {"product": name})
            return references.current()

        with ThreadPoolExecutor(3) as pool:
            self.assertEqual(list(pool.map(worker, ["a", "b", "c"])), [{}, {}, {}])
        self.assertFalse(references.current())

    def test_real_readonly_stdio_never_exposes_a_command_or_a_path_from_another_job(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            cli = CodeBuddy(root / "cli.db", executable="buddycn.cmd")
            codex = Codex(root / "codex.db", executable="codex.exe")
            text = "产品细则\n" * 9200 + "🟦 只有本轮能读\npassword=example-private"
            with references.attached({"product": text}), project_tools.session(root, root, read_only=True):
                args = project_tools.flags("ask")
                self.assertIn("mcp__se_project__project_reference", args)
                self.assertNotIn("mcp__se_project__project_command", args)
                self.assertIn("--mcp-config", str(cli._arguments(mode="ask")))
                self.assertIn("mcp_servers.se_project", str(codex._arguments(mode="ask")))
                cfg = Path(args[args.index("--mcp-config") + 1])
                source_file = cfg.with_name("references.json")
                self.assertNotIn("example-private", source_file.read_text("utf8"))
                server = json.loads(cfg.read_text("utf8"))["mcpServers"]["se_project"]

                def call(i, name, args):
                    return dict(id=i, method="tools/call", params=dict(name=name, arguments=args))

                requests = [
                    dict(id=1, method="tools/list"),
                    call(2, "project_reference", dict(source="product", query="只有本轮")),
                    call(3, "project_command", dict(argv=["python", "-V"])),
                    call(4, "project_reference", dict(source="../cli.db")),
                    call(5, "project_browser", dict(steps=[])),
                ]
                proc = subprocess.run(
                    [server["command"], *server["args"]],
                    input="".join(json.dumps(req) + "\n" for req in requests),
                    capture_output=True,
                    cwd=root,
                    encoding="utf8",
                    timeout=18,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                result = [json.loads(line)["result"] for line in proc.stdout.splitlines()]
                self.assertEqual(["project_reference"], [x["name"] for x in result[0]["tools"]])
                self.assertFalse(result[1]["isError"])
                content = json.loads(result[1]["content"][0]["text"])
                self.assertIn("只有本轮能读", content["text"])
                self.assertNotIn("example-private", content["text"])
                self.assertLess(len(content["text"]), 3700)
                self.assertTrue(all(row["isError"] for row in result[2:]))
            self.assertFalse(source_file.exists())
            self.assertFalse(project_tools.flags())
            self.assertFalse(project_tools.codex_flags())
            self.assertNotIn("mcp_servers.se_project", str(codex._arguments(mode="ask")))
            self.assertNotIn("--mcp-config", str(cli._arguments(mode="ask")))
            self.assertIn(
                "产品企划",
                describe(dict(name="mcp__se_project__project_reference", input=dict(source="product"))),
            )
