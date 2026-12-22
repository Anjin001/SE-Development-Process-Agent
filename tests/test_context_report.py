import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from eval.context_report import report


class ContextReport(unittest.TestCase):
    def setUp(self):
        location = tempfile.TemporaryDirectory()
        self.addCleanup(location.cleanup)
        self.path = Path(location.name, "中文 & 项目 #1.sqlite3")
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE runs(id, project_id, state);
                CREATE TABLE run_tasks(run_id, state);
                CREATE TABLE outcome_actions(run, owner, intent, state, payload);
                CREATE TABLE outcome_journal(seq, run, kind, body);
                CREATE TABLE studio_contexts(seq, run, project, reads);
                CREATE TABLE release_receipts(run_id, project_id);
                INSERT INTO runs VALUES ('R1','A','active'), ('R2','B','completed');
                INSERT INTO run_tasks VALUES ('R1','running'), ('R2','approved');
                INSERT INTO outcome_actions VALUES ('R1','steward','repair','queued','PRIVATE');
                INSERT INTO release_receipts VALUES ('R2','B');
            """)
            def record(seq, kind, run="R1", **fields):
                db.execute("INSERT INTO outcome_journal VALUES(?,?,?,?)",
                           (seq, run, kind, json.dumps(dict(fields, text="PRIVATE"))))

            record(1, "prompt", inline_chars=100, full_chars=650, selection=dict(
                parts={"confirmed": 42}, budget={"saved": 150, "over": 4},
                assignment={"origin": "planner", "text": "PRIVATE"}, repository={"files": 7},
                memory=[{"observation": "PRIVATE"}],
            ))
            reads = [dict(mode="index"), dict(query="PRIVATE", hits=[{"source": "PRIVATE"}]),
                     dict(found=False), dict(mode="read", start=10, end=30)]
            db.execute("INSERT INTO studio_contexts VALUES(1,'R1','A',?)", (json.dumps(reads),))
            record(2, "prompt")
            record(3, "check", status="failed", carried_from="上一批")
            record(4, "check_plan", shared=3, evidence_from=["S1"])
            record(5, "check", status="passed")
            record(6, "manual", run="R2")
            record(7, "blocked")
            record(8, "diagnosis")
            record(9, "prompt", run="R2")
            db.commit()

    def test_explicit_control_sources_do_not_guess_legacy_events_or_expose_payloads(self):
        self.assertIsNone(report(self.path, "R1")["dispatch"])
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE events(run_id,type,payload)")
            db.executemany("INSERT INTO events VALUES(?,?,?)", [
                ("R1", "run.paused", json.dumps(dict(origin="system", detail="PRIVATE"))),
                ("R1", "run.paused", json.dumps(dict(origin="operator"))),
                ("R1", "run.resumed", json.dumps(dict(origin="operator"))),
                ("R1", "run.resumed", json.dumps(dict(origin="PRIVATE"))),
                ("R1", "run.resumed", "{}"),
                ("R1", "run.paused", None),
                ("R1", "run.paused", "incomplete"),
                ("R1", "run.started", "{}"),
                ("R2", "run.resumed", json.dumps(dict(origin="operator"))),
            ])
            db.commit()
        value = report(self.path, "R1")
        self.assertEqual(value["dispatch"], {
            "paused": {"system": 1, "operator": 1, "unknown": 2},
            "resumed": {"operator": 1, "unknown": 2},
        })
        self.assertNotIn("PRIVATE", json.dumps(value))

    def test_consultations_count_their_reads_and_unlaunched_checks_are_not_replays(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO outcome_journal VALUES(10,'R1','consult_request',?)",
                       (json.dumps(dict(prompt="PRIVATE", action="consultation")),))
            db.execute("INSERT INTO studio_contexts VALUES(10,'R1','A',?)",
                       (json.dumps([dict(mode="read", start=0, end=2)]),))
            db.execute("INSERT INTO outcome_journal VALUES(11,'R1','check',?)",
                       (json.dumps(dict(status="failed", execution="not_started", carried_from="earlier")),))
            db.commit()
        result = report(self.path, "R1")
        self.assertEqual(result["context"]["consultation_prompts"], 1)
        self.assertEqual(result["context"]["prompt_records"], 3)
        self.assertEqual(result["context"]["returned_content"], 3)
        self.assertEqual(result["events"]["checks_not_started"], 1)
        self.assertEqual(result["events"]["inherited_plan_rechecks"], 1)
        self.assertNotIn("PRIVATE", json.dumps(result))

    def test_report_scopes_reads_counts_and_keeps_private_text_out(self):
        original = hashlib.sha256(self.path.read_bytes()).digest()
        info = report(self.path, "R1")
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).digest(), original)
        self.assertNotIn("PRIVATE", json.dumps(info))
        self.assertEqual(info["release_receipts"], 0)
        self.assertEqual(info["tasks"], {"running": 1})
        self.assertEqual(info["brief_origins"], {"planner": 1})
        self.assertEqual(info["context"]["prompt_records"], 2)
        self.assertEqual(info["context"]["snapshots"], 1)
        self.assertEqual(info["context"]["tool_requests"], 4)
        self.assertEqual(info["context"]["returned_content"], 2)
        self.assertEqual(info["context"]["misses"], 1)
        self.assertEqual(info["context"]["over_target"], 1)
        self.assertEqual(info["characters"]["sent"], 100)
        self.assertEqual(info["check_records"], {"passed": 1, "failed": 1})
        self.assertEqual(info["events"]["shared_check_references"], 3)
        self.assertEqual(info["events"]["inherited_plan_rechecks"], 1)
        self.assertEqual(info["events"]["manual"], 0)
        self.assertEqual(info["actions"][0]["owner"], "steward")
        other = report(self.path, "R2")
        self.assertEqual(other["context"]["with_budget"], 0)
        self.assertEqual(other["release_receipts"], 1)
        self.assertEqual(other["events"]["manual"], 1)
        self.assertFalse(other["check_records"])

    def test_missing_run_or_db_never_creates_or_falls_back(self):
        with self.assertRaises(ValueError):
            report(self.path, "R1' OR 1=1 --")
        missing = self.path.parent / "missing.db"
        with self.assertRaises(FileNotFoundError):
            report(missing, "R1")
        self.assertFalse(missing.exists())
