"""Runtime boundary: an executor receives a task contract and returns evidence."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from v2.domain.models import TaskContract


@dataclass
class ExecutionContext:
    worktree: Path
    base_commit: str | None = None
    spec: dict[str, Any] = field(default_factory=dict)
    upstream: list[dict[str, Any]] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    timeout_seconds: int = 1800
    feedback: list[str] = field(default_factory=list)


@dataclass
class ExecutionResult:
    status: str
    summary: str = ""
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    changed_paths: list[str] = field(default_factory=list)
    scope_violations: list[str] = field(default_factory=list)
    missing_outputs: list[str] = field(default_factory=list)
    duration_seconds: float = 0.0
    error_code: str | None = None

    @property
    def ok(self) -> bool:
        return (
            self.status == "succeeded"
            and not self.scope_violations
            and not self.missing_outputs
            and self.exit_code == 0
        )


class TaskExecutor(Protocol):
    def execute(self, task: TaskContract, context: ExecutionContext) -> ExecutionResult: ...


def normalize_path(value: str) -> str:
    return value.replace("\\", "/").strip("/").casefold()


def within_scope(path: str, scopes: list[str]) -> bool:
    path = normalize_path(path)
    for scope in scopes:
        scope = normalize_path(scope)
        if path == scope or path.startswith(scope + "/"):
            return True
    return False


def scope_violations(changed: list[str], scopes: list[str]) -> list[str]:
    return [path for path in changed if not within_scope(path, scopes)]
