"""Claude Code executor.

The workbench does not call a model API here. Claude Code is launched as a
subprocess in the task worktree; it talks to DeepSeek through the Anthropic
compatible endpoint (or any configured Anthropic-compatible gateway).

The domain layer still owns validation, tests, commit and review.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

from v2.domain.models import TaskContract
from v2.runtime.base import (
    ExecutionContext,
    ExecutionResult,
    normalize_path,
    scope_violations,
)

DEFAULT_COMMAND = [
    "claude",
    "-p",
    "{prompt}",
    "--output-format",
    "stream-json",
    "--permission-mode",
    "acceptEdits",
]


def _prompt(task: TaskContract, context: ExecutionContext) -> str:
    outputs = [item.path for item in task.outputs]
    return (
        f"任务：{task.id} {task.title}\n"
        f"角色：{task.role}\n"
        f"写入范围（只能改这些路径）：{task.write_paths}\n"
        f"必须产物：{outputs}\n"
        f"验收条件：{task.completion_condition}\n"
        f"规格摘要：{context.spec}\n"
        f"上游产物：{context.upstream}\n"
        "硬性约束（违反任何一条都视为失败）：\n"
        f"- 只允许创建或修改以下路径：{task.write_paths}\n"
        "- 禁止创建 README、测试、文档或其他文件；\n"
        "- 页面标题必须逐字为 Hello Todo，禁止使用其他标题或品牌名；\n"
        "- 只实现添加待办；禁止添加完成、删除、编辑、筛选、localStorage/持久化、主题等未要求功能；\n"
        "- 验收条件必须逐条满足，不得自行改写需求。\n"
        "请直接在工作区实现并运行最小检查。不要提交 Git。"
        "完成后用一段中文总结：改了哪些文件、运行了哪些命令、结果如何。"
        + ("\n上一轮验收失败，必须只修复以下问题：\n- " + "\n- ".join(context.feedback)
           if context.feedback else "")
    )


def _git(worktree: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(worktree), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.stdout if proc.returncode == 0 else ""


def changed_paths(worktree: Path, base_commit: str | None) -> list[str]:
    values: set[str] = set()
    if base_commit:
        values.update(_git(worktree, "diff", "--name-only", base_commit).splitlines())
    else:
        values.update(_git(worktree, "diff", "--name-only", "HEAD").splitlines())
    values.update(_git(worktree, "ls-files", "--others", "--exclude-standard").splitlines())
    return sorted(path for path in (normalize_path(item) for item in values if item.strip())
                  if path and not path.startswith(".git/"))


def missing_outputs(task: TaskContract, worktree: Path) -> list[str]:
    return [item.path for item in task.outputs if not (worktree / item.path).exists()]


class ClaudeCodeExecutor:
    name = "claude-code"

    def __init__(self, command: list[str] | None = None, *, cwd: Path | None = None):
        self.command = list(command or DEFAULT_COMMAND)
        self.cwd = cwd

    def _command(self, prompt: str) -> list[str]:
        values = []
        replaced = False
        for item in self.command:
            if "{prompt}" in item:
                values.append(item.replace("{prompt}", prompt))
                replaced = True
            else:
                values.append(item)
        if not replaced:
            values.append(prompt)
        return values

    def prompt(self, task: TaskContract, context: ExecutionContext) -> str:
        return _prompt(task, context)

    def execute(self, task: TaskContract, context: ExecutionContext) -> ExecutionResult:
        worktree = Path(self.cwd or context.worktree).resolve()
        started = time.time()
        env = dict(os.environ)
        env.update(context.env)
        env.setdefault("SE_AGENT_TASK_ID", task.id)

        executable = shutil.which(self.command[0]) or self.command[0]
        if shutil.which(executable) is None and not Path(executable).exists():
            return ExecutionResult(
                status="failed",
                error_code="RUNTIME_NOT_FOUND",
                stderr=f"executable not found: {executable}",
                duration_seconds=round(time.time() - started, 2),
            )

        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            env.setdefault("PYTHONIOENCODING", "utf-8")
        else:
            startupinfo = None

        command = self._command(self.prompt(task, context))
        command[0] = executable
        process = subprocess.Popen(
            command,
            cwd=str(worktree),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            start_new_session=os.name != "nt",
            creationflags=creationflags,
            startupinfo=startupinfo,
        )
        try:
            stdout, stderr = process.communicate(timeout=max(1, context.timeout_seconds))
            exit_code = process.returncode
        except subprocess.TimeoutExpired:
            self._terminate(process)
            stdout, stderr = process.communicate()
            exit_code = None
            result = self._result(task, context, worktree, stdout, stderr, exit_code, started)
            result.status = "failed"
            result.error_code = "TIMEOUT"
            return result

        result = self._result(task, context, worktree, stdout, stderr, exit_code, started)
        if exit_code != 0:
            result.status = "failed"
            result.error_code = "RUNTIME_EXIT"
        elif result.scope_violations:
            result.status = "failed"
            result.error_code = "SCOPE_VIOLATION"
        elif result.missing_outputs:
            result.status = "failed"
            result.error_code = "MISSING_OUTPUT"
        else:
            result.status = "succeeded"
        return result

    def _result(
        self,
        task: TaskContract,
        context: ExecutionContext,
        worktree: Path,
        stdout: str,
        stderr: str,
        exit_code: int | None,
        started: float,
    ) -> ExecutionResult:
        changed = changed_paths(worktree, context.base_commit)
        return ExecutionResult(
            status="succeeded" if exit_code == 0 else "failed",
            summary=stdout[-4000:],
            exit_code=exit_code,
            stdout=stdout[-12000:],
            stderr=stderr[-8000:],
            changed_paths=changed,
            scope_violations=scope_violations(changed, task.write_paths),
            missing_outputs=missing_outputs(task, worktree),
            duration_seconds=round(time.time() - started, 2),
        )

    @staticmethod
    def _terminate(process: subprocess.Popen):
        if process.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                    capture_output=True,
                    check=False,
                )
            else:
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except Exception:
            process.kill()
