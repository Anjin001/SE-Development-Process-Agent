"""Verify the v2 Worker bridge directly (no old plan/gate pipeline)."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from se_agent.local_model_settings import load, settings_path
from se_agent.providers import OpenAICompatibleProvider
from se_agent.worker import Worker


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout


def main() -> int:
    settings = load(settings_path("data/workbench.sqlite3"))
    if not settings or not settings.get("api_key"):
        print("no saved DeepSeek key", file=sys.stderr)
        return 2
    root = Path(tempfile.mkdtemp(prefix="v2-worker-g01-"))
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "eval@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "eval"], cwd=root, check=True)
    (root / "index.html").write_text("<!doctype html><html><body></body></html>", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(["git", "commit", "-m", "seed"], cwd=root, check=True, capture_output=True)
    base = git(root, "rev-parse", "HEAD").strip()

    task = {
        "id": "T1",
        "title": "实现单文件静态待办页",
        "phase": "development",
        "role": "develop",
        "depends_on": [],
        "write_paths": ["index.html"],
        "outputs": [{"id": "OUT-01", "kind": "git_commit", "path": "index.html"}],
        "requirement_ids": ["REQ-01"],
        "decision_ids": [],
        "open_item_ids": [],
        "estimate_seconds": 300,
        "review_required": True,
        "completion_condition": (
            "index.html 位于仓库根目录；标题 Hello Todo；输入框、添加按钮、列表；"
            "点击添加把输入追加到列表；HTML 内联 CSS/JS；不启动服务、无外部资源。"
        ),
    }
    provider = OpenAICompatibleProvider(base_url=settings["base_url"], api_key=settings["api_key"])
    worker = Worker(mode="real", provider=provider)
    state = {"checkout_commit": base}
    produced = worker._run_v2_artifacts(root, task, state, lambda msg: print("progress:", msg))
    print("root", root)
    print("produced", {key: len(value) for key, value in produced.items()})
    print("v2_attempts", state.get("v2_attempts"))
    hidden = Path(__file__).resolve().parents[2] / "eval" / "cases" / "G01-static-todo" / "hidden_tests" / "test_static.py"
    check = subprocess.run([sys.executable, str(hidden)],
                           env=dict(os.environ, CASE_WORKSPACE=str(root)),
                           capture_output=True, text=True, timeout=120)
    print("hidden", check.returncode, check.stdout[-1000:], check.stderr[-1000:])
    return 0 if check.returncode == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
