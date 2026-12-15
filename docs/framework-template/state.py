"""Typed state shared by the LangGraph workflow and task agent."""
from __future__ import annotations

from typing import Annotated, Any, TypedDict

from langgraph.graph.message import add_messages


class TaskSpec(TypedDict, total=False):
    id: str
    title: str
    phase: str
    role: str
    depends_on: list[str]
    write_paths: list[str]
    outputs: list[dict[str, Any]]
    completion_condition: str


class WorkbenchState(TypedDict, total=False):
    messages: Annotated[list, add_messages]
    requirement: str
    spec: dict[str, Any]
    tasks: list[TaskSpec]
    current_task: TaskSpec | None
    artifacts: list[dict[str, Any]]
    review: dict[str, Any] | None
    error: str | None
