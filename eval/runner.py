"""Run one golden case against the current workbench and record a baseline report.

This is intentionally stdlib-only so it can run in the existing Python environment.
It starts a real job in the selected workbench with an isolated target directory.
Use a test workbench. The run is recorded and may consume model quota.
"""
from __future__ import annotations

import argparse
import hashlib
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
sys.path.insert(0, str(ROOT))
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


def read_case(folder: Path) -> dict:
    """Read both existing fixture formats. Never inject historical task permissions."""
    yaml = folder / "case.yaml"
    if yaml.is_file():
        return parse_yaml_subset(yaml.read_text(encoding="utf-8"))
    return json.loads((folder / "case.json").read_text(encoding="utf-8"))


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


def extract_source(release_dir: Path, target: Path, expected_hash=None) -> Path:
    target.mkdir(parents=True)
    archive = release_dir / "source.zip"
    if archive.is_file():
        if archive.resolve().parent != release_dir.resolve():
            raise ValueError("archive outside release")
        with archive.open("rb") as stream:
            if expected_hash and hashlib.file_digest(stream, "sha256").hexdigest() != expected_hash:
                raise ValueError("release source digest differs from the receipt")
            stream.seek(0)
            with zipfile.ZipFile(stream) as bundle:
                for item in bundle.infolist():
                    path = Path(item.filename.replace("\\", "/"))
                    if path.anchor or ".." in path.parts or ":" in item.filename:
                        raise ValueError("invalid archive path")
                bundle.extractall(target)
    elif expected_hash:
        raise ValueError("release source is missing")
    else:
        # Fallback: use release directory directly.
        shutil.copytree(release_dir, target, dirs_exist_ok=True)
    return target


def run_checks(case_dir: Path, workspace: Path, declared=None, *, extra=None, deadline=None) -> list[dict[str, Any]]:
    results = []
    root = (case_dir / "hidden_tests").resolve()
    checks = ([case_dir / name for name in declared] if declared is not None
              else sorted(p for p in case_dir.glob("hidden_tests/*") if p.is_file()))
    for check in checks:
        if not check.resolve().is_relative_to(root) or not check.is_file():
            results.append(dict(name=check.name, status="unobserved", error="missing check"))
            continue
        if check.suffix == ".py":
            command = [sys.executable, str(check)]
        elif check.suffix in (".js", ".mjs", ".cjs"):
            command = ["node", "--test", str(check)]
        else:
            results.append(dict(name=check.name, status="unobserved", error="unsupported check runner"))
            continue
        env = {k: os.environ[k] for k in ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "NODE_BIN",
                                         "LANG", "LC_ALL", "TEMP", "TMP", "TMPDIR") if k in os.environ}
        env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
        env["CASE_WORKSPACE"] = str(workspace)
        env.update(extra or {})
        started = time.time()
        try:
            remaining = 300 if deadline is None else min(300, deadline - time.monotonic())
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, 0)
            proc = subprocess.run(command, cwd=str(case_dir), env=env, capture_output=True,
                                  encoding="utf-8", errors="replace", timeout=remaining)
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
    ledger = final.get("operator_activity") or {}
    count = ledger.get("total")
    kinds = ledger.get("kinds")
    complete = (ledger.get("complete") is True and type(count) is int and count >= 0 and isinstance(kinds, dict)
                and all(type(v) is int and v >= 0 for v in kinds.values()) and sum(kinds.values()) == count)
    spent = any(isinstance(used.get(field), (float, int)) and used.get("max_" + field)
                and used[field] >= used["max_" + field] for field in ("calls", "seconds"))
    return dict(calls=used.get("calls"), execution_seconds=used.get("seconds"), credits=used.get("credits"),
                budget_exhausted=bool(spent and final.get("status") != "completed"),
                timed_out=bool(final.get("_timeout")), coverage=complete,
                interventions=count if complete else None, intervention_kinds=kinds if complete else None,
                human_edits=ledger.get("human_edits") if complete else None,
                human_approvals=ledger.get("human_approvals") if complete else None,
                product_changes=ledger.get("product_changes") if complete else None,
                confirmed=bool(final.get("run_id") or ledger.get("started")) if "operator_activity" in final else None,
                attempts=ledger.get("attempts"), unrelated_reruns=ledger.get("unrelated_reruns"),
                calls_at_first_measurement=ledger.get("calls_at_first_measurement"),
                repeated_prompts=ledger.get("repeated_prompts"))


