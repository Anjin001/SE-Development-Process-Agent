"""Run one task-level golden case through the full v2 Worker bridge."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from se_agent.local_model_settings import load, settings_path
from se_agent.providers import OpenAICompatibleProvider
from se_agent.runner import execute_task
from se_agent.worker import Worker

ROOT = Path(__file__).resolve().parents[2]


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout


def run_hidden(case_dir: Path, workspace: Path) -> list[dict]:
    results = []
    for path in case_dir.glob("hidden_tests/*"):
        if not path.is_file():
            continue
        env = dict(os.environ, CASE_WORKSPACE=str(workspace))
        node = shutil.which("node")
        if node:
            env["NODE_BIN"] = node
        command = [sys.executable, str(path)] if path.suffix == ".py" else ["node", "--test", str(path)]
        proc = subprocess.run(command, cwd=str(case_dir), env=env, capture_output=True, text=True, timeout=120)
        results.append({"name": path.name, "status": "passed" if proc.returncode == 0 else "failed",
                        "exit_code": proc.returncode, "stdout": proc.stdout[-2000:],
                        "stderr": proc.stderr[-2000:]})
    return results


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", required=True)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--report", default="")
    args = parser.parse_args()

    case_dir = ROOT / "eval" / "cases" / args.case
    case = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    settings = load(settings_path("data/workbench.sqlite3"))
    if not settings or not settings.get("api_key"):
        print("no saved DeepSeek key", file=sys.stderr)
        return 2

    os.environ["SE_AGENT_ENGINE"] = "v2"
    os.environ.setdefault("SE_AGENT_TEST_IMAGE", "se-agent-mathpaper:local")
    os.environ.setdefault("SE_AGENT_V2_TIMEOUT", "240")

    root = Path(tempfile.mkdtemp(prefix=f"v2-eval-{case['id']}-"))
    seed = case_dir / "seed"
    if seed.is_dir():
        for item in seed.iterdir():
            target = root / item.name
            if item.is_dir():
                shutil.copytree(item, target)
            else:
                shutil.copy2(item, target)
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "eval@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "eval"], cwd=root, check=True)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(["git", "commit", "-m", "seed"], cwd=root, check=True, capture_output=True)
    base = git(root, "rev-parse", "HEAD").strip()

    task = case["task"]
    request = {
        "project_id": f"PROJECT-{case['id']}",
        "run_id": f"RUN-{case['id']}",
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

    report = {
        "case": case["id"], "engine": "v2-worker-aider", "attempts": number,
        "status": result.get("status"), "error": result.get("error"),
        "artifacts": result.get("artifacts"), "checks": result.get("validation_checks"),
        "hidden": [],
    }
    if result.get("status") == "succeeded":
        content = None
        commit = None
        for artifact in result.get("artifacts", []):
            if artifact.get("output_id") == case["task"]["outputs"][0]["id"]:
                commit = artifact.get("commit_sha")
                if commit:
                    content = git(root, "show", f"{commit}:{case['task']['outputs'][0]['path']}")
                break
        if content is not None:
            artifact_root = root / ".eval-artifact"
            artifact_root.mkdir(exist_ok=True)
            (artifact_root / case["task"]["outputs"][0]["path"]).parent.mkdir(parents=True, exist_ok=True)
            (artifact_root / case["task"]["outputs"][0]["path"]).write_text(content, encoding="utf-8")
            # For multi-file cases, materialize all outputs from the commit.
            for output in case["task"].get("outputs", []):
                if not commit:
                    break
                path = output.get("path")
                if not path:
                    continue
                target = artifact_root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(git(root, "show", f"{commit}:{path}"), encoding="utf-8")
            report["hidden"] = run_hidden(case_dir, artifact_root)
            report["commit"] = commit
    report["hidden_passed"] = bool(report["hidden"]) and all(
        item["status"] == "passed" for item in report["hidden"])
    report_path = Path(args.report) if args.report else ROOT / "eval" / "reports" / f"v2-worker-{case['id']}.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("root", root)
    print("report", report_path)
    print("hidden_passed", report["hidden_passed"])
    if args.keep:
        print("kept", root)
    else:
        shutil.rmtree(root / ".worktrees", ignore_errors=True)
    return 0 if result.get("status") == "succeeded" and report["hidden_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
