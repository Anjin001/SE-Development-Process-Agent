"""Aider executor.

Aider is a mature CLI coding agent. It uses DeepSeek through LiteLLM; the
workbench still owns the task contract, scope checks, tests and commit.
"""
from __future__ import annotations

from v2.domain.models import TaskContract
from v2.runtime.base import ExecutionContext, ExecutionResult
from v2.runtime.claude_code import ClaudeCodeExecutor

DEFAULT_COMMAND = [
    "aider",
    "--model", "deepseek/deepseek-chat",
    "{files}",
    "--message", "{prompt}",
    "--yes-always",
    "--no-auto-commits",
    "--no-gitignore",
    "--no-stream",
    "--no-auto-lint",
    "--no-auto-test",
]


class AiderExecutor(ClaudeCodeExecutor):
    name = "aider"

    def __init__(self, command: list[str] | None = None, *, cwd=None):
        super().__init__(list(command or DEFAULT_COMMAND), cwd=cwd)

    def _command(self, prompt: str) -> list[str]:
        values = super()._command(prompt)
        files = getattr(self, "_files", [])
        expanded = []
        for item in values:
            if item == "{files}":
                expanded.extend(files)
            else:
                expanded.append(item.replace("{files}", ""))
        return [item for item in expanded if item]

    def execute(self, task, context):
        worktree = context.worktree
        self._files = [path for path in task.write_paths if (worktree / path).is_file()]
        return super().execute(task, context)

    def prompt(self, task: TaskContract, context: ExecutionContext) -> str:
        outputs = [item.path for item in task.outputs]
        return (
            f"只实现下面这个任务，不要扩展需求。\n"
            f"任务：{task.id} {task.title}\n"
            f"写入范围：{task.write_paths}\n"
            f"必须产物：{outputs}\n"
            f"验收条件：{task.completion_condition}\n"
            "硬性约束：只改写入范围；不要创建 README、测试或文档；"
            "不要添加未要求的功能；完成后简要总结。\n"
            + ("上一轮验收失败，必须只修复：\n- " + "\n- ".join(context.feedback)
               if context.feedback else "")
        )

    def _result(self, task, context, worktree, stdout, stderr, exit_code, started):
        result = super()._result(task, context, worktree, stdout, stderr, exit_code, started)
        # Aider writes .aider* history/cache files; they are runtime metadata,
        # not task artifacts.
        result.changed_paths = [path for path in result.changed_paths
                                if not path.startswith(".aider")]
        result.scope_violations = [path for path in result.scope_violations
                                   if not path.startswith(".aider")]
        return result
