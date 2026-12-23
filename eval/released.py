"""Independently check a specific finished workbench job from a read-only backup.

Model calls and the workbench server are not used. Only supply trusted observers,
a trusted delivery, and the exact directory containing it.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from eval import runner
from se_agent.outcome import interventions


def result(backup, job_id):
    with closing(sqlite3.connect(backup.resolve(strict=True).as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        row = db.execute("SELECT payload FROM steward_jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            raise ValueError("job not found in this backup")
        job = json.loads(row[0])
        run = job.get("run_id")
        if job.get("id") != job_id or job.get("status") not in ("completed", "failed", "cancelled", "paused"):
            raise ValueError("select a single settled job")
        if run:
            row = db.execute("SELECT settings,calls,seconds FROM outcome_runs WHERE run=?", (run,)).fetchone()
            if not row or json.loads(row[0]).get("job") != job_id:
                raise ValueError("job and run differ")
            limits = json.loads(row[0])
            used = dict(calls=row[1], seconds=row[2])
        else:
            limits = job.get("settings", {})
            used = dict(calls=job.get("planning_calls"), seconds=job.get("planning_seconds"))
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        ledger = dict(complete=False)
        if {"outcome_coverage", "outcome_observation", "outcome_interventions", "outcome_observations"} <= tables:
            ledger = interventions.report(db, job_id, run, detail=True)
        receipt = job.get("delivery") or {}
        if receipt and (receipt.get("run_id") != run or receipt.get("project_id") != job.get("project_id")):
            raise ValueError("wrong release scope")
        usage = dict(used, max_calls=limits.get("max_calls"), max_seconds=limits.get("max_seconds"))
        return dict(job, resource_usage=usage, operator_activity=ledger)


def observe(backup, job_id, case_dir, delivery):
    final = result(backup, job_id)
    case = runner.read_case(case_dir)
    start, stop = final.get("created"), final.get("activity_at")
    elapsed = round(stop-start, 2) if start and stop and stop >= start else None
    report = dict(case=case.get("id"), title=case.get("title"), engine=final.get("execution_policy"),
                  job_id=job_id, status=final["status"], run_id=final.get("run_id"), stage=final.get("stage"),
                  elapsed_seconds=elapsed, checks=[], metrics=dict(
                      release=False, hidden_tests_passed=False, scope_violation=None, **runner.observed_metrics(final)))
    with TemporaryDirectory(prefix="archived-observation-") as temp:
        runner.inspect_delivery(report, final, case, case_dir, Path(temp), delivery)
        report.pop("artifact_root", None)
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--backup", required=True, type=Path)
    p.add_argument("--job", required=True)
    p.add_argument("--case-dir", required=True, type=Path)
    p.add_argument("--delivery-root", required=True, type=Path)
    p.add_argument("--report", required=True, type=Path)
    args = p.parse_args()
    if args.report.exists():
        p.error("choose a new report name")
    report = observe(args.backup, args.job, args.case_dir.resolve(strict=True), args.delivery_root.resolve(strict=True))
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with args.report.open("x", encoding="utf-8") as out:
        json.dump(report, out, ensure_ascii=False, indent=2)
    print(json.dumps(report["metrics"], ensure_ascii=False))
    return 0 if report["metrics"]["qualified_product"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
