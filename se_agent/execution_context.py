"""Project-scoped model context and durable, validated generation checkpoints."""
import hashlib
import json
import re

from .contracts import StaleAttempt


PROFILE_ROLES = ("plan", "develop", "integrate", "review", "docs")


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS worker_checkpoints (
        attempt_id TEXT NOT NULL REFERENCES attempts(id), slot TEXT NOT NULL,
        fingerprint TEXT NOT NULL, content TEXT NOT NULL,
        PRIMARY KEY (attempt_id, slot))""")


def fingerprint(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def resumable_error(error):
    return isinstance(error, dict) and (
        error.get("code") == "WORKER_TIMEOUT" or (error.get("details") or {}).get("transport_interrupted") is True)


def context_refs(context):
    profile = context.get("profile")
    return {
        "profile": ({key: profile[key] for key in ("id", "name", "version", "role")}
                    | {"applied_lessons": [{"id": lesson["id"], "version": lesson["version"]}
                                           for lesson in profile.get("applied_lessons", [])]}) if profile else None,
        "experiences": [{key: card[key] for key in ("id", "version", "matched")}
                        for card in context.get("experiences", [])],
    }


class WorkerSession:
    def __init__(self, store, run_id, attempt_id, executor):
        self.store, self.run_id, self.attempt_id, self.executor = store, run_id, attempt_id, executor

    def _active(self, db):
        from .store import _stamp
        row = db.execute(
            "SELECT * FROM attempts WHERE run_id=? AND id=? AND worker_id='workspace-worker'"
            " AND state='running' AND lease_until>=?",
            (self.run_id, self.attempt_id, _stamp(self.store.now()))).fetchone()
        if row is None:
            raise StaleAttempt()
        return row

    def load(self, slot, key):
        with self.store._lock:
            db = self.store.db
            active = self._active(db)
            previous = db.execute(
                "SELECT id,error,state FROM attempts WHERE run_id=? AND task_id=? AND number<?"
                " ORDER BY number DESC LIMIT 1", (self.run_id, active["task_id"], active["number"])).fetchone()
            if not previous or previous["state"] != "failed" or not resumable_error(json.loads(previous["error"] or "{}")):
                return None
            prior = db.execute("SELECT content FROM worker_checkpoints"
                               " WHERE attempt_id=? AND slot=? AND fingerprint=?",
                               (previous["id"], slot, key)).fetchone()
            return (prior["content"], previous["id"]) if prior else None

    def save(self, slot, key, path, content, *, restored_from=None):
        if len(content.encode("utf-8")) > 256_000:
            return
        with self.store.tx() as db:
            active = self._active(db)
            db.execute("INSERT OR REPLACE INTO worker_checkpoints VALUES (?,?,?,?)",
                       (self.attempt_id, slot, key, content))
            db.execute("DELETE FROM worker_checkpoints WHERE attempt_id IN (SELECT id FROM attempts"
                       " WHERE run_id=? AND task_id=? AND number<?)",
                       (self.run_id, active["task_id"], active["number"] - 1))
            self.store._emit(db, self.run_id, "worker.checkpoint_restored" if restored_from else "worker.checkpoint_saved",
                             active["task_id"], self.attempt_id,
                             {"path": path, "from_attempt": restored_from, "executor": self.executor})

    def failed_source(self, output_id, path):
        """Return a failing candidate as editing context, never as a validated result."""
        with self.store._lock:
            db = self.store.db
            active = self._active(db)
            prior = db.execute(
                "SELECT c.content FROM attempts a JOIN worker_checkpoints c ON a.id=c.attempt_id"
                " WHERE a.run_id=? AND a.task_id=? AND a.number=? AND a.state='failed'"
                " AND c.slot=? AND length(c.content)<=64000 AND json_valid(a.error)"
                " AND json_extract(a.error,'$.code')='OUTPUT_INVALID'"
                " AND json_extract(a.error,'$.details.path')=?",
                (self.run_id, active["task_id"], active["number"] - 1, "implement:" + output_id, path)
            ).fetchone()
            return prior["content"] if prior else None

    def model_call(self, context, options, path):
        with self.store.tx() as db:
            active = self._active(db)
            refs = context_refs(context)
            step = {key: options[key] for key in ("stage", "tier", "model", "provider")}
            self.store._emit(db, self.run_id, "worker.model_requested", active["task_id"], self.attempt_id,
                             {**step, **refs, "path": path, "executor": self.executor})

    def checkout(self, commit):
        with self.store.tx() as db:
            active = self._active(db)
            db.execute("UPDATE attempts SET checkout_commit=? WHERE id=?", (commit, self.attempt_id))
            self.store._emit(db, self.run_id, "worker.checkout_prepared", active["task_id"], self.attempt_id,
                             {"commit": commit, "branch": f"attempt/{self.run_id}/{self.attempt_id}"})
