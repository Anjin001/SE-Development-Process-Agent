"""SQLite persistence for v2 plans and runs (docs/接口契约-v2.md §3-§5).

One database serves both modules this member owns. This slice implements the
run lifecycle: the eight task states, lease-based claiming, worker reports,
human review, events and revisions. The memory tables ship as schema; their
service is the next slice.

Concurrency rules that matter here:
  * every externally visible state change bumps ``runs.revision`` once per
    transaction and appends its event in the same transaction;
  * renewing a lease touches only ``attempts.lease_until``;
  * an idempotent replay changes nothing;
  * tasks whose ``write_paths`` overlap never run at the same time, and the
    comparison is by path segment so ``app`` does not collide with ``app2``.
"""
import json
import hashlib
import re
import sqlite3

from .api_contract import service_units
from .arbitration import Arbitration, native_role_context
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .decision_readiness import require_ready_decisions
from .contracts import (Conflict, DomainError, InvalidOutput, InvalidReference, InvalidState,
                        NotFound, StaleAttempt, VersionConflict)
from .gitcheck import GIT_METADATA_TIMEOUT
from .plan_rules import overlaps, validate_plan
from .schedule import schedule_plan

SCHEMA = Path(__file__).with_name("schema.sql")

WAITING, READY, RUNNING = "waiting", "ready", "running"
REVIEW, DONE, FAILED = "review", "done", "failed"
INPUT_REQUIRED, BLOCKED = "input_required", "blocked"
OPEN_STATES = (WAITING, READY, BLOCKED, INPUT_REQUIRED)

_MISSING = object()


def utcnow():
    return datetime.now(timezone.utc).replace(microsecond=0)


def _stamp(moment):
    return moment.isoformat()


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _load(text, default):
    return default if text in (None, "") else json.loads(text)


