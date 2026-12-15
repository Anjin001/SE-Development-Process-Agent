"""One-off smoke: run Claude Code against DeepSeek for G01.

This is not part of the unit suite because it spends real API tokens.
The API key is loaded from the local encrypted model setting and is never printed.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from v2.domain.models import OutputSpec, TaskContract
from v2.runtime.base import ExecutionContext
from v2.runtime.claude_code import ClaudeCodeExecutor
from v2.execution.task_runner import TaskRunner
from v2.domain.models import CheckResult
from se_agent.local_model_settings import load, settings_path


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout


def main() -> int:
    settings = load(settings_path("data/workbench.sqlite3"))
    if not settings or not settings.get("api_key"):
        print("no saved DeepSeek key", file=sys.stderr)
        return 2

    root = Path(tempfile.mkdtemp(prefix="v2-claude-g01-"))
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "eval@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "eval"], cwd=root, check=True)
    subprocess.run(["git", "commit", "--allow-empty", "-m", "seed"], cwd=root, check=True, capture_output=True)
    base = git(root, "rev-parse", "HEAD").strip()

    task = TaskContract(
        id="T1",
        title="实现单文件静态待办页",
        phase="development",
        role="develop",
        write_paths=["index.html"],
        outputs=[OutputSpec(id="OUT-01", path="index.html")],
        completion_condition=(
            "index.html 位于仓库根目录；标题 Hello Todo；输入框、添加按钮、列表；"
            "点击添加把输入追加到列表；HTML 内联 CSS/JS；不启动服务、无外部资源。"
        ),
    )
    env = {
        "ANTHROPIC_BASE_URL": "https://api.deepseek.com/anthropic",
        "ANTHROPIC_AUTH_TOKEN": settings["api_key"],
        "ANTHROPIC_DEFAULT_OPUS_MODEL": "deepseek-flash[1m]",
        "ANTHROPIC_DEFAULT_SONNET_MODEL": "deepseek-flash[1m]",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": "deepseek-flash",
        "CLAUDE_CODE_SUBAGENT_MODEL": "deepseek-flash",
        "CLAUDE_CODE_EFFORT_LEVEL": "max",
        "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "786432",
    }
    command = [
        "claude", "-p", "{prompt}",
        "--model", "sonnet",
        "--output-format", "stream-json",
        "--permission-mode", "bypassPermissions",
        "--max-turns", "3",
        "--disallowedTools", "Bash",
        "--append-system-prompt", "严格按任务契约实现，不得添加未要求的功能；页面标题必须逐字为 Hello Todo；只允许写 index.html。",
    ]
    context = ExecutionContext(worktree=root, base_commit=base, env=env, timeout_seconds=180)
    hidden = Path(__file__).resolve().parents[2] / "eval" / "cases" / "G01-static-todo" / "hidden_tests" / "test_static.py"

    def acceptance(task, context, result):
        check_env = dict(os.environ, CASE_WORKSPACE=str(context.worktree))
        proc = subprocess.run([sys.executable, str(hidden)], env=check_env,
                              capture_output=True, text=True, timeout=120)
        return [CheckResult(
            check_id="G01-hidden",
            status="passed" if proc.returncode == 0 else "failed",
            detail=(proc.stdout + proc.stderr)[-2000:],
            exit_code=proc.returncode,
        )]

    runner = TaskRunner(ClaudeCodeExecutor(command), acceptance, max_attempts=2)
    outcome = runner.run(task, context)
    print("root", root)
    print("status", outcome.status, "error", outcome.error_code)
    for attempt in outcome.attempts:
        print("attempt", attempt.number, attempt.result.status, attempt.result.error_code,
              attempt.result.changed_paths, "feedback", attempt.feedback)
        print("stdout tail", attempt.result.stdout[-2000:])
        print("stderr tail", attempt.result.stderr[-1000:])
        for check in attempt.checks:
            print("check", check.check_id, check.status, check.detail[-1000:])
    return 0 if outcome.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
