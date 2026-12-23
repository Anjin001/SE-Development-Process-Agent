"""Run one golden case against the current workbench and record a baseline report.

This is intentionally stdlib-only so it can run in the existing Python environment.
It starts a real job in the selected workbench with an isolated target directory.
Use a test workbench. The run is recorded and may consume model quota.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASE = "http://127.0.0.1:8008"


def read_scalar(value: str) -> Any:
    value = value.strip()
    if value.lower() in ("true", "false"):
        return value.lower() == "true"
    if re.fullmatch(r"-?\d+", value):
        return int(value)
    if re.fullmatch(r"-?\d+\.\d+", value):
        return float(value)
    return value.strip('"').strip("'")


def parse_yaml_subset(text: str) -> dict[str, Any]:
    """Parse the small YAML subset used by eval/cases/*/case.yaml."""
    lines = []
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        lines.append(raw.rstrip())

    def block(index: int, indent: int) -> tuple[Any, int]:
        # Decide list or mapping from the first line at this indent.
        if index >= len(lines):
            return {}, index
        current = lines[index]
        current_indent = len(current) - len(current.lstrip(" "))
        is_list = current.lstrip().startswith("- ")
        result: Any = [] if is_list else {}
        while index < len(lines):
            line = lines[index]
            line_indent = len(line) - len(line.lstrip(" "))
            if line_indent < indent:
                break
            if line_indent > indent:
                raise ValueError(f"unexpected indentation: {line!r}")
            stripped = line.strip()
            if is_list:
                if not stripped.startswith("- "):
                    break
                result.append(read_scalar(stripped[2:]))
                index += 1
                continue
            if ":" not in stripped:
                raise ValueError(f"invalid case.yaml line: {line!r}")
            key, raw_value = stripped.split(":", 1)
            key = key.strip()
            raw_value = raw_value.strip()
            index += 1
            if raw_value:
                result[key] = read_scalar(raw_value)
                continue
            if index >= len(lines):
                result[key] = {}
                break
            next_indent = len(lines[index]) - len(lines[index].lstrip(" "))
            if next_indent <= indent:
                result[key] = {}
                continue
            result[key], index = block(index, next_indent)
        return result, index

    parsed, _ = block(0, 0)
    if not isinstance(parsed, dict):
        raise ValueError("case.yaml must be a mapping")
    return parsed


def request(base: str, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
    data = None
    headers = {"Origin": base}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as response:
        raw = response.read().decode("utf-8")
    return json.loads(raw) if raw else {}


def wait_for_job(base: str, job_id: str, timeout: int) -> tuple[dict[str, Any], float]:
    deadline = time.time() + timeout
    started = time.time()
    last = ""
    while time.time() < deadline:
        job = request(base, "GET", f"/workspace/steward/{job_id}")
        line = f"{job.get('status')} / {job.get('stage')}"
        if line != last:
            print(f"  {line}", flush=True)
            last = line
        if job.get("status") in ("completed", "failed", "cancelled"):
            return job, time.time() - started
        if job.get("status") == "gate":
            return job, time.time() - started
        time.sleep(2)
    job = request(base, "GET", f"/workspace/steward/{job_id}")
    job["_timeout"] = True
    return job, time.time() - started


def extract_source(release_dir: Path, target: Path) -> Path:
    target.mkdir(parents=True, exist_ok=True)
    archive = release_dir / "source.zip"
    if archive.is_file():
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(target)
    else:
        # Fallback: use release directory directly.
        shutil.copytree(release_dir, target, dirs_exist_ok=True)
    indexes = list(target.rglob("index.html"))
    if indexes:
        return indexes[0].parent
    return target


def run_checks(case_dir: Path, workspace: Path) -> list[dict[str, Any]]:
    results = []
    for check in case_dir.glob("hidden_tests/*"):
        if not check.is_file():
            continue
        if check.suffix == ".py":
            command = [sys.executable, str(check)]
        elif check.suffix in (".js", ".mjs", ".cjs"):
            command = ["node", "--test", str(check)]
        else:
            continue
        env = dict(os.environ)
        env["CASE_WORKSPACE"] = str(workspace)
        started = time.time()
        try:
            proc = subprocess.run(command, cwd=str(case_dir), env=env, capture_output=True,
                                  encoding="utf-8", errors="replace", timeout=300)
        except (OSError, subprocess.TimeoutExpired) as exc:
            results.append(dict(name=check.name, status="unobserved", exit_code=None,
                                seconds=round(time.time() - started, 2), error=type(exc).__name__))
            continue
        results.append({
            "name": check.name,
            "status": "passed" if proc.returncode == 0 else "failed",
            "exit_code": proc.returncode,
            "seconds": round(time.time() - started, 2),
            "stdout": proc.stdout[-4000:],
            "stderr": proc.stderr[-4000:],
        })
    return results


def release_path(final: dict, output: Path) -> Path | None:
    """Never inspect the evaluator's working directory or another case's release."""
    delivery = final.get("delivery") or {}
    raw = delivery.get("release_directory") or delivery.get("directory")
    if final.get("status") != "completed" or not isinstance(raw, str) or not raw.strip():
        return None
    selected = Path(raw).resolve()
    if selected.is_dir() and selected.is_relative_to(output.resolve()) and any(selected.iterdir()):
        return selected
    return None


def observed_metrics(final: dict) -> dict:
    used = final.get("resource_usage") or {}
    spent = any(isinstance(used.get(field), (float, int)) and used.get("max_" + field)
                and used[field] >= used["max_" + field] for field in ("calls", "seconds"))
    return dict(calls=used.get("calls"), execution_seconds=used.get("seconds"), credits=used.get("credits"),
                budget_exhausted=bool(spent and final.get("status") != "completed"),
                timed_out=bool(final.get("_timeout")), human_edits=None, human_approvals=None)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=DEFAULT_BASE)
    parser.add_argument("--case", required=True, help="case directory name, e.g. G01-static-todo")
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--report", default="")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()

    case_dir = ROOT / "eval" / "cases" / args.case
    if not case_dir.is_dir():
        raise SystemExit(f"case not found: {case_dir}")
    case = parse_yaml_subset((case_dir / "case.yaml").read_text(encoding="utf-8"))
    requirement = (case_dir / "requirement.md").read_text(encoding="utf-8")

    run_root = Path(tempfile.mkdtemp(prefix=f"se-eval-{case.get('id', 'case')}-"))
    target = run_root / "repo"
    delivery = run_root / "delivery"
    target.mkdir()
    delivery.mkdir()
    seed = case_dir / "seed"
    if seed.is_dir():
        for item in seed.iterdir():
            if item.name == "README.md" and item.read_text(encoding="utf-8").startswith("# Seed"):
                continue
            if item.is_dir():
                shutil.copytree(item, target / item.name)
            else:
                shutil.copy2(item, target / item.name)

    print(f"case={case.get('id')} target={target}", flush=True)
    settings = {
        "gates": [] if case.get("auto_gates", True) else ["spec", "plan", "verification", "delivery"],
        "directory": str(target),
        "delivery_directory": str(delivery),
        "repository_intent": "new",
        "mode": "real",
        "group_count": 2,
        "discussion_mode": "classic",
        "parallel": 1,
        "race_parallel": 2,
    }
    try:
        job = request(args.base_url, "POST", "/workspace/steward",
                      {"markdown": requirement, "settings": settings})
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"start failed: HTTP {exc.code}: {body}") from exc

    job_id = job["id"]
    print(f"job={job_id}", flush=True)
    final, elapsed = wait_for_job(args.base_url, job_id, args.timeout)

    report: dict[str, Any] = {
        "case": case.get("id"),
        "title": case.get("title"),
        "engine": "baseline",
        "job_id": job_id,
        "status": final.get("status"),
        "stage": final.get("stage"),
        "gate": final.get("gate"),
        "error": final.get("error"),
        "elapsed_seconds": round(elapsed, 2),
        "settings": settings,
        "checks": [],
        "metrics": {
            "release": False,
            "hidden_tests_passed": False,
            "scope_violation": None,
            **observed_metrics(final),
            "attempts": None,
            "cost_usd": None,
        },
    }

    release_dir = release_path(final, delivery)
    if final.get("delivery"):
        report["delivery"] = final["delivery"]
        report["metrics"]["release"] = release_dir is not None

    if report["metrics"]["release"]:
        artifact = extract_source(release_dir, run_root / "artifact")
        report["artifact_root"] = str(artifact)
        report["checks"] = run_checks(case_dir, artifact)
        report["metrics"]["hidden_tests_passed"] = bool(report["checks"]) and all(
            item["status"] == "passed" for item in report["checks"])
        expected = case.get("expected") or {}
        missing = [name for name in expected.get("files", []) if not (artifact / name).exists()]
        forbidden = [name for name in expected.get("forbidden", []) if (artifact / name).exists()]
        report["metrics"]["missing_files"] = missing
        report["metrics"]["forbidden_files"] = forbidden
        report["metrics"]["scope_violation"] = bool(missing or forbidden)
    elif final.get("status") == "gate":
        report["metrics"]["gate_blocked"] = True

    report["final_events"] = final.get("events", [])[-8:]
    report_path = Path(args.report) if args.report else ROOT / "eval" / "reports" / f"baseline-{case.get('id')}.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"report={report_path}", flush=True)
    print(json.dumps(report["metrics"], ensure_ascii=False), flush=True)

    if args.keep or final.get("status") not in ("completed", "failed", "cancelled"):
        print(f"kept={run_root}", flush=True)
    else:
        shutil.rmtree(run_root, ignore_errors=True)
    metrics = report["metrics"]
    return 0 if (metrics["release"] and metrics["hidden_tests_passed"] and not metrics["scope_violation"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
