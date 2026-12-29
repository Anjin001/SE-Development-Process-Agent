"""Durable, per-run coordination on the Store connection.

The normal scheduler owns task state. This service owns operator intent, evidence
and recovery checkpoints, never a second dispatch queue.
"""

import json
import time

from ..contracts import InvalidReference, InvalidState, NotFound
from . import followup, interventions
from .protocol import Blocked, dump, redact
from .resources import ExecutionTime
from .trials import SCHEMA as TRIAL_SCHEMA

SCHEMA = """
CREATE TABLE IF NOT EXISTS outcome_plans(
 project TEXT, plan TEXT, version INTEGER, settings TEXT NOT NULL,
 PRIMARY KEY(project,plan,version));
CREATE TABLE IF NOT EXISTS outcome_runs(
 run TEXT PRIMARY KEY REFERENCES runs(id), settings TEXT NOT NULL,
 calls INTEGER NOT NULL DEFAULT 0, seconds REAL NOT NULL DEFAULT 0,
 stop_reason TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS outcome_attempts(
 attempt TEXT PRIMARY KEY REFERENCES attempts(id), run TEXT, task TEXT,
 stamp TEXT, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS outcome_attempt_lookup ON outcome_attempts(run,task);
CREATE TABLE IF NOT EXISTS outcome_points(
 id TEXT PRIMARY KEY, run TEXT, task TEXT, attempt TEXT REFERENCES attempts(id),
 stamp TEXT NOT NULL, kind TEXT NOT NULL, source TEXT NOT NULL, created REAL,
 identity TEXT NOT NULL, UNIQUE(attempt,identity));
CREATE INDEX IF NOT EXISTS outcome_points_scope ON outcome_points(run,task,created);
CREATE TABLE IF NOT EXISTS outcome_interventions(
 run TEXT, origin TEXT, request TEXT, task TEXT, kind TEXT, created REAL,
 PRIMARY KEY(run,origin,request));
CREATE TABLE IF NOT EXISTS outcome_observation(
 run TEXT PRIMARY KEY REFERENCES outcome_runs(run), recorded INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS outcome_parked_by_run ON events(run_id) WHERE type='repair.withdrawn';
CREATE TABLE IF NOT EXISTS outcome_commands(
 run TEXT,request_id TEXT,digest TEXT NOT NULL,result TEXT,PRIMARY KEY(run,request_id));
CREATE TABLE IF NOT EXISTS outcome_actions(
 run TEXT, request_id TEXT, task TEXT, intent TEXT, owner TEXT,
 payload TEXT, state TEXT, attempt TEXT, created REAL,
 PRIMARY KEY(run,request_id));
CREATE INDEX IF NOT EXISTS outcome_action_lookup ON outcome_actions(run,task,state);
CREATE TABLE IF NOT EXISTS outcome_failures(
 run TEXT, task TEXT, fingerprint TEXT, solution TEXT, created REAL,
 PRIMARY KEY(run,task,fingerprint,solution));
CREATE TABLE IF NOT EXISTS outcome_journal(
 seq INTEGER PRIMARY KEY, run TEXT, task TEXT, attempt TEXT,
 kind TEXT, body TEXT, created REAL);
CREATE INDEX IF NOT EXISTS outcome_journal_lookup ON outcome_journal(run,task,seq);
CREATE INDEX IF NOT EXISTS outcome_journal_by_attempt ON outcome_journal(attempt,kind);
"""


def parked_attempts(db, run):
    """Usable on the monitor's separate read-only connection as well."""
    return {
        attempt
        for row in db.execute("SELECT payload FROM events WHERE run_id=? AND type='repair.withdrawn'", (run,))
        for attempt in json.loads(row[0])["parked"]
    }


