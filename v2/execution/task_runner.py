"""Task runner: execute, verify, and retry with concrete failure feedback."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Callable

from v2.domain.models import CheckResult, TaskContract
from v2.runtime.base import ExecutionContext, ExecutionResult, TaskExecutor


Acceptance = Callable[[TaskContract, ExecutionContext, ExecutionResult], list[CheckResult]]


@dataclass
class AttemptRecord:
    number: int
    result: ExecutionResult
    checks: list[CheckResult] = field(default_factory=list)
    feedback: list[str] = field(default_factory=list)


@dataclass
class TaskRunResult:
    status: str
    attempts: list[AttemptRecord] = field(default_factory=list)
    error_code: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "succeeded"


def failure_feedback(result: ExecutionResult, checks: list[CheckResult]) -> list[str]:
    values: list[str] = []
    if result.error_code:
        values.append(f"执行失败：{result.error_code}")
    if result.scope_violations:
        values.append("越界写入：" + ", ".join(result.scope_violations))
    if result.missing_outputs:
        values.append("缺少产物：" + ", ".join(result.missing_outputs))
    if result.exit_code not in (None, 0):
        values.append(f"退出码 {result.exit_code}")
    for check in checks:
        if check.status != "passed":
            detail = check.detail.strip() or check.status
            values.append(f"验收失败 {check.check_id}：{detail}")
    if not values and result.stderr:
        values.append("执行器输出：" + result.stderr[-800:])
    if not values:
        values.append("执行器未给出明确失败原因")
    return values


class TaskRunner:
    def __init__(self, executor: TaskExecutor, acceptance: Acceptance | None = None,
                 max_attempts: int = 2):
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        self.executor = executor
        self.acceptance = acceptance
        self.max_attempts = max_attempts

    def run(self, task: TaskContract, context: ExecutionContext) -> TaskRunResult:
        attempts: list[AttemptRecord] = []
        feedback: list[str] = []
        for number in range(1, self.max_attempts + 1):
            attempt_context = replace(context, feedback=list(feedback))
            try:
                result = self.executor.execute(task, attempt_context)
            except Exception as exc:  # executor boundary must not kill the workflow
                result = ExecutionResult(
                    status="failed",
                    error_code="EXECUTOR_EXCEPTION",
                    stderr=f"{type(exc).__name__}: {exc}",
                )

            checks: list[CheckResult] = []
            if result.ok and self.acceptance is not None:
                checks = self.acceptance(task, attempt_context, result)

            passed = result.ok and all(check.status == "passed" for check in checks)
            attempts.append(AttemptRecord(number=number, result=result, checks=checks,
                                          feedback=list(feedback)))
            if passed:
                return TaskRunResult(status="succeeded", attempts=attempts)

            feedback = failure_feedback(result, checks)
            if number < self.max_attempts:
                # Keep the worktree; the retry sees its previous output and the
                # concrete acceptance failure, not a generic "try again".
                context.feedback = list(feedback)

        return TaskRunResult(status="failed", attempts=attempts,
                             error_code=attempts[-1].result.error_code or "ACCEPTANCE_FAILED")
