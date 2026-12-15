"""Full Worker v2 bridge test: worktree + Aider + test + commit."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from se_agent.local_model_settings import load, settings_path
from se_agent.providers import OpenAICompatibleProvider
from se_agent.runner import execute_task
from se_agent.worker import Worker

NODE_TEST = r"""
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const html = readFileSync('index.html', 'utf8');

test('basic todo page', () => {
  assert.match(html, /Hello\s+Todo/i);
  assert.match(html, /<input[\s>]/i);
  assert.match(html, /<button[\s>]/i);
  assert.match(html, /<ul[\s>]|<ol[\s>]/i);
  assert.match(html, /<script[\s>]/i);
});
"""


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout


def main() -> int:
    settings = load(settings_path("data/workbench.sqlite3"))
    if not settings or not settings.get("api_key"):
        print("no saved DeepSeek key", file=sys.stderr)
        return 2

    root = Path(tempfile.mkdtemp(prefix="v2-worker-full-g01-"))
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "eval@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "eval"], cwd=root, check=True)
    (root / "index.html").write_text("<!doctype html><html><body></body></html>", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "site.test.mjs").write_text(NODE_TEST, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(["git", "commit", "-m", "seed"], cwd=root, check=True, capture_output=True)
    base = git(root, "rev-parse", "HEAD").strip()

    task = {
        "id": "T1",
        "title": "实现单文件静态待办页",
        "phase": "development",
        "role": "develop",
        "depends_on": [],
        "write_paths": ["index.html", "tests/site.test.mjs"],
        "outputs": [
            {"id": "OUT-01", "kind": "git_commit", "path": "index.html"},
            {"id": "OUT-02", "kind": "git_commit", "path": "tests/site.test.mjs"},
        ],
        "requirement_ids": ["REQ-01"],
        "decision_ids": [],
        "open_item_ids": [],
        "estimate_seconds": 300,
        "review_required": False,
        "completion_condition": (
            "index.html 标题 Hello Todo；输入框、添加按钮、列表；HTML 内联 CSS/JS；"
            "现有 tests/site.test.mjs 必须通过。"
        ),
    }
    request = {
        "project_id": "PROJECT-EVAL",
        "run_id": "RUN-EVAL",
        "attempt_id": "T1.1",
        "task": task,
        "spec_ref": {"id": "SPEC-EVAL", "version": 1},
        "spec_context": {"requirements": [], "decisions": [], "open_items": []},
        "base_commit": base,
        "workspace_id": "WS-EVAL",
        "inputs": [],
        "supplied_inputs": {},
    }
    provider = OpenAICompatibleProvider(base_url=settings["base_url"], api_key=settings["api_key"])
    worker = Worker(mode="real", repo_root=str(root), worktree_root=str(root / ".worktrees"),
                    provider=provider)
    result = None
    for number in (1, 2):
        result = execute_task(request, worker)
        print("attempt", number, "status", result.get("status"), "error", result.get("error"))
        if result.get("status") == "succeeded":
            break
        request = dict(request, attempt_id=f"T1.{number + 1}",
                       retry_feedback=json.dumps(result.get("error") or {}, ensure_ascii=False))
    print("root", root)
    print("status", result.get("status"), "error", result.get("error"))
    print("artifacts", result.get("artifacts"))
    print("checks", result.get("validation_checks"))

    content = None
    for artifact in result.get("artifacts", []):
        if artifact.get("output_id") == "OUT-01":
            content = artifact.get("content")
    if not content:
        for artifact in result.get("artifacts", []):
            if artifact.get("output_id") == "OUT-01" and artifact.get("commit_sha"):
                try:
                    content = git(root, "show", f"{artifact['commit_sha']}:index.html")
                except subprocess.CalledProcessError:
                    content = None
                break
    if content:
        hidden_dir = Path(tempfile.mkdtemp(prefix="v2-worker-hidden-"))
        (hidden_dir / "index.html").write_text(content, encoding="utf-8")
        hidden = Path(__file__).resolve().parents[2] / "eval" / "cases" / "G01-static-todo" / "hidden_tests" / "test_static.py"
        check = subprocess.run([sys.executable, str(hidden)],
                               env=dict(os.environ, CASE_WORKSPACE=str(hidden_dir)),
                               capture_output=True, text=True, timeout=120)
        print("hidden", check.returncode, check.stdout[-1000:], check.stderr[-1000:])
        return 0 if check.returncode == 0 and result.get("status") == "succeeded" else 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