class Store:
    def __init__(self, path=":memory:", now=None, verifier=None):
        self.now = now or utcnow
        self.verifier = verifier
        self.verifier_for = lambda project_id: self.verifier
        self._lock = threading.RLock()
        # The HTTP and dispatcher threads share the connection. Keep prepared
        # statements local to their cursors instead of reusing a shared cache.
        self.db = sqlite3.connect(str(path), isolation_level=None,
                                  check_same_thread=False, cached_statements=0)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA busy_timeout = 5000")
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript(SCHEMA.read_text(encoding="utf-8"))
        from .domain_memory import DomainMemory
        self.memory = DomainMemory(store=self)
        self.arbitration = Arbitration(self)
        from .outcome.board import Board
        self.board = Board(self)
        from .studio import SCHEMA as STUDIO_SCHEMA
        self.db.executescript(STUDIO_SCHEMA)
        self.runtime_memory = None

    def close(self):
        # Shutdown must not interrupt an SQLite transaction on a shared connection.
        # This is the same lock used across BEGIN, commit/rollback and nested writes.
        with self._lock:
            self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()

    @contextmanager
    def tx(self):
        with self._lock:
            nested = self.db.in_transaction
            if nested:
                import uuid
                point = "tx_" + uuid.uuid4().hex
                self.db.execute("SAVEPOINT " + point)
            else:
                self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
            except BaseException:
                if nested:
                    self.db.execute("ROLLBACK TO " + point)
                    self.db.execute("RELEASE " + point)
                else:
                    self.db.execute("ROLLBACK")
                raise
            self.db.execute("RELEASE " + point if nested else "COMMIT")

    # ---------- projects, specs ----------

    def create_project(self, project_id, stage="intake"):
        with self.tx() as db:
            db.execute("INSERT INTO projects(id, stage, created_at) VALUES (?,?,?)",
                       (project_id, stage, _stamp(self.now())))
        return {"id": project_id, "stage": stage}

    def save_spec(self, project_id, spec):
        """Persist a confirmed specification so plans can bind it."""
        with self.tx() as db:
            db.execute(
                "INSERT INTO specifications(project_id, version, id, status,"
                " requirement_version, selection, markdown, confirmed_by, confirmed_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (project_id, spec["version"], spec["id"], spec.get("status", "confirmed"),
                 spec.get("requirement_version"), spec.get("selection"),
                 spec.get("markdown", ""), spec.get("confirmed_by"), spec.get("confirmed_at")))
            for decision in spec.get("decisions", []):
                db.execute(
                    "INSERT INTO spec_decisions(project_id, spec_version, id, scope, choice,"
                    " reason, requirement_ids, draft_ids) VALUES (?,?,?,?,?,?,?,?)",
                    (project_id, spec["version"], decision["id"], decision.get("scope"),
                     decision.get("choice", ""), decision.get("reason"),
                     _dump(decision.get("requirement_ids", [])),
                     _dump(decision.get("draft_ids", []))))
            for item in spec.get("open_items", []):
                db.execute(
                    "INSERT INTO spec_open_items(project_id, spec_version, id, question,"
                    " blocking, requirement_ids, resolution) VALUES (?,?,?,?,?,?,?)",
                    (project_id, spec["version"], item["id"], item.get("question", ""),
                     1 if item.get("blocking", True) else 0,
                     _dump(item.get("requirement_ids", [])), item.get("resolution")))
            # Specification and memory handoff share this exact SQLite transaction.
            actor = spec.get("confirmed_by") or "__specification_service__"
            self.memory.join(project_id, actor, None)
            checkpoint = db.execute(
                "SELECT revision FROM dm_checkpoints WHERE project=? AND run=?",
                (project_id, "__specification__")).fetchone()
            self.memory.commit_stage(
                project_id, "__specification__", actor,
                "specification:" + str(spec["version"]),
                [dict(id=project_id + ":specification:" + str(spec["version"]),
                      kind="artifact", body=dict(spec), visibility="project")],
                dict(stage="integration", completed=[spec["version"]], pending=["planning"]),
                checkpoint["revision"] if checkpoint else 0)
        return spec

    def get_spec(self, project_id, version):
        row = self.db.execute("SELECT * FROM specifications WHERE project_id=? AND version=?",
                              (project_id, version)).fetchone()
        if row is None:
            raise NotFound("规格版本不存在", field="spec_ref", version=version)
        if row["status"] != "confirmed":
            raise InvalidState("规格尚未确认", version=version)
        return {"id": row["id"], "version": row["version"], "status": row["status"],
                "selection": row["selection"], "markdown": row["markdown"]}

    def open_items(self, project_id, spec_version, blocking_only=True):
        rows = self.db.execute(
            "SELECT id, blocking, resolution FROM spec_open_items"
            " WHERE project_id=? AND spec_version=?", (project_id, spec_version)).fetchall()
        return [row["id"] for row in rows
                if (not blocking_only or row["blocking"]) and not row["resolution"]]

    # ---------- plans ----------

    def create_plan(self, project_id, spec, base_commit, max_parallel, tasks,
                    plan_id=None):
        version = self._next_plan_version(project_id, plan_id)
        plan = {"id": plan_id or self._plan_id(project_id), "version": version,
                "spec_ref": {"id": spec["id"], "version": spec["version"]},
                "base_commit": base_commit, "max_parallel": max_parallel,
                "tasks": tasks}
        require_ready_decisions(spec)
        self._require_saved_rules(project_id, spec["version"])
        validate_plan(plan, self._spec_payload(project_id, spec))
        with self.tx() as db:
            self._insert_plan(db, project_id, plan)
        return plan

    def _insert_plan(self, db, project_id, plan):
        db.execute(
            "INSERT INTO plans(project_id, id, version, spec_id, spec_version,"
            " base_commit, max_parallel, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (project_id, plan["id"], plan["version"], plan["spec_ref"]["id"],
             plan["spec_ref"]["version"], plan["base_commit"], plan["max_parallel"],
             _stamp(self.now())))
        for position, task in enumerate(plan["tasks"]):
            db.execute(
                "INSERT INTO plan_tasks(project_id, plan_id, plan_version, position,"
                " id, title, phase, role, depends_on, write_paths, outputs,"
                " requirement_ids, decision_ids, open_item_ids, estimate_seconds,"
                " review_required, completion_condition)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (project_id, plan["id"], plan["version"], position, task["id"],
                 task["title"], task["phase"], task["role"],
                 _dump(task.get("depends_on", [])), _dump(task.get("write_paths", [])),
                 _dump(task.get("outputs", [])), _dump(task.get("requirement_ids", [])),
                 _dump(task.get("decision_ids", [])), _dump(task.get("open_item_ids", [])),
                 task.get("estimate_seconds"), 1 if task.get("review_required") else 0,
                 task["completion_condition"]))

    def get_plan(self, project_id, plan_id, version):
        row = self.db.execute("SELECT * FROM plans WHERE project_id=? AND id=? AND version=?",
                              (project_id, plan_id, version)).fetchone()
        if row is None:
            raise NotFound("计划版本不存在", field="plan_ref",
                           plan_id=plan_id, version=version)
        plan = {"id": row["id"], "version": row["version"],
                "spec_ref": {"id": row["spec_id"], "version": row["spec_version"]},
                "base_commit": row["base_commit"], "max_parallel": row["max_parallel"],
                "tasks": self.plan_tasks(project_id, plan_id, version)}
        return {"plan": plan, "schedule": schedule_plan(plan)}

    def latest_plan_version(self, project_id, plan_id):
        row = self.db.execute("SELECT MAX(version) AS version FROM plans"
                              " WHERE project_id=? AND id=?", (project_id, plan_id)).fetchone()
        if row["version"] is None:
            raise NotFound("计划不存在", field="plan_id", plan_id=plan_id)
        return row["version"]

    def patch_plan(self, project_id, plan_id, expected_version, max_parallel=None,
                   tasks=None):
        latest = self.latest_plan_version(project_id, plan_id)
        if expected_version != latest:
            raise VersionConflict(current_version=latest)
        current = self.get_plan(project_id, plan_id, latest)["plan"]
        updated = {**current, "version": latest + 1,
                   "max_parallel": current["max_parallel"] if max_parallel is None
                   else max_parallel,
                   "tasks": current["tasks"] if tasks is None else tasks}
        spec = self._spec_payload(project_id, dict(current["spec_ref"]))
        validate_plan(updated, spec)
        with self.tx() as db:
            self._insert_plan(db, project_id, updated)
        return self.get_plan(project_id, plan_id, updated["version"])

    def set_run_parallel(self, project_id, run_id, expected_version, max_parallel):
        """Revise only the active run's slot count. Existing leases finish normally."""
        if type(max_parallel) is not int or max_parallel < 1:
            raise InvalidReference("同时开发的任务数必须为正整数", field="max_parallel")
        with self.tx() as db:
            run = db.execute("SELECT * FROM runs WHERE id=? AND project_id=?",
                             (run_id, project_id)).fetchone()
            if not run:
                raise NotFound("运行不存在", run_id=run_id)
            if run["state"] != "active":
                raise InvalidState("本轮已结束", run_id=run_id)
            plan_id, version = run["plan_id"], run["plan_version"]
            if type(expected_version) is not int or version != expected_version:
                raise VersionConflict(current_version=version)
            old = self.get_plan(project_id, plan_id, version)["plan"]
            if old["max_parallel"] == max_parallel:
                return old
            latest = self.latest_plan_version(project_id, plan_id)
            if latest != version:
                raise VersionConflict(current_version=latest)
            # Keep the original task contracts intact, including branch outputs
            # whose actual paths are determined by the worker at delivery time.
            updated = dict(old, version=version + 1, max_parallel=max_parallel)
            self._insert_plan(db, project_id, updated)
            db.execute("INSERT INTO outcome_plans(project,plan,version,settings) "
                       "SELECT project,plan,?,settings FROM outcome_plans "
                       "WHERE project=? AND plan=? AND version=?",
                       (updated["version"], project_id, plan_id, version))
            db.execute("UPDATE runs SET plan_version=? WHERE id=?", (updated["version"], run_id))
            self._emit(db, run_id, "run.parallel_changed", payload={
                "before": old["max_parallel"], "max_parallel": max_parallel,
                "plan_id": plan_id, "previous_version": version, "version": updated["version"]})
            self._bump(db, run_id)
            return updated

    def _plan_id(self, project_id):
        total = self.db.execute("SELECT COUNT(DISTINCT id) AS n FROM plans WHERE project_id=?",
                                (project_id,)).fetchone()["n"]
        return "PLAN-%02d" % (total + 1)

    def _next_plan_version(self, project_id, plan_id):
        if plan_id is None:
            return 1
        row = self.db.execute("SELECT COALESCE(MAX(version), 0) AS last FROM plans"
                              " WHERE project_id=? AND id=?", (project_id, plan_id)).fetchone()
        return row["last"] + 1

    def _require_saved_rules(self, project_id, version):
        rows = self.db.execute(
            "SELECT id,scope,choice FROM spec_decisions WHERE project_id=? AND spec_version=?",
            (project_id, version)).fetchall()
        require_ready_decisions(dict(version=version, decisions=[dict(row) for row in rows]))

    def _spec_payload(self, project_id, spec):
        """The bound specification as validate_plan sees it."""
        if "decisions" in spec:
            return spec
        version = spec["version"]
        payload = {"id": spec["id"], "version": version,
                "decisions": [dict(row) for row in self.db.execute(
                    "SELECT id FROM spec_decisions WHERE project_id=? AND spec_version=?",
                    (project_id, version))],
                "open_items": [dict(row) for row in self.db.execute(
                    "SELECT id, blocking FROM spec_open_items"
                    " WHERE project_id=? AND spec_version=?", (project_id, version))]}
        requirements = [dict(row) for row in self.db.execute(
            "SELECT id FROM requirement_items WHERE project_id=?"
            " AND requirement_version=(SELECT requirement_version FROM specifications"
            " WHERE project_id=? AND version=?)", (project_id, project_id, version))]
        if requirements:
            payload["requirements"] = requirements
        return payload

    def plan_tasks(self, project_id, plan_id, version):
        rows = self.db.execute(
            "SELECT * FROM plan_tasks WHERE project_id=? AND plan_id=? AND plan_version=?"
            " ORDER BY position", (project_id, plan_id, version)).fetchall()
        return [{"id": row["id"], "title": row["title"], "phase": row["phase"],
                 "role": row["role"], "depends_on": _load(row["depends_on"], []),
                 "write_paths": _load(row["write_paths"], []),
                 "outputs": _load(row["outputs"], []),
                 "requirement_ids": _load(row["requirement_ids"], []),
                 "decision_ids": _load(row["decision_ids"], []),
                 "open_item_ids": _load(row["open_item_ids"], []),
                 "estimate_seconds": row["estimate_seconds"],
                 "review_required": bool(row["review_required"]),
                 "completion_condition": row["completion_condition"]} for row in rows]

    # ---------- runs ----------

    def create_run(self, project_id, plan_id, plan_version, mode="manual", *, revision_source=None, delivery_scope=None, product_version=None, git_workflow=False):
        # Keep the connection open from the first plan read to the response.
        # The inner transaction still commits before reading the snapshot.
        with self._lock:
            return self._create_run_locked(project_id, plan_id, plan_version, mode,
                                           revision_source, delivery_scope, product_version, git_workflow)

    def _create_run_locked(self, project_id, plan_id, plan_version, mode,
                           revision_source, delivery_scope, product_version, git_workflow):
        plan = self.db.execute("SELECT * FROM plans WHERE project_id=? AND id=? AND version=?",
                               (project_id, plan_id, plan_version)).fetchone()
        if plan is None:
            raise NotFound("计划版本不存在", field="plan_ref",
                           plan_id=plan_id, version=plan_version)
        active = self.db.execute("SELECT id FROM runs WHERE project_id=? AND state='active'",
                                 (project_id,)).fetchone()
        if active:
            raise InvalidState("同一项目已有活动运行", run_id=active["id"])
        self._require_saved_rules(project_id, plan["spec_version"])
        tasks = self.plan_tasks(project_id, plan_id, plan_version)
        pending = set(self.open_items(project_id, plan["spec_version"]))
        now = _stamp(self.now())
        with self.tx() as db:
            self._require_model_plan_review(db, project_id, plan)
            prior = self._revision_run(project_id, plan["base_commit"], revision_source)
            run_id = self._run_id(project_id)
            db.execute(
                "INSERT INTO runs(id, project_id, plan_id, plan_version, mode, dispatch,"
                " state, revision, started_at, latest_event_seq) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (run_id, project_id, plan_id, plan_version, mode, "active", "active",
                 1, now, 0))
            for task in tasks:
                missing = [item for item in task["open_item_ids"] if item in pending]
                db.execute(
                    "INSERT INTO run_tasks(run_id, task_id, state, blockers, missing_input_ids)"
                    " VALUES (?,?,?,?,?)", (run_id, task["id"], WAITING, "[]", _dump(missing)))
            outcome = self.board.start(db, run_id, plan)
            payload = {"plan_ref": {"id": plan_id, "version": plan_version}}
            if outcome:
                payload.update(policy=outcome["policy"], provider=outcome["provider"])
                db.execute("UPDATE outcome_runs SET calls=?, seconds=? WHERE run=?",
                           (outcome.get("planning_calls",0),outcome.get("planning_seconds",0),run_id))
            if prior:
                payload["revision_source"] = revision_source
            if git_workflow and plan["base_commit"]:
                payload["git_workflow"] = True
            if delivery_scope:
                payload["delivery_scope"] = delivery_scope
            if product_version:
                payload["product_version"] = product_version
            self._emit(db, run_id, "run.started", payload=payload)
            if prior and not outcome:
                self._inherit_approved_outputs(db, run_id, plan, prior, tasks, pending, now)
            self._recompute(db, run_id)
        return self.snapshot(run_id)

    @staticmethod
    def _require_model_plan_review(db, project_id, plan):
        # The same guarded transaction protects Studio, normal Workbench and
        # v2. Legacy/standalone Stores may not have loaded the steward table.
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='steward_jobs'").fetchone():
            return
        rows = db.execute(
            "SELECT payload FROM steward_jobs WHERE json_extract(payload,'$.project_id')=?"
            " AND (json_type(payload,'$.decomposition_gate')='object'"
            " OR json_type(payload,'$.decomposition_gate_history')='array')",(project_id,)).fetchall()
        spec_ref = {"id":plan["spec_id"],"version":plan["spec_version"]}
        def matches(candidate):
            return candidate.get("plan_id")==plan["id"] and candidate.get("spec_ref")==spec_ref
        active = []
        historic = False
        for row in rows:
            job=json.loads(row["payload"])
            if matches(job.get("decomposition_gate") or {}):
                active.append(job)
            historic |= any(matches(entry) for entry in job.get("decomposition_gate_history",[]))
        if not active and not historic:
            return
        ref = {"id":plan["id"], "version":plan["version"]}
        # The Workspace JSON is authoritative even before the next spec is
        # copied to the normalized tables by plan generation.
        review = (db.execute("SELECT payload FROM workspace_reviews WHERE id=?",(project_id,)).fetchone()
                  if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspace_reviews'").fetchone()
                  else None)
        versions = json.loads(review["payload"]).get("versions",[]) if review else []
        current = versions[-1] if versions else {}
        if (current.get("status")!="confirmed" or current.get("id")!=plan["spec_id"]
                or current.get("version")!=plan["spec_version"]):
            raise InvalidState("当前已另有更新或未确认规格，不能从旧计划开工。",
                               failure_code="DECOMPOSITION_REVIEW_REQUIRED")
        newest = db.execute("SELECT id,version FROM plans WHERE project_id=? AND id=? ORDER BY version DESC LIMIT 1",
                           (project_id, plan["id"])).fetchone()
        if (historic or not newest or dict(newest)!=ref or len(active)!=1 or active[0].get("reviewed_plan")!=ref
                or active[0]["decomposition_gate"].get("verified_plan")!=ref):
            raise InvalidState("当前仅有任务编排草稿，或计划已变更。请回主理流程复核当前工作流后再开工。",
                               failure_code="DECOMPOSITION_REVIEW_REQUIRED")

    def _revision_run(self, project_id, baseline, source):
        if not source or not baseline:
            return None
        verifier = self.verifier_for(project_id)
        if not verifier or not verifier.exists(baseline) or not verifier.exists(source["git_commit"]):
            return None
        if not verifier.is_ancestor(source["git_commit"], baseline):
            return None
        return self.db.execute(
            "SELECT * FROM runs WHERE id=? AND project_id=? AND state IN ('completed','stopped')",
            (source["run_id"], project_id)).fetchone()

    def _inherit_approved_outputs(self, db, run_id, plan, prior, tasks, pending, now):
        project_id = prior["project_id"]
        old_tasks = self.plan_tasks(project_id, prior["plan_id"], prior["plan_version"])
        previous = {task["id"]:task for task in old_tasks}
        old_plan = self.get_plan(project_id, prior["plan_id"], prior["plan_version"])["plan"]
        verifier = self.verifier_for(project_id)
        handoff = lambda items: (service_units(items), [(t["title"], t["outputs"]) for t in items])
        same_handoff = handoff(tasks) == handoff(old_tasks)
        completed = {row["task_id"] for row in db.execute(
            "SELECT task_id FROM run_tasks WHERE run_id=? AND state=?", (prior["id"], DONE))}
        candidates = {}
        for task in tasks:
            task_id = task["id"]
            if task_id not in completed or task["phase"] not in ("planning", "development"):
                continue
            if task["phase"] == "planning" and not same_handoff:
                continue
            old = previous[task_id]
            if dict(old, estimate_seconds=task["estimate_seconds"]) != task or pending.intersection(task["open_item_ids"]):
                continue
            if self._spec_context(project_id, old_plan["spec_ref"]["version"], old) != self._spec_context(
                    project_id, plan["spec_version"], task):
                continue
            outputs = {output["id"]:output for output in task["outputs"]}
            artifacts = self._approved_inputs(db, prior["id"], [task_id])
            if {item["output_id"] for item in artifacts} != outputs.keys():
                continue
            if not all((item["kind"] == "text" and item["content"] is not None) or (
                    item["kind"] == "git_commit" and item["commit_sha"] and
                    verifier.same_approved_paths(item["commit_sha"], plan["base_commit"],
                                                 [outputs[item["output_id"]]["path"], *item["changed_paths"]]))
                    for item in artifacts):
                continue
            candidates[task_id] = artifacts
        reused = set()
        while candidates:
            ready = [task["id"] for task in tasks if task["id"] in candidates and set(task["depends_on"]) <= reused]
            if not ready:
                break
            for task_id in ready:
                source_artifacts = candidates.pop(task_id)
                for item in source_artifacts:
                    db.execute(
                        "INSERT INTO artifacts(id,run_id,task_id,output_id,version,kind,origin,status,"
                        " commit_sha,changed_paths,content,created_at) VALUES (?,?,?,?,1,?,?,?,?,?,?,?)",
                        (f"ART-{run_id}-{task_id}-{item['output_id']}", run_id, task_id, item["output_id"],
                         item["kind"], "reused", "approved", item["commit_sha"], _dump(item["changed_paths"]),
                         item["content"], now))
                db.execute("UPDATE run_tasks SET state=? WHERE run_id=? AND task_id=?", (DONE, run_id, task_id))
                self._emit(db, run_id, "task.reused", task_id=task_id, payload={
                    "from_run":prior["id"], "note":f"沿用 {prior['id']} 的已批准产物",
                    "outputs":[{"id":item["id"], "version":item["version"]} for item in source_artifacts]})
                reused.add(task_id)

    def _run_id(self, project_id):
        total = self.db.execute("SELECT COUNT(*) AS n FROM runs").fetchone()["n"]
        return "RUN-%02d" % (total + 1)

    # ---------- state machine ----------

    def _task_map(self, db, run_id):
        run = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if run is None:
            raise NotFound("运行不存在", run_id=run_id)
        return run, {row["task_id"]: row for row in db.execute(
            "SELECT * FROM run_tasks WHERE run_id=? AND state!='retired'", (run_id,))}

    def _recompute(self, db, run_id):
        """Settle waiting/ready/blocked/input_required from predecessors."""
        run, rows = self._task_map(db, run_id)
        tasks = {task["id"]: task for task in
                 self.plan_tasks(run["project_id"], run["plan_id"], run["plan_version"])}
        changed = True
        while changed:
            changed = False
            for task_id, row in rows.items():
                if row["state"] not in OPEN_STATES:
                    continue
                state, blockers = self._settle(rows, tasks[task_id])
                missing = _load(row["missing_input_ids"], [])
                if state == READY and missing:
                    state, blockers = INPUT_REQUIRED, [
                        {"code": "MISSING_INPUT", "ref_id": item,
                         "message": "等待补充输入"} for item in missing]
                if state != row["state"] or _dump(blockers) != _dump(_load(row["blockers"], [])):
                    db.execute("UPDATE run_tasks SET state=?, blockers=? WHERE run_id=? AND task_id=?",
                               (state, _dump(blockers), run_id, task_id))
                    row = dict(row, state=state, blockers=_dump(blockers))
                    rows[task_id] = row
                    changed = True
        done = [row for row in rows.values() if row["state"] == DONE]
        if len(done) == len(rows):
            db.execute("UPDATE runs SET state='completed', ended_at=? WHERE id=?",
                       (_stamp(self.now()), run_id))
        self._refresh_findings(db, run_id, rows, tasks)

    def _refresh_findings(self, db, run_id, rows, tasks):
        """Rebuild the supervisor prompts; they are derived, never hand-edited."""
        found = []
        for task_id, row in rows.items():
            downstream = self._descendants(tasks, task_id)
            if row["state"] == FAILED:
                found.append(("TASK_FAILED", task_id, "execution", "error",
                              f"{task_id} 失败，下游等待重试", [f"task:{task_id}"],
                              [task_id] + downstream, "查看尝试记录后重试或退回重做"))
            elif row["state"] == BLOCKED:
                found.append(("TASK_BLOCKED", task_id, "execution", "warning",
                              f"{task_id} 因上游失败受阻", [f"task:{task_id}"],
                              [task_id], "先处理失败的上游任务"))
            elif row["state"] == REVIEW:
                found.append(("REVIEW_WAITING", task_id, "execution", "info",
                              f"{task_id} 等待人工审核，下游暂停", [f"task:{task_id}"],
                              [task_id] + downstream, "审阅产物并放行"))
            elif row["state"] == INPUT_REQUIRED:
                found.append(("INPUT_REQUIRED", task_id, "execution", "warning",
                              f"{task_id} 缺少输入：{'、'.join(_load(row['missing_input_ids'], []))}",
                              [f"task:{task_id}"], [task_id] + downstream,
                              "在任务详情补充缺项"))
        db.execute("DELETE FROM findings WHERE run_id=?", (run_id,))
        for code, ref_id, stage, severity, summary, evidence, affected, action in found:
            db.execute(
                "INSERT INTO findings(run_id, code, ref_id, stage, severity, summary,"
                " evidence_refs, affected_task_ids, suggested_action)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (run_id, code, ref_id, stage, severity, summary, _dump(evidence),
                 _dump(affected), action))

    def _descendants(self, tasks, task_id):
        children = {}
        for task in tasks.values():
            for dep in task["depends_on"]:
                children.setdefault(dep, []).append(task["id"])
        seen, queue = [], [task_id]
        while queue:
            current = queue.pop(0)
            for child in children.get(current, []):
                if child not in seen:
                    seen.append(child)
                    queue.append(child)
        return sorted(seen)

    def _settle(self, rows, task):
        """Failure first, then unfinished predecessors, then input."""
        deps = task["depends_on"]
        broken = [dep for dep in deps if rows[dep]["state"] in (FAILED, BLOCKED)]
        if broken:
            return BLOCKED, [{"code": "UPSTREAM_FAILED", "ref_id": broken[0],
                              "message": "上游任务失败"}]
        reviewing = [dep for dep in deps if rows[dep]["state"] == REVIEW]
        if reviewing:
            return WAITING, [{"code": "UPSTREAM_REVIEW", "ref_id": reviewing[0],
                              "message": "等待上游审核放行"}]
        unfinished = [dep for dep in deps
                      if rows[dep]["state"] in (WAITING, READY, RUNNING, INPUT_REQUIRED)]
        if unfinished:
            code = "UPSTREAM_RUNNING" if any(rows[dep]["state"] in (READY, RUNNING)
                                             for dep in unfinished) else "UPSTREAM_PENDING"
            return WAITING, [{"code": code, "ref_id": unfinished[0],
                              "message": "等待上游任务"}]
        return READY, []

    # ---------- dispatch ----------

    def step(self, run_id, *, single=False, task_id=None):
        """Manual mode: fix this batch as the queue that claim() consumes."""
        with self.tx() as db:
            run, rows = self._task_map(db, run_id)
            if run["mode"] != "manual":
                raise InvalidState("自动模式不需要单步", run_id=run_id)
            if run["state"] != "active" or run["dispatch"] != "active":
                raise InvalidState("当前不可派发", run_id=run_id)
            pending = [row["task_id"] for row in db.execute(
                "SELECT task_id FROM dispatch_queue WHERE run_id=? ORDER BY position",
                (run_id,))]
            if pending:
                raise InvalidState("上一批名单尚未领取完", pending=pending)
            tasks = {task["id"]: task for task in self.plan_tasks(
                run["project_id"], run["plan_id"], run["plan_version"])}
            if task_id is not None and (not isinstance(task_id, str) or task_id not in rows):
                raise NotFound("任务不存在", task_id=task_id)
            order = ([task_id] if task_id is not None else
                     sorted(t for t, row in rows.items() if row["state"] == READY))
            batch = self._admit(db, run, rows, tasks, order)
            if single:
                batch = batch[:1]
            if not batch:
                raise InvalidState("没有可派发的任务", run_id=run_id)
            for position, task_id in enumerate(batch):
                db.execute("INSERT INTO dispatch_queue(run_id, task_id, position)"
                           " VALUES (?,?,?)", (run_id, task_id, position))
            return batch

    def _admit(self, db, run, rows, tasks, order):
        """Slots and write-path contention decide which candidates may start."""
        plan = db.execute("SELECT max_parallel,base_commit FROM plans WHERE project_id=? AND id=?"
                          " AND version=?", (run["project_id"], run["plan_id"],
                                             run["plan_version"])).fetchone()
        running = [task_id for task_id, row in rows.items() if row["state"] == RUNNING]
        slots = plan["max_parallel"] - len(running)
        if slots <= 0:
            return []
        busy = [path for task_id in running for path in tasks[task_id]["write_paths"]]
        concurrent_branches = bool(plan["base_commit"])
        taken, batch = [], []
        for task_id in order:
            if len(batch) >= slots:
                break
            if rows[task_id]["state"] != READY:
                continue
            paths = tasks[task_id]["write_paths"]
            if not (concurrent_branches and tasks[task_id]["phase"] == "development") and any(
                    overlaps(left, right) for left in paths for right in busy + taken):
                continue
            taken.extend(paths)
            batch.append(task_id)
        return batch

    def claim(self, run_id, worker_id, lease_seconds=300, limit=None):
        """Hand out ready tasks: one attempt each, respecting slots and paths."""
        with self.tx() as db:
            run, rows = self._task_map(db, run_id)
            if run["state"] != "active" or run["dispatch"] != "active":
                return []
            plan = db.execute("SELECT * FROM plans WHERE project_id=? AND id=?"
                              " AND version=?", (run["project_id"], run["plan_id"],
                                                 run["plan_version"])).fetchone()
            tasks = {task["id"]: task for task in self.plan_tasks(
                run["project_id"], run["plan_id"], run["plan_version"])}
            queued = [row["task_id"] for row in db.execute(
                "SELECT task_id FROM dispatch_queue WHERE run_id=? ORDER BY position",
                (run_id,))]
            if run["mode"] == "manual" and not queued:
                return []                       # manual dispatch only follows step()
            order = queued or sorted(task_id for task_id, row in rows.items()
                                     if row["state"] == READY)
            if self.board.info(run_id):
                deciding = self.board.decision_scope(run_id, tasks)
                order = [key for key in order if key not in deciding and not self.board.hold(run_id, key)]
            batch = self._admit(db, run, rows, tasks, order)
            if limit is not None:
                batch = batch[:limit]
            for task_id in queued:
                if rows[task_id]["state"] != READY:      # stale entry, drop it
                    db.execute("DELETE FROM dispatch_queue WHERE run_id=? AND task_id=?",
                               (run_id, task_id))
            for task_id in batch:
                db.execute("DELETE FROM dispatch_queue WHERE run_id=? AND task_id=?",
                           (run_id, task_id))
            if not batch:
                return []
            now = self.now()
            requests = []
            for task_id in batch:
                number = self._next_attempt_number(db, run_id, task_id)
                attempt_id = f"{task_id}.{number}"
                if db.execute("SELECT 1 FROM attempts WHERE id=?", (attempt_id,)).fetchone():
                    attempt_id = f"{run_id}.{task_id}.{number}"
                inputs = self._approved_inputs(db, run_id, tasks[task_id]["depends_on"])
                db.execute(
                    "INSERT INTO attempts(id, run_id, task_id, number, state, worker_id,"
                    " lease_until, created_at, started_at, input_refs)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (attempt_id, run_id, task_id, number, "running", worker_id,
                     _stamp(now + timedelta(seconds=lease_seconds)),
                     _stamp(now), _stamp(now), _dump([
                         {key: item[key] for key in ("id", "version", "commit_sha", "task_id", "output_id")} for item in inputs])))
                db.execute("UPDATE run_tasks SET state=?, blockers='[]' WHERE run_id=? AND task_id=?",
                           (RUNNING, run_id, task_id))
                request = self._worker_request(db, run, plan, tasks[task_id],attempt_id,inputs)
                self._emit(db, run_id, "task.dispatched", task_id=task_id, attempt_id=attempt_id,
                           payload={"contract_version":max(
                               (item["version"] for item in request["contract_amendments"]), default=1)})
                requests.append(request)
            self._bump(db, run_id)
            return requests

    def _worker_request(self, db, run, plan, task, attempt_id, inputs):
        """The WorkerRequest shape from docs/接口契约-v2.md §5."""
        supplied = {row["item_id"]: row["value"] for row in db.execute(
            "SELECT item_id, value FROM input_submissions WHERE run_id=? AND task_id=?",
            (run["id"], task["id"]))}
        feedback = self._repair_history(db, run["id"], task["id"], attempt_id, for_worker=True)
        retry_note = db.execute(
            "SELECT seq,payload FROM events WHERE run_id=? AND task_id=? AND type='task.retry_requested'"
            " AND json_extract(payload,'$.note')<>'' AND seq>COALESCE((SELECT MAX(seq) FROM events"
            " WHERE run_id=? AND task_id=? AND type='artifact.approved'),0) ORDER BY seq DESC LIMIT 1",
            (run["id"], task["id"], run["id"], task["id"])).fetchone()
        if retry_note:
            payload = _load(retry_note["payload"], {})
            note = payload["note"]
            if payload.get("repair_paths"):
                feedback["repair_paths"] = payload["repair_paths"]
            feedback["retry_feedback"] = (feedback["retry_feedback"] + "\n待复验的修复要求：" + note).strip()
            feedback["repair_note_event"] = retry_note["seq"]
        policy = self.board.info(run["id"])
        if policy:
            return dict(project_id=run["project_id"],run_id=run["id"],attempt_id=attempt_id,task=task,
                        outcome=policy,inputs=inputs,git_workflow=True,base_commit=plan["base_commit"],
                        spec_context=self._spec_context(run["project_id"],plan["spec_version"],task),
                        spec_ref={"id":plan["spec_id"],"version":plan["spec_version"]},
                        **feedback,**self.arbitration.context(run["id"],task["id"]))
        candidate = self._revalidation_candidate(db, run["id"], task, attempt_id, inputs)
        rework = self._pending_upstream_rework(db, run["id"], task["id"])
        handoff = ""
        units = []
        future = self.plan_tasks(run["project_id"],plan["id"],plan["version"])
        # Text artifacts may omit path. Normalize only this freshly decoded
        # handoff view; do not mutate the stored plan or invent a file reference.
        for item in future:
            for output in item["outputs"]:
                if output["kind"] == "text":
                    output.setdefault("path", None)
        input_paths = {(item["id"], output["id"]):output["path"]
                       for item in future if item["id"] in task["depends_on"]
                       for output in item["outputs"] if output["path"]}
        regression = []
        verification_tests = []
        if task["phase"] in ("integration","verification"):
            from .candidate_checks import test_paths
            verification_tests = test_paths(output for item in future if item["phase"] == "verification"
                                            for output in item["outputs"] if output["kind"] == "git_commit")
            by_id = {item["id"]:item for item in future}
            ancestors = set()
            remaining = list(task["depends_on"])
            while remaining:
                id_ = remaining.pop()
                if id_ not in ancestors:
                    ancestors.add(id_)
                    remaining.extend(by_id[id_]["depends_on"])
            regression = test_paths([output for item in future if item["id"] in ancestors
                                     for output in item["outputs"] if output["kind"] == "git_commit"])
        if task["phase"] == "planning":
            units = service_units(future)
            handoff = "\n".join(t["title"]+" → "+", ".join(o["path"] or "" for o in t["outputs"])
                                for t in future if t["phase"] != "planning")
        started = db.execute("SELECT payload FROM events WHERE run_id=? AND type='run.started'", (run["id"],)).fetchone()
        baseline = _load(started["payload"], {}) if started else {}
        revision = baseline.get("revision_source")
        if revision and task["phase"] in ("integration","verification"):
            previous = db.execute("SELECT plan_id,plan_version FROM runs WHERE id=? AND project_id=?",
                                  (revision["run_id"],run["project_id"])).fetchone()
            if previous:
                inherited = self.plan_tasks(run["project_id"],previous["plan_id"],previous["plan_version"])
                if task["phase"] == "verification":
                    prior_tests = test_paths(output for item in inherited for output in item["outputs"]
                                             if output["kind"] == "git_commit")
                    regression = list(dict.fromkeys([*regression,*prior_tests]))
                verification_tests.extend(test_paths(
                    output for item in inherited if item["phase"] == "verification" for output in item["outputs"]
                    if output["kind"] == "git_commit"))
        spec_context = self._spec_context(run["project_id"],plan["spec_version"],task)
        delivery = baseline.get("delivery_scope")
        if delivery:
            spec_context["requirements"] = [dict(item,text=delivery["items"][item["id"]])
                for item in spec_context["requirements"] if item["id"] in delivery["items"]]
        acceptance_evidence = []
        if task.get("phase") == "documentation":
            upstream = {}
            for item in inputs:
                upstream.setdefault(item["task_id"], {})[item["output_id"]] = item["version"]
            for owner, versions in upstream.items():
                for check in self.validation_checks(run["id"], owner, versions):
                    if check["status"] == "passed" and check.get("exit_code") == 0:
                        acceptance_evidence.append({"task_id":owner,"kind":check["kind"],"path":check["path"],
                            "command":check.get("command"),"image":check.get("image"),"summary":check.get("detail","")[-450:]})
        coordination = self.arbitration.context(run["id"], task["id"], include_native_notes=True)
        role_context = native_role_context(
            {"project_id":run["project_id"], "run_id":run["id"], "task_id":task["id"], "attempt_id":attempt_id,
             "plan_ref":{"id":plan["id"], "version":plan["version"]},
             "spec_ref":{"id":plan["spec_id"], "version":plan["spec_version"]}},
            task, coordination, inputs)
        coordination.pop("native_direct_notes", None)
        return {"project_id": run["project_id"], "run_id": run["id"],
                "attempt_id": attempt_id, "task": task, **feedback,
                **({"acceptance_evidence":acceptance_evidence[:12]} if acceptance_evidence else {}),
                **coordination, **({"native_role_context":role_context} if role_context else {}),
                "other_source_owners":{o["path"]:t["id"] for t in future if t["id"] != task["id"]
                                       for o in t["outputs"] if (o.get("path") or "").endswith(".py")},
                "regression_test_paths": regression,
                "verification_test_paths": list(dict.fromkeys(verification_tests)),
                "git_workflow": baseline.get("git_workflow", False),
                **({"revision_source":revision} if revision else {}),
                **({"revalidate_source": candidate} if candidate else {}),
                **({"upstream_rework": rework} if rework else {}),
                "handoff_package":handoff[:10000],"handoff_units":units,
                "spec_ref": {"id": plan["spec_id"], "version": plan["spec_version"]},
                "spec_context":spec_context,
                **({"delivery_path":delivery["path"]} if delivery else {}),
                "base_commit": plan["base_commit"],
                "workspace_id": f"{run['id']}/{task['id']}",
                "inputs": [{**artifact, "path":input_paths[(artifact["task_id"], artifact["output_id"])]}
                           if (artifact["task_id"], artifact["output_id"]) in input_paths else artifact
                           for artifact in inputs],
                "supplied_inputs": supplied}

    @staticmethod
    def _repair_history(db, run_id, task_id, current_id, *, for_worker=False):
        """Tie each failure to its own attempt; an intervening approval ends a streak."""
        from .execution_context import resumable_error
        from .outcome.protocol import retry_excerpt
        result = {"retry_feedback": ""}
        count = 0
        fingerprint = None
        cli_failure = None
        for attempt in db.execute(
                "SELECT id,state,error FROM attempts WHERE run_id=? AND task_id=? AND id<>?"
                " ORDER BY number DESC", (run_id, task_id, current_id)):
            if attempt["state"] == "failed":
                error = _load(attempt["error"], {})
                if resumable_error(error):
                    continue
                details = error.get("details") or {}
                if (for_worker and error.get("code") == "OUTPUT_INVALID"
                        and details.get("environment_blocked") is True
                        and details.get("reason") == GIT_METADATA_TIMEOUT
                        and db.execute("SELECT 1 FROM events WHERE run_id=? AND attempt_id=?"
                                       " AND type='task.failed' AND payload=?",
                                       (run_id, attempt["id"], attempt["error"])).fetchone()):
                    # Only the verifier stores the full matching event. A failed
                    # report from a worker must not erase its own repair evidence.
                    continue
                feedback = error.get("message") or _dump(error.get("problems") or error)
                # A transport failure has no test verdict. Keep the preceding
                # evidence for the same task, up to its last approved attempt.
                if not count and details.get("path") == "Agent":
                    cli_failure = cli_failure or str(feedback)[:400]
                    continue
                identity = [error.get("code"), details.get("check_id"), details.get("path")]
            elif attempt["state"] == "succeeded":
                review = db.execute(
                    "SELECT r.note FROM review_records r JOIN json_each(r.expected_versions) v"
                    " JOIN artifacts a ON a.output_id=v.key AND a.version=v.value AND a.run_id=r.run_id"
                    " AND a.task_id=r.task_id WHERE a.attempt_id=? AND a.status='rejected'"
                    " AND r.decision='reject' ORDER BY r.id DESC LIMIT 1", (attempt["id"],)).fetchone()
                if not review:
                    break
                feedback, identity = review["note"], ["review"]
            else:
                break
            normalized = str(feedback).partition("。日志目录：")[0]
            summary, location, stack = normalized.partition("。源码位置：")
            if location and re.search(r"(?:Error|Exception):", summary):
                # A different launcher or inserted line can change the printed stack,
                # even when the leaf function and exception are exactly the same.
                leaf = stack.partition("。")[0].rsplit(" → ", 1)[-1]
                undefined = re.search(
                    r"(?:UnboundLocalError: cannot access local variable '([^']+)' where it is not associated with a value"
                    r"|NameError: name '([^']+)' is not defined)", summary)
                if undefined:
                    summary = summary[:undefined.start()] + "UndefinedName: " + (undefined[1] or undefined[2])
                normalized = summary + location + re.sub(r":\d+(?=\s|$)", ":#", leaf)
            normalized = re.sub(r"\b[0-9a-f]{40,64}\b|(?<=line )\d+|(?<=第)\s*\d+(?=\s*行)",
                                "#", normalized, flags=re.I)
            key = hashlib.sha256(_dump([identity, " ".join(normalized.split())]).encode()).hexdigest()
            if fingerprint is not None and key != fingerprint:
                break
            if not count:
                diagnostic = str(feedback)
                result["retry_feedback"] = retry_excerpt(diagnostic)
                fingerprint = key
            count += 1
        if cli_failure:
            result["retry_feedback"] = cli_failure + (
                "\n最近一次有效的失败证据（请重新验证）：\n" + result["retry_feedback"] if count else "")
        if count >= 2:
            result["repair_context"] = {"fingerprint": fingerprint, "consecutive_failures": count,
                                        "feedback": result["retry_feedback"]}
        if count:
            # Preserve the latest rejected source across a subsequent failed local check.
            rows = db.execute(
                "SELECT output_id,commit_sha FROM artifacts a WHERE run_id=? AND task_id=?"
                " AND status='rejected' AND commit_sha IS NOT NULL"
                " AND version=(SELECT MAX(version) FROM artifacts WHERE id=a.id)",
                (run_id, task_id))
            commits = {row["output_id"]: row["commit_sha"] for row in rows}
            if commits:
                result["repair_commits"] = commits
        return result

    def repeated_repair(self, run_id, task_id, *, exclude_attempt=None):
        with self._lock:
            return self._repair_history(self.db, run_id, task_id, exclude_attempt or "").get("repair_context", {})

    @staticmethod
    def _revalidation_candidate(db, run_id, task, attempt_id, inputs):
        # Once claimed, fall back to ordinary repair if that candidate fails fresh checks.
        event = db.execute(
            "SELECT payload FROM events WHERE run_id=? AND task_id=? AND type='task.revalidation_requested'"
            " AND seq>COALESCE((SELECT MAX(seq) FROM events WHERE run_id=? AND task_id=?"
            " AND type='task.dispatched' AND attempt_id<>?),0) ORDER BY seq DESC LIMIT 1",
            (run_id, task["id"], run_id, task["id"], attempt_id)).fetchone()
        if not event:
            return None
        payload = _load(event["payload"], {})
        previous = db.execute("SELECT checkout_commit,input_refs FROM attempts WHERE id=? AND run_id=?"
                              " AND task_id=? AND state='succeeded'",
                              (payload["attempt_id"], run_id, task["id"])).fetchone()
        if not previous or not previous["checkout_commit"]:
            return None
        # Git trees account for the contents of Git inputs, including transitive deps.
        # Text inputs live in SQLite, so their exact versions must agree independently.
        def text_refs(refs):
            return sorted((ref["id"], ref["version"]) for ref in refs if not ref.get("commit_sha"))
        if text_refs(_load(previous["input_refs"], [])) != text_refs(inputs):
            return None
        return {**payload, "checkout": previous["checkout_commit"]}

    @staticmethod
    def _pending_upstream_rework(db, run_id, task_id):
        # An execution failure or a later review rejection must not replace runtime evidence.
        row = db.execute(
            "SELECT payload FROM events WHERE run_id=? AND task_id=? AND type='artifact.rejected'"
            " AND (json_type(payload, '$.verification_task_id') IS NOT NULL"
            " OR json_type(payload, '$.integration_task_id') IS NOT NULL"
            " OR json_type(payload, '$.development_task_id') IS NOT NULL)"
            " AND seq > COALESCE((SELECT MAX(seq) FROM events WHERE run_id=? AND task_id=?"
            " AND type='artifact.approved'), 0) ORDER BY seq DESC LIMIT 1",
            (run_id, task_id, run_id, task_id)).fetchone()
        if row is None:
            return None
        payload = _load(row["payload"], {})
        versions = payload.get("versions", {})
        commits = {}
        for output_id, version in versions.items():
            artifact = db.execute(
                "SELECT commit_sha FROM artifacts WHERE run_id=? AND task_id=? AND output_id=? AND version=?",
                (run_id, task_id, output_id, version)).fetchone()
            if artifact and artifact["commit_sha"]:
                commits[output_id] = artifact["commit_sha"]
        return {"feedback":payload["note"],"commits":commits,
                **({"repair_paths":payload["repair_paths"]} if payload.get("repair_paths") else {})}

    def _spec_context(self, project_id, spec_version, task):
        spec = self.db.execute("SELECT requirement_version, markdown FROM specifications"
                               " WHERE project_id=? AND version=?", (project_id, spec_version)).fetchone()
        decisions = [dict(row) for row in self.db.execute(
            "SELECT id, scope, choice, reason FROM spec_decisions"
            " WHERE project_id=? AND spec_version=?", (project_id, spec_version))]
        open_items = [dict(row) for row in self.db.execute(
            "SELECT id, question, blocking, resolution FROM spec_open_items"
            " WHERE project_id=? AND spec_version=?", (project_id, spec_version))]
        wanted_requirements = set(task.get("requirement_ids", []))
        wanted_decisions = set(task.get("decision_ids", []))
        wanted_items = set(task.get("open_item_ids", []))
        requirements = [dict(row) for row in self.db.execute(
            "SELECT id, title, text FROM requirement_items WHERE project_id=?"
            " AND requirement_version=(SELECT requirement_version FROM specifications"
            " WHERE project_id=? AND version=?)", (project_id, project_id, spec_version))
            if row["id"] in wanted_requirements]
        notes = spec["markdown"].partition("\n\n## 人工补充说明\n\n")[2] if spec else ""
        return {"requirements": requirements, "notes": notes,
                "requirement_version": spec["requirement_version"] if spec else None,
                "decisions": [item for item in decisions if item["id"] in wanted_decisions],
                "open_items": [item for item in open_items if item["id"] in wanted_items]}

    def _next_attempt_number(self, db, run_id, task_id):
        row = db.execute("SELECT COALESCE(MAX(number), 0) AS last FROM attempts"
                         " WHERE run_id=? AND task_id=?", (run_id, task_id)).fetchone()
        return row["last"] + 1

    def _approved_inputs(self, db, run_id, deps):
        inputs = []
        for task_id in deps:
            rows = db.execute(
                "SELECT a.* FROM artifacts a WHERE a.run_id=? AND a.task_id=? AND a.status='approved'"
                " AND a.version=(SELECT MAX(b.version) FROM artifacts b WHERE b.run_id=a.run_id"
                " AND b.task_id=a.task_id AND b.output_id=a.output_id AND b.status='approved')"
                " ORDER BY a.output_id", (run_id, task_id)).fetchall()
            for row in rows:
                artifact = dict(row)
                artifact["changed_paths"] = _load(row["changed_paths"], [])
                inputs.append(artifact)
        return inputs

    def renew(self, run_id, attempt_id, worker_id, lease_seconds=300):
        with self.tx() as db:
            attempt = db.execute("SELECT * FROM attempts WHERE run_id=? AND id=?",
                                 (run_id, attempt_id)).fetchone()
            if attempt is None or attempt["state"] != "running" or attempt["worker_id"] != worker_id:
                raise StaleAttempt(current_attempt_id=self._current_attempt(db, run_id,
                                                                            attempt["task_id"]
                                                                            if attempt else None))
            lease = _stamp(self.now() + timedelta(seconds=lease_seconds))
            db.execute("UPDATE attempts SET lease_until=? WHERE id=?", (lease, attempt_id))
            return lease

    # ---------- reports ----------

    def report(self, run_id, attempt_id, worker_id, status, artifacts=None, error=None,
               provider=None, model=None, usage=None, checkout_commit=None, validation_checks=None):
        # Keep shutdown out until the response is built. Only the inner tx
        # owns the commit: runtime memory still observes a committed report.
        with self._lock:
            return self._report_locked(run_id, attempt_id, worker_id, status, artifacts, error,
                                       provider, model, usage, checkout_commit, validation_checks)

    def _report_locked(self, run_id, attempt_id, worker_id, status, artifacts, error,
                       provider, model, usage, checkout_commit, validation_checks):
        if status not in ("succeeded", "failed", "input_required"):
            raise InvalidReference("回报状态无效", field="status", status=status)
        if validation_checks is not None and (
                not isinstance(validation_checks, list) or any(not isinstance(check, dict)
                    or check.get("status") not in ("passed", "failed", "blocked", "not_run")
                    or not isinstance(check.get("check_id"), str) or not check["check_id"].strip()
                    for check in validation_checks)):
            raise InvalidOutput("实测记录缺少检查编号或有效状态", field="validation_checks")
        payload_hash = _dump({"status": status, "artifacts": artifacts or [], "error": error or {},
                              **({"validation_checks": validation_checks} if validation_checks is not None else {})})
        expired, stale_id = False, None
        with self.tx() as db:
            run, rows = self._task_map(db, run_id)
            attempt = db.execute("SELECT * FROM attempts WHERE run_id=? AND id=?",
                                 (run_id, attempt_id)).fetchone()
            if attempt is None:
                raise StaleAttempt(current_attempt_id=self._current_attempt(db, run_id, None))
            if attempt["report_hash"] == payload_hash:
                return self.snapshot(run_id)           # idempotent replay
            if attempt["state"] != "running" or attempt["worker_id"] != worker_id:
                raise StaleAttempt(current_attempt_id=self._current_attempt(
                    db, run_id, attempt["task_id"]))
            if attempt["lease_until"] and attempt["lease_until"] < _stamp(self.now()):
                self._timeout(db, run_id, attempt)
                self._bump(db, run_id)
                expired = True
                stale_id = self._current_attempt(db, run_id, attempt["task_id"])
            else:
                task_id = attempt["task_id"]
                task = next(item for item in self.plan_tasks(
                    run["project_id"], run["plan_id"], run["plan_version"])
                    if item["id"] == task_id)
                now = _stamp(self.now())
                outcome = self.board.info(run_id)
                if outcome and status=="succeeded":
                    from .outcome.evidence import check_report
                    problem = check_report(self,run,task,attempt,artifacts,validation_checks,checkout_commit)
                    if problem:
                        status, error = "failed", problem
                if status == "succeeded":
                    dispatched = db.execute("SELECT seq FROM events WHERE run_id=? AND attempt_id=?"
                                            " AND type='task.dispatched'", (run_id,attempt_id)).fetchone()
                    changes = self.arbitration.context(run_id,task_id)["contract_amendments"]
                    if dispatched and any(change["seq"] > dispatched["seq"] for change in changes):
                        status = "failed"
                        error = {"code":"CONTRACT_UPDATED","message":"执行期间收到新契约，请按最新约定核对本节点交付。",
                                 "details":{"contract_version":changes[-1]["version"]}}
                if status == "succeeded":
                    baseline = db.execute("SELECT base_commit FROM plans WHERE project_id=? AND id=? AND version=?",
                                          (run["project_id"], run["plan_id"], run["plan_version"])).fetchone()["base_commit"]
                    problems = self._check_git(run["project_id"], task, attempt, artifacts or [],
                                               baseline, checkout_commit, outcome=bool(outcome))
                    if problems:
                        failure = {"code": "OUTPUT_INVALID", "problems": problems}
                        # A timeout alone cannot tell us the submitted code is wrong.
                        # Keep ordinary validation failures when the batch is mixed.
                        if all(p["details"].get("reason") == GIT_METADATA_TIMEOUT for p in problems):
                            failure["details"] = {"environment_blocked": True,
                                                  "reason": GIT_METADATA_TIMEOUT}
                        db.execute("UPDATE attempts SET state='failed', ended_at=?,"
                                   " error=?, report_hash=? WHERE id=?",
                                   (now, _dump(failure), payload_hash, attempt_id))
                        db.execute("UPDATE run_tasks SET state=? WHERE run_id=?"
                                   " AND task_id=?", (FAILED, run_id, task_id))
                        self._emit(db, run_id, "task.failed", task_id=task_id,
                                   attempt_id=attempt_id, payload=failure)
                    else:
                        self._accept(db, run_id, task, attempt, artifacts or [], now,
                                     payload_hash)
                elif status == "failed":
                    db.execute("UPDATE attempts SET state='failed', ended_at=?, error=?,"
                               " report_hash=? WHERE id=?",
                               (now, _dump(error or {}), payload_hash, attempt_id))
                    db.execute("UPDATE run_tasks SET state=? WHERE run_id=? AND task_id=?",
                               (FAILED, run_id, task_id))
                    self._emit(db, run_id, "task.failed", task_id=task_id,
                               attempt_id=attempt_id,
                               payload={"code": (error or {}).get("code",
                                                                  "EXECUTION_FAILED")})
                else:
                    missing = list((error or {}).get("details", {}).get("item_ids", []))
                    db.execute("UPDATE attempts SET state='input_required', ended_at=?,"
                               " error=?, report_hash=? WHERE id=?",
                               (now, _dump(error or {}), payload_hash, attempt_id))
                    db.execute(
                        "UPDATE run_tasks SET state=?, missing_input_ids=?, blockers=?"
                        " WHERE run_id=? AND task_id=?",
                        (INPUT_REQUIRED, _dump(missing),
                         _dump([{"code": "MISSING_INPUT", "ref_id": item,
                                 "message": "等待补充输入"} for item in missing]),
                         run_id, task_id))
                db.execute("UPDATE attempts SET provider=?, model=?, usage=?,"
                           " checkout_commit=COALESCE(?,checkout_commit) WHERE id=?",
                           (provider, model, _dump(usage) if usage else None,
                            checkout_commit, attempt_id))
                if validation_checks is not None:
                    db.execute("INSERT INTO attempt_validation(attempt_id, checks) VALUES(?,?)",
                               (attempt_id, _dump(validation_checks)))
                    # Live attempts publish checks as they finish, including pre-repair failures.
                    for check in ([] if self.board.streamed_checks(attempt_id) else validation_checks):
                        self._emit(db,run_id,"worker.check_finished",task_id,attempt_id,
                                   {key:check[key] for key in ("kind","path","status","exit_code","command","detail")
                                    if key in check})
                if outcome:
                    state = db.execute("SELECT state FROM attempts WHERE id=?", (attempt_id,)).fetchone()["state"]
                    self.board.settle(db,run_id,task_id,attempt_id,state=="succeeded")
                self._recompute(db, run_id)
                self._bump(db, run_id)
        if expired:
            raise StaleAttempt(current_attempt_id=stale_id)
        if self.runtime_memory and validation_checks:
            self.runtime_memory.observe_attempt(attempt_id)
        return self.snapshot(run_id)

    def _check_git(self, project_id, task, attempt, artifacts, baseline, reported_checkout=None, *, outcome=False):
        """Reject a commit the plan cannot account for (§5 verification)."""
        verifier = self.verifier_for(project_id) if baseline or self.verifier else None
        if verifier is None:
            return []
        kinds = {output["id"]: output["kind"] for output in task["outputs"]}
        commits = [item for item in artifacts
                   if kinds.get(item.get("output_id")) == "git_commit"]
        if not commits:
            return []
        required = [ref.get("commit_sha") for ref in _load(attempt["input_refs"], [])
                    if ref.get("commit_sha")]
        checkout = reported_checkout or attempt["checkout_commit"] or baseline
        if reported_checkout and baseline:
            try:
                verifier.verify_checkout(reported_checkout,baseline,required)
            except DomainError as exc:
                return [{"message":exc.message,"details":exc.details}]
        # Outcome workers own a whole branch. Compare a record of what was tested
        # with the commit, without converting the record into permissions.
        allowed = []
        if not outcome:
            scope = self.db.execute(
                "SELECT payload FROM events WHERE run_id=? AND attempt_id=? AND type='worker.repair_scope'"
                " ORDER BY seq DESC LIMIT 1", (attempt["run_id"], attempt["id"])).fetchone()
            additions = _load(scope["payload"], {}).get("paths", []) if scope else []
            allowed = [*task["write_paths"], *additions]
        problems = []
        for item in {commit.get("commit_sha"):commit for commit in commits}.values():
            try:
                sha = item.get("commit_sha")
                verifier.verify(commit_sha=sha, checkout_commit=checkout,
                                required_shas=required, allowed_paths=allowed)
                if outcome:
                    actual = set(verifier.changed_paths(sha, checkout))
                    recorded = set(item.get("changed_paths") or [])
                    if recorded != actual:
                        problems.append({"message": "实测变更清单与提交不一致，需要核对并复验",
                                         "details": {"field": "changed_paths",
                                                     "paths": sorted(actual ^ recorded)}})
            except DomainError as exc:
                problems.append({"message": exc.message, "details": exc.details})
        return problems

    def submit(self, run_id, result, worker_id):
        """Route a WorkerResult dict (contract §5) through report()."""
        if not isinstance(result, dict) or not result.get("attempt_id"):
            raise InvalidReference("回报缺少尝试编号", field="attempt_id")
        return self.report(run_id, result["attempt_id"], worker_id,
                           result.get("status", "failed"),
                           result.get("artifacts") or [],
                           result.get("error"),
                           provider=result.get("provider"),
                           model=result.get("model"),
                           usage=result.get("usage"),
                           checkout_commit=result.get("checkout_commit"),
                           validation_checks=result.get("validation_checks"))

    def validation_checks(self, run_id, task_id, versions):
        """Only a check against the submitted Git commit can support that version's review."""
        if not versions:
            return []
        with self._lock:
            rows = self.db.execute(
                "SELECT a.output_id,a.version,a.commit_sha,v.checks FROM artifacts a"
                " JOIN attempts t ON t.id=a.attempt_id JOIN attempt_validation v ON v.attempt_id=t.id"
                " JOIN json_each(?) ref ON ref.key=a.output_id AND ref.value=a.version"
                " WHERE a.run_id=? AND a.task_id=? AND a.origin='agent' AND t.state='succeeded'"
                " AND a.status IN ('approved','draft')",
                (_dump(versions), run_id, task_id)).fetchall()
            if len(rows) != len(versions):
                return []
            checks = {}
            for row in rows:
                for check in _load(row["checks"], []):
                    if row["commit_sha"] and check.get("commit_sha") == row["commit_sha"]:
                        checks[_dump(check)] = check
            return list(checks.values())

    def _accept(self, db, run_id, task, attempt, artifacts, now, report_hash):
        task_id = task["id"]
        outputs = {output["id"]: output for output in task["outputs"]}
        unknown = [item.get("output_id") for item in artifacts
                   if item.get("output_id") not in outputs]
        if unknown:
            raise InvalidOutput("回报了未声明的输出", field="artifacts", unknown=unknown)
        missing = [output_id for output_id in outputs
                   if output_id not in {item.get("output_id") for item in artifacts}]
        if missing:
            raise InvalidOutput("成功回报缺少输出", field="artifacts", missing=missing)
        db.execute("UPDATE attempts SET state='succeeded', ended_at=?, report_hash=?,"
                   " error='{}' WHERE id=?",
                   (now, report_hash, attempt["id"]))
        needs_review = False
        for item in artifacts:
            output = outputs[item["output_id"]]
            version = self._next_artifact_version(db, run_id, task_id, output["id"])
            approved = not task["review_required"]
            needs_review = needs_review or task["review_required"]
            previous = db.execute(
                "SELECT id FROM artifacts WHERE run_id=? AND task_id=? AND output_id=? LIMIT 1",
                (run_id, task_id, output["id"])).fetchone()
            artifact_id = previous["id"] if previous else f"ART-{run_id}-{task_id}-{output['id']}"
            db.execute(
                "INSERT INTO artifacts(id, run_id, task_id, attempt_id, output_id, version,"
                " based_on_version, kind, origin, status, commit_sha, changed_paths, content,"
                " created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (artifact_id, run_id, task_id, attempt["id"], output["id"], version, None,
                 output["kind"], "agent", "approved" if approved else "draft",
                 item.get("commit_sha"), _dump(item.get("changed_paths", [])),
                 item.get("content"), now))
            self._emit(db, run_id, "artifact.submitted", task_id=task_id,
                       attempt_id=attempt["id"],
                       payload={"artifact_id": artifact_id, "version": version,
                                "output_id": output["id"]})
            if approved:
                self._emit(db, run_id, "artifact.approved", task_id=task_id,
                           attempt_id=attempt["id"],
                           payload={"artifact_id": artifact_id, "version": version})
        db.execute("UPDATE run_tasks SET state=? WHERE run_id=? AND task_id=?",
                   (REVIEW if needs_review else DONE, run_id, task_id))

    def _next_artifact_version(self, db, run_id, task_id, output_id):
        row = db.execute("SELECT COALESCE(MAX(version), 0) AS last FROM artifacts"
                         " WHERE run_id=? AND task_id=? AND output_id=?",
                         (run_id, task_id, output_id)).fetchone()
        return row["last"] + 1

    def _timeout(self, db, run_id, attempt):
        now = _stamp(self.now())
        db.execute("UPDATE attempts SET state='failed', ended_at=?, error=?"
                   " WHERE id=?",
                   (now, _dump({"code": "WORKER_TIMEOUT", "message": "租约到期"}), attempt["id"]))
        db.execute("UPDATE run_tasks SET state=? WHERE run_id=? AND task_id=?",
                   (FAILED, run_id, attempt["task_id"]))
        self.board.settle(db,run_id,attempt["task_id"],attempt["id"],False)
        self._emit(db, run_id, "task.failed", task_id=attempt["task_id"],
                   attempt_id=attempt["id"], payload={"code": "WORKER_TIMEOUT"})

    def expire_leases(self, run_id=None, *, force=False):
        clause, params = ("", ()) if run_id is None else (" AND run_id=?", (run_id,))
        if force:
            rows = self.db.execute(
                "SELECT * FROM attempts WHERE state='running'" + clause, params).fetchall()
        else:
            rows = self.db.execute(
                "SELECT * FROM attempts WHERE state='running' AND lease_until < ?" + clause,
                (_stamp(self.now()),) + params).fetchall()
        released = 0
        for attempt in rows:
            with self.tx() as db:
                current = db.execute("SELECT * FROM attempts WHERE id=?",
                                     (attempt["id"],)).fetchone()
                if current is None or current["state"] != "running":
                    continue
                self._timeout(db, current["run_id"], current)
                self._recompute(db, current["run_id"])
                self._bump(db, current["run_id"])
                released += 1
        return released

    # ---------- human operations ----------

    def review(self, run_id, task_id, decision, expected_versions, revisions=None,
               note="", actor_id="tester"):
        revisions = revisions or {}
        if decision not in ("approve", "revise", "reject"):
            raise InvalidReference("审核决定无效", field="decision")
        if decision == "reject" and not str(note).strip():
            raise InvalidReference("退回必须填写备注", field="note")
        with self._lock:
            return self._review_locked(run_id, task_id, decision, expected_versions,
                                       revisions, note, actor_id)

    def _review_locked(self, run_id, task_id, decision, expected_versions, revisions, note, actor_id):
        with self.tx() as db:
            run, rows = self._task_map(db, run_id)
            row = rows.get(task_id)
            if row is None or row["state"] != REVIEW:
                raise InvalidState("该任务当前无需审核", task_id=task_id)
            drafts = {artifact["output_id"]: dict(artifact) for artifact in db.execute(
                "SELECT * FROM artifacts WHERE run_id=? AND task_id=? AND status='draft'",
                (run_id, task_id))}
            if _dump(sorted(drafts)) != _dump(sorted(expected_versions or {})):
                raise VersionConflict(current_versions={key: value["version"]
                                                        for key, value in drafts.items()})
            for output_id, artifact in drafts.items():
                if str(artifact["version"]) != str((expected_versions or {}).get(output_id)):
                    raise VersionConflict(current_versions={output_id: artifact["version"]})
            if decision == "reject":
                db.execute("UPDATE artifacts SET status='rejected'"
                           " WHERE run_id=? AND task_id=? AND status='draft'", (run_id, task_id))
                db.execute("UPDATE run_tasks SET state=? WHERE run_id=? AND task_id=?",
                           (FAILED, run_id, task_id))
                versions = {output_id: item["version"] for output_id, item in drafts.items()}
                self._emit(db, run_id, "artifact.rejected", task_id=task_id,
                           payload={"note": note, "versions": versions})
            else:
                for output_id, artifact in drafts.items():
                    new_version = artifact["version"]
                    if decision == "revise" and output_id in revisions:
                        payload = revisions[output_id]
                        new_version = artifact["version"] + 1
                        db.execute(
                            "INSERT INTO artifacts(id, run_id, task_id, attempt_id, output_id,"
                            " version, based_on_version, kind, origin, status, commit_sha,"
                            " changed_paths, content, created_at)"
                            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (artifact["id"], run_id, task_id, artifact["attempt_id"], output_id,
                             new_version, artifact["version"], artifact["kind"], "human",
                             "approved", payload.get("commit_sha", artifact["commit_sha"]),
                             _dump(payload.get("changed_paths", [])),
                             payload.get("content", artifact["content"]),
                             _stamp(self.now())))
                        # the original stays readable and approved; the review
                        # record carries the version that downstream now uses
                        db.execute("UPDATE artifacts SET status='approved' WHERE id=? AND"
                                   " run_id=? AND version=?", (artifact["id"], run_id,
                                                               artifact["version"]))
                    else:
                        db.execute("UPDATE artifacts SET status='approved' WHERE id=? AND"
                                   " run_id=? AND version=?",
                                   (artifact["id"], run_id, artifact["version"]))
                    self._emit(db, run_id, "artifact.approved", task_id=task_id,
                               payload={"artifact_id": artifact["id"], "version": new_version})
                db.execute("UPDATE run_tasks SET state=? WHERE run_id=? AND task_id=?",
                           (DONE, run_id, task_id))
            db.execute(
                "INSERT INTO review_records(run_id, task_id, decision, expected_versions,"
                " approved_versions, note, actor_id, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (run_id, task_id, decision, _dump(expected_versions or {}),
                 _dump(revisions), note, actor_id, _stamp(self.now())))
            self._recompute(db, run_id)
            self._bump(db, run_id)
        if self.runtime_memory and decision == "approve":
            for attempt_id in {artifact["attempt_id"] for artifact in drafts.values()}:
                self.runtime_memory.observe_attempt(attempt_id)
        return self.snapshot(run_id)

    def return_from_verification(self, run_id, verification_id, target_id, note, actor_id):
        return self._return_upstream(run_id, verification_id, target_id, note, actor_id,
                                     phase="verification", states=(REVIEW, FAILED))

    def return_from_integration(self, run_id, integration_id, target_id, note):
        return self._return_upstream(run_id, integration_id, target_id, note, "steward",
                                     phase="integration", states=(FAILED,))

    def return_from_development(self, run_id, source_id, target_id, note, actor_id="steward"):
        return self._return_upstream(run_id, source_id, target_id, note, actor_id,
                                     phase="development", states=(REVIEW, FAILED))

    def _return_upstream(self, run_id, verification_id, target_id, note, actor_id, *, phase, states, repair_paths=()):
        if not isinstance(note, str) or not note.strip() or len(note) > 2000:
            raise InvalidReference("请填写验收证据和返工要求（最多 2000 字）")
        with self.tx() as db:
            run, rows = self._task_map(db, run_id)
            tasks = {task["id"]: task for task in
                     self.plan_tasks(run["project_id"], run["plan_id"], run["plan_version"])}
            if (run["state"] != "active" or verification_id not in tasks
                    or tasks[verification_id]["phase"] != phase
                    or rows[verification_id]["state"] not in states):
                raise InvalidState("当前任务状态不允许退回上游")
            if not isinstance(target_id, str) or target_id not in rows or rows[target_id]["state"] != DONE:
                raise InvalidReference("返工目标必须是已完成的上游任务")
            downstream = self._descendants(tasks, target_id)
            if verification_id not in downstream:
                raise InvalidReference("返工目标必须是提出问题的任务的上游")
            affected = [target_id, *downstream]
            if any(rows[key]["state"] == RUNNING for key in affected):
                raise InvalidState("请等受影响的执行结束后再退回")
            versions = {item["output_id"]: item["version"] for item in db.execute(
                "SELECT output_id, version FROM artifacts WHERE run_id=? AND task_id=?"
                " AND status='approved' ORDER BY version", (run_id, target_id))}
            for key in affected:
                if (key != target_id and tasks[key]["review_required"] and not tasks[key]["open_item_ids"]
                        and rows[key]["state"] in (DONE, REVIEW)
                        and all(o["kind"] == "git_commit" for o in tasks[key]["outputs"])):
                    # Only source candidates qualify. Approval and runtime evidence expire below.
                    candidates = db.execute(
                        "SELECT output_id,attempt_id,commit_sha FROM artifacts a WHERE run_id=? AND task_id=?"
                        " AND status IN ('approved','draft') AND origin='agent' AND commit_sha IS NOT NULL"
                        " AND version=(SELECT MAX(version) FROM artifacts WHERE id=a.id)", (run_id,key)).fetchall()
                    if (len(candidates) == len(tasks[key]["outputs"]) and candidates
                            and len({item["attempt_id"] for item in candidates}) == 1):
                        self._emit(db, run_id, "task.revalidation_requested", task_id=key,
                                   payload={"attempt_id": candidates[0]["attempt_id"],
                                            "was_approved": rows[key]["state"] == DONE,
                                            "commits": {item["output_id"]: item["commit_sha"] for item in candidates}})
                db.execute("UPDATE artifacts SET status=? WHERE run_id=? AND task_id=?"
                           " AND status IN ('approved','draft')",
                           ("rejected" if key == target_id else "superseded", run_id, key))
                db.execute("UPDATE run_tasks SET state=?, blockers='[]' WHERE run_id=? AND task_id=?",
                           (WAITING, run_id, key))
            db.executemany("DELETE FROM dispatch_queue WHERE run_id=? AND task_id=?",
                           [(run_id, key) for key in affected])
            stage = {"verification":"验收", "integration":"集成", "development":"开发"}.get(phase,"执行")
            feedback = f"{verification_id} {stage}退回：{note.strip()}"
            db.execute("INSERT INTO review_records(run_id, task_id, decision, expected_versions,"
                       " approved_versions, note, actor_id, created_at) VALUES (?,?,?,?,?,?,?,?)",
                       (run_id, target_id, "reject", _dump(versions), "{}", feedback, actor_id, _stamp(self.now())))
            self._emit(db, run_id, "artifact.rejected", task_id=target_id,
                           payload={"note": feedback, f"{phase}_task_id": verification_id,
                                "affected_task_ids": downstream, "versions": versions,
                                **({"repair_paths":repair_paths} if repair_paths else {})})
            self._recompute(db, run_id)
            self._bump(db, run_id)
            return self.snapshot(run_id)

    def retry(self, run_id, task_id, *, note="", repair_paths=()):
        with self.tx() as db:
            run, rows = self._task_map(db, run_id)
            row = rows.get(task_id)
            if row is None or row["state"] != FAILED:
                raise InvalidState("仅可重试失败任务", task_id=task_id)
            db.execute("UPDATE run_tasks SET state=?, blockers='[]' WHERE run_id=? AND task_id=?",
                       (WAITING, run_id, task_id))
            self._emit(db, run_id, "task.retry_requested", task_id=task_id,
                       payload={"note":note, **({"repair_paths":repair_paths} if repair_paths else {})}
                       if note else None)
            self._recompute(db, run_id)
            self._bump(db, run_id)
            return self.snapshot(run_id)

    def supply_input(self, run_id, task_id, values, submitted_by=None):
        with self.tx() as db:
            run, rows = self._task_map(db, run_id)
            row = rows.get(task_id)
            if row is None or row["state"] not in OPEN_STATES:
                raise InvalidState("该任务当前不需要补充输入", task_id=task_id)
            missing = _load(row["missing_input_ids"], [])
            if not missing:
                raise InvalidState("该任务当前不需要补充输入", task_id=task_id)
            if not isinstance(values, dict) or not values:
                raise InvalidReference("请提供至少一项补充输入", field="values")
            unknown = [key for key in values if key not in missing]
            if unknown:
                raise InvalidReference("提交了非当前缺项的编号", field="values", unknown=unknown)
            if any(not str(value).strip() for value in values.values()):
                raise InvalidReference("补充内容不能为空", field="values")
            left = [item for item in missing if item not in values]
            db.execute("UPDATE run_tasks SET missing_input_ids=?, state=? WHERE run_id=?"
                       " AND task_id=?", (_dump(left), WAITING, run_id, task_id))
            for item, text in values.items():
                db.execute(
                    "INSERT INTO input_submissions(run_id, task_id, item_id, value,"
                    " submitted_by, created_at) VALUES (?,?,?,?,?,?)"
                    " ON CONFLICT(run_id, task_id, item_id) DO UPDATE SET"
                    " value=excluded.value, submitted_by=excluded.submitted_by",
                    (run_id, task_id, item, text, submitted_by, _stamp(self.now())))
                self._emit(db, run_id, "task.input_supplied", task_id=task_id,
                           payload={"item_id": item, "submitted_by": submitted_by})
            self._recompute(db, run_id)
            self._bump(db, run_id)
            return self.snapshot(run_id)

    def stop_run(self, run_id):
        with self.tx() as db:
            run, rows = self._task_map(db, run_id)
            if run["state"] != "active":
                raise InvalidState("这次运行已结束。")
            if any(row["state"] == RUNNING for row in rows.values()):
                raise InvalidState("还有任务正在收尾。请先暂停派发，等正在执行的任务结束。")
            db.execute("UPDATE runs SET state='stopped', dispatch='paused', ended_at=? WHERE id=?",
                       (_stamp(self.now()), run_id))
            db.execute("DELETE FROM dispatch_queue WHERE run_id=?", (run_id,))
            self._emit(db, run_id, "run.stopped")
            self._bump(db, run_id)

    def set_dispatch(self, run_id, paused, *, origin=None):
        with self.tx() as db:
            run, _ = self._task_map(db, run_id)
            if run["state"] != "active":
                raise InvalidState("这次运行已结束。")
            if origin == "api" and (run["dispatch"] == "paused") != paused:
                from .outcome.interventions import record

                if db.execute("SELECT 1 FROM outcome_observation WHERE run=?", (run_id,)).fetchone():
                    record(db, run_id, "api", str(run["latest_event_seq"] + 1), None,
                           "pause" if paused else "resume")
            db.execute("UPDATE runs SET dispatch=? WHERE id=?",
                       ("paused" if paused else "active", run_id))
            if paused:      # the contract clears unconsumed manual slots
                db.execute("DELETE FROM dispatch_queue WHERE run_id=?", (run_id,))
            self._emit(db, run_id, "run.paused" if paused else "run.resumed",
                       payload={"origin": origin} if origin else None)
            self._bump(db, run_id)
            return self.snapshot(run_id)

    # ---------- reads ----------

    def snapshot(self, run_id):
        run = self.db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if run is None:
            raise NotFound("运行不存在", run_id=run_id)
        tasks = {}
        for row in self.db.execute("SELECT * FROM run_tasks WHERE run_id=? AND state!='retired'", (run_id,)):
            tasks[row["task_id"]] = {
                "task_id": row["task_id"], "state": row["state"],
                "blockers": _load(row["blockers"], []),
                "missing_input_ids": _load(row["missing_input_ids"], []),
                "attempts": [self._attempt_snapshot(attempt) for attempt in self.db.execute(
                    "SELECT t.id, number, state, worker_id, lease_until, created_at,"
                    " started_at, ended_at, error, provider, model, usage,"
                    " checkout_commit, input_refs, v.checks FROM attempts t LEFT JOIN attempt_validation v ON t.id=v.attempt_id"
                    " WHERE run_id=? AND task_id=?"
                    " ORDER BY number", (run_id, row["task_id"]))],
                "artifacts": [dict(artifact) for artifact in self.db.execute(
                    "SELECT id, output_id, version, kind, origin, status, commit_sha,"
                    " based_on_version FROM artifacts WHERE run_id=? AND task_id=?"
                    " ORDER BY output_id, version", (run_id, row["task_id"]))],
            }
        parked = self.board.parked(run_id)
        if parked:
            for node in tasks.values():
                for attempt in node["attempts"]:
                    if attempt["id"] in parked:
                        attempt["parked"] = True
        for event in self.db.execute("SELECT task_id,payload FROM events WHERE run_id=? AND type='task.reused'", (run_id,)):
            task = tasks[event["task_id"]]
            if any(item["origin"] == "reused" and item["status"] == "approved" for item in task["artifacts"]):
                task["reused_from"] = _load(event["payload"], {})
        return {"id": run["id"], "project_id": run["project_id"],
                "plan_ref": {"id": run["plan_id"], "version": run["plan_version"]},
                "mode": run["mode"], "dispatch": run["dispatch"], "state": run["state"],
                "revision": run["revision"], "started_at": run["started_at"],
                "ended_at": run["ended_at"], "latest_event_seq": run["latest_event_seq"],
                "tasks": tasks,
                "findings": [{"code": row["code"], "ref_id": row["ref_id"],
                              "stage": row["stage"], "severity": row["severity"],
                              "summary": row["summary"],
                              "evidence_refs": _load(row["evidence_refs"], []),
                              "affected_task_ids": _load(row["affected_task_ids"], []),
                              "suggested_action": row["suggested_action"]}
                             for row in self.db.execute(
                                 "SELECT * FROM findings WHERE run_id=?"
                                 " ORDER BY severity, code, ref_id", (run_id,))]}

    @staticmethod
    def _attempt_snapshot(row):
        result = dict(row)
        inputs = _load(result.pop("input_refs"), [])
        if inputs:
            result["input_versions"] = [
                {name: ref[name] for name in ("id", "task_id", "output_id", "version") if name in ref}
                for ref in inputs
            ]
        checks = result.pop("checks")
        if checks is not None:
            result["validation_checks"] = _load(checks, [])
        return result

    def events(self, run_id, after=0, limit=100):
        rows = self.db.execute(
            "SELECT * FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?",
            (run_id, after, limit + 1)).fetchall()
        items = [{"seq": row["seq"], "type": row["type"], "run_id": run_id,
                  "task_id": row["task_id"], "attempt_id": row["attempt_id"],
                  "created_at": row["created_at"], "payload": _load(row["payload"], {})}
                 for row in rows[:limit]]
        return {"items": items, "next_after": items[-1]["seq"] if items else after,
                "has_more": len(rows) > limit}

    # ---------- internals ----------

    def _current_attempt(self, db, run_id, task_id):
        if task_id is None:
            return None
        row = db.execute("SELECT id FROM attempts WHERE run_id=? AND task_id=?"
                         " ORDER BY number DESC LIMIT 1", (run_id, task_id)).fetchone()
        return row["id"] if row else None

    def _emit(self, db, run_id, kind, task_id=None, attempt_id=None, payload=None):
        row = db.execute("SELECT latest_event_seq FROM runs WHERE id=?", (run_id,)).fetchone()
        seq = row["latest_event_seq"] + 1
        db.execute("INSERT INTO events(run_id, seq, type, task_id, attempt_id, created_at,"
                   " payload) VALUES (?,?,?,?,?,?,?)",
                   (run_id, seq, kind, task_id, attempt_id, _stamp(self.now()),
                    _dump(payload or {})))
        db.execute("UPDATE runs SET latest_event_seq=? WHERE id=?", (seq, run_id))

    def _bump(self, db, run_id):
        db.execute("UPDATE runs SET revision=revision+1 WHERE id=?", (run_id,))
