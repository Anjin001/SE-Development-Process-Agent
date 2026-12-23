"""Historical operator evidence stays scoped, immutable and separate from today's checks."""
import hashlib
import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from types import SimpleNamespace
from zipfile import ZipFile

from se_agent.outcome.board import Board
from se_agent.studio.briefing import Reading


class CitedChecks(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name).resolve()
        branch = self.repo / ".se_agent_worktrees" / ("b" * 12)
        checkout = branch / "source"
        (checkout / ".git").mkdir(parents=True)
        self.zip = branch / "evidence" / ("c" * 32) / "release.zip"
        self.zip.parent.mkdir(parents=True)
        with ZipFile(self.zip, "w") as out:
            out.writestr("app/start.bin", "main")
            out.writestr("other.bin", "other")
        self.hex = hashlib.sha256(self.zip.read_bytes()).hexdigest()
        self.note = f"原始观察 #28，归档 {self.hex}，请核对 app/start.bin。" + "补充说明" * 150
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE events(run_id,type)")
        self.reader = Reading(SimpleNamespace(supports_references=True))
        self.reader.board = Board(SimpleNamespace(db=db, _lock=RLock()))
        self.reader.run, self.reader.task_id = "r", "t"
        db.execute("INSERT INTO outcome_attempts VALUES('old','r','t','s',?)",
                   (json.dumps({"workspace": str(checkout)}),))
        for n, run, task, kind in [
            (28, "r", "t", "check"), (29, "other", "t", "check"),
            (30, "r", "other", "check"), (31, "r", "t", "reply"),
        ]:
            data = dict(tool="workbench", commit_sha="b" * 40, status="passed", kind="test",
                        check_id=str(n), folder="c" * 32, exit_code=0,
                        files=[dict(name="release.zip", sha256=self.hex, size=self.zip.stat().st_size)])
            db.execute("INSERT INTO outcome_journal VALUES(?,?,?,'old',?,?,1)",
                       (n, run, task, kind, json.dumps(data)))

    def source(self):
        return json.loads(self.reader.sources["steward_followup"])

    def test_exact_original_and_archive_member_are_reachable_without_approving_anything(self):
        note = self.note + " #29 #30 #31 #28 ＃28 #999999999999999999999"
        writes = self.reader.board.db.total_changes
        self.assertTrue(self.reader.attach_followup(note, review_repo=self.repo))
        data = self.source()
        self.assertEqual(data["message"], note)
        record, = data["historical_checks"]
        self.assertEqual((record["seq"], record["attempt"], record["check"]["check_id"]), (28, "old", "28"))
        self.assertEqual(record["files"][0]["sha256"], self.hex)
        self.assertEqual(record["rechecked_members"], [
            dict(archive_sha256=self.hex, name="app/start.bin", size=4, sha256=hashlib.sha256(b"main").hexdigest())
        ])
        self.assertNotIn(str(self.repo), self.reader.sources["steward_followup"])
        self.assertEqual(self.reader.board.db.total_changes, writes)
        self.assertFalse((self.zip.parent / "app").exists())

    def test_removed_or_replaced_archives_are_only_history(self):
        old = self.zip.read_bytes()
        for repo, content, note in [
            (self.repo.parent, old, self.note),
            (self.repo, old, self.note.replace(self.hex, "d" * 64)),
            (self.repo, old, self.note.replace("app/start.bin", "missing")),
            (self.repo, b"!" * len(old), self.note),
            (self.repo, None, self.note),
        ]:
            if content is None:
                self.zip.unlink()
            else:
                self.zip.write_bytes(content)
            self.assertTrue(self.reader.attach_followup(note, review_repo=repo))
            row, = self.source()["historical_checks"]
            self.assertNotIn("rechecked_members", row)
            self.assertEqual(row["files"][0]["sha256"], self.hex)

    def test_followups_are_optional_and_only_reference_scoped_checks(self):
        self.assertFalse(self.reader.attach_followup("问题 #29 #30 #31"))
        self.assertFalse(self.reader.attach_followup("请继续"))
        self.assertFalse(self.reader.sources)
        note = "开头" * 180 + "原始证据放在中间" + "末尾" * 180
        self.assertTrue(self.reader.attach_followup(note, shortened=True))
        self.assertEqual(self.source(), dict(message=note, historical_checks=[]))
        self.assertFalse(Reading(SimpleNamespace()).attach_followup(note, shortened=True))
