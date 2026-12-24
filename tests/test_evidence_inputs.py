"""Real branch resume, review and release, with simulated model calls."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import unittest
from zipfile import ZipFile

import test_outcome_continuation as continuation
from se_agent.contracts import InvalidReference, InvalidState
from se_agent.outcome import supplements
from se_agent.outcome.protocol import Blocked
from se_agent.studio.incoming import Incoming


def observations():
    b = BytesIO()
    with ZipFile(b, "w") as z:
        z.writestr("独立观察.txt", "这份附件只是测试输入")
    return b.getvalue()


class EvidenceInputs(unittest.TestCase):
    setUp = continuation.ResumeCandidate.setUp
    pause = continuation.ResumeCandidate.pause
    resume = continuation.ResumeCandidate.resume

    def test_upload_is_bound_reviewed_and_not_shipped(self):
        self.pause()
        f, data = self.f, observations()
        p = f.pipeline
        p.incoming = Incoming()
        self.addCleanup(p.incoming.close)
        origin = supplements.binding(p, self.pid, self.run_id, "T3")
        upload = p.incoming.preview("w", origin, BytesIO(data), len(data), material=True)
        body = dict(owner="w", request_id="observation", text="核对同版主界面", ticket=upload["ticket"])
        for task, owner in [("T1", "w"), ("T3", "other")]:
            with self.assertRaises(InvalidState):
                supplements.submit(p, self.pid, self.run_id, task, dict(body, owner=owner))
        item = supplements.submit(p, self.pid, self.run_id, "T3", body)["item"]
        self.assertEqual(item["sha256"], sha256(data).hexdigest())
        board = p.db.board
        repo = Path(p.workspace.delivery.target(self.pid)["repo"])
        clean = f.home / "independent"
        clean.mkdir()
        args = (board, self.run_id, repo, clean)
        self.assertFalse(supplements.guide(board, self.run_id, "T1", repo, clean))
        supplements.stage_check(*args, {"argv": ["python", "unrelated.py"]})
        saved = clean / item["path"]
        self.assertFalse(saved.exists())
        spec = dict(argv=["python", "assertion.py", item["path"]])
        supplements.stage_check(*args, spec)
        self.assertEqual(data, saved.read_bytes())
        saved.write_bytes(b"local edits")
        self.assertIn("外部观察", supplements.guide(board, self.run_id, "T3", repo, clean))
        self.assertEqual(data, saved.read_bytes())
        self.assertEqual("paused", p.public(self.key)["status"])
        self.resume()
        prompts = [r["body"]["text"] for r in board.journal(self.run_id, "T3", limit=200)
                   if r["kind"] == "prompt" and r["body"]["action"] == "review"]
        self.assertIn(item["path"], prompts[-1])
        self.assertIn("核对同版主界面", prompts[-1])
        with ZipFile(Path(p.public(self.key)["delivery"]["release_directory"]) / "source.zip") as z:
            self.assertNotIn(item["path"], z.namelist())
        with self.assertRaises(InvalidState):
            supplements.binding(p, self.pid, self.run_id, "T3")

    def test_original_archive_is_verified_and_edits_rejected(self):
        prior = self.pause()
        f, data = self.f, observations()
        p = f.pipeline
        board = p.db.board
        root = Path(prior["workspace"]).parent / "evidence" / ("2" * 32)
        root.mkdir(parents=True)
        archive = root / "initial.zip"
        archive.write_bytes(data)
        record = dict(tool="workbench", commit_sha="a" * 40, folder=root.name,
                      files=[dict(name=archive.name, size=len(data), sha256=sha256(data).hexdigest())])
        seq = board.put(self.run_id, "T3", self.first, "check", record)
        body = dict(owner="w", request_id="original", text="核对跨节点交接", seq=seq, path=archive.name)
        def send(**updates):
            return supplements.submit(p, self.pid, self.run_id, "T4", dict(body, **updates))
        with self.assertRaises(InvalidReference):
            send(path="../other.zip")
        with self.assertRaises(InvalidReference):
            send(seq=seq + 200)
        receipt = send()
        self.assertEqual(receipt["item"]["seq"], seq)
        self.assertEqual(receipt["item"]["source"], "T3")
        self.assertTrue(send()["duplicate"])
        archive.write_bytes(b"tampered")
        with self.assertRaises((InvalidState, Blocked)):
            send()
