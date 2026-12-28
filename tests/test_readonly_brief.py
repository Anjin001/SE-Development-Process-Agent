"""Progress questions use evidence already recorded for this attempt, not a new investigation."""

import json
import sqlite3
import unittest
from contextlib import nullcontext
from types import SimpleNamespace

from se_agent.outcome.operations import question_status
from se_agent.outcome.references import read
from se_agent.studio.briefing import Reading


class ReadOnlyBrief(unittest.TestCase):
    def setUp(self):
        self.reader = Reading(SimpleNamespace(supports_references=True))
        self.reader.board = object()
        self.reader.catalog = {"interface": "mock screen", "specification": "long specification " * 1200}
        self.reader.sources.update(self.reader.catalog)
        self.tasks = [{"id": "A", "title": "Build", "state": "running"}] + [
            {"id": str(i), "title": "unrelated step", "state": "done"} for i in range(25)
        ]
        self.board = {"tasks": self.tasks, "decisions": ["readable decision" * 300]}
        self.checks = [dict(commit_sha="old", batch=7, status="passed", detail="high volume log " * 250)
                       for _ in range(14)]

    def test_no_visual_instruction_or_all_green_claim_during_repair(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE outcome_journal(seq,run,task,attempt,kind,body)")
        db.executemany("INSERT INTO outcome_journal VALUES(?,?,?,?,?,?)", [
            (1, "r", "A", "a", "prompt", '{"action":"repair"}'),
            (2, "r", "A", "a", "reply", '{"action":"steward_chat"}'),
            (3, "r", "A", "a", "prompt", '{"action":"question"}'),
            (4, "r", "A", "b", "check", '{}'),
            (5, "other", "A", "a", "change", '{}'),
        ])
        state = dict(candidate="new", check_plan={"planned": 20, "summary": "0/20"},
                     review_feedback={"commit": "old", "problem": "需要调整" * 200})
        status = question_status(SimpleNamespace(store=SimpleNamespace(_lock=nullcontext()), db=db), "r", "A", "a", state)
        request = dict(action="question", question="还有什么问题？", task="A", goal="broad goal" * 500, checkpoint=status)
        text, meta = self.reader.task_prompt("read", request, dict(board=self.board, recent=self.checks), {})
        self.assertIn(request["question"], text)
        self.assertIn("repair", text)
        self.assertIn("new", text)
        self.assertIn("0/20", text)
        self.assertIn("passed 14", text)
        self.assertNotIn('"checkpoint"', text)
        self.assertEqual(self.board, json.loads(self.reader.sources["board"]))
        self.assertEqual(self.checks, json.loads(self.reader.sources["recent"]))
        self.assertEqual(status, json.loads(self.reader.sources["checkpoint"]))
        self.assertIn("mock screen", read(self.reader.sources, dict(source="interface"))["text"])
        self.assertNotIn("复现关键体验", text)
        self.assertNotIn("unrelated step", text)
        self.assertLess(len(text), 1900)
        self.assertEqual(len(text), meta["inline_chars"])

    def test_progress_counts_only_latest_plan_in_the_active_attempt(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE outcome_journal(seq,run,task,attempt,kind,body)")
        db.executemany("INSERT INTO outcome_journal VALUES(?,?,?,?,?,?)", [
            (1, "r", "A", "a", "check_plan", '{"commit":"old","batch":4}'),
            (2, "r", "A", "a", "check", '{"plan_seq":1,"status":"passed"}'),
            (3, "r", "A", "a", "check_plan", '{"commit":"new","batch":5}'),
            (4, "r", "A", "a", "check", '{"plan_seq":3,"status":"failed"}'),
            (5, "r", "A", "b", "check", '{"plan_seq":3,"status":"passed"}'),
            (6, "r", "A", "a", "prompt", '{"action":"review"}'),
            (7, "r", "A", "a", "reply", '{"action":"question"}'),
        ])
        status = question_status(SimpleNamespace(store=SimpleNamespace(_lock=nullcontext()), db=db), "r", "A", "a", {})
        self.assertEqual(dict(batch=5, commit="new", counts={"failed": 1}), status["latest_batch"])
        self.assertEqual(6, status["last_event"]["seq"])

    def test_question_keeps_subtask_and_mixed_results_and_original_user_text(self):
        step = dict(id="A.2", title="Detail", state="pending", tests="evidence" * 600)
        checks = self.checks + [dict(status="failed", detail="lost file", commit_sha="new", batch=8)]
        request = dict(action="question", question="精确核对\n" + "条件" * 1300, subtask=step, task="A")
        text, _ = self.reader.task_prompt("read", request, dict(recent=checks), {})
        self.assertIn("A.2", text)
        self.assertIn(request["question"], text)
        self.assertIn("lost file", text)
        self.assertIn("failed 1", text)
        self.assertIn("passed 14", text)
        self.assertEqual(checks, json.loads(self.reader.sources["recent"]))
        self.assertEqual(step, json.loads(self.reader.sources["subtask"]))

    def test_readonly_lead_and_dispatch_are_different(self):
        request = dict(action="steward_chat", message="最近怎样", inspecting="A", task="A", question_only=True,
                       progress={t["id"]: dict(state=t["state"], summary=t["title"]) for t in self.tasks},
                       conversation=[{"role": "user", "text": "earlier question"}])
        text, _ = self.reader.task_prompt("read", request, dict(board=self.board), {})
        sent = json.loads(text.splitlines()[-1])
        self.assertEqual({"done": 25, "running": 1}, sent["states"])
        self.assertEqual("A", sent["inspecting"])
        self.assertEqual(["A"], list(sent["progress"]))
        self.assertEqual(request["progress"], json.loads(self.reader.sources["progress"]))
        agent = Reading(SimpleNamespace(supports_references=True))
        agent.board = object()
        active = dict(request, question_only=False, resolved=["preserve the decision"], decisions=["history"] * 800)
        full, _ = agent.task_prompt("coordinate", active, dict(board=self.board), {})
        body = json.loads(full.splitlines()[-1])
        self.assertFalse(body["question_only"])
        self.assertEqual(["preserve the decision"], body["resolved"])
        self.assertEqual(active["progress"], json.loads(agent.sources["progress"]))
        self.assertEqual(active["decisions"], json.loads(agent.sources["decisions"]))
        self.assertNotIn("unrelated step", full)

    def test_inline_only_executor_has_no_dead_links(self):
        agent = Reading(SimpleNamespace(supports_references=False))
        agent.board = object()
        agent.catalog["specification"] = "full"
        text, _ = agent.task_prompt("read", dict(action="question", question="why"), dict(recent=self.checks[:1]), {})
        self.assertNotIn("project_reference", text)
        self.assertIn("passed 1", text)
        self.assertNotIn("high volume log", text)
        self.assertEqual({}, agent.sources)
