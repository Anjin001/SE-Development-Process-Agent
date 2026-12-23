"""Check a real Git tree without relying on a model or the current user workspace."""

import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from se_agent.contracts import InvalidReference, InvalidState
from se_agent.outcome import landmarks
from se_agent.outcome.board import SCHEMA
from se_agent.outcome.branches import git


class RecoveryPoints(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve()
        self.root = root = self.repo / ".se_agent_worktrees" / "0123456789ab" / "source"
        root.mkdir(parents=True)
        git(root, "init", "-q")
        for name in ["readme", "obsolete"]:
            (root / name).write_bytes(b"original\n")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "base")
        self.base = git(root, "rev-parse", "HEAD")
        self.data = dict(checkout=self.base, base=self.base, workspace=str(root), inputs=[],
                         spec_ref=dict(id="s", version=1))

    def library(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
          CREATE TABLE events(run_id,type);
          CREATE TABLE attempts(id PRIMARY KEY,run_id,task_id,number);
          INSERT INTO attempts VALUES('a','r','T1',1);
        """ + SCHEMA + """
          INSERT INTO outcome_attempts VALUES('a','r','T1','inputs','{}');
        """)
        return db

    def test_handback_preserves_new_deleted_and_staged_without_touching_the_index(self):
        root = self.root
        (root / "readme").write_bytes(b"staged")
        git(root, "add", "readme")
        (root / "readme").write_bytes(b"user changed this\n")
        (root / "obsolete").unlink()
        (root / "added").write_bytes(b"new file")
        idx = root / ".git" / "index"
        before = idx.read_bytes()
        saved = landmarks.protect(root, self.data)
        self.assertEqual(before, idx.read_bytes())
        self.assertEqual(self.base, git(root, "rev-parse", "HEAD"))
        self.assertEqual(b"staged", git(root, "show", ":readme", raw=True))
        self.assertEqual(["added", "readme"], git(root, "ls-tree", "--name-only", saved["candidate"]).splitlines())
        self.assertEqual("user changed this", git(root, "show", saved["candidate"] + ":readme"))
        self.assertEqual("new file", git(root, "show", saved["candidate"] + ":added"))
        self.assertFalse(landmarks.compare(root, saved, root)["changes"])
        (root / "added").unlink()
        (root / "renamed").write_bytes(b"new file")
        (root / "readme").write_bytes(b"current\n")
        result = landmarks.compare(root, saved, root, "readme")
        self.assertIn("-user changed this\n+current", result["diff"])
        self.assertEqual({r["kind"] for r in result["changes"]}, {"deleted", "added", "modified"})
        self.assertEqual(before, idx.read_bytes())
        self.assertEqual(b"current\n", (root / "readme").read_bytes())
        with self.assertRaises(InvalidReference):
            landmarks.compare(root, saved, root, "../outside")

    def test_scoped_immutable_references_and_missing_object(self):
        db, other = self.library(), self.library()
        original = landmarks.protect(self.root, self.data)
        (self.root / "readme").write_bytes(b"new")
        newer = landmarks.protect(self.root, self.data)
        for conn in (db, other):
            for source in (original, original, newer):
                landmarks.remember(conn, "r", "T1", "a", "inputs", "candidate", source)
        db.execute("PRAGMA query_only=ON")
        rows = landmarks.history(db, "r", "T1")
        self.assertEqual([newer["tree"], original["tree"]], [r["tree"] for r in rows])
        key = rows[0]["id"]
        with self.assertRaises(InvalidReference):
            landmarks.load(other, "r", "T1", key)
        with self.assertRaises(InvalidReference):
            landmarks.load(db, "r", "T2", key)
        saved = landmarks.load(db, "r", "T1", key)
        self.assertNotIn("workspace", rows[0])
        self.assertEqual(self.root, landmarks.folder(self.repo, saved))
        with self.assertRaises(InvalidState):
            landmarks.folder(self.repo / "other", saved)
        sha = saved["candidate"]
        (self.root / ".git" / "objects" / sha[:2] / sha[2:]).rename(self.repo / "detached")
        with self.assertRaises(InvalidState):
            landmarks.verify(self.root, saved)
        self.assertEqual(2, len(landmarks.history(db, "r", "T1")))
        self.assertEqual(b"new", (self.root / "readme").read_bytes())

        # Simulate losing the source object after the operator has already submitted the request.
        from contextlib import nullcontext
        from types import SimpleNamespace
        from threading import RLock
        from se_agent.outcome import resume
        from se_agent.outcome.protocol import digest

        db.execute("PRAGMA query_only=OFF")
        db.executescript("CREATE TABLE runs(id,plan_version); INSERT INTO runs VALUES('r',1);"
                         "INSERT INTO outcome_actions(run,task,request_id,state) VALUES('r','T1','q','queued');")
        choice = dict(point=key, state_id=digest(*landmarks._work(self.root)))
        anchor = dict(attempt="a", version=1, stamp="inputs")
        queued = [dict(request_id="q", payload=dict(recovery=choice, resume_anchor=anchor))]
        board = SimpleNamespace(store=SimpleNamespace(_lock=RLock(), tx=lambda: nullcontext(db)), db=db,
                                pending=lambda *_: queued, parked=lambda _: set())
        log = []
        worker = SimpleNamespace(board=board, run="r", tid="T1", stamp="inputs", branch=SimpleNamespace(repo=self.repo),
                                 log=lambda *args: log.append(args))
        self.assertEqual(({}, None), resume.activate(worker, dict(self.data, attempt="a")))
        self.assertEqual("superseded", db.execute("SELECT state FROM outcome_actions").fetchone()[0])
        self.assertEqual("recovery_skipped", log[0][0])
        self.assertEqual(b"new", (self.root / "readme").read_bytes())
