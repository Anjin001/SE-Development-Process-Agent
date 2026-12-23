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

    def test_dense_passed_checks_are_addressable_without_the_neighboring_output(self):
        records = [
            dict(kind="entry", exit_code=0, status="passed",
                 spec={"argv": ["runner", f"test {i}", "--trace", "token=hidden-value"]},
                 detail=("一项 🔍 \"用例\"\n" * (4000 if i == 4 else 40)) + f"end-{i}")
            for i in range(38)
        ]
        reader = Reading(self.cli)
        reader.pressure = True
        view = reader.checks("checks", records)
        self.assertEqual(view["status"], "passed")
        self.assertEqual(len(view["rows"]), len(records))
        self.assertNotIn("hidden-value", dump(view))
        self.assertNotIn("hidden-value", reader.sources["checks"])
        cursor = 0
        with references.attached(reader.sources):
            for i, pointer in enumerate(view["rows"]):
                row = dict(zip(view["columns"], pointer, strict=True))
                self.assertEqual((row["index"], row["start"], row["kind"]), (i+1, cursor, "entry"))
                self.assertIn(f"test {i}", row["preview"])
                boundary = cursor + row["length"]
                text = []
                while cursor < boundary:
                    args = dict(source=view["reference"], start=cursor,
                                length=min(references.MAX_READ, boundary-cursor))
                    page = references.page(references.read(references.current(), args), 850)
                    self.assertGreater(page["end"], cursor)
                    self.assertLessEqual(page["end"], boundary)
                    text.append(page["text"])
                    cursor = page["end"]
                line = "".join(text)
                self.assertEqual(line, f"#{i+1}\n" + dump(redact(records[i])) + "\n")
        self.assertEqual(cursor, len(reader.sources["checks"]))
        self.assertIn("hidden-value", records[0]["spec"]["argv"][-1])

    def test_check_labels_never_imply_an_unrun_or_failed_check_passed(self):
        record = dict(kind="test", spec={"argv": ["program", "arg" * 100]},
                      detail="measured " * 130, status="passed", exit_code=0)
        passed = [dict(record, check_id=str(i)) for i in range(36)]
        for state in (dict(status="failed", detail="preserve the actual failure"),
                      dict(status="planned"), dict(exit_code=None), dict(exit_code=1)):
            reader = Reading(self.cli)
            reader.pressure = True
            items = passed + [dict(record, **state)]
            view = reader.checks("checks", items)
            self.assertIsInstance(view, list)
            target = view[-1]
            item = references.read(reader.sources, dict(source=target["reference"], start=target["start"],
                                                        length=target["length"]))
            self.assertEqual(json.loads(item["text"].splitlines()[1]), items[-1])
            if state.get("status") == "failed":
                self.assertEqual(target["detail"], state["detail"])
        no_tools = Reading(SimpleNamespace())
        no_tools.pressure = True
        self.assertIs(no_tools.checks("checks", passed), passed)

    def test_long_receipt_index_can_yield_space_to_active_work(self):
        from se_agent.studio import context_budget

        reader = Reading(self.cli)
        reader.pressure = True
        records = [dict(kind="test", status="passed", exit_code=0,
                        detail="test output" * 80, spec=dict(argv=["program", str(i)]))
                   for i in range(300)]
        index = reader.checks("checks", records)
        goal = "用户的完整要求" * 90
        payload = {"requirement": goal, "checks": index}
        view, stats = context_budget.fit(payload, reader.sources, 1200, 50, enabled=True)
        self.assertEqual(view["requirement"], goal)
        self.assertEqual(view["checks"]["passed"], 300)
        self.assertLessEqual(stats["used"], 1200)
        original = reader.sources[view["checks"]["reference"]]
        self.assertEqual(json.loads(original.splitlines()[-1]), records[-1])

    def test_cli_pages_use_the_transmitted_length_and_keep_every_character(self):
        text = ("第七章🔎\n\"正文\"\\\t\x01é" * 870) + "末尾"
        sources = {"product": text}
        args = dict(source="product", length=16000)
        first = references.read(sources, args)
        self.assertIs(references.page(first, 0), first)
        parts = []
        while True:
            data = references.page(references.read(sources, args), 860)
            self.assertLessEqual(len(json.dumps(data, ensure_ascii=False).encode()), 860)
            self.assertEqual(data["start"], args.get("start", 0))
            self.assertEqual(data["text"], text[data["start"]:data["end"]])
            self.assertGreater(data["end"], data["start"])
            parts.append(data["text"])
            if data["next_start"] is None:
                break
            args["start"] = data["next_start"]
        self.assertGreater(len(parts), 1)
        self.assertEqual("".join(parts), text)
        self.assertEqual(references.read(sources, dict(source="product", length=16000)), first)

    def test_short_page_cannot_push_the_requested_match_out_of_view(self):
        text = "前" * 1500 + "关键依据" + "后" * 2100
        raw = references.read({"product": text}, dict(source="product", query="关键依据"))
        for budget in (365, 1830):
            data = references.page(raw, budget)
            self.assertEqual(data["match"], text.index("关键依据"))
            self.assertIn("关键依据", data["text"])
            self.assertEqual(data["text"], text[data["start"]:data["next_start"]])
        last = references.read({"s": "页" * 800 + "完"}, dict(source="s", query="完"))
        self.assertEqual(references.page(last, 256)["text"], "完")
        self.assertIsNone(references.page(last, 256)["next_start"])
        empty = references.read({"s": ""}, dict(source="s"))
        self.assertIsNone(references.page(empty, 1)["next_start"])

    def test_index_outline_and_ranked_search_can_resume_between_complete_rows(self):
        body = "\n\n".join(f"## 条目 {i}\n核验文字 {i} " + "示例" * 40 for i in range(70))
        sources = {"product": body, **{f"extra{i}": "内容" for i in range(18)}}
        for args, key, cursor, offset in (
            ({}, "sources", "next_skip", "skip"),
            (dict(source="product", mode="outline"), "sections", "next_start", "start"),
            (dict(query="核验文字", mode="literal"), "hits", "next_skip", "skip"),
        ):
            def collect(budget):
                pos, rows = 0, []
                while True:
                    response = references.read(sources, {**args, offset: pos})
                    data = references.page(response, budget, skip=pos if offset == "skip" else 0)
                    rows.extend(data[key])
                    if data.get(cursor) is None:
                        return rows
                    self.assertGreater(data[cursor], pos)
                    pos = data[cursor]
            with self.subTest(key=key):
                expected = collect(0)
                self.assertGreater(len(expected), 10)
                self.assertEqual(collect(280), expected)

    def test_only_codex_receives_its_own_page_limit_and_lookup_logs_the_returned_range(self):
        text = "对照资料" * 2600
        logged = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with references.attached({"product": text}, logged.extend), project_tools.session(root, root, read_only=True):
                def server_args(limit):
                    return json.loads(project_tools.codex_flags(limit)[-1].split("=", 1)[1])

                flags = project_tools.flags("ask")
                cfg = json.loads(Path(flags[flags.index("--mcp-config") + 1]).read_text("utf8"))
                server = cfg["mcpServers"]["se_project"]
                self.assertEqual(server_args(0), server["args"])
                args = server_args(1024)
                self.assertEqual(args[:-1], server["args"])
                self.assertEqual(server_args(0), server["args"])
                request = dict(id=1, method="tools/call", params=dict(
                    name="project_reference", arguments=dict(source="product", length=16000)))
                output = subprocess.run([server["command"], *args], cwd=root, capture_output=True, timeout=18,
                                        input=json.dumps(request) + "\n", encoding="utf8", check=True)
                reply = json.loads(output.stdout)["result"]
                self.assertFalse(reply["isError"])
                raw = reply["content"][0]["text"]
                self.assertLessEqual(len(raw.encode("utf8")), int(args[-1]))
                part = json.loads(raw)
                self.assertEqual(part["text"], text[:part["next_start"]])
                self.assertLess(part["end"], len(text))
        self.assertEqual(len(logged), 1)
        self.assertTrue(logged[0]["paged"])
        self.assertEqual(logged[0]["end"], part["next_start"])

    def test_review_keeps_exact_differences_between_explicit_expectations(self):
        old = dict(action="contains", selector="#summary", value="计数 117")
        label = dict(old, value="计数")
        same = dict(action="hidden", selector=".progress")
        # The same expectation also appears in a different check. Removing
        # only the second occurrence must still be visible to the reviewer.
        before = [
            dict(kind="browser", steps=[same, old, old], expect_no_external=True),
            dict(kind="test", expect=["稀疏输入"], produces=["result.txt"]),
        ]
        after = [
            dict(kind="browser", steps=[old, label, same], expect_no_external=True),
            dict(kind="test", expect=["稀疏输入"]),
        ]
        record = dict(previous=before, replacement=after, reason="数据可变", patch="差异说明" * 2100)
        reading = Reading(SimpleNamespace(supports_references=True, prompt_char_budget=3000))
        text, info = reading.task_prompt("guide", dict(action="review"), dict(test_revisions=[record]), {})
        out = json.loads(text.splitlines()[-1])
        diff = out["test_revisions"][0]
        self.assertLess(info["inline_chars"], 2000)
        self.assertEqual(diff["only_before"]["count"], 2)
        self.assertEqual(diff["only_after"]["count"], 1)
        self.assertIn("计数 117", str(diff["only_before"]["examples"]))
        self.assertIn("result.txt", str(diff["only_before"]["examples"]))
        self.assertIn("计数", str(diff["only_after"]["examples"]))
        self.assertNotIn("稀疏输入", text)
        self.assertEqual(diff["reason"], "数据可变")
        self.assertIn("不能据此认定等效或降级", out["revision_note"])
        self.assertEqual(json.loads(reading.sources["test_revisions"]), record)

    def test_revision_index_keeps_offsets_after_redaction_and_can_page_across_large_records(self):
        before = [dict(kind="test", argv=["cmd", "A"], expect="旧值")]
        changed = [dict(kind="test", argv=["cmd", "B"], expect="新值")]
        revisions = [
            dict(previous=before, replacement=changed, commit=str(i), files=["d/e"],
                 reason='测量 "replacement" 已有值 ' + str(i) + "\n" + "🔍" * 500,
                 patch='{"previous":999,"replacement":"包含引号"}\n' + "password=private123\n" + "a" * 18000)
            for i in range(3)
        ]
        snapshot = dump(revisions)
        reading = Reading(self.cli)
        text, _ = reading.task_prompt("guide", dict(action="review"), dict(test_revisions=revisions), {})
        view = json.loads(text.splitlines()[-1])["test_revisions"]
        self.assertEqual(len(view), 3)
        self.assertEqual(snapshot, dump(revisions))
        self.assertNotIn("private123", text)
        self.assertNotIn("private123", reading.sources["test_revisions"])
        with reading.attached(None):
            source = references.current()
            for row, original in zip(view, revisions):
                spec = dict(source=row["reference"], start=row["start"])
                chunk = references.read(source, dict(spec, length=16000))
                more = references.read(source, dict(spec, start=chunk["next_start"], length=row["length"] - 16000))
                self.assertEqual(json.loads(chunk["text"] + more["text"]), redact(original))
                for key, offset in row["section_starts"].items():
                    expected = dump(redact(original[key]))
                    piece = references.read(source, dict(spec, start=offset, length=len(expected)))
                    self.assertEqual(piece["text"], expected[:16000])

    def test_revision_index_is_only_for_long_retrievable_material(self):
        check = dict(kind="test", expect="返回准确内容")
        edit = dict(reason="原命令错误", previous=[check], replacement=[check], patch="短说明")
        short = Reading(self.cli)
        self.assertEqual(short.task(dict(test_revisions=[edit]), {})["test_revisions"], [edit])
        self.assertNotIn("test_revisions", short.sources)
        details = dict(test_revisions=[dict(edit, patch="大量上下文" * 9200)])
        client = Reading(SimpleNamespace(supports_references=False))
        text, meta = client.task_prompt("review", {}, details, {})
        self.assertEqual(json.loads(text.splitlines()[-1]), details)
        self.assertEqual(meta, {})
        self.assertFalse(client.sources)

    def test_index_omits_values_already_matched_and_bounds_the_examples(self):
        a = dict(kind="test", expect="base")
        b = dict(kind="browser", steps=[dict(action="click", selector="button")])
        step = dict(action="contains", selector=".details", value="各项目")
        records = [
            dict(reason="只调整顺序", previous=[a, b], replacement=[b, a]),
            dict(reason="更改页面", previous=[dict(b, steps=[step] * 30)], replacement=[a]),
            dict(reason="另一处", previous=[], replacement=[b]),
        ]
        reader = Reading(self.cli, compact=True)
        reader.pressure = True
        records[-1]["patch"] = "原文" * 4000
        rows = reader.task(dict(test_revisions=records), {})["test_revisions"]
        self.assertNotIn("only_before", rows[0])
        self.assertEqual(rows[1]["only_before"]["count"], 30)
        self.assertEqual(len(rows[1]["only_before"]["examples"]), 3)
        self.assertNotIn("only_before", rows[-1])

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
                hints = result[0]["tools"][0]["annotations"]
                self.assertIs(hints["readOnlyHint"], True)
                self.assertIs(hints["openWorldHint"], False)
                for action in project_tools.TOOLS:
                    self.assertFalse(action.get("annotations", {}).get("readOnlyHint"))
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
