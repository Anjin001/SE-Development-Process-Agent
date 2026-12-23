"""Private project context, late calls and retrieval are independent of the CLI provider."""

import json
import unittest
from types import SimpleNamespace

from se_agent.contracts import InvalidReference
from se_agent.outcome import references
from se_agent.outcome.planning import normalize
from se_agent.outcome.protocol import dump
from se_agent.store import Store
from se_agent.studio import knowledge, retrieval
from se_agent.studio.briefing import Reading


def seed(store, project="P", run="R"):
    store.create_project(project)
    db = store.db
    spec = dict(id="SPEC", version=1, requirement_version=1, markdown="## 边界\n同一时间只能预约一次", decisions=[])
    req = dict(items=[dict(id="REQ")])
    db.execute("INSERT INTO requirements VALUES(?,?,?,?)", (project, 1, project + " 的要求", "today"))
    store.save_spec(project, spec)
    tasks = normalize(dict(tasks=[dict(title="预约", acceptance="预约后显示结果")]), req, spec)
    store._insert_plan(db, project, dict(
        id="Plan", version=1, spec_ref=spec, base_commit="base", max_parallel=3, tasks=tasks
    ))
    db.execute("INSERT INTO runs(id,project_id,plan_id,plan_version,started_at) VALUES(?,?,?,1,?)",
               (run, project, "Plan", "today"))
    db.execute("INSERT INTO outcome_runs(run,settings) VALUES(?,?)",
               (run, dump(dict(goal=project + " 的要求", decisions=["由本人操作"], max_seconds=1200))))
    db.execute("INSERT INTO run_tasks(run_id,task_id) VALUES(?,?)", (run, "T1"))
    db.execute("INSERT INTO attempts(id,run_id,task_id,number,state,created_at) VALUES(?,?,?,1,'running','now')",
               (run + "-a", run, "T1"))
    return run + "-a"


