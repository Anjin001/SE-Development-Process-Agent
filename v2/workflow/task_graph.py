"""LangGraph task workflow: execute -> verify (inside TaskRunner) -> deliver."""
from __future__ import annotations

from pathlib import Path
from typing import Any, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from v2.domain.models import TaskContract
from v2.execution.task_runner import Acceptance, TaskRunner
from v2.runtime.base import ExecutionContext, TaskExecutor


class TaskState(TypedDict, total=False):
    task: dict[str, Any]
    worktree: str
    base_commit: str | None
    env: dict[str, str]
    timeout_seconds: int
    status: str
    attempts: list[dict[str, Any]]
    error: str | None
    delivered: bool


class TaskWorkflow:
    def __init__(self, executor: TaskExecutor, acceptance: Acceptance | None = None,
                 max_attempts: int = 2, checkpointer=None):
        self.runner = TaskRunner(executor, acceptance, max_attempts=max_attempts)
        self.checkpointer = checkpointer

    def execute(self, state: TaskState) -> TaskState:
        task = TaskContract.model_validate(state["task"])
        context = ExecutionContext(
            worktree=Path(state["worktree"]),
            base_commit=state.get("base_commit"),
            env=state.get("env", {}),
            timeout_seconds=int(state.get("timeout_seconds", 1800)),
        )
        outcome = self.runner.run(task, context)
        attempts = [
            {
                "number": item.number,
                "status": item.result.status,
                "error_code": item.result.error_code,
                "changed_paths": item.result.changed_paths,
                "scope_violations": item.result.scope_violations,
                "checks": [check.model_dump() for check in item.checks],
                "feedback": item.feedback,
            }
            for item in outcome.attempts
        ]
        return {
            "status": outcome.status,
            "attempts": attempts,
            "error": outcome.error_code,
            "delivered": False,
        }

    def deliver(self, state: TaskState) -> TaskState:
        return {"status": "delivered", "delivered": True}

    @staticmethod
    def route(state: TaskState) -> str:
        return "deliver" if state.get("status") == "succeeded" else END

    def build(self):
        builder = StateGraph(TaskState)
        builder.add_node("execute", self.execute)
        builder.add_node("deliver", self.deliver)
        builder.add_edge(START, "execute")
        builder.add_conditional_edges("execute", self.route, {"deliver": "deliver", END: END})
        builder.add_edge("deliver", END)
        return builder.compile(checkpointer=self.checkpointer or InMemorySaver())
