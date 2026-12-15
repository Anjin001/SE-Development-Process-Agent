"""v2 API schemas: the contract the new UI consumes."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Stage = Literal["goal", "groups", "race", "evaluate", "merge", "discussion",
                "decisions", "confirm", "plan", "start", "develop", "delivery"]
TaskState = Literal["waiting", "ready", "running", "review", "done", "failed", "input_required"]


class Health(BaseModel):
    status: str = "ok"
    version: str = "v2"


class ProjectSummary(BaseModel):
    id: str
    title: str
    status: str
    stage: Stage
    activity: str = ""
    updated_at: str = ""


class TaskView(BaseModel):
    id: str
    title: str
    phase: str
    role: str
    state: TaskState
    outputs: list[str] = Field(default_factory=list)
    checks: list[dict[str, Any]] = Field(default_factory=list)
    attempts: int = 0
    depends_on: list[str] = Field(default_factory=list)


class PlanView(BaseModel):
    id: str
    version: int
    tasks: list[TaskView] = Field(default_factory=list)


class RunView(BaseModel):
    id: str
    project_id: str
    state: str
    stage: Stage
    tasks: list[TaskView] = Field(default_factory=list)
    events: list[dict[str, Any]] = Field(default_factory=list)


class DeliveryView(BaseModel):
    release_id: str | None = None
    files: list[str] = Field(default_factory=list)
    manifest: dict[str, Any] = Field(default_factory=dict)


class ProjectDetail(BaseModel):
    summary: ProjectSummary
    requirement: str = ""
    spec: dict[str, Any] = Field(default_factory=dict)
    plan: PlanView | None = None
    run: RunView | None = None
    delivery: DeliveryView | None = None


class RequirementCreate(BaseModel):
    markdown: str = Field(min_length=1, max_length=100_000)
    gates: list[str] = Field(default_factory=list)
    directory: str = ""
