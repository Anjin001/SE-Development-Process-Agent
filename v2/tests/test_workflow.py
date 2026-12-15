"""LangGraph workflow tests with fake executor and real checkpointing."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver

from v2.domain.models import CheckResult, OutputSpec, TaskContract
from v2.runtime.base import ExecutionContext, ExecutionResult
from v2.workflow.task_graph import TaskWorkflow


def task() -> TaskContract:
    return TaskContract(
        id="T1",
        title="写页面",
        phase="development",
        role="develop",
        write_paths=["index.html"],
        outputs=[OutputSpec(id="OUT-01", path="index.html")],
        completion_condition="标题必须是 Hello Todo",
    )


def acceptance(task, context, result):
    path = context.worktree / "index.html"
    if not path.exists():
        return [CheckResult(check_id="title", status="failed", detail="missing")]
    ok = "Hello Todo" in path.read_text(encoding="utf-8")
    return [CheckResult(check_id="title", status="passed" if ok else "failed",
                        detail="title must be Hello Todo")]


class FakeExecutor:
    def __init__(self, values):
        self.values = list(values)

    def execute(self, task, context):
        value = self.values.pop(0)
        (context.worktree / "index.html").write_text(value, encoding="utf-8")
        return ExecutionResult(status="succeeded", exit_code=0, changed_paths=["index.html"])


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def initial(self):
        return {
            "task": task().model_dump(),
            "worktree": str(self.root),
            "base_commit": None,
            "env": {},
            "timeout_seconds": 10,
        }

    def test_retry_then_deliver(self):
        workflow = TaskWorkflow(FakeExecutor(["bad", "<h1>Hello Todo</h1>"]), acceptance,
                                max_attempts=2, checkpointer=InMemorySaver())
        graph = workflow.build()
        result = graph.invoke(self.initial(), config={"configurable": {"thread_id": "g1"}})
        self.assertEqual(result["status"], "delivered")
        self.assertTrue(result["delivered"])
        self.assertEqual(len(result["attempts"]), 2)

    def test_sqlite_checkpoint(self):
        connection = sqlite3.connect(str(self.root / "checkpoints.sqlite3"), check_same_thread=False)
        try:
            workflow = TaskWorkflow(FakeExecutor(["<h1>Hello Todo</h1>"]), acceptance,
                                    max_attempts=2, checkpointer=SqliteSaver(connection))
            graph = workflow.build()
            result = graph.invoke(self.initial(), config={"configurable": {"thread_id": "g-sqlite"}})
            self.assertEqual(result["status"], "delivered")
            self.assertTrue((self.root / "checkpoints.sqlite3").exists())
        finally:
            connection.close()

    def test_failure_stops_without_delivery(self):
        workflow = TaskWorkflow(FakeExecutor(["bad", "still bad"]), acceptance,
                                max_attempts=2, checkpointer=InMemorySaver())
        graph = workflow.build()
        result = graph.invoke(self.initial(), config={"configurable": {"thread_id": "g2"}})
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result.get("delivered", False))
        self.assertEqual(len(result["attempts"]), 2)


if __name__ == "__main__":
    unittest.main()
