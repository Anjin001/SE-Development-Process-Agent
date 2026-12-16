"""Commit verification against a real repository: reachability, ancestry, scope."""
import shutil
import subprocess
import unittest
from datetime import datetime, timezone
from pathlib import Path

from se_agent.contracts import OutputInvalid
from se_agent.gitcheck import CommitVerifier
from se_agent.store import Store

FIXTURE = Path(__file__).with_name("_git_fixture")


def git(repo, *args):
    result = subprocess.run(["git", "-C", str(repo), *args],
                            capture_output=True, text=True)
    if result.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {result.stderr}")
    return result.stdout.strip()


class Repo:
    def __init__(self, path):
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)
        git(self.path, "init", "-q")
        git(self.path, "config", "user.name", "tester")
        git(self.path, "config", "user.email", "tester@example.com")

    def commit(self, name, content, message):
        target = self.path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        git(self.path, "add", name)
        git(self.path, "commit", "-q", "-m", message)
        return git(self.path, "rev-parse", "HEAD")


class GitCase(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(FIXTURE, ignore_errors=True)
        self.repo = Repo(FIXTURE)
        self.c1 = self.repo.commit("app/status.py", "v1\n", "add status")
        self.c2 = self.repo.commit("app/status.py", "v2\n", "change status")
        self.c3 = self.repo.commit("docs/notes.md", "notes\n", "add notes")
        self.verifier = CommitVerifier(FIXTURE)

    def tearDown(self):
        shutil.rmtree(FIXTURE, ignore_errors=True)


class VerifierTest(GitCase):
    def test_filename_and_both_sides_of_a_rename_are_literal(self):
        git(FIXTURE, "config", "core.quotePath", "true")
        old, new = "界面 1/ 云汐拼落.html", "界面 1/试卷 第1份.html"
        first = self.repo.commit(old, "title", "add UI")
        self.assertIn(old, self.verifier.tracked_paths(first))
        self.assertEqual(self.verifier.changed_paths(first), [old])
        git(FIXTURE, "mv", old, new)
        git(FIXTURE, "commit", "-qm", "rename")
        second = self.verifier.head()
        self.assertCountEqual(self.verifier.changed_paths(second, first), [old, new])
        with self.assertRaises(OutputInvalid):
            self.verifier.verify(second, first, allowed_paths=[new])
        self.verifier.verify(second, first, allowed_paths=[old, new])

    def test_accepts_a_commit_inside_the_write_scope(self):
        self.assertIsNone(self.verifier.verify(self.c2,
                                               allowed_paths=["app/status.py"]))

    def test_rejects_changes_outside_the_write_scope(self):
        with self.assertRaises(OutputInvalid) as caught:
            self.verifier.verify(self.c3, allowed_paths=["app/status.py"])
        self.assertEqual(caught.exception.code, "OUTPUT_INVALID")
        self.assertEqual(caught.exception.details["paths"], ["docs/notes.md"])

    def test_directory_scope_covers_its_children(self):
        self.assertIsNone(self.verifier.verify(self.c3, allowed_paths=["docs"]))

    def test_rejects_an_unreadable_commit(self):
        with self.assertRaises(OutputInvalid) as caught:
            self.verifier.verify("d" * 40)
        self.assertIn("不可读", caught.exception.message)

    def test_requires_the_commit_to_descend_from_checkout(self):
        with self.assertRaises(OutputInvalid):
            self.verifier.verify(self.c1, checkout_commit=self.c2)
        self.assertIsNone(self.verifier.verify(self.c2, checkout_commit=self.c1))

    def test_requires_upstream_shas_to_be_merged_in(self):
        self.assertIsNone(self.verifier.verify(self.c2, required_shas=[self.c1]))
        with self.assertRaises(OutputInvalid) as caught:
            self.verifier.verify(self.c1, required_shas=[self.c2])
        self.assertEqual(caught.exception.details["missing"], [self.c2])

    def test_changed_paths_use_the_checkout_as_base(self):
        self.assertEqual(self.verifier.changed_paths(self.c2, self.c1), ["app/status.py"])

    def test_revision_rejects_overwritten_outputs_and_keeps_scope_checks(self):
        self.assertTrue(self.verifier.same_approved_paths(self.c2, self.c3, ["app/status.py"]))
        self.assertFalse(self.verifier.same_approved_paths(self.c1, self.c3, ["app/status.py"]))
        self.assertFalse(self.verifier.same_approved_paths(self.c1, self.c3, ["app/missing.py"]))
        unrelated = self.repo.commit("app/status.py", "v3\n", "unapproved checkout change")
        with self.assertRaises(OutputInvalid) as caught:
            self.verifier.verify_checkout(unrelated, self.c3, [self.c1])
        self.assertEqual(caught.exception.details["paths"], ["app/status.py"])


def task(task_id, writes, depends_on=()):
    return {"id": task_id, "title": task_id, "phase": "development", "role": "develop",
            "depends_on": list(depends_on), "write_paths": [writes],
            "outputs": [{"id": "OUT-01", "kind": "git_commit", "path": writes}],
            "requirement_ids": [], "decision_ids": [], "open_item_ids": [],
            "estimate_seconds": 300, "review_required": False,
            "completion_condition": f"{task_id} 可读。"}


SPEC = {"id": "SPEC-01", "version": 1, "status": "confirmed", "markdown": "# 规格",
        "decisions": [], "open_items": []}


class StoreVerificationTest(GitCase):
    def test_revision_reuses_only_unchanged_scope_and_dispatches_fresh_verification(self):
        git(self.repo.path, "switch", "-c", "independent-feature", self.c1)
        feature = self.repo.commit("app/feature.py", "unchanged feature\n", "implement feature")
        git(self.repo.path, "merge", "--no-edit", self.c2)
        joined = git(self.repo.path, "rev-parse", "HEAD")
        integrated = self.repo.commit("app/main.py", "integration\n", "integrate")
        release = self.repo.commit("tests/test_main.py", "verification\n", "verify")
        old_spec = {**SPEC, "decisions":[{"id":"DEC-01", "choice":"状态默认启用"}]}
        new_spec = {**old_spec, "version":2, "decisions":[{"id":"DEC-01", "choice":"状态默认停用"}]}
        tasks = [
            task("T1", "app/feature.py"),
            dict(task("T2", "app/status.py"), decision_ids=["DEC-01"]),
            dict(task("T3", "app/main.py", ["T1", "T2"]), phase="integration"),
            dict(task("T4", "tests/test_main.py", ["T3"]), phase="verification"),
        ]
        store = Store(":memory:", verifier=self.verifier)
        self.addCleanup(store.close)
        store.create_project("P1")
        store.save_spec("P1", old_spec)
        plan = store.create_plan("P1", old_spec, self.c1, 2, tasks)
        old = store.create_run("P1", plan["id"], plan["version"], "auto")
        for batch in ({"T1":(feature, self.c1), "T2":(self.c2, self.c1)},
                      {"T3":(integrated, joined)}, {"T4":(release, integrated)}):
            requests = store.claim(old["id"], "w1")
            self.assertEqual({request["task"]["id"] for request in requests}, batch.keys())
            for request in requests:
                commit, checkout = batch[request["task"]["id"]]
                store.submit(old["id"], {"attempt_id":request["attempt_id"], "status":"succeeded",
                             "checkout_commit":checkout, "artifacts":[{"output_id":"OUT-01", "commit_sha":commit}]}, "w1")
        self.assertEqual(store.snapshot(old["id"])["state"], "completed")

        store.save_spec("P1", new_spec)
        plan = store.create_plan("P1", new_spec, release, 2, tasks)
        source = {"run_id":old["id"], "git_commit":release}
        new = store.create_run("P1", plan["id"], plan["version"], "auto", revision_source=source)
        self.assertEqual(new["tasks"]["T1"]["state"], "done")
        self.assertFalse(new["tasks"]["T1"]["attempts"])
        self.assertEqual(new["tasks"]["T1"]["reused_from"]["from_run"], old["id"])
        self.assertEqual(new["tasks"]["T1"]["artifacts"][0]["commit_sha"], feature)
        ready = store.claim(new["id"], "w1")
        self.assertEqual([request["task"]["id"] for request in ready], ["T2"])
        updated = self.repo.commit("app/status.py", "v3\n", "update status")
        store.submit(new["id"], {"attempt_id":ready[0]["attempt_id"], "status":"succeeded",
                     "checkout_commit":release, "artifacts":[{"output_id":"OUT-01", "commit_sha":updated}]}, "w1")
        integration = store.claim(new["id"], "w1")[0]
        self.assertEqual(integration["task"]["id"], "T3")
        self.assertEqual([(item["task_id"], item["commit_sha"]) for item in integration["inputs"]],
                         [("T1", feature), ("T2", updated)])
        store.submit(new["id"], {"attempt_id":integration["attempt_id"], "status":"succeeded",
                     "checkout_commit":updated, "artifacts":[{"output_id":"OUT-01", "commit_sha":updated}]}, "w1")
        verification = store.claim(new["id"], "w1")[0]
        self.assertEqual(verification["task"]["id"], "T4")
        self.assertEqual(verification["revision_source"], source)
        store.submit(new["id"], {"attempt_id":verification["attempt_id"], "status":"succeeded",
                     "checkout_commit":updated, "artifacts":[{"output_id":"OUT-01", "commit_sha":updated}]}, "w1")
        notes_spec = {**new_spec, "version":3, "markdown":"# 规格\n\n## 人工补充说明\n\n所有模块应补充操作日志。"}
        store.save_spec("P1", notes_spec)
        plan = store.create_plan("P1", notes_spec, updated, 2, tasks)
        following = store.create_run("P1", plan["id"], plan["version"], "auto",
                                     revision_source={"run_id":new["id"], "git_commit":updated})
        self.assertFalse(any(task.get("reused_from") for task in following["tasks"].values()))
        self.assertEqual(following["tasks"]["T1"]["state"], "ready")

    def start(self, plan_tasks, base):
        store = Store(":memory:", now=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc),
                      verifier=self.verifier)
        store.create_project("P1")
        store.save_spec("P1", SPEC)
        plan = store.create_plan("P1", SPEC, base, 2, plan_tasks)
        run = store.create_run("P1", plan["id"], plan["version"], "auto")
        return store, run["id"]

    def submitted(self, store, run_id, commit):
        request = store.claim(run_id, "w1")[0]
        return store.submit(run_id, {"attempt_id": request["attempt_id"],
                                     "status": "succeeded",
                                     "artifacts": [{"output_id": "OUT-01",
                                                    "kind": "git_commit",
                                                    "commit_sha": commit}],
                                     "provider": "mock"}, "w1")

    def test_unreadable_commit_fails_the_attempt(self):
        store, run_id = self.start([task("T1", "app/status.py")], self.c1)
        try:
            snapshot = self.submitted(store, run_id, "d" * 40)
            self.assertEqual(snapshot["tasks"]["T1"]["state"], "failed")
            self.assertIn("OUTPUT_INVALID",
                          snapshot["tasks"]["T1"]["attempts"][0]["error"])
        finally:
            store.close()

    def test_in_scope_commit_is_accepted(self):
        store, run_id = self.start([task("T1", "app/status.py")], self.c1)
        try:
            snapshot = self.submitted(store, run_id, self.c2)
            self.assertEqual(snapshot["tasks"]["T1"]["state"], "done")
            self.assertEqual(snapshot["tasks"]["T1"]["artifacts"][0]["commit_sha"],
                             self.c2)
        finally:
            store.close()

    def test_out_of_scope_commit_is_rejected(self):
        store, run_id = self.start([task("T1", "app/status.py")], self.c1)
        try:
            snapshot = self.submitted(store, run_id, self.c3)
            self.assertEqual(snapshot["tasks"]["T1"]["state"], "failed")
            self.assertIn("docs/notes.md",
                          snapshot["tasks"]["T1"]["attempts"][0]["error"])
        finally:
            store.close()

    def test_downstream_must_have_merged_the_upstream_commit(self):
        store, run_id = self.start(
            [task("T1", "app/status.py"), task("T2", "docs/notes.md", ["T1"])], self.c1)
        try:
            self.submitted(store, run_id, self.c2)          # T1 delivers c2
            snapshot = self.submitted(store, run_id, self.c1)   # T2 reports an old commit
            self.assertEqual(snapshot["tasks"]["T2"]["state"], "failed")
            self.assertIn("上游提交未纳入",
                          snapshot["tasks"]["T2"]["attempts"][0]["error"])
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
