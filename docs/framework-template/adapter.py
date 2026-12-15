"""Adapter between the existing Worker task contract and LangGraph."""
from __future__ import annotations

from typing import Any, Protocol

from agent import build_task_agent


class TaskExecutor(Protocol):
    def execute(self, task: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        ...


class LangGraphTaskExecutor:
    """Run one task contract through the LangGraph task agent.

    The caller still owns worktree preparation, validation, tests, commit and
    review. This adapter only returns the agent's final message and tool trace
    for the existing worker to persist.
    """

    def __init__(self, agent=None):
        self.agent = agent or build_task_agent()

    def execute(self, task: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        outputs = task.get("outputs", [])
        prompt = (
            f"任务：{task.get('id')} {task.get('title')}\n"
            f"写入范围：{task.get('write_paths')}\n"
            f"必须产物：{[item.get('path') for item in outputs]}\n"
            f"验收条件：{task.get('completion_condition')}\n"
            f"上游上下文：{context}\n"
            "完成后确认所有产物存在，并运行验收命令。"
        )
        config = {"configurable": {"thread_id": task.get("id", "task")}}
        result = self.agent.invoke(
            {"messages": [{"role": "user", "content": prompt}]},
            config=config,
        )
        messages = result.get("messages", [])
        return {
            "summary": getattr(messages[-1], "content", "") if messages else "",
            "messages": [getattr(message, "content", "") for message in messages],
        }
