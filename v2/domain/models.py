"""v2 domain models.

These models are the migration boundary: old plans/tasks are parsed into them,
validated, and only then handed to the new runtime. They intentionally allow
extra legacy fields so existing artifacts can be read without loss.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Phase = Literal["planning", "development", "integration", "verification", "documentation"]
Role = Literal["plan", "develop", "integrate", "review", "docs"]
SpecStatus = Literal["draft", "confirmed", "superseded"]


class LegacyModel(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)


class SourceRef(LegacyModel):
    id: str
    version: int = 1


class RequirementItem(LegacyModel):
    id: str
    title: str
    text: str
    source: dict[str, Any] = Field(default_factory=dict)


class Requirement(LegacyModel):
    id: str
    version: int = 1
    markdown: str
    items: list[RequirementItem] = Field(default_factory=list)

    @model_validator(mode="after")
    def _items_unique(self):
        ids = [item.id for item in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError("requirement item ids must be unique")
        return self


class Decision(LegacyModel):
    id: str
    scope: str = ""
    choice: str
    reason: str = ""
    requirement_ids: list[str] = Field(default_factory=list)
    draft_ids: list[str] = Field(default_factory=list)
    status: Literal["proposed", "confirmed", "rejected"] = "confirmed"


class OpenItem(LegacyModel):
    id: str
    question: str
    blocking: bool = False
    resolution: str | None = None
    owner: str = "human"
    affected_requirement_ids: list[str] = Field(default_factory=list)


class Specification(LegacyModel):
    id: str
    version: int = 1
    status: SpecStatus = "draft"
    requirement_ref: SourceRef
    decisions: list[Decision] = Field(default_factory=list)
    open_items: list[OpenItem] = Field(default_factory=list)
    markdown: str = ""

    @model_validator(mode="after")
    def _blocking_open_items(self):
        if self.status == "confirmed":
            unresolved = [item.id for item in self.open_items if item.blocking and not item.resolution]
            if unresolved:
                raise ValueError(f"confirmed spec has unresolved blocking items: {unresolved}")
        return self

    @field_validator("decisions")
    @classmethod
    def _decision_ids_unique(cls, value):
        ids = [item.id for item in value]
        if len(ids) != len(set(ids)):
            raise ValueError("decision ids must be unique")
        return value


class OutputSpec(LegacyModel):
    id: str
    kind: Literal["git_commit", "text"] = "git_commit"
    path: str
    validation: dict[str, Any] = Field(default_factory=dict)


class TaskContract(LegacyModel):
    id: str
    title: str
    phase: Phase
    role: Role
    depends_on: list[str] = Field(default_factory=list)
    write_paths: list[str] = Field(default_factory=list)
    outputs: list[OutputSpec] = Field(default_factory=list)
    requirement_ids: list[str] = Field(default_factory=list)
    decision_ids: list[str] = Field(default_factory=list)
    open_item_ids: list[str] = Field(default_factory=list)
    estimate_seconds: int = 600
    review_required: bool = True
    completion_condition: str

    @field_validator("id")
    @classmethod
    def _id_format(cls, value: str) -> str:
        if not value or not value.replace("-", "").isalnum():
            raise ValueError("task id must be a non-empty identifier")
        return value

    @field_validator("completion_condition")
    @classmethod
    def _condition_not_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("completion_condition must not be empty")
        return value

    @model_validator(mode="after")
    def _outputs_in_scope(self):
        missing = [item.path for item in self.outputs if item.path not in self.write_paths]
        if missing:
            raise ValueError(f"output paths not in write_paths: {missing}")
        if len({item.id for item in self.outputs}) != len(self.outputs):
            raise ValueError("output ids must be unique per task")
        return self


class Plan(LegacyModel):
    id: str
    version: int = 1
    spec_ref: SourceRef
    base_commit: str | None = None
    max_parallel: int = 1
    tasks: list[TaskContract] = Field(default_factory=list)

    @field_validator("max_parallel")
    @classmethod
    def _positive_parallel(cls, value: int) -> int:
        if value < 1:
            raise ValueError("max_parallel must be >= 1")
        return value

    @model_validator(mode="after")
    def _task_ids_unique(self):
        ids = [task.id for task in self.tasks]
        if len(ids) != len(set(ids)):
            raise ValueError("task ids must be unique")
        return self


class CheckResult(LegacyModel):
    check_id: str
    status: Literal["passed", "failed", "blocked", "not_run"]
    kind: str = ""
    detail: str = ""
    exit_code: int | None = None


class Evidence(LegacyModel):
    task_id: str
    attempt_id: str
    commit_sha: str | None = None
    checks: list[CheckResult] = Field(default_factory=list)
    changed_paths: list[str] = Field(default_factory=list)

    def passed(self) -> bool:
        return bool(self.checks) and all(item.status == "passed" for item in self.checks)


class Release(LegacyModel):
    id: str
    project_id: str
    run_id: str
    plan_ref: SourceRef
    spec_ref: SourceRef
    commit_sha: str
    files: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
