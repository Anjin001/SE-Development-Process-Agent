"""Real Aider + LangGraph G01: proves workflow + executor + acceptance together."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver

from v2.domain.models import CheckResult, OutputSpec, TaskContract
from v2.runtime.aider import AiderExecutor
from v2.workflow.task_graph import TaskWorkflow
from se_agent.local_model_settings import load, settings_path


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout


def main() -> int:
    settings = load(settings_path("data/workbench.sqlite3"))
    if not settings or not settings.get("api_key"):
        print("no saved DeepSeek key", file=sys.stderr)
        return 2

    root = Path(tempfile.mkdtemp(prefix="v2-graph-g01-"))
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "eval@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "eval"], cwd=root, check=True)
    (root / "index.html").write_text("<!doctype html><html><body></body></html>", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(["git", "commit", "-m", "seed"], cwd=root, check=True, capture_output=True)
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
    hidden = Path(__file__).resolve().parents[2] / "eval" / "cases" / "G01-static-todo" / "hidden_tests" / "test_static.py"

    def acceptance(task, context, result):
        proc = subprocess.run([sys.executable, str(hidden)],
                              env=dict(os.environ, CASE_WORKSPACE=str(context.worktree)),
                              capture_output=True, text=True, timeout=120)
        return [CheckResult(check_id="G01-hidden",
                            status="passed" if proc.returncode == 0 else "failed",
                            detail=(proc.stdout + proc.stderr)[-2000:],
                            exit_code=proc.returncode)]

    workflow = TaskWorkflow(AiderExecutor(), acceptance, max_attempts=2,
                            checkpointer=InMemorySaver())
    graph = workflow.build()
    result = graph.invoke({
        "task": task.model_dump(),
        "worktree": str(root),
        "base_commit": base,
        "env": {"DEEPSEEK_API_KEY": settings["api_key"]},
        "timeout_seconds": 300,
    }, config={"configurable": {"thread_id": "real-g01"}})

    print("root", root)
    print("status", result.get("status"), "delivered", result.get("delivered"),
          "error", result.get("error"))
    for attempt in result.get("attempts", []):
        print("attempt", attempt["number"], attempt["status"], attempt["error_code"],
              attempt["changed_paths"], attempt["feedback"])
        for check in attempt["checks"]:
            print("check", check["check_id"], check["status"], check["detail"][-1000:])
    return 0 if result.get("status") == "delivered" else 1


if __name__ == "__main__":
    raise SystemExit(main())
