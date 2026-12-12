from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import patch

from se_agent.codebuddy_runtime import CodeBuddy, cli_node


class CodeBuddyRuntimeTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.runtime = CodeBuddy(Path(directory.name) / "journal.sqlite3", executable="codebuddy")

    def test_cli_timeout_preserves_previous_check_until_approval(self):
        import sqlite3
        import json
        from se_agent.store import Store

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE attempts(id,run_id,task_id,state,error,number);
            CREATE TABLE artifacts(id,run_id,task_id,output_id,commit_sha,status,version,attempt_id);
            CREATE TABLE review_records(id,run_id,task_id,expected_versions,note,decision);
        """)
        for n, path in enumerate(["tests/demo.py", "Agent", "Agent"]):
            db.execute("INSERT INTO attempts VALUES (?,1,2,'failed',?,?)",
                       (n,json.dumps({"details":{"path":path},"message":path+str(n)}),n))
        feedback = Store._repair_history(db,1,2,99)["retry_feedback"]
        self.assertIn("tests/demo.py0",feedback)
        self.assertIn("Agent2",feedback)
        db.execute("UPDATE attempts SET state='succeeded' WHERE id=1")
        self.assertEqual(Store._repair_history(db,1,2,99)["retry_feedback"],"Agent2")

    def test_worker_checkpoints_native_candidate_before_validation(self):
        from unittest.mock import Mock
        from se_agent.worker import Worker

        root = Path(self.runtime.database_path).parent
        task = {"id":"T1","outputs":[{"kind":"git_commit","path":"example.py","id":"OUT"}]}
        session = Mock()
        def edit(*args, **kwargs):
            (root / "example.py").write_text("value = 2",encoding="utf8")
            return "edited"

        with patch.object(self.runtime, "run", side_effect=edit):
            Worker(native_cli=self.runtime)._run_codebuddy_artifacts(
                root, task, {"run_id":"RUN-1","existing_files":{"example.py":"value = 1"}}, {"session":session}, None)
        session.save.assert_called_once()
        self.assertEqual(session.save.call_args.args[0],"implement:OUT")
        self.assertEqual(session.save.call_args.args[2:],("example.py","value = 2"))

    def test_conversation_pages_only_this_task_handoffs(self):
        target = ("task","RUN-05","T2")
        record = self.runtime._record
        record(("task","RUN-04","T2"),"prompt","prior run")
        record(("task","RUN-05","T5"),"prompt","other task")
        record(target,"prompt","initial")
        record(target,"cli",{"type":"assistant","message":{"content":[]}})
        record(target,"cli",{"type":"result","result":"done"})
        for n in range(49):
            record(target,"prompt",str(n))
        page = self.runtime.conversation(target)
        self.assertTrue(page["more"])
        self.assertEqual([e["body"] for e in page["events"][:2]],["initial","done"])
        tail = self.runtime.conversation(target,page["events"][-1]["seq"])
        self.assertFalse(tail["more"])
        self.assertEqual([e["body"] for e in tail["events"]],["48"])

    def test_race_challenge_matches_original_steward_contract(self):
        with patch.object(self.runtime, "run", return_value='{"question":"What should be verified?"}'):
            self.assertEqual(self.runtime("challenge", {}), "What should be verified?")

    def test_review_reads_the_final_object_after_a_tool_summary(self):
        response = 'Checked the source.\n\n```json\n{"approved":true,"reason":"Tests passed."}\n```'
        with patch.object(self.runtime, "run", return_value=response):
            self.assertEqual(self.runtime("steward_review", {}), {"approved": True, "reason": "Tests passed."})

    def test_codebuddy_can_open_the_snapshot_of_an_empty_repository(self):
        repo = Path(self.runtime.database_path).parent / "empty-repo"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.org",
                        "commit", "--allow-empty", "-qm", "Initialize"], check=True)
        with patch.object(self.runtime, "run", side_effect=lambda _, workdir: '{"modules":[]}' if workdir.is_dir() else ""):
            result = self.runtime.call_with_tools("steward_plan", {"repository": {"root": str(repo)}})
        self.assertEqual(result, {"modules": []})

    def test_human_changes_resume_same_cli_session_and_preserve_prompt(self):
        entered, finish, finished = Event(), Event(), Event()
        target = ("task", "RUN-1", "T2")
        results = []
        calls = []

        def execute(workdir, prompt, on_event, *, mode, session, permissions):
            calls.append((prompt, session))
            if len(calls) == 1:
                entered.set()
                finish.wait(10)
            return "result", "1" * 24

        def worker():
            try:
                with cli_node(*target):
                    results.append(self.runtime.run("initial", mode="craft"))
            finally:
                finished.set()

        with patch.object(self.runtime, "_execute", side_effect=execute):
            worker_thread = Thread(target=worker, daemon=True)
            worker_thread.start()
            self.assertTrue(entered.wait(5))
            self.runtime.control(target, "takeover")
            self.runtime.control(target, "note", "recheck the delivered PDF")
            finish.set()
            with self.runtime.condition:
                self.assertTrue(self.runtime.condition.wait_for(
                    lambda: self.runtime.active[target]["waiting"], timeout=5))
            self.runtime.control(target, "continue")
            self.assertTrue(finished.wait(5))

        self.assertEqual(results, ["result"])
        self.assertIn("recheck the delivered PDF", calls[1][0])
        self.assertEqual(calls[1][1], "1" * 24)
        prompts = [event["body"] for event in self.runtime.events(target)["events"] if event["kind"] == "prompt"]
        self.assertEqual(prompts, [call[0] for call in calls])