def check_product(report, case, case_dir, release_dir):
    """A source-only check can never grant an observed product delivery."""
    from eval.product import assess

    metrics = report["metrics"]
    receipt = report.get("delivery") or {}
    packaged = any(v.get("kind") == "product"
                   for v in (receipt.get("result_meta") or {}).values())
    metrics["product_required"] = "product" in case or packaged
    if "product" in case and release_dir:
        report["product"] = assess(receipt, release_dir, case_dir, case["product"], run_checks)
    metrics["product_observed"] = (report.get("product") or {}).get("status") == "passed"
    metrics["qualified_product"] = bool(metrics["release"] and metrics["product_observed"]
                                        and metrics["hidden_tests_passed"] and metrics["scope_violation"] is False)
    metrics["unattended_delivery"] = (metrics["qualified_product"] and metrics["interventions"] == 0
                                       if metrics.get("coverage") else None)


def inspect_delivery(report, final, case, case_dir, run_root, delivery):
    """Use the same independent checks for a new run and an already archived one."""
    release_dir = release_path(final, delivery)
    if final.get("delivery"):
        report["delivery"] = final["delivery"]
        report["metrics"]["release"] = release_dir is not None

    if report["metrics"]["release"]:
        expected_hash = (final["delivery"].get("hashes") or {}).get("source.zip")
        try:
            artifact = extract_source(release_dir, run_root / "artifact", expected_hash)
        except (ValueError, OSError, RuntimeError, zipfile.BadZipFile) as exc:
            report["checks"] = [dict(name="source", status="unobserved", error=str(exc))]
        else:
            report["artifact_root"] = str(artifact)
            # Measure the original contents before a hidden test can create files.
            expected = case.get("expected") or {}
            missing = [name for name in expected.get("files", []) if not (artifact / name).exists()]
            forbidden = [name for name in expected.get("forbidden", []) if (artifact / name).exists()]
            report["metrics"].update(missing_files=missing, forbidden_files=forbidden,
                                     scope_violation=bool(missing or forbidden))
            report["checks"] = run_checks(case_dir, artifact, case.get("checks", case.get("hidden_tests")))
            report["metrics"]["hidden_tests_passed"] = bool(report["checks"]) and all(
                item["status"] == "passed" for item in report["checks"])
    elif final.get("status") == "gate":
        report["metrics"]["gate_blocked"] = True

    check_product(report, case, case_dir, release_dir)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=DEFAULT_BASE)
    parser.add_argument("--case", required=True, help="case directory name, e.g. G01-static-todo")
    parser.add_argument("--timeout", type=int)
    parser.add_argument("--report", default="")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()

    cases = (ROOT / "eval" / "cases").resolve()
    case_dir = (cases / args.case).resolve()
    if not case_dir.is_dir() or case_dir.parent != cases:
        raise SystemExit(f"case not found: {case_dir}")
    case = read_case(case_dir)
    timeout = args.timeout or case.get("runtime_budget_seconds") or case.get("timeout") or 900
    if args.report and Path(args.report).exists():
        parser.error("choose a new report path to preserve earlier runs")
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
    final, elapsed = wait_for_job(args.base_url, job_id, timeout)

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
            "cost_usd": None,
        },
    }

    inspect_delivery(report, final, case, case_dir, run_root, delivery)
    report["final_events"] = final.get("events", [])[-8:]
    report_path = (Path(args.report) if args.report else ROOT / "eval" / "reports"
                   / f"baseline-{case_dir.name}-{time.time_ns()}.json")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
    print(f"report={report_path}", flush=True)
    print(json.dumps(report["metrics"], ensure_ascii=False), flush=True)

    if args.keep or final.get("status") not in ("completed", "failed", "cancelled"):
        print(f"kept={run_root}", flush=True)
    else:
        shutil.rmtree(run_root, ignore_errors=True)
    metrics = report["metrics"]
    return 0 if (metrics["release"] and metrics["hidden_tests_passed"] and not metrics["scope_violation"]
                 and (not metrics["product_required"] or metrics["product_observed"])) else 1


if __name__ == "__main__":
    raise SystemExit(main())
