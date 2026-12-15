"""Task runner tests: acceptance must gate success; retries get feedback."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from v2.domain.models import CheckResult, OutputSpec, TaskContract
from v2.execution.task_runner import TaskRunner
from v2.runtime.base import ExecutionContext, ExecutionResult


def make_task() -> TaskContract:
    return TaskContract(
        id="T1",
        title="写页面",
        phase="development",
        role="develop",
        write_paths=["index.html"],
        outputs=[OutputSpec(id="OUT-01", path="index.html")],
        completion_condition="标题必须是 Hello Todo",
    )


def check(task, context, result) -> list[CheckResult]:
    workspace = context.worktree
    path = workspace / "index.html"
    if not path.exists():
        return [CheckResult(check_id="title", status="failed", detail="index.html 不存在")]
    text = path.read_text(encoding="utf-8")
    ok = "Hello Todo" in text
    return [CheckResult(check_id="title", status="passed" if ok else "failed",
                        detail="标题必须是 Hello Todo")]


class FakeExecutor:
    def __init__(self, values):
        self.values = list(values)
        self.calls = []

    def execute(self, task, context):
        self.calls.append(list(context.feedback))
        value = self.values.pop(0)
        if value is None:
            return ExecutionResult(status="succeeded", exit_code=0, changed_paths=[])
        (context.worktree / "index.html").write_text(value, encoding="utf-8")
        return ExecutionResult(status="succeeded", exit_code=0, changed_paths=["index.html"])


class TaskRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_acceptance_failure_retries_with_feedback(self):
        executor = FakeExecutor(["<h1>Wrong</h1>", "<h1>Hello Todo</h1>"])
        runner = TaskRunner(executor, check, max_attempts=2)
        result = runner.run(make_task(), ExecutionContext(worktree=self.root))
        self.assertTrue(result.ok)
        self.assertEqual(len(result.attempts), 2)
        self.assertIn("Hello Todo", " ".join(executor.calls[1]))

    def test_always_wrong_fails(self):
        executor = FakeExecutor(["bad", "still bad"])
        runner = TaskRunner(executor, check, max_attempts=2)
        result = runner.run(make_task(), ExecutionContext(worktree=self.root))
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "ACCEPTANCE_FAILED")
        self.assertEqual(len(result.attempts), 2)

    def test_scope_violation_is_feedback(self):
        class ScopeExecutor(FakeExecutor):
            def execute(self, task, context):
                self.calls.append(list(context.feedback))
                (context.worktree / "index.html").write_text("Hello Todo", encoding="utf-8")
                (context.worktree / "readme.md").write_text("x", encoding="utf-8")
                return ExecutionResult(status="failed", error_code="SCOPE_VIOLATION",
                                       changed_paths=["index.html", "readme.md"],
                                       scope_violations=["readme.md"], exit_code=0)

        executor = ScopeExecutor([None, None])
        runner = TaskRunner(executor, check, max_attempts=2)
        result = runner.run(make_task(), ExecutionContext(worktree=self.root))
        self.assertFalse(result.ok)
        self.assertIn("readme.md", " ".join(executor.calls[1]))

    def test_success_does_not_retry(self):
        executor = FakeExecutor(["<h1>Hello Todo</h1>"])
        runner = TaskRunner(executor, check, max_attempts=2)
        result = runner.run(make_task(), ExecutionContext(worktree=self.root))
        self.assertTrue(result.ok)
        self.assertEqual(len(result.attempts), 1)


if __name__ == "__main__":
    unittest.main()
