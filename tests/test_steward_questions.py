"""The steward writes the handoff. Only the selected node answers."""

import contextlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from se_agent.contracts import InvalidState
from se_agent.codebuddy_runtime import CodeBuddy, cli_node
from se_agent.outcome import operations, references
from se_agent.outcome.steward import node_request


class StewardQuestions(unittest.TestCase):
    def test_only_current_project_writer_and_checkout_supply_an_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            wire = CodeBuddy(folder / "events.sqlite3", executable="dummy")
            def run(workdir, prompt, on_event, **unused):
                on_event("cli", dict(type="item.completed", item=dict(type="agent_message", text="正在验证新姿态")))
                on_event("cli", dict(type="item.completed", item=dict(type="command_execution", text="工具输出")))
                self.assertEqual("正在验证新姿态", wire.writer_update("r", "A", "p", folder))
                for args in (("r", "A", "p", folder / "old"), ("r", "A", "other", folder),
                             ("r", "B", "p", folder), ("old", "A", "p", folder)):
                    self.assertIsNone(wire.writer_update(*args))
                on_event("cli", dict(type="assistant", message=dict(content=[dict(type="text", text="进展已更新")])))
                self.assertEqual("进展已更新", wire.writer_update("r", "A", "p", folder))
                return "ok", None
            with patch.object(wire, "_execute", run), cli_node("task", "r", "A", project_id="p"):
                wire.run("执行任务", workdir=folder, mode="craft")
            self.assertIsNone(wire.writer_update("r", "A", "p", folder))

    def exercise(self, replies, *, question="我的提问", live=None, available=2, lookup=True):
        rows, calls = [], []
        self.calls, self.rows = calls, rows
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE outcome_journal(seq,run,task,attempt,kind,body)")
        def put(run, task, attempt, kind, data):
            rows.append((kind, data))
            return len(rows)
        store = SimpleNamespace(_lock=contextlib.nullcontext())
        desk = SimpleNamespace(db=db, store=store, put=put,
                               reserve=lambda run, leave_calls=0: available-len(calls) > leave_calls,
                               info=lambda run: dict(max_seconds=3600, seconds=0),
                               shared=lambda run: dict(tasks=[dict(id="A", title="unit", state="running")]))
        store.board = desk
        pipeline = SimpleNamespace(db=store)
        def run(text, workdir, mode):
            calls.append((text, references.current().copy(), mode, workdir))
            return replies[len(calls)-1]
        cli = SimpleNamespace(execution_backend="dummy", supports_references=lookup, run=run,
                              writer_update=lambda *args: live)
        docs = {"technology": "implementation notes", "product": "plan", "private_example": "not selected"}
        with (patch("se_agent.outcome.executors.for_run", return_value=cli),
              patch("se_agent.studio.knowledge.snapshot", return_value=(docs, {"run": "r"})),
              patch("se_agent.studio.knowledge.audit", return_value=None),
              patch("se_agent.studio.briefing.Reading.repository"),
              patch.object(operations, "inspect_candidate", return_value=contextlib.nullcontext(Path("snapshot"))),
              patch.object(operations, "cli_node", return_value=contextlib.nullcontext())):
            result = operations._question(pipeline, "p", "r", "A", "a", Path("working"),
                                          dict(summary="stored state"), dict(provider="dummy", goal="overall"),
                                          dict(text=question))
        self.assertEqual({}, references.current())
        self.assertTrue(all(c[2:] == ("ask", Path("snapshot")) for c in calls))
        self.assertIn("项目主理人", calls[0][0])
        self.assertIn(question, calls[0][0])
        return result, calls, rows

    def test_direct_answer_echo_or_raw_packet_cannot_replace_the_node(self):
        for bad in ("还在处理", '{"ask_node":" 我 的 提 问 "}', '{"ask_node":"{\\"task\\": 3}"}',
                    '{"ask_node":"新问题","sources":["unknown"]}'):
            with self.subTest(bad=bad), self.assertRaises(InvalidState):
                self.exercise([bad])
            self.assertEqual(1, len(self.calls))
            self.assertEqual(["prompt", "reply"], [k for k, v in self.rows])
            self.assertTrue(all(v["role"] == "steward" for k, v in self.rows))

    def test_budget_check_does_not_spend_the_last_call_on_a_draft(self):
        with self.assertRaisesRegex(InvalidState, "两次调用"):
            self.exercise([], available=1)
        self.assertEqual([], self.calls)
        self.assertEqual([], self.rows)

    def test_latest_note_is_evidence_for_the_steward_not_an_automatic_appendix(self):
        question = "还差多少"
        note = "第一个问题已改，第二个还要复测。"
        draft = "你刚处理的两个问题，目前各自复测到哪一步？提交之前还缺什么？"
        result, calls, rows = self.exercise([json.dumps(dict(ask_node=draft)), "第二项还没通过。"],
                                           question=question, live=note)
        self.assertEqual({"text":"第二项还没通过。", "answered_by":"node"}, result)
        self.assertIn(note, calls[0][0])
        self.assertNotIn("stored state", calls[0][0])
        self.assertNotIn('"checkpoint"', calls[0][0])
        self.assertEqual((draft, {}), calls[1][:2])
        self.assertEqual(["steward", "steward", "node", "node"], [v["role"] for _, v in rows])
        self.assertEqual([t[0] for t in calls], [v["text"] for k, v in rows if k=="prompt"])

    def test_inline_executor_still_gets_only_the_draft(self):
        _, calls, _ = self.exercise(['{"ask_node":"请核对执行中的问题。"}', "还在处理"], lookup=False)
        self.assertNotIn("project_reference", calls[0][0])
        self.assertEqual(("请核对执行中的问题。", {}), calls[1][:2])

    def test_empty_node_answer_has_no_steward_fallback(self):
        with self.assertRaisesRegex(InvalidState, "节点没有返回"):
            self.exercise(['{"ask_node":"请核对现状。"}', " "])
        self.assertEqual(2, len(self.calls))

    def test_forward_exact_text_and_only_selected_material(self):
        question = "核对这一个差异。\n保留原文。"
        result, calls, rows = self.exercise([json.dumps(dict(ask_node=question, sources=["technology"])), "已核对"])
        self.assertEqual(2, len(calls))
        self.assertEqual(question, calls[1][0])
        self.assertEqual({"technology": "implementation notes"}, calls[1][1])
        self.assertEqual("node", result["answered_by"])
        self.assertEqual("已核对", result["text"])
        self.assertEqual(1, rows[2][1]["forwarded_by"])
        self.assertEqual(calls[1][1], rows[2][1]["_materials"])
        self.assertEqual(3, rows[-1][1]["prompt_seq"])

    def test_no_implicit_material_or_recursive_handoff(self):
        result, calls, rows = self.exercise(['{"ask_node":"请核实"}', '{"ask_node":"再问一次"}'])
        self.assertEqual(2, len(calls))
        self.assertEqual({}, calls[1][1])
        self.assertEqual("node", result["answered_by"])

    def test_invalid_or_quoted_instructions_never_trigger_a_call(self):
        self.assertIsNone(node_request('例子 {"ask_node":"请核对"}', {}))
        self.assertIsNone(node_request('{"target":"T1","instruction":"修改"}', {}))
        for obj in (dict(ask_node=" "), dict(ask_node="x", sources=["unbound"]),
                    dict(ask_node="x", instruction="edit"), dict(ask_node="x", sources="unexpected")):
            with self.assertRaises(InvalidState):
                node_request(json.dumps(obj), {})