class Knowledge(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.addCleanup(self.store.close)
        self.attempt = seed(self.store)
        self.board = self.store.board
        self.cli = SimpleNamespace(supports_references=True)

    def prompt(self):
        reading = Reading(self.cli, "预约").bind(self.board, "R", "T1")
        message, meta = reading.task_prompt("guide", dict(action="review"), {}, {})
        seq = self.board.put("R", "T1", self.attempt, "prompt", dict(text=message, **reading.trace(meta)))
        return reading, seq, message

    def test_steward_response_never_crosses_an_interruption_or_borrows_the_next_reply(self):
        def put(kind, **fields):
            return self.board.put("R", "T1", self.attempt, kind, fields)

        def ask():
            return put("prompt", text="失败现场", action="rebrief", _materials={"repair_evidence": "记录"})

        def advice(seq):
            return knowledge.archived(self.store, "R", seq, "P")[2]["advice"]

        first = ask()
        self.assertEqual("pending", advice(first)["state"])
        second = ask()
        put("reply", action="rebrief", text="核查已有记录")
        self.assertEqual(dict(state="interrupted"), advice(first))
        self.assertEqual(dict(state="returned", text="核查已有记录"), advice(second))
        third = ask()
        put("brief_unavailable", reason="工具连接中断")
        put("reply", action="repair", text="开发结果")
        self.assertEqual(dict(state="unavailable", reason="工具连接中断"), advice(third))
        with self.assertRaises(InvalidReference):
            knowledge.archived(self.store, "R", second, "other")

    def test_call_is_pinned_across_plan_changes_and_archived_once_per_project(self):
        self.store.save_spec("P", dict(id="v2", version=2, markdown="未进入编排的规格"))
        reading, seq, text = self.prompt()
        self.assertIn("同一时间", text)
        self.assertNotIn("未进入编排", text)
        self.assertEqual(reading.sources["requirement"], "P 的要求")
        self.assertIn("预约后显示", reading.sources["workflow"])
        self.assertNotIn("_materials", str(self.board.journal("R")))
        count = self.store.db.execute("SELECT count(*) FROM studio_material").fetchone()[0]
        self.prompt()
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM studio_material").fetchone()[0], count)
        self.store.db.execute("UPDATE plan_tasks SET title='标题已改'")
        with reading.attached(seq):
            references.collect([{"source": "specification", "start": 0, "query": "password=secret_value"}])
        current = knowledge.view(self.store, "R", "P", dict(source="workflow"))
        self.assertIn("标题已改", current["text"])
        call = knowledge.view(self.store, "R", "P", dict(seq=seq))["call"]
        self.assertEqual(call["prompt"], text)
        self.assertNotIn("secret_value", str(call))
        self.assertNotIn("标题已改", knowledge.view(self.store, "R", "P", dict(source="workflow", seq=seq))["text"])
        self.assertEqual(knowledge.history(self.store, "R", "T1")["calls"][1]["reads"], 1)
        seed(self.store, "Q", "S")
        for project, run in (("P", "S"), ("Q", "R"), ("Q", "S")):
            with self.assertRaises(InvalidReference):
                knowledge.view(self.store, run, project, dict(seq=seq, source="specification"))
        with self.assertRaises(InvalidReference):
            knowledge.snapshot(self.store, "S", project="P")

    def test_journal_masking_does_not_break_the_assignment_in_a_quoted_example(self):
        from se_agent.outcome.protocol import redact

        reading = Reading(self.cli, "示例").bind(self.board, "R", "T1")
        example = 'post -d "user=demo&password=mock-value" -v\nsecret=mock-next\n继续核对'
        prompt, meta = reading.task_prompt("guide", dict(action="review", current_subtask="T1.1"),
                                           dict(example=example), {})
        self.assertNotIn("mock-", prompt)
        self.assertEqual(redact(redact(prompt)), prompt)
        self.assertEqual(redact("password=[已隐藏]extra"), "password=[已隐藏]")
        seq = self.board.put("R", "T1", self.attempt, "prompt", dict(text=prompt, **reading.trace(meta)))
        call = knowledge.view(self.store, "R", "P", dict(seq=seq))["call"]
        self.assertEqual(call["prompt"], prompt)
        packet = json.loads(call["prompt"].split("\n")[-1])
        self.assertEqual(packet["current_subtask"], "T1.1")
        self.assertIn('password=[已隐藏]" -v\nsecret=[已隐藏]\n继续核对', packet["example"])

    def test_snapshot_rejects_valid_compression_with_a_nonmatching_digest(self):
        import zlib
        from se_agent.contracts import InvalidState

        _, seq, _ = self.prompt()
        for wrong in [zlib.compress("其他版本".encode()), b"damaged"]:
            self.store.db.execute("UPDATE studio_material SET content=? WHERE project='P'", (wrong,))
            with self.assertRaisesRegex(InvalidState, "快照不符"):
                knowledge.view(self.store, "R", "P", dict(seq=seq))

    def test_catalog_names_and_search_misses_do_not_substitute_another_source(self):
        catalog = dict(regression="run check", product="批准访问本人记录")
        indexed = references.read(catalog, {})["sources"]
        self.assertEqual(indexed[0]["title"], "回归清单")
        self.assertIn("产品企划", references.schema(catalog)["inputSchema"]["properties"]["source"]["description"])
        miss = references.read(catalog, dict(source="regression", mode="hybrid", query="本人记录"))
        self.assertFalse(miss["hits"])
        self.assertIn("query", miss["suggestion"])
        self.assertNotIn("批准", str(miss))
        self.assertEqual(references.read(catalog, dict(query="本人记录"))["hits"][0]["source"], "product")

    def test_hybrid_expands_from_local_evidence_and_preserves_offsets(self):
        values = dict(
            doc="## A\n报修工单 maintenance\n## B\nmaintenance ticket\n## C\n会议安排",
            other="### 独立\n工单补充\n" + "x" * 2500 + "\n## 更多\n🟦工单",
        )
        for text in (*values.values(), "## 标题\n" + "🌊" * 6900 + "\r\n附注"):
            self.assertEqual(text, "".join(p[2] for p in retrieval.blocks(text)))
        found = references.read(values, {"query": "报修"})
        self.assertEqual(found["hits"][0]["reason"], "literal")
        self.assertTrue(any(r["reason"] == "related" and r["title"] == "B" for r in found["hits"]))
        self.assertEqual(references.read(values, dict(query="报修", mode="literal"))["total"], 1)
        self.assertEqual(references.read(values, dict(query="不存在的词"))["hits"], [])
        for hit in found["hits"]:
            raw = references.read(values, dict(source=hit["source"], start=hit["excerpt_start"]))
            self.assertTrue(raw["text"].startswith(hit["text"]))
        parts = references.read(values, dict(source="other", mode="outline"))["sections"]
        self.assertEqual(parts[-1]["title"], "更多")
        for kwargs in (dict(skip=-1), dict(mode="bad"), dict(query="a"*513), dict(source="private")):
            with self.assertRaises(ValueError):
                references.read(values, kwargs)

    def test_project_terminology_is_optional_local_and_handles_paragraph_boundaries(self):
        data = {"concepts": dump([["设备维护", "maintenance"]]), "product": "## 窗口\nmaintenance", "test": "a"*778+"跨段落边界"+"b"*500}
        hit = references.read(data, dict(source="product", query="设备维护", mode="hybrid"))["hits"][0]
        self.assertEqual(hit["reason"], "concept")
        self.assertIn("maintenance", hit["via"])
        self.assertFalse(references.read(data, dict(source="product", query="设备维护", mode="literal"))["hits"])
        self.assertFalse(references.read({"product": data["product"]}, dict(query="设备维护"))["hits"])
        self.assertEqual(references.read(data, dict(query="跨段落边界", mode="literal"))["total"], 1)
        for invalid in (None, 3, "not json", [dict(action="command")]):
            self.assertFalse(retrieval.aliases("设备维护", invalid))

    def test_no_tool_client_still_sees_exact_spec_and_current_obligations(self):
        client = Reading(SimpleNamespace(), topic="预约").bind(self.board, "R", "T1")
        common = dict(action="implement", instructions=["必须留下原预约"])
        msg, meta = client.task_prompt("guide", common, dict(priority_checks=["未完成"]), {})
        self.assertNotIn("project_reference", msg)
        self.assertIn("必须留下原预约", msg)
        self.assertIn("同一时间只能预约一次", msg)
        self.assertFalse(client.sources)
        self.assertFalse(meta["references"])

    def test_dynamic_context_keeps_obligations_and_exposes_complete_revisions(self):
        cli = SimpleNamespace(supports_references=True, prompt_char_budget=4500)
        reading = Reading(cli, "重试").bind(self.board, "R", "T1")
        checks = [dict(kind="browser", file=f"{i}.html", steps=[dict(assertion="标题")] * 70) for i in range(22)]
        items = [dict(spec=c, status="passed", kind="browser", detail="原文" * 620) for c in checks]
        items.append(dict(kind="test", status="failed", detail="边界未通过"))
        materials = dict(
            regression=checks, current_subtask="T1.2", priority_checks=[checks[3]],
            previous=[dict(checks=items)], checks=items,
            test_revisions=[dict(reason="必须保留", previous=checks, replacement=checks, patch="修改\n" * 700)],
            blackboard=dict(decisions=["版本"+str(i)+"。" * 400 for i in range(35)], tasks=[]),
        )
        kept = dict(action="review", confirmed={"goal": "原始要求"}, instructions=["保留异常选择"])
        msg, meta = reading.task_prompt("guide", kept, materials, {})
        out = json.loads(msg.splitlines()[-1])
        for k in kept:
            self.assertEqual(out[k], kept[k])
        self.assertIn("边界未通过", msg)
        self.assertEqual(out["current_subtask"], "T1.2")
        self.assertEqual(out["priority_checks"], [checks[3]])
        self.assertEqual(json.loads(reading.sources["regression"]), checks)
        self.assertEqual(json.loads(reading.sources["blackboard"]), materials["blackboard"])
        self.assertEqual(json.loads(reading.sources["previous_1"]), items)
        self.assertIn("必须保留", msg)
        self.assertLess(meta["inline_chars"], meta["full_chars"] // 3)
