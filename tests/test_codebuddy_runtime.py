from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import patch

from se_agent.codebuddy_runtime import CodeBuddy, cli_node


class CodeBuddyRuntimeTest(TestCase):
    def test_model_preferences_survive_restart_and_limit_arguments(self):
        from se_agent.codebuddy_models import parse_models
        from se_agent.agent_client import AgentConfigurationError

        self.runtime._catalog = parse_models({"availableModels": [
            {"modelId":"hy4flash-free", "_meta":{"effortOptions":[{"value":"high"}]}},
            {"modelId":"bad & cmd"}]})
        self.assertEqual(len(self.runtime.catalog()["models"]), 1)
        for model, depth in [("hy4flash-free", "max"), ("bad & cmd", "high"), ("", "high")]:
            with self.assertRaises(AgentConfigurationError):
                self.runtime.configure("save", model, depth)
        self.runtime.configure("save", "hy4flash-free", "high")
        restored = CodeBuddy(self.runtime.database_path, executable="codebuddy")
        for mode in ("ask", "craft"):
            args, _ = restored._arguments(mode=mode)
            self.assertEqual(args[args.index("--model")+1], "hy4flash-free")
            self.assertEqual(args[args.index("--effort")+1], "high")
        restored.configure("save", "", "")
        self.assertNotIn("--model", restored._arguments(mode="ask")[0])

    def test_test_connection_does_not_overwrite_preference(self):
        self.runtime._catalog = {"models":[{"id":"demo", "levels":["high"]}]}
        def probe(*args, **kwargs):
            command, _ = self.runtime._arguments(mode="ask")
            self.assertIn("demo", command)
            return {"ok":True}
        with patch.object(self.runtime, "_call_json", side_effect=probe):
            self.assertTrue(self.runtime.configure("test", "demo", "high")["ok"])
        self.assertNotIn("--model", self.runtime._arguments(mode="ask")[0])

    def test_standalone_review_and_edit_modes(self):
        args, _ = self.runtime._arguments(mode="ask")
        self.assertNotIn("--agent-mode", args)
        self.assertEqual(args[args.index("--tools")+1], "Read,Glob,Grep")
        self.assertNotIn("acceptEdits", args)
        self.assertEqual(args.count("stream-json"), 2)
        args, _ = self.runtime._arguments(mode="craft", permissions=["Bash(pytest)"])
        self.assertNotIn("--agent-mode", args)
        self.assertIn("acceptEdits", args)
        self.assertNotIn("Bash(pytest)", args)
        self.assertEqual(args[args.index("--tools")+1], "Read,Glob,Grep,Write,Edit")
        self.assertIn("Bash", args[args.index("--disallowedTools")+1].split(","))

    def test_windows_cli_and_desktop_use_distinct_arguments(self):
        self.runtime.executable = Path("codebuddy.cmd")
        command, _ = self.runtime._arguments(mode="ask")
        self.assertNotIn("--agent-mode", command)
        self.assertIn("--output-format stream-json", command)
        self.runtime.executable = Path("buddycn.cmd")
        command, _ = self.runtime._arguments(mode="ask")
        self.assertIn("--cli -- -p --agent-mode ask", command)

    def _wire_cli(self, code, events):
        workdir = Path(self.runtime.database_path).parent
        with patch.object(self.runtime, "_arguments", return_value=([sys.executable, "-u", "-c", code], sys.executable)):
            return self.runtime._execute(workdir, "test", lambda *e: events.append(e),
                                         mode="craft", session=None, permissions=())

    def test_desktop_unfinished_question_is_not_a_successful_reply(self):
        from se_agent.codebuddy_runtime import CodeBuddyRecoveryRequired

        self.runtime.executable = Path("buddycn.cmd")
        args, _ = self.runtime._arguments(mode="ask")
        self.assertIn("--disallowedTools AskUserQuestion", args)
        with self.assertRaisesRegex(CodeBuddyRecoveryRequired, "中断标记"):
            self._wire_cli("""
import sys
sys.stdin.read()
print('{"type":"result","subtype":"success","is_error":false,"result":"Interrupted by user"}',flush=True)
""", [])

    def test_desktop_print_launch_reads_through_eof_before_it_can_answer(self):
        self.runtime.executable = Path("buddycn.CMD")
        with patch("se_agent.codebuddy_runtime.CLI_TIMEOUT_SECONDS", 4):
            answer = self._wire_cli("""
import json, sys
packet = json.loads(sys.stdin.read())
assert packet == {"type":"user", "message":{"role":"user", "content":"test"}}
print(json.dumps(dict(type="result", result="read to EOF")), flush=True)
""", [])
        self.assertEqual(answer, ("read to EOF", None))

    def test_desktop_print_permissions_fail_without_granting_access(self):
        from se_agent.agent_client import AgentError
        self.runtime.executable = Path("buddycn.cmd")
        events = []
        with patch("se_agent.codebuddy_runtime.CLI_TIMEOUT_SECONDS", 4):
            with self.assertRaisesRegex(AgentError, "无法交互授权"):
                self._wire_cli("""
import sys
sys.stdin.read()
print('{"type":"control_request","request_id":"x","request":{"subtype":"can_use_tool"}}', flush=True)
""", events)
        self.assertEqual(events[0][1]["request_id"], "x")

    def test_stream_answers_permissions_before_result_and_closes_afterward(self):
        events = []
        answer = self._wire_cli("""
import json, sys
def emit(x): print(json.dumps(x), flush=True)
assert json.loads(sys.stdin.readline())["type"] == "user"
for i, name in enumerate(("Bash", "PowerShell")):
    request_id = str(i)
    emit(dict(type="control_request", request_id=request_id,
              request=dict(subtype="can_use_tool", tool_name=name, tool_use_id="t"+request_id,
                           input=dict(command="pwd && ls -la"))))
    p = json.loads(sys.stdin.readline())
    assert p["type"] == "control_response"
    r = p["response"]
    assert r["request_id"] == request_id and r["subtype"] == "success"
    assert r["response"]["allowed"] is False and r["response"]["tool_use_id"] == "t"+request_id
emit(dict(type="result", result="file ready", session_id="1"*24))
assert sys.stdin.readline() == ""
""", events)
        self.assertEqual(answer, ("file ready", "1" * 24))
        self.assertEqual(sum(kind == "status" for kind, _ in events), 2)

    def test_stream_answers_unknown_controls_and_rejects_duplicate_ids(self):
        from se_agent.agent_client import AgentError
        with self.assertRaisesRegex(AgentError, "repeated"):
            self._wire_cli("""
import json, sys
sys.stdin.readline()
packet = json.dumps(dict(type="control_request", request_id="r", request=dict(subtype="unknown")))
print(packet, flush=True)
response = json.loads(sys.stdin.readline())["response"]
assert response["subtype"] == "error" and response["request_id"] == "r"
print(packet, flush=True)
sys.stdin.readline()
""", [])

    def test_invalid_control_id_fails_closed(self):
        from se_agent.agent_client import AgentError
        with self.assertRaisesRegex(AgentError, "valid request ID"):
            self._wire_cli("""
import sys, time
sys.stdin.readline()
print('{"type":"control_request","request":{}}', flush=True)
time.sleep(20)
""", [])

    def test_manual_stop_is_bound_to_active_task_and_preserves_recovery_note(self):
        from se_agent.codebuddy_runtime import CodeBuddyRecoveryRequired
        target = ("task", "RUN-01", "T1")
        project = "a" * 32
        folder = Path(self.runtime.database_path).parent
        errors = []
        code = """
import json, sys, time
from pathlib import Path
sys.stdin.readline()
Path('candidate.txt').write_text('checkpoint',encoding='utf8')
print(json.dumps(dict(type='system',subtype='started')),flush=True)
time.sleep(60)
"""
        def run():
            try:
                with cli_node(*target, project_id=project):
                    self.runtime.run("work", workdir=folder, mode="craft")
            except BaseException as exc:
                errors.append(exc)
        with patch.object(self.runtime, "_arguments", return_value=([sys.executable,"-u","-c",code],sys.executable)):
            t=Thread(target=run,daemon=True)
            t.start()
            from time import monotonic,sleep
            deadline=monotonic()+5
            while not (folder/"candidate.txt").is_file() and monotonic()<deadline:
                sleep(.02)
            current=self.runtime.events(target,project_id=project)
            token=current["stop_token"]
            self.assertTrue(token)
            self.assertIsNone(self.runtime.events(target,project_id="b"*32)["stop_token"])
            with self.assertRaises(ValueError):
                self.runtime.control(target,"stop_call",project_id="b"*32,call_token=token)
            with self.assertRaises(ValueError):
                self.runtime.control(target,"stop_call",project_id=project,call_token="obsolete")
            self.runtime.control(target,"stop_call",project_id=project,call_token=token)
            t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual((folder/"candidate.txt").read_text(),"checkpoint")
        self.assertIsInstance(errors[0],CodeBuddyRecoveryRequired)
        self.assertTrue(self.runtime.events(target,project_id=project)["recovery_pending"])
        self.assertFalse(self.runtime.events(target,project_id="b"*32)["recovery_pending"])
        self.runtime.control(target,"note","preserve the candidate",project_id=project)
        with cli_node(*target,project_id=project):
            self.assertEqual(self.runtime._notes(target)[-1][1],"preserve the candidate")

    def test_timeout_returns_recovery_required(self):
        from se_agent.codebuddy_runtime import CodeBuddyRecoveryRequired
        with patch("se_agent.codebuddy_runtime.CLI_TIMEOUT_SECONDS", .15):
            with self.assertRaises(CodeBuddyRecoveryRequired):
                self._wire_cli("import sys,time; sys.stdin.readline(); time.sleep(30)", [])

    def test_error_event_keeps_partial_reply_but_reports_provider_diagnostic(self):
        from se_agent.agent_client import AgentError
        from se_agent.outcome.protocol import category

        events = []
        with self.assertRaises(AgentError) as failure:
            self._wire_cli("""
import json, sys
sys.stdin.readline()
print(json.dumps(dict(type='result', subtype='error_during_execution', is_error=True,
                      result='I have located the issue. Next I will fix it.',
                      errors=['The current usage limit does not allow this request.'])), flush=True)
sys.exit(1)
""", events)
        self.assertEqual("quota", category(failure.exception))
        self.assertIn("usage limit", str(failure.exception))
        self.assertIn("Next I will", events[-1][1]["result"])

    def test_diagnostic_wins_over_quota_text_in_partial_progress(self):
        from se_agent.outcome.protocol import category

        for errors, expected in (
            (["Authentication required. Please use /login"], "login"),
            (["connection reset"], "network"),
            ([{"message": "connection reset", "other": "not for display"}], "network"),
        ):
            with self.subTest(errors=errors):
                event = dict(is_error=True, result="Read usage limit in the docs", errors=errors)
                failure = self.runtime._failure_message(1, event)
                self.assertEqual(expected, category(failure))
                self.assertNotIn("not for display", failure)
        for errors in (None, [], ["", None, {}]):
            event = dict(is_error=True, result="connection reset", errors=errors)
            self.assertEqual("network", category(self.runtime._failure_message(1, event)))

    def test_error_result_with_exit_zero_reports_login(self):
        event = {"is_error": True, "errors": ["Authentication required. Please use /login"]}
        self.assertIn("/login", self.runtime._failure_message(0, event))
        self.assertIn("stream-json", self.runtime._failure_message(1, None))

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