class Board:
    def __init__(self, store):
        self.store = store
        self.db = store.db
        self.db.executescript(SCHEMA + TRIAL_SCHEMA + followup.SCHEMA + interventions.SCHEMA)
        self.tool_locks = {}
        self.inflight = set()
        self.clock = ExecutionTime()

    def start(self, db, run, plan):
        row = db.execute(
            "SELECT settings FROM outcome_plans WHERE project=? AND plan=? AND version=?",
            (plan["project_id"], plan["id"], plan["version"]),
        ).fetchone()
        if not row:
            return None
        from ..studio.brief_strategy import pin

        policy = json.loads(row["settings"])
        policy["brief_strategy"] = pin(db, plan["project_id"])
        db.execute(
            "INSERT INTO outcome_runs(run,settings,calls,seconds) VALUES(?,?,?,?)",
            (run, dump(policy), policy.get("planning_calls", 0), policy.get("planning_seconds", 0)),
        )
        interventions.attach(db, policy.get("job"), run)
        return policy

    def info(self, run):
        with self.store._lock:
            row = self.db.execute("SELECT * FROM outcome_runs WHERE run=?", (run,)).fetchone()
            if not row:
                return None
            return {
                **json.loads(row["settings"]),
                "calls": row["calls"],
                "seconds": row["seconds"] + self.clock.elapsed(run),
                "stop_reason": row["stop_reason"],
            }

    def reserve(self, run, *, probe=False, leave_calls=0):
        with self.store.tx() as db:
            info = self.info(run)
            if info["stop_reason"] and not probe:
                raise Blocked("suspended", info["stop_reason"])
            if info["calls"] >= info["max_calls"] or info["seconds"] >= info["max_seconds"]:
                raise Blocked("budget", "本次运行的调用或执行时间预算已用完，保留候选和所有测试记录。")
            # Optional advice shares the real budget. Leave room for the worker
            # and its independent review even when several branches ask at once.
            if leave_calls and info["max_calls"] - info["calls"] <= leave_calls:
                return False
            db.execute("UPDATE outcome_runs SET calls=calls+1 WHERE run=?", (run,))
            return True

    def begin(self, run):
        with self.store._lock:
            row = self.db.execute("SELECT settings,seconds FROM outcome_runs WHERE run=?", (run,)).fetchone()
            return self.clock.begin(run, json.loads(row["settings"])["max_seconds"] - row["seconds"])

    def charge(self, run, started):
        with self.store.tx() as db:
            seconds = self.clock.finish(started)
            db.execute(
                "UPDATE outcome_runs SET seconds=seconds+? WHERE run=?",
                (seconds, run),
            )

    def suspend(self, run, reason):
        with self.store.tx() as db:
            db.execute(
                "UPDATE outcome_runs SET stop_reason=? WHERE run=? AND stop_reason=''", (redact(reason), run)
            )
            if db.execute(
                "SELECT 1 FROM runs WHERE id=? AND dispatch='active' AND state='active'", (run,)
            ).fetchone():
                self.store.set_dispatch(run, True, origin="system")

    def put(self, run, task, attempt, kind, body):
        with self.store.tx() as db:
            materials = body.get("_materials") if isinstance(body, dict) else None
            if materials is not None:
                body = {k: v for k, v in body.items() if k != "_materials"}
            clean = redact(body)
            record = db.execute(
                "INSERT INTO outcome_journal(run,task,attempt,kind,body,created) VALUES(?,?,?,?,?,?)",
                (run, task, attempt, kind, dump(clean), time.time()),
            )
            if materials is not None:
                from ..studio.knowledge import archive

                archive(db, record.lastrowid, run, task, materials)
            if kind == "prompt" and clean.get("recalled"):
                from ..studio.lessons import track

                track(db, record.lastrowid, clean)
            if kind == "check" and clean.get("status") == "failed":
                from ..studio.lessons import observed

                observed(db, run, task, attempt, clean)
            if kind == "check" and clean.get("plan_seq"):
                followup.link(db, run, task, attempt, record.lastrowid, clean)
            interventions.observe(db, run, task, record.lastrowid, kind, clean)
            # Publish in the same transaction. Final validation alone would hide
            # failures fixed during this attempt and all mid-flight progress.
            fields = {
                "check": (
                    "kind",
                    "path",
                    "status",
                    "exit_code",
                    "command",
                    "detail",
                    "check_id",
                    "batch",
                    "acceptance_stage",
                    "timing",
                    "carried_from",
                    "commit_sha",
                ),
                "change": ("commit", "summary", "files"),
                "manual": ("action", "file", "command", "exit_code", "status", "error"),
                "diagnosis": ("strategy", "problem"),
                "coordination": ("target", "role", "candidate", "strategy", "new_task", "withdrawn", "affected"),
                "check_plan": ("summary", "planned", "deferred", "focused", "remaining", "merged_deadlines", "order_reason"),
                "check_stage": ("summary", "completed", "remaining"),
                "subtask": ("summary",),
                "subtask_result": ("summary", "commit", "files"),
                "restore": ("source", "paths"),
                "continue_checks": ("source", "summary"),
                "instructions_pending": ("summary", "commit", "completed"),
                "conflict": ("files",),
                "resolution": ("files", "source"),
                "consultation": ("source", "target", "question", "answer", "examined", "snapshot_owner"),
                "test_change": ("reason", "previous", "replacement", "files", "entry_inputs", "compared_to"),
                "blocked": ("reason", "category"),
                "verified": ("commit", "summary", "paths"),
            }
            if kind in fields:
                event = "worker.check_finished" if kind == "check" else "node." + kind
                payload = {k: clean[k] for k in fields[kind] if k in clean}
                if clean.get("subtask_ids"):
                    payload["subtask_ids"] = clean["subtask_ids"]
                self.store._emit(db, run, event, task, attempt, dict(payload, journal_seq=record.lastrowid))

            return record.lastrowid

    def streamed_checks(self, attempt):
        return (
            self.db.execute(
                "SELECT 1 FROM outcome_journal WHERE attempt=? AND kind='check' LIMIT 1", (attempt,)
            ).fetchone()
            is not None
        )

    def journal(self, run, task=None, *, after=0, limit=100, attempt=None, subtask=None, before=None, newest=False):
        with self.store._lock:
            rows = self.db.execute(
                "SELECT * FROM outcome_journal WHERE run=? AND (? IS NULL OR task=?) "
                "AND (? IS NULL OR attempt=?) AND seq>? "
                "AND (? IS NULL OR EXISTS (SELECT 1 FROM json_each(outcome_journal.body, '$.subtask_ids') "
                "WHERE value=?)) AND (? IS NULL OR seq<?) "
                + ("ORDER BY seq DESC LIMIT ?" if newest else "ORDER BY seq LIMIT ?"),
                (run, task, task, attempt, attempt, after, subtask, subtask, before, before, min(limit, 300)),
            )
            return [{**dict(r), "body": json.loads(r["body"])} for r in rows]

    def checkpoint(self, session, task, stamp, **values):
        with self.store.tx() as db:
            session._active(db)
            before = self.get(session.attempt_id) or {}
            data = dict(before, **values)
            db.execute(
                "INSERT INTO outcome_attempts VALUES(?,?,?,?,?) ON CONFLICT(attempt) DO UPDATE SET "
                "data=excluded.data",
                (session.attempt_id, session.run_id, task, stamp, dump(redact(data))),
            )
            if values.get("candidate") and values.get("tree"):
                from .landmarks import remember

                remember(db, session.run_id, task, session.attempt_id, stamp, "candidate", data)

    def get(self, attempt):
        with self.store._lock:
            row = self.db.execute("SELECT data FROM outcome_attempts WHERE attempt=?", (attempt,)).fetchone()
            return json.loads(row["data"]) if row else None

    def parked(self, run):
        with self.store._lock:
            return parked_attempts(self.db, run)

    def previous(self, run, task, stamp, attempt):
        with self.store._lock:
            parked = self.parked(run)
            rows = self.db.execute(
                "SELECT b.attempt,b.data FROM outcome_attempts b JOIN attempts a ON a.id=b.attempt "
                "WHERE b.run=? AND b.task=? AND b.attempt<>? AND b.stamp=? AND a.state<>'running' "
                "AND json_extract(b.data, '$.checkout') IS NOT NULL "
                "ORDER BY a.number DESC",
                (run, task, attempt, stamp),
            )
            row = next((r for r in rows if r["attempt"] not in parked), None)
            return {**json.loads(row["data"]), "attempt": row["attempt"]} if row else None

    def repair_source(self, run, task, consumer, stamp=None):
        """Pin only the latest failed draft, never an older superseded failure.

        A repair requested at acceptance is inserted *before* integration.
        Its incoming dependencies must therefore match the integration stamp,
        and the acceptance checkout must be that exact verified integration.
        """
        with self.store._lock:
            parked = self.parked(run)

            def latest(tid, state):
                row = self.db.execute(
                    "SELECT a.id,a.state,b.stamp,b.data FROM attempts a LEFT JOIN outcome_attempts b "
                    "ON b.attempt=a.id AND b.run=a.run_id AND b.task=a.task_id "
                    "WHERE a.run_id=? AND a.task_id=? ORDER BY a.number DESC LIMIT 1",
                    (run, tid),
                ).fetchone()
                if not row or row["state"] != state or row["id"] in parked or not row["data"]:
                    return None
                if tid == consumer and stamp is not None and row["stamp"] != stamp:
                    return None
                data = json.loads(row["data"])
                if not data.get("candidate") or not data.get("checkout"):
                    return None
                return dict(data, attempt=row["id"])

            draft = latest(task, "failed")
            if not draft:
                return None
            seed = dict(task=task, attempt=draft["attempt"], sha=draft["candidate"])
            if task != consumer:
                integrated = latest(consumer, "succeeded")
                inputs = draft.get("inputs") or []
                if (not integrated or integrated.get("verified") != integrated["candidate"]
                        or draft["checkout"] != integrated["candidate"]
                        or draft.get("base") != integrated.get("base")
                        or draft.get("spec_ref") != integrated.get("spec_ref")
                        or len(inputs) != 1 or inputs[0].get("task_id") != consumer
                        or inputs[0].get("commit_sha") != draft["checkout"]):
                    return None
                seed["integration"] = dict(task=consumer, attempt=integrated["attempt"], sha=integrated["candidate"])
                # Keep the actual incoming merge as the repair's baseline.
                # Both integration edits and acceptance edits must show up in
                # the new diff and go through checks, not become trusted input.
                draft["checkout"] = integrated["checkout"]
            return dict(draft, seed=seed)

    def repair_seed(self, run, task, stamp):
        with self.store._lock:
            item = self.db.execute(
                "SELECT json_extract(payload,'$.repair_seed') FROM events WHERE run_id=? AND type='plan.adjusted' "
                "AND json_extract(payload,'$.new_task')=? ORDER BY seq DESC LIMIT 1",
                (run, task),
            ).fetchone()
            if not item or not item[0]:
                return None
            seed = json.loads(item[0])
            source = self.repair_source(run, seed["task"], seed.get("integration", seed)["task"], stamp)
            return source if source and source["seed"] == seed else None

    def seen(self, run, task, fingerprint, solution):
        with self.store._lock:
            return (
                self.db.execute(
                    "SELECT 1 FROM outcome_failures WHERE run=? AND task=? AND fingerprint=? AND solution=?",
                    (run, task, fingerprint, solution),
                ).fetchone()
                is not None
            )

    def repeated(self, run, task, fingerprint, solution):
        with self.store.tx() as db:
            return (
                db.execute(
                    "INSERT OR IGNORE INTO outcome_failures VALUES(?,?,?,?,?)",
                    (run, task, fingerprint, solution, time.time()),
                ).rowcount
                == 0
            )

    def entries(self, run, task=None):
        with self.store._lock:
            rows = self.db.execute(
                "SELECT a.*, i.request AS via_operator FROM outcome_actions a "
                "LEFT JOIN outcome_interventions i ON i.run=a.run AND i.origin='dispatch' "
                "AND i.request=a.request_id AND i.task=a.task AND i.kind=a.intent "
                "WHERE a.run=? AND (? IS NULL OR a.task=?) ORDER BY a.rowid",
                (run, task, task),
            )
            result = []
            for row in rows:
                entry = dict(row)
                if entry.pop("via_operator") and entry["owner"] == "steward":
                    entry["from_dialogue"] = True
                entry["payload"] = json.loads(entry["payload"])
                result.append(entry)
            return result

    def hold(self, run, task):
        with self.store._lock:
            row = self.db.execute(
                "SELECT owner,state,request_id FROM outcome_actions WHERE run=? AND task=? "
                "AND intent='takeover' AND state IN ('requested','held')",
                (run, task),
            ).fetchone()
            return dict(row) if row else None

    def decision_scope(self, run, tasks=None):
        """An already accepted input may be under discussion. Follow today's DAG, not yesterday's."""
        with self.store._lock:
            roots = {row[0] for row in self.db.execute(
                "SELECT task FROM studio_decisions WHERE run=? AND state='open'", (run,)
            )}
            if not roots:
                return set()
            if tasks is None:
                current, _ = self.store._task_map(self.db, run)
                tasks = {t["id"]: t for t in self.store.plan_tasks(
                    current["project_id"], current["plan_id"], current["plan_version"]
                )}
            blocked = roots.intersection(tasks)
            for root in tuple(blocked):
                blocked.update(self.store._descendants(tasks, root))
            return blocked

    def ready(self, run, task):
        with self.store._lock:
            return not self.hold(run, task) and task not in self.decision_scope(run)

    def settle(self, db, run, task, attempt, passed):
        from ..studio.lessons import settle

        settle(self.store, db, run, task, attempt, passed)
        db.execute(
            "UPDATE outcome_actions SET state='held' WHERE run=? AND task=? AND intent='takeover' "
            "AND state='requested'",
            (run, task),
        )
        db.execute(
            "UPDATE outcome_actions SET state=? WHERE run=? AND task=? AND attempt=? AND state='applied'",
            ("verified" if passed else "attempted", run, task, attempt),
        )

    def pending(self, run, task):
        return [r for r in self.entries(run, task) if r["state"] == "queued"]

    def consume(self, session, task, ids):
        with self.store.tx() as db:
            session._active(db)
            for request in ids:
                db.execute(
                    "UPDATE outcome_actions SET state='applied',attempt=? WHERE run=? AND task=? "
                    "AND request_id=? AND state='queued'",
                    (session.attempt_id, session.run_id, task, request),
                )

    def operate(self, project, run, task, body):
        """One operation for UI, steward and arbitration. Responses are idempotent."""
        request = body.get("request_id")
        owner = body.get("owner") or "lead-local"
        intent = body.get("intent")
        text = body.get("text") or ""
        if not all(isinstance(x, str) and x.strip() and len(x) <= 160 for x in (request, owner)):
            raise InvalidReference("需要操作编号和操作者")
        if not isinstance(text, str) or (intent in ("note", "repair", "amend") and not text.strip()):
            raise InvalidReference("请填写给节点的具体要求")
        payload = redact(
            {
                "text": text.strip(),
                "role": body.get("role"),
                "repair": body.get("repair"),
                "depends_on": body.get("depends_on"),
                **({"subtask": body["subtask"]} if body.get("subtask") else {}),
                **({"subtasks": body["subtasks"]} if body.get("subtasks") else {}),
                **({"fields": body["fields"]} if body.get("fields") else {}),
                **({"withdraw": body["withdraw"]} if body.get("withdraw") is not None else {}),
                **({"recovery": body["recovery"]} if body.get("recovery") else {}),
            }
        )
        with self.store.tx() as db:
            current, rows = self.store._task_map(db, run)
            if current["project_id"] != project or task not in rows or not self.info(run):
                raise NotFound("项目、运行和节点不匹配")
            saved = db.execute(
                "SELECT * FROM outcome_actions WHERE run=? AND request_id=?", (run, request)
            ).fetchone()
            if saved:
                original = json.loads(saved["payload"])
                original.pop("resume_anchor", None)
                if (saved["task"], saved["intent"], saved["owner"], dump(original)) != (
                    task,
                    intent,
                    owner,
                    dump(payload),
                ):
                    raise InvalidReference("操作编号已被另一条消息使用")
                return dict(
                    request_id=request, state=saved["state"], attempt=saved["attempt"], duplicate=True
                )
            if current["state"] != "active":
                raise InvalidState("历史运行只读，可从该交付发起迭代。")
            if body.get("version") is not None and body["version"] != current["plan_version"]:
                raise InvalidState("任务依赖已调整。请核对当前编排。")
            if body.get("attempt_id"):
                parked = self.parked(run)
                attempts = db.execute(
                    "SELECT id FROM attempts WHERE run_id=? AND task_id=? ORDER BY number DESC",
                    (run, task),
                )
                latest = next((a for a in attempts if a["id"] not in parked), None)
                if not latest or latest["id"] != body["attempt_id"]:
                    raise InvalidState("这个节点已开始新的尝试，请刷新再操作。")
            held = self.hold(run, task)
            state = rows[task]["state"]
            if self.tool_locks.get((run, task)):
                raise InvalidState("正在执行人工操作，完成后再交还。")
            if payload.get("recovery"):
                from .resume import bind

                if intent != "repair":
                    raise InvalidReference("恢复工作副本与调整依赖分开执行。")
                payload["resume_anchor"] = bind(self, db, current, task, state, payload["recovery"],
                                                body.get("attempt_id"))
            if intent == "takeover":
                if held:
                    if held["state"] != "held" or body.get("replace") != held["request_id"]:
                        raise InvalidState("该节点已被接管或正在停稳。")
                    db.execute(
                        "UPDATE outcome_actions SET state='transferred' WHERE run=? AND request_id=?",
                        (run, held["request_id"]),
                    )
                status = "requested" if state == "running" else "held"
                # A pending recommendation predates this takeover. Preserve its
                # history and every user decision, but don't silently replay it.
                db.execute(
                    "UPDATE outcome_actions SET state='superseded' WHERE run=? AND task=? "
                    "AND owner='steward' AND intent='repair' AND state='queued'",
                    (run, task),
                )
            elif intent == "return":
                if not held or held["owner"] != owner or held["state"] != "held":
                    raise InvalidState("仅当前接管者可以在停稳后交还")
                db.execute(
                    "UPDATE outcome_actions SET state='returned' WHERE run=? AND request_id=?",
                    (run, held["request_id"]),
                )
                status = "queued"
            elif intent in ("note", "repair", "amend"):
                if held and held["owner"] != owner:
                    raise InvalidState("当前由其他窗口接管")
                status = "queued"
            else:
                raise InvalidReference("操作类型无效")
            scope = None
            if intent == "amend" and (
                payload["repair"]
                or payload["depends_on"] is not None
                or payload.get("fields")
                or payload.get("withdraw")
            ):
                from .changes import amend

                scope = amend(
                    self.store,
                    run,
                    task,
                    reason=text,
                    depends_on=payload["depends_on"],
                    repair=payload["repair"],
                    fields=payload.get("fields"),
                    withdraw=payload.get("withdraw"),
                )
            if state == "done" and not scope and intent not in ("takeover", "return", "repair", "amend"):
                raise InvalidState("已完成节点请选择定向修复，并核对下游影响。")
            db.execute(
                "INSERT INTO outcome_actions VALUES (?,?,?,?,?,?,?,?,?)",
                (run, request, task, intent, owner, dump(payload), status, None, time.time()),
            )
            self.store._emit(
                db, run, "operator." + intent, task, payload=dict(request_id=request, state=status, **payload)
            )
            if scope:
                pass
            elif intent in ("takeover", "repair", "return", "amend") and state == "done":
                from .changes import reopen

                scope = reopen(self.store, run, task, text or "接管并重新验证受影响的工作")
            elif (
                intent in ("repair", "return", "note", "amend")
                and state == "failed"
                and self.ready(run, task)
            ):
                self.store.retry(run, task, note=text or "核对人工修改并重新验证")
            self.store._bump(db, run)
            return dict(request_id=request, state=status, attempt=None, duplicate=False, impact=scope)

    def shared(self, run):
        """Only share conclusions across branches. Large raw transcripts stay per attempt."""
        from .changes import temporary_tasks

        with self.store._lock:
            temporary = temporary_tasks(self.store, run)
            result = self.store.snapshot(run)
            tasks = self.store.plan_tasks(
                result["project_id"], result["plan_ref"]["id"], result["plan_ref"]["version"]
            )
            advice = self.db.execute(
                "SELECT body FROM outcome_journal WHERE run=? AND kind='consultation' ORDER BY seq DESC LIMIT 12",
                (run,),
            ).fetchall()
            return dict(
                consultations=[
                    {
                        k: str(item[k])[:720]
                        for k in ("source", "target", "question", "answer", "examined", "snapshot_owner")
                    }
                    for item in (json.loads(r["body"]) for r in reversed(advice))
                ],
                tasks=[
                    dict(
                        id=t["id"],
                        title=t["title"],
                        phase=t["phase"],
                        temporary=t["id"] in temporary,
                        depends_on=t["depends_on"],
                        state=result["tasks"][t["id"]]["state"],
                    )
                    for t in tasks
                ],
                decisions=[r["payload"]["text"] for r in self.entries(run) if r["intent"] == "amend"],
                results=[
                    dict(
                        task=r["task_id"],
                        commit=r["commit_sha"],
                        summary=(r["content"] or "")[:800],
                        paths=json.loads(r["changed_paths"])[:35],
                    )
                    for r in self.db.execute(
                        "SELECT * FROM artifacts WHERE run_id=? AND status='approved' ORDER BY rowid", (run,)
                    )
                ],
            )
