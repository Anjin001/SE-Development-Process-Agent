"""Dependency changes must trigger a real check even for indirect resource access."""

import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import RLock
import unittest
from types import SimpleNamespace

import test_outcome_flow as flow
from se_agent.outcome import handoffs
from se_agent.outcome.board import Board
from se_agent.outcome.branches import Branch, changed, git


class DraftInputs(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        repo = Path(temp.name).resolve()
        git(repo, "init", "-q")
        (repo / "style").write_bytes(b"old")
        (repo / "unused").write_bytes(b"old")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "base")
        base = git(repo, "rev-parse", "HEAD")
        spec = dict(id="spec", version=2)
        policy = dict(build_material={"sha256": "e" * 64})
        task = dict(id="front", phase="development")
        req = dict(run_id="run", task=task, base_commit=base, inputs=[], attempt_id="prior", spec_ref=spec)
        self.old = old = Branch(repo, req)
        old.init()
        old.merge(None)
        (old.path / "style").write_bytes(b"saved draft")
        (old.path / "unused").unlink()
        (old.path / "test.py").write_text("print('new check')")
        sha, self.paths = old.save("saved before adding an upstream task")
        data = dict(workspace=str(old.path), checkout=base, inputs=[], category="reassign",
                    candidate=sha, tree=git(old.path, "rev-parse", "HEAD^{tree}"), paths=self.paths,
                    required=[dict(argv=["stale"])], last_results=[dict(status="passed")])
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
          CREATE TABLE events(seq INTEGER PRIMARY KEY,run_id,type,payload);
          CREATE TABLE attempts(id PRIMARY KEY,run_id,task_id,number,state);
          INSERT INTO attempts VALUES('prior','run','front',1,'failed');
        """)
        board = Board(SimpleNamespace(db=db, _lock=RLock()))
        stamp = handoffs.input_stamp(spec, base, [], policy)
        db.execute("INSERT INTO outcome_attempts VALUES('prior','run','front',?,?)", (stamp, json.dumps(data)))
        (repo / "build").write_bytes(b"new prerequisite")
        git(repo, "add", "build")
        git(repo, "commit", "-qm", "upstream")
        current = dict(req, inputs=[dict(commit_sha=git(repo, "rev-parse", "HEAD"))], attempt_id="current")
        self.new = branch = Branch(repo, current)
        branch.init()
        branch.merge(None)
        self.saved, self.log = {}, []
        self.worker = SimpleNamespace(
            board=board, branch=branch, request=current, inputs=current["inputs"], task=task,
            run="run", tid="front", aid="current", policy=policy, resume={}, history=[],
            record=self.saved.update, log=lambda kind, row: self.log.append((kind, row)))

    def test_draft_survives_a_new_prerequisite_without_inheriting_success(self):
        self.assertIsNone(handoffs.prepare(self.worker))  # no automatic reviewer replay
        self.assertEqual(changed(self.new.path, self.new.checkout), self.paths)
        self.assertEqual((self.new.path / "style").read_bytes(), b"saved draft")
        self.assertEqual((self.new.path / "build").read_bytes(), b"new prerequisite")
        self.assertFalse((self.new.path / "unused").exists())
        self.assertEqual((self.new.path / "test.py").read_text(), "print('new check')")
        self.assertEqual(self.saved.keys(), {"draft_origin"})
        self.assertEqual(self.saved["draft_origin"]["restored"], self.paths)
        self.assertEqual(self.saved["draft_origin"]["changed"], ["build"])
        self.assertTrue(self.saved["draft_origin"]["draft"])
        self.assertEqual(self.worker.restored, self.paths)
        self.assertEqual(changed(self.old.path, "HEAD"), [])
        self.assertEqual((self.old.repo / "style").read_bytes(), b"old")

    def test_current_edits_and_changed_contract_are_never_overwritten(self):
        (self.new.path / "style").write_bytes(b"new work")
        self.assertIsNone(handoffs.prepare(self.worker))
        self.assertEqual((self.new.path / "style").read_bytes(), b"new work")
        self.assertEqual(self.saved, {})
        self.new.checkout, _ = self.new.save("conflicting upstream file")
        self.assertIsNone(handoffs.prepare(self.worker))
        self.assertEqual(self.log[-1][1]["conflicts"], ["style"])
        self.assertEqual(changed(self.new.path, self.new.checkout), [])
        self.worker.request["spec_ref"]["version"] += 1
        self.assertIsNone(handoffs._draft(self.worker))

    def test_repair_ignores_superseded_failure_and_rechecks_both_input_boundaries(self):
        board = self.worker.board
        db = board.db
        original = board.repair_source("run", "front", "front")
        self.assertEqual("prior", original["seed"]["attempt"])
        db.execute("INSERT INTO events(run_id,type,payload) VALUES('run','plan.adjusted',?)",
                   (json.dumps(dict(new_task="old-fix", repair_seed=original["seed"])),))
        db.execute("INSERT INTO attempts VALUES('integrated','run','front',2,'succeeded')")
        final = dict(checkout="base", candidate="combined", verified="combined")
        db.execute("INSERT INTO outcome_attempts VALUES('integrated','run','front','inputs',?)",
                   (json.dumps(final),))
        self.assertIsNone(board.repair_source("run", "front", "front"))
        self.assertIsNone(board.repair_seed("run", "old-fix", db.execute(
            "SELECT stamp FROM outcome_attempts WHERE attempt='prior'").fetchone()[0]))
        db.execute("INSERT INTO attempts VALUES('draft','run','verify',1,'failed')")
        draft = dict(checkout="combined", candidate="new", inputs=[dict(task_id="front", commit_sha="combined")])
        db.execute("INSERT INTO outcome_attempts VALUES('draft','run','verify','final-input',?)",
                   (json.dumps(draft),))
        source = board.repair_source("run", "verify", "front")
        db.execute("INSERT INTO events(run_id,type,payload) VALUES('run','plan.adjusted',?)",
                   (json.dumps(dict(new_task="fix", repair_seed=source["seed"])),))
        self.assertEqual("new", board.repair_seed("run", "fix", "inputs")["candidate"])
        self.assertIsNone(board.repair_seed("run", "fix", "different-inputs"))
        for changes in (dict(checkout="old"), dict(inputs=[]), dict(candidate="other"),
                        dict(inputs=[dict(task_id="other", commit_sha="combined")])):
            db.execute("UPDATE outcome_attempts SET data=? WHERE attempt='draft'",
                       (json.dumps(dict(draft, **changes)),))
            self.assertIsNone(board.repair_seed("run", "fix", "inputs"))
        db.execute("UPDATE outcome_attempts SET data=? WHERE attempt='draft'", (json.dumps(draft),))
        db.execute("INSERT INTO events(run_id,type,payload) VALUES('run','repair.withdrawn',?)",
                   (json.dumps(dict(parked=["draft"])),))
        self.assertIsNone(board.repair_seed("run", "fix", "inputs"))

    def test_dirty_or_withdrawn_attempt_does_not_supply_a_draft(self):
        (self.old.path / "style").write_bytes(b"new local work")
        self.assertIsNone(handoffs.prepare(self.worker))
        self.assertEqual(self.saved, {})
        self.assertEqual(changed(self.new.path, self.new.checkout), [])
        self.worker.board.db.execute(
            "INSERT INTO events(run_id,type,payload) VALUES('run','repair.withdrawn',?)",
            (json.dumps({"parked": ["prior"]}),))
        self.assertIsNone(handoffs._draft(self.worker))


class RecheckScope(unittest.TestCase):
    def test_does_not_overwrite_overlapping_resource_or_folder_changes(self):
        before = {"assets": "1", "unused": "2", "line": "3"}
        prior = {"assets": "2", "line": "4"}
        current = {"assets/key": "a", "line": "5", "unused": "x"}
        _, _, conflict = handoffs.overlay(before, prior, current)
        # The original file itself was modified downstream and replaced by a
        # directory upstream. Both sides of the collision belong in the review.
        self.assertEqual(["assets", "assets/key", "line", "unused"], conflict)
        restore, upstream, conflict = handoffs.overlay(before, prior, {**before, "theme": "2"})
        self.assertEqual(restore, ["assets", "line", "unused"])
        self.assertEqual(upstream, ["theme"])
        self.assertFalse(conflict)

    def test_scope_is_advisory_and_reports_a_dynamic_miss(self):
        rows = []
        first, other = [dict(kind="test", argv=["python", n], workspace="clean")
                        for n in ("direct", "indirect")]
        who = SimpleNamespace(log=lambda kind, row: rows.append(row))
        handoffs.assess(who, (None, dict(source="x", changed=["direct"])), [first, other], [
            dict(spec=first, status="passed", check_id="A"), dict(spec=other, status="failed", check_id="B")
        ])
        self.assertEqual(rows[0]["suggested"], 1)
        self.assertEqual(rows[0]["missed"], ["B"])
        self.assertEqual(rows[0]["executed"], 2)


class Revalidation(unittest.TestCase):
    def exercise(self, changed_format):
        f = flow.RealFlow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        checks = [["python", "flow.py"]]
        referred = []
        calls = []
        implementation = (
            "import page,service\nfrom pathlib import Path\n"
            "assert service.routes[page.path]=='ok'\n"
            "record=Path('records').read_text().split(',')\n"
            "assert record[0]=='7' and record[1]=='9', 'incompatible resource'\nprint('booked')\n"
        )

        def work(tid, root, req):
            if tid == "T1":
                if req["action"] == "implement":
                    f.cli.barrier.wait()
                    (root / "page.py").write_text("path='/booking'\n")
                    (root / "check-page").write_text("import page\nassert page.path.startswith('/')\n")
                    (root / "records").write_text("7,9")
                else:
                    if changed_format:
                        (root / "records").write_text("7|9")
                    else:
                        (root / "description").write_text("explanatory note")
                return dict(summary="提供筛选结果", checks=[["python", "check-page"]])
            if tid == "T3":
                calls.append(req["action"])
                if req["action"] == "implement":
                    (root / "flow.py").write_text(implementation)
                else:
                    self.assertTrue((root / "flow.py").exists())
                    (root / "flow.py").write_text(implementation.replace(".split(',')", ".replace('|',',').split(',')"))
                    return dict(summary="修复解析，保留相同的编号断言", checks=checks,
                                test_change="入口也包含自检，补充解析方式，原来要求的两个编号和不匹配断言保留。")
                return dict(summary="收取两个独立编号", checks=checks)
            if tid == "T4" and not referred:
                referred.append(True)
                return dict(repair=dict(target="T1", reason="上游提供新数据"))
        f.cli.fail = work
        f.cli.diagnosis = lambda _: dict(strategy="更新上游数据，复验下游使用方", target="T1")
        job = f.wait(f.begin(), "completed", seconds=200)
        rid = job["run_id"]
        tasks = f.store.snapshot(rid)["tasks"]
        self.assertEqual(len(tasks["T2"]["attempts"]), 1)
        self.assertEqual(len(tasks["T3"]["attempts"]), 2)
        rows = f.store.board.journal(rid, "T3", attempt=tasks["T3"]["attempts"][-1]["id"])
        self.assertIn("handoff_scope", [r["kind"] for r in rows], [r["kind"] for r in rows])
        self.assertEqual(calls, ["implement", "repair"] if changed_format else ["implement"])
        self.assertTrue(any(x["kind"] == "impact_comparison" for x in rows))
        statuses = [x["body"]["status"] for x in rows
                    if x["kind"] == "check" and "flow.py" in str(x["body"]["command"])]
        self.assertEqual(statuses, ["failed", "passed"] if changed_format else ["passed"])
        self.assertEqual(sum(x["kind"] == "verified" for x in rows), 1)
        self.assertIn("review", [x["body"].get("action") for x in rows if x["kind"] == "prompt"])

    def test_document_only_change_keeps_downstream_code_with_full_new_checks(self):
        self.exercise(False)

    def test_dynamic_resource_still_fails_before_targeted_repair(self):
        self.exercise(True)
