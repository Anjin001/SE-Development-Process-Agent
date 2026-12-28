"""Run lifecycle: eight states, lease claiming, reports, review and events."""
import json
import unittest
from io import BytesIO
from unittest.mock import Mock, patch
from datetime import datetime, timedelta, timezone
from pathlib import Path

from se_agent.agent_client import ChatAgent
from se_agent.contracts import (InvalidOutput, InvalidReference, InvalidState,
                                StaleAttempt, VersionConflict)
from se_agent.execution_context import WorkerSession, initialize as initialize_checkpoints
from se_agent.store import Store
from se_agent.workspace import Workspace

SHA = "a" * 40


class Clock:
    def __init__(self):
        self.moment = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self):
        return self.moment

    def tick(self, seconds):
        self.moment += timedelta(seconds=seconds)
        return self.moment


def make_tasks(same_path=False):
    shared = "app/shared.py"
    return [
        {"id": "T1", "title": "定义状态", "phase": "prep", "role": "develop",
         "depends_on": [], "write_paths": ["app/status.py"],
         "outputs": [{"id": "OUT-01", "kind": "git_commit", "path": "app/status.py"}],
         "requirement_ids": ["REQ-01"], "decision_ids": ["DEC-01"], "open_item_ids": [],
         "estimate_seconds": 300, "review_required": False,
         "completion_condition": "状态约定可读。"},
        {"id": "T2", "title": "实现预约", "phase": "build", "role": "develop",
         "depends_on": ["T1"],
         "write_paths": [shared if same_path else "app/reservations.py"],
         "outputs": [{"id": "OUT-01", "kind": "git_commit",
                      "path": shared if same_path else "app/reservations.py"}],
         "requirement_ids": ["REQ-01"], "decision_ids": ["DEC-01"], "open_item_ids": [],
         "estimate_seconds": 600, "review_required": True,
         "completion_condition": "预约接口可读。"},
        {"id": "T3", "title": "写说明", "phase": "build", "role": "docs",
         "depends_on": ["T1"],
         "write_paths": [shared if same_path else "docs/usage.md"],
         "outputs": [{"id": "OUT-01", "kind": "text", "path": "docs/usage.md"}],
         "requirement_ids": ["REQ-01"], "decision_ids": ["DEC-01"], "open_item_ids": [],
         "estimate_seconds": 300, "review_required": False,
         "completion_condition": "说明可读。"},
        {"id": "T4", "title": "集成", "phase": "integration", "role": "develop",
         "depends_on": ["T2", "T3"], "write_paths": ["app/integration.py"],
         "outputs": [{"id": "OUT-01", "kind": "git_commit", "path": "app/integration.py"}],
         "requirement_ids": ["REQ-01"], "decision_ids": ["DEC-01"], "open_item_ids": [],
         "estimate_seconds": 300, "review_required": False,
         "completion_condition": "集成提交可读。"},
    ]


def make_spec(open_items=None):
    return {"id": "SPEC-01", "version": 1, "status": "confirmed", "selection": "merge",
            "markdown": "# 规格", "decisions": [{"id": "DEC-01", "choice": "统一状态"}],
            "open_items": open_items if open_items is not None else []}


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.store = Store(":memory:", now=self.clock)
        self.project = "PROJECT-01"
        self.store.create_project(self.project)

    def tearDown(self):
        self.store.close()

    def start(self, tasks=None, spec=None, max_parallel=2, mode="auto"):
        self.store.save_spec(self.project, spec or make_spec())
        plan = self.store.create_plan(self.project, spec or make_spec(), SHA, max_parallel,
                                      tasks or make_tasks())
        run = self.store.create_run(self.project, plan["id"], plan["version"], mode)
        return plan, run

    def succeed(self, run_id, request, commit=SHA):
        return self.store.report(run_id, request["attempt_id"], "w1", "succeeded",
                                 artifacts=[{"output_id": "OUT-01", "kind": "git_commit",
                                             "commit_sha": commit}])


class InitialStateTest(StoreTestCase):
    def test_predecessors_start_waiting_and_head_is_ready(self):
        _, run = self.start()
        states = {task_id: task["state"] for task_id, task in run["tasks"].items()}
        self.assertEqual(states["T1"], "ready")
        self.assertEqual(states["T2"], "waiting")
        self.assertEqual(states["T4"], "waiting")
        self.assertEqual(run["tasks"]["T2"]["blockers"][0]["code"], "UPSTREAM_RUNNING")

    def test_one_active_run_per_project(self):
        plan, _ = self.start()
        with self.assertRaises(InvalidState):
            self.store.create_run(self.project, plan["id"], plan["version"])


class DispatchTest(StoreTestCase):
    def test_parallel_changes_keep_attempts_and_only_use_new_slots(self):
        tasks = make_tasks()
        tasks[1]["depends_on"] = []
        tasks[2]["depends_on"] = []
        plan, run = self.start(tasks)
        rid = run["id"]
        first = self.store.claim(rid, "w1")
        self.assertEqual([r["task"]["id"] for r in first], ["T1", "T2"])
        before = self.store.snapshot(rid)
        new = self.store.set_run_parallel(self.project, rid, 1, 3)
        self.assertEqual(new, dict(plan, max_parallel=3, version=2))
        self.assertEqual(self.store.get_plan(self.project, plan["id"], 1)["plan"], plan)
        self.assertEqual(self.store.snapshot(rid)["tasks"], before["tasks"])
        self.assertEqual(self.store.set_run_parallel(self.project, rid, 2, 3), new)
        self.assertEqual(self.store.snapshot(rid)["revision"], before["revision"]+1)
        self.assertEqual([r["task"]["id"] for r in self.store.claim(rid, "w1")], ["T3"])
        self.store.set_run_parallel(self.project, rid, 2, 1)
        self.assertEqual(self.store.claim(rid, "w1"), [])
        self.assertEqual(len([t for t in self.store.snapshot(rid)["tasks"].values()
                              if t["state"] == "running"]), 3)
        self.succeed(rid, first[0])
        self.assertEqual(self.store.snapshot(rid)["tasks"]["T1"]["state"], "done")

    def test_parallel_change_cannot_resume_or_overwrite_another_version(self):
        plan, run = self.start()
        rid = run["id"]
        self.store.set_dispatch(rid, paused=True)
        for invalid in (0, -1, False, "3", 1.5):
            with self.assertRaises(InvalidReference):
                self.store.set_run_parallel(self.project, rid, 1, invalid)
        self.store.set_run_parallel(self.project, rid, 1, 3)
        with self.assertRaises(VersionConflict):
            self.store.set_run_parallel(self.project, rid, 1, 4)
        self.assertEqual(self.store.snapshot(rid)["dispatch"], "paused")
        self.assertEqual(self.store.claim(rid, "w1"), [])
        self.assertEqual(self.store.latest_plan_version(self.project, plan["id"]), 2)

    def test_claim_respects_concurrency_limit(self):
        _, run = self.start(max_parallel=1)
        self.assertEqual(len(self.store.claim(run["id"], "w1")), 1)
        self.assertEqual(self.store.claim(run["id"], "w1"), [])

    def test_overlapping_write_paths_are_serialized(self):
        _, run = self.start(tasks=make_tasks(same_path=True), max_parallel=4)
        first = self.store.claim(run["id"], "w1")
        self.assertEqual([item["task"]["id"] for item in first], ["T1"])
        self.succeed(run["id"], first[0])
        second = self.store.claim(run["id"], "w1")
        self.assertEqual(len(second), 1)
        self.assertEqual(self.store.snapshot(run["id"])["tasks"]["T2"]["state"], "running")

    def test_released_path_lets_the_other_start(self):
        _, run = self.start(tasks=make_tasks(same_path=True), max_parallel=4)
        self.succeed(run["id"], self.store.claim(run["id"], "w1")[0])
        claimed = self.store.claim(run["id"], "w1")
        self.assertEqual([item["task"]["id"] for item in claimed], ["T2"])
        self.clock.tick(5)
        self.store.report(run["id"], claimed[0]["attempt_id"], "w1", "succeeded",
                          artifacts=[{"output_id": "OUT-01", "kind": "git_commit",
                                      "commit_sha": SHA}])
        following = self.store.claim(run["id"], "w1")
        self.assertEqual([item["task"]["id"] for item in following], ["T3"])

    def test_directory_prefix_is_not_a_conflict(self):
        tasks = make_tasks()
        tasks[1]["write_paths"] = ["app/reservations.py"]
        tasks[2]["write_paths"] = ["app2/usage.md"]
        _, run = self.start(tasks=tasks, max_parallel=4)
        self.succeed(run["id"], self.store.claim(run["id"], "w1")[0])
        claimed = self.store.claim(run["id"], "w1")
        self.assertEqual(sorted(item["task"]["id"] for item in claimed), ["T2", "T3"])

    def test_paused_run_hands_out_nothing(self):
        _, run = self.start()
        self.store.set_dispatch(run["id"], paused=True)
        self.assertEqual(self.store.claim(run["id"], "w1"), [])

    def test_input_required_blocks_the_task_until_supplied(self):
        spec = make_spec(open_items=[{"id": "OPEN-01", "question": "停用怎么处理",
                                      "blocking": True}])
        tasks = make_tasks()
        tasks[0]["open_item_ids"] = ["OPEN-01"]
        _, run = self.start(tasks=tasks, spec=spec)
        self.assertEqual(run["tasks"]["T1"]["state"], "input_required")
        self.assertEqual(run["tasks"]["T1"]["missing_input_ids"], ["OPEN-01"])
        self.assertEqual(self.store.claim(run["id"], "w1"), [])
        run = self.store.supply_input(run["id"], "T1", {"OPEN-01": "停用即取消"})
        self.assertEqual(run["tasks"]["T1"]["state"], "ready")


class ReportTest(StoreTestCase):
    def test_failed_source_available_only_as_repair_input_for_failing_output(self):
        initialize_checkpoints(self.store.db)
        _, run = self.start()
        rid = run["id"]
        worker = "workspace-worker"
        attempt = self.store.claim(rid, worker)[0]["attempt_id"]
        session = WorkerSession(self.store, rid, attempt, "prompt")
        session.save("implement:OUT-01", "key", "app/status.py", "VALUE = 3")
        session.save("implement:OUT-02", "test-key", "tests/test_status.py", "assert VALUE == 3")
        self.store.report(rid, attempt, worker, "failed", error={
            "code": "OUTPUT_INVALID", "message": "callback failed", "details": {"path": "app/status.py"}})
        self.store.retry(rid, "T1")
        retry = WorkerSession(self.store, rid, self.store.claim(rid, worker)[0]["attempt_id"], "prompt")
        files, error = retry.failed_candidates()
        self.assertEqual(files, {"OUT-01":"VALUE = 3","OUT-02":"assert VALUE == 3"})
        self.assertEqual(error["details"]["path"], "app/status.py")
        self.assertEqual(retry.failed_source("OUT-01", "app/status.py"), "VALUE = 3")
        self.assertIsNone(retry.failed_source("OUT-01", "app/other.py"))
        self.assertIsNone(retry.load("implement:OUT-01", "key"))

    def test_repair_note_and_failed_candidate_survive_transport_retries(self):
        initialize_checkpoints(self.store.db)
        _, run = self.start()
        rid, worker = run["id"], "workspace-worker"
        first = self.store.claim(rid, worker)[0]
        session = WorkerSession(self.store, rid, first["attempt_id"], "prompt")
        session.save("implement:OUT-01", "key", "app/status.py", "VALUE = 3")
        self.store.report(rid, first["attempt_id"], worker, "failed", error={
            "code": "OUTPUT_INVALID", "message": "Wrong result", "details": {"path": "app/status.py"}})
        self.store.retry(rid, "T1", note="先排查输入，再复验原断言")
        for _ in range(3):
            retry = self.store.claim(rid, worker)[0]
            self.assertIn("先排查输入，再复验原断言", retry["retry_feedback"])
            WorkerSession(self.store, rid, retry["attempt_id"], "prompt").save("boundary", "new", None, "reviewed")
            self.store.report(rid, retry["attempt_id"], worker, "failed", error={"code":"WORKER_TIMEOUT"})
            self.store.retry(rid, "T1")
        retry = self.store.claim(rid, worker)[0]
        self.assertIn("先排查输入，再复验原断言", retry["retry_feedback"])
        session = WorkerSession(self.store, rid, retry["attempt_id"], "prompt")
        files, error = session.failed_candidates()
        self.assertEqual(files, {"OUT-01":"VALUE = 3"})
        self.assertEqual(error["candidate_attempt_id"], first["attempt_id"])
        session.checkout(SHA)
        self.assertEqual(session.failed_candidates(), ({}, {}))

    def test_documentation_receives_the_approved_upstream_test_evidence(self):
        tasks = make_tasks()
        tasks[0]["phase"] = "verification"
        tasks[1]["phase"] = "documentation"
        tasks[1]["depends_on"] = ["T1"]
        _, run = self.start(tasks=tasks[:2])
        rid = run["id"]
        first = self.store.claim(rid,"w1")[0]
        self.store.report(rid,first["attempt_id"],"w1","succeeded",
            artifacts=[{"output_id":"OUT-01","kind":"git_commit","commit_sha":SHA}],
            validation_checks=[{"check_id":"test:integration","kind":"unit_tests",
                "path":"tests/test_integration.py","status":"passed","exit_code":0,"commit_sha":SHA,
                "command":["python","-m","unittest"],"detail":"Ran 5 tests\nOK"}])
        request = self.store.claim(rid,"w1")[0]
        self.assertEqual(request["task"]["phase"],"documentation")
        self.assertEqual(request["acceptance_evidence"][0]["summary"],"Ran 5 tests\nOK")

    def test_checks_bound_to_versions_and_idempotence(self):
        _, run = self.start()
        rid = run["id"]
        request = self.store.claim(rid, "w1")[0]
        check = {"check_id": "compile", "status": "passed", "path": "app/status.py", "commit_sha": SHA}
        result = {"attempt_id": request["attempt_id"], "status": "succeeded",
                  "validation_checks": [check, {**check, "commit_sha": "f" * 40}],
                  "artifacts": [{"kind": "git_commit", "output_id": "OUT-01", "commit_sha": SHA}]}
        run = self.store.submit(rid, result, "w1")
        self.assertEqual(self.store.validation_checks(rid, "T1", {"OUT-01": 1}), [check])
        self.assertEqual(self.store.validation_checks(rid, "T1", {"OUT-01": 2}), [])
        self.assertEqual(self.store.submit(rid, result, "w1")["revision"], run["revision"])
        with self.assertRaises(StaleAttempt):
            self.store.submit(rid, dict(result, validation_checks=[]), "w1")

    def test_repeated_defect_history_resets_after_distinct_failure(self):
        _, run = self.start()
        rid = run["id"]
        for line in (12, 26):
            request = self.store.claim(rid, "w1")[0]
            self.assertNotIn("repair_context", request)
            self.store.report(rid, request["attempt_id"], "w1", "failed", error={
                "code": "OUTPUT_INVALID", "message": f"line {line}: bad option",
                "details": {"path": "app/status.py"}})
            self.store.retry(rid, "T1")
        request = self.store.claim(rid, "w1")[0]
        self.assertEqual(request["repair_context"]["consecutive_failures"], 2)
        self.store.report(rid, request["attempt_id"], "w1", "failed",
                          error={"code": "EXECUTION_FAILED", "message": "connection failed"})
        self.store.retry(rid, "T1")
        self.assertNotIn("repair_context", self.store.claim(rid, "w1")[0])

    def test_repeated_runtime_failure_survives_line_and_launcher_changes(self):
        _, run = self.start()
        rid = run["id"]
        message = ("source-gui-test.log 退出码 1：UnboundLocalError: app_instance is undefined。"
                   "源码位置：")
        for stack in ("desktop_main.py:363 (<module>) → desktop_main.py:246 (run_gui_test)",
                      "desktop_main.py:285 (run_gui_test)"):
            request = self.store.claim(rid, "w1")[0]
            self.store.report(rid, request["attempt_id"], "w1", "failed", error={
                "code": "OUTPUT_INVALID", "message": message + stack,
                "details": {"path": "desktop_main.py"}})
            self.store.retry(rid, "T1")
        request = self.store.claim(rid, "w1")[0]
        self.assertEqual(request["repair_context"]["consecutive_failures"], 2)
        self.assertIn("desktop_main.py:285", request["retry_feedback"])

    def test_success_marks_done_and_appends_contiguous_events(self):
        _, run = self.start(max_parallel=1)
        request = self.store.claim(run["id"], "w1")[0]
        run = self.succeed(run["id"], request)
        self.assertEqual(run["tasks"]["T1"]["state"], "done")
        self.assertEqual(run["tasks"]["T1"]["artifacts"][0]["status"], "approved")
        stream = self.store.events(run["id"])
        self.assertEqual([item["seq"] for item in stream["items"]],
                         list(range(1, len(stream["items"]) + 1)))
        self.assertEqual(stream["items"][0]["type"], "run.started")

    def test_review_required_holds_downstream(self):
        _, run = self.start(max_parallel=4)
        self.succeed(run["id"], self.store.claim(run["id"], "w1")[0])
        claimed = {item["task"]["id"]: item for item in self.store.claim(run["id"], "w1")}
        self.assertIn("T3", claimed)
        run = self.store.report(run["id"], claimed["T2"]["attempt_id"], "w1", "succeeded",
                                artifacts=[{"output_id": "OUT-01", "kind": "git_commit",
                                            "commit_sha": SHA}])
        self.assertEqual(run["tasks"]["T2"]["state"], "review")
        self.assertEqual(run["tasks"]["T4"]["blockers"][0]["code"], "UPSTREAM_REVIEW")

    def test_failure_blocks_downstream_but_not_independent_branch(self):
        _, run = self.start(max_parallel=4)
        self.succeed(run["id"], self.store.claim(run["id"], "w1")[0])
        claimed = {item["task"]["id"]: item for item in self.store.claim(run["id"], "w1")}
        run = self.store.report(run["id"], claimed["T2"]["attempt_id"], "w1", "failed",
                                error={"code": "EXECUTION_FAILED", "message": "炸了",
                                       "retryable": True, "details": {}})
        self.assertEqual(run["tasks"]["T2"]["state"], "failed")
        self.assertEqual(run["tasks"]["T4"]["state"], "blocked")
        self.assertEqual(run["tasks"]["T3"]["state"], "running")
        run = self.store.report(run["id"], claimed["T3"]["attempt_id"], "w1", "succeeded",
                                artifacts=[{"output_id": "OUT-01", "kind": "text",
                                            "content": "说明"}])
        self.assertEqual(run["tasks"]["T3"]["state"], "done")
        self.assertEqual(run["tasks"]["T4"]["state"], "blocked")

    def test_report_replay_changes_nothing(self):
        _, run = self.start(max_parallel=1)
        request = self.store.claim(run["id"], "w1")[0]
        first = self.succeed(run["id"], request)
        second = self.succeed(run["id"], request)
        self.assertEqual(first["revision"], second["revision"])
        self.assertEqual(first["latest_event_seq"], second["latest_event_seq"])

    def test_undeclared_output_is_rejected(self):
        _, run = self.start(max_parallel=1)
        request = self.store.claim(run["id"], "w1")[0]
        with self.assertRaises(InvalidOutput):
            self.store.report(run["id"], request["attempt_id"], "w1", "succeeded",
                              artifacts=[{"output_id": "OUT-99", "kind": "text",
                                          "content": "x"}])


class ArbitrationTest(StoreTestCase):
    def test_arbiter_chat_keeps_issue_thread_without_deciding_or_dispatching(self):
        initialize_checkpoints(self.store.db)
        _, run = self.start()
        rid = run["id"]
        first = self.store.claim(rid, "workspace-worker")[0]
        session = WorkerSession(self.store, rid, first["attempt_id"], "prompt")
        session.save("implement:OUT-01", "key", "app/status.py",
                     "# other content\n" * 29 + "raise ValueError('test fixture')\n")
        failure = 'Traceback: File "D:\\project\\worktree\\app\\status.py", line 30\nValueError: test fixture'
        self.store.report(rid, first["attempt_id"], "workspace-worker", "failed", error={"message":failure})
        arbiter = self.store.arbitration
        issue = arbiter.report(rid,{"source":"T1","evidence":"错误摘要","attempt_id":first["attempt_id"]})["issues"][0]
        decision = {"issue_id":issue["id"],"outcome":"keep","version":1,"reason":"核对夹具"}
        with self.assertRaises(InvalidReference):
            arbiter.decide(rid,{**decision,"repair_paths":["app/not-owned.py"]})
        arbiter.decide(rid,{**decision,"repair_paths":["app/status.py"]})
        workspace = Workspace(self.store, Mock())
        self.addCleanup(workspace.dispatch.close)
        agent = Mock(return_value={"answer":"候选代码第 1 行触发异常。"})
        result = workspace.coordinate(self.project,rid,{"action":"ask_arbiter","issue_id":issue["id"],
            "message":"证据在哪？"},agent)
        role, context = agent.call_args.args
        self.assertEqual(role,"boundary_arbiter_chat")
        self.assertEqual(context["failure"],failure)
        self.assertIn("test fixture",context["candidate_excerpts"][0]["text"])
        self.assertGreater(context["candidate_excerpts"][0]["start_line"], 1)
        self.assertEqual(result["messages"][-1]["reply_to"],result["messages"][0]["id"])
        self.assertEqual(result["messages"][-1]["issue_id"],issue["id"])
        self.assertEqual(result["issues"][0]["decision"]["reason"],"核对夹具")
        self.assertEqual(self.store.snapshot(rid)["tasks"]["T1"]["state"],"failed")
        workspace.coordinate(self.project,rid,{"action":"ask_arbiter","issue_id":issue["id"],
            "message":"这会影响公开接口吗？"},agent)
        self.assertEqual(len(agent.call_args.args[1]["messages"]),2)
        self.store.retry(rid,"T1",note=decision["reason"],repair_paths=["app/status.py"])
        self.assertEqual(self.store.claim(rid,"w1")[0]["repair_paths"],["app/status.py"])

    def test_arbiter_chat_retries_saved_question_through_model_client(self):
        _, run = self.start()
        rid = run["id"]
        workspace = Workspace(self.store,Mock())
        self.addCleanup(workspace.dispatch.close)
        issue = self.store.arbitration.report(rid,{"source":"T1","evidence":"测试证据"})["issues"][0]
        body = {"action":"ask_arbiter","issue_id":issue["id"],"message":"是哪条约定？"}
        model = ChatAgent("http://example.invalid/v1", "test-model")
        wire = json.dumps({"choices":[{"message":{
            "content":json.dumps({"answer":"The test fixture conflicts with the limit."})}}]}).encode()
        with patch("se_agent.agent_client.urlopen",return_value=BytesIO(b"invalid JSON")):
            result = workspace.coordinate(self.project,rid,body,model)
        self.assertIn("仲裁对话失败",result["reply_error"])
        self.assertEqual(len(result["messages"]),1)
        with patch("se_agent.agent_client.urlopen",return_value=BytesIO(wire)) as call:
            result = workspace.coordinate(self.project,rid,body,model)
        call.assert_called_once()
        question, answer = result["messages"]
        self.assertEqual(answer["reply_to"],question["id"])
        self.assertIn("fixture",answer["message"])

    def test_automatic_arbitration_requires_evidence_and_a_new_repair_action(self):
        _, run = self.start()
        rid = run["id"]
        arbiter = self.store.arbitration
        failure = "ERROR: test_limit (SelectPortTest.test_limit)\n"
        old = arbiter.report(rid,{"source":"T1","evidence":failure+"line 12"})["issues"][0]
        action = {"outcome":"keep","diagnosis":"test","repair_paths":["app/status.py"],"reason":"修测试夹具"}
        arbiter.decide(rid,{**action,"issue_id":old["id"],"version":1})
        new = arbiter.report(rid,{"source":"T1","evidence":failure+"line 27"})["issues"][-1]
        workspace = Workspace(self.store,Mock())
        self.addCleanup(workspace.dispatch.close)
        body = {"action":"arbitrate","issue_id":new["id"],"diagnose_before_retry":True}
        with self.assertRaisesRegex(InvalidState,"定位"):
            workspace.coordinate(self.project,rid,body,Mock(return_value={"outcome":"keep","reason":"重试"}))
        agent = Mock(side_effect=[{"outcome":"keep","reason":"重试"},action])
        with self.assertRaisesRegex(InvalidState,"仍然失败"):
            workspace.coordinate(self.project,rid,body,agent)
        self.assertEqual(agent.call_count,2)
        self.assertIn("app/status.py", agent.call_args.args[1]["repair_choices"]["T1"])
        self.assertEqual(agent.call_args.args[1]["prior_decisions_for_this_failure"][0]["issue_id"],old["id"])
        self.assertNotIn("decision",arbiter.read(rid)["issues"][-1])

    def test_known_owner_receives_repair_before_reporting_task_retries(self):
        tasks = make_tasks()
        tasks[1]["phase"] = "verification"
        _, run = self.start(tasks=tasks[:2])
        rid = run["id"]
        self.succeed(rid,self.store.claim(rid,"w1")[0])
        verification = self.store.claim(rid,"w1")[0]
        self.store.report(rid,verification["attempt_id"],"w1","failed",error={"message":"上游交付缺项"})
        arbiter = self.store.arbitration
        issue = arbiter.report(rid,{"source":"T2","owner":"T1","evidence":"上游结果缺少必要字段"})["issues"][0]
        decision = {"issue_id":issue["id"],"outcome":"keep","version":1,"reason":"补齐交易状态字段"}
        with self.assertRaises(InvalidReference):
            arbiter.decide(rid,{**decision,"repair_task_id":"T2"})
        result = arbiter.decide(rid,decision)["issues"][0]["decision"]
        self.assertEqual(result["repair_task_id"],"T1")
        resumed = self.store.return_from_verification(rid,"T2",result["repair_task_id"],result["reason"],"steward")
        self.assertEqual(resumed["tasks"]["T1"]["state"],"ready")
        self.assertEqual(resumed["tasks"]["T2"]["state"],"waiting")
        self.assertEqual(self.store.claim(rid,"w1")[0]["task"]["id"],"T1")
        self.assertEqual(resumed["plan_ref"],run["plan_ref"])

    def test_amendment_keeps_approved_work_and_rechecks_only_its_recipients(self):
        _, run = self.start()
        key = run["id"]
        self.succeed(key,self.store.claim(key,"w1")[0])
        requests = {item["task"]["id"]:item for item in self.store.claim(key,"w1")}
        arbiter = self.store.arbitration
        arbiter.message(key,{"message":"核对预约边界","recipient":"T2"})
        issue = arbiter.report(key,{"source":"T2","owner":"T1","attempt_id":requests["T2"]["attempt_id"],
                                    "evidence":"未找到满额时的返回示例"})["issues"][0]
        body = {"issue_id":issue["id"],"version":1,"outcome":"amend","compatible":True,
                "reason":"已通过的交接保留，补充现有行为示例","clause":"满额时返回不可用","audience":["T2"]}
        result = arbiter.decide(key,body)
        self.assertEqual(result["version"],2)
        self.assertEqual(result["amendments"][0]["audience"],["T2","T4"])
        with self.assertRaises(VersionConflict):
            arbiter.decide(key,body)
        self.succeed(key,requests["T2"])
        self.store.report(key,requests["T3"]["attempt_id"],"w1","succeeded",
                          artifacts=[{"kind":"text","output_id":"OUT-01","content":"使用说明"}])
        current = self.store.snapshot(key)
        self.assertEqual(current["plan_ref"],run["plan_ref"])
        self.assertEqual([current["tasks"][node]["state"] for node in ("T1","T2","T3")],["done","failed","done"])
        self.assertIn("CONTRACT_UPDATED",current["tasks"]["T2"]["attempts"][-1]["error"])
        self.store.retry(key,"T2")
        request = self.store.claim(key,"w1")[0]
        self.assertEqual(request["task"]["id"],"T2")
        self.assertEqual(request["contract_amendments"][0]["clause"],"满额时返回不可用")
        self.assertEqual(request["room_messages"],["核对预约边界"])


class LeaseTest(StoreTestCase):
    def test_expired_lease_turns_into_stale_attempt(self):
        _, run = self.start(max_parallel=1)
        request = self.store.claim(run["id"], "w1", lease_seconds=30)[0]
        self.clock.tick(31)
        with self.assertRaises(StaleAttempt) as caught:
            self.succeed(run["id"], request)
        self.assertEqual(caught.exception.details["current_attempt_id"], request["attempt_id"])
        run = self.store.snapshot(run["id"])
        self.assertEqual(run["tasks"]["T1"]["state"], "failed")
        self.assertEqual(run["tasks"]["T1"]["attempts"][0]["error"],
                         '{"code": "WORKER_TIMEOUT", "message": "租约到期"}')

    def test_renew_extends_without_touching_revision(self):
        _, run = self.start(max_parallel=1)
        request = self.store.claim(run["id"], "w1", lease_seconds=30)[0]
        before = self.store.snapshot(run["id"])["revision"]
        self.clock.tick(20)
        self.store.renew(run["id"], request["attempt_id"], "w1", lease_seconds=60)
        self.assertEqual(self.store.snapshot(run["id"])["revision"], before)
        self.clock.tick(30)
        run = self.succeed(run["id"], request)
        self.assertEqual(run["tasks"]["T1"]["state"], "done")

    def test_expire_leases_releases_the_slot(self):
        _, run = self.start(max_parallel=1)
        self.store.claim(run["id"], "w1", lease_seconds=10)
        self.clock.tick(11)
        self.assertEqual(self.store.expire_leases(run["id"]), 1)
        run = self.store.retry(run["id"], "T1")
        self.assertEqual(run["tasks"]["T1"]["state"], "ready")


class ReviewTest(StoreTestCase):
    def test_rework_revalidates_descendant_source_once_without_old_evidence(self):
        tasks = make_tasks()
        tasks[3]["review_required"] = True
        tasks.append(dict(tasks[3], id="T5", phase="verification", depends_on=["T4"],
                          write_paths=["tests/test_integration.py"],
                          outputs=[dict(tasks[3]["outputs"][0], path="tests/test_integration.py")]))
        _, run = self.start(tasks=tasks)
        rid = run["id"]
        def submit(request, sha):
            return self.store.report(rid, request["attempt_id"], "w1", "succeeded",
                checkout_commit=SHA, artifacts=[{"output_id": "OUT-01", "kind": "git_commit", "commit_sha": sha}],
                validation_checks=[{"check_id": "compile", "status": "passed", "commit_sha": sha}])
        self.succeed(rid, self.store.claim(rid, "w1")[0])
        requests = {r["task"]["id"]:r for r in self.store.claim(rid, "w1")}
        self.succeed(rid, requests["T2"])
        self.store.review(rid, "T2", "approve", {"OUT-01": 1})
        self.store.report(rid, requests["T3"]["attempt_id"], "w1", "succeeded",
                          artifacts=[{"kind": "text", "output_id": "OUT-01", "content": "说明"}])
        integration = self.store.claim(rid, "w1")[0]
        submit(integration, "c" * 40)
        self.store.review(rid, "T4", "approve", {"OUT-01": 1})
        submit(self.store.claim(rid, "w1")[0], "d" * 40)
        self.store.return_from_verification(rid, "T5", "T2", "runtime defect in T2", "steward")
        self.assertEqual(self.store.validation_checks(rid, "T4", {"OUT-01": 1}), [])
        owner = self.store.claim(rid, "w1")[0]
        self.assertNotIn("revalidate_source", owner)
        submit(owner, "e" * 40)
        self.store.review(rid, "T2", "approve", {"OUT-01": 2})
        follower = self.store.claim(rid, "w1")[0]
        self.assertEqual(follower["revalidate_source"], {"attempt_id": integration["attempt_id"],
                         "was_approved": True, "commits": {"OUT-01": "c" * 40}, "checkout": SHA})
        self.assertEqual(follower["inputs"][0]["commit_sha"], "e" * 40)
        self.store.report(rid, follower["attempt_id"], "w1", "failed", error={"message":"now incompatible"})
        self.store.retry(rid, "T4")
        self.assertNotIn("revalidate_source", self.store.claim(rid, "w1")[0])

    def reach_review(self):
        _, run = self.start(max_parallel=4)
        self.succeed(run["id"], self.store.claim(run["id"], "w1")[0])
        claimed = {item["task"]["id"]: item for item in self.store.claim(run["id"], "w1")}
        self.store.report(run["id"], claimed["T3"]["attempt_id"], "w1", "succeeded",
                          artifacts=[{"output_id": "OUT-01", "kind": "text",
                                      "content": "说明"}])
        run = self.store.report(run["id"], claimed["T2"]["attempt_id"], "w1", "succeeded",
                                artifacts=[{"output_id": "OUT-01", "kind": "git_commit",
                                            "commit_sha": SHA}])
        return run["id"]

    def test_approve_releases_downstream(self):
        run_id = self.reach_review()
        run = self.store.review(run_id, "T2", "approve", {"OUT-01": 1}, note="可以")
        self.assertEqual(run["tasks"]["T2"]["state"], "done")
        self.assertEqual(run["tasks"]["T4"]["state"], "ready")

    def test_development_handoff_reopens_only_the_responsible_chain(self):
        tasks = make_tasks()
        tasks[1]["phase"] = "development"
        tasks[2]["depends_on"] = []
        _, run = self.start(tasks=tasks)
        rid = run["id"]
        first = {item["task"]["id"]:item for item in self.store.claim(rid,"w1")}
        self.succeed(rid,first["T1"])
        self.store.report(rid,first["T3"]["attempt_id"],"w1","succeeded",
                          artifacts=[{"output_id":"OUT-01","kind":"text","content":"说明"}])
        downstream = self.store.claim(rid,"w1")[0]
        self.store.report(rid,downstream["attempt_id"],"w1","failed",error={"message":"missing shared field"})
        with self.assertRaises(InvalidReference):
            self.store.return_from_development(rid,"T2","T3","字段缺失")
        snapshot = self.store.return_from_development(rid,"T2","T1","共享契约缺少返回字段")
        self.assertEqual(snapshot["tasks"]["T3"]["state"],"done")
        self.assertNotEqual(snapshot["tasks"]["T2"]["state"],"ready")
        repair = self.store.claim(rid,"w1")[0]
        self.assertEqual(repair["task"]["id"],"T1")
        self.assertEqual(repair["upstream_rework"]["feedback"],"T2 开发退回：共享契约缺少返回字段")
        self.assertEqual(repair["upstream_rework"]["commits"],{"OUT-01":SHA})
        self.succeed(rid,repair,commit="b"*40)
        resumed = self.store.claim(rid,"w1")[0]
        self.assertEqual(resumed["task"]["id"],"T2")
        self.assertEqual(resumed["inputs"][0]["version"],2)

    def test_integration_rework_keeps_runtime_evidence_across_later_failures(self):
        run_id = self.reach_review()
        self.store.review(run_id, "T2", "approve", {"OUT-01": 1})
        integration = self.store.claim(run_id, "w1")[0]
        failure = {"code": "OUTPUT_INVALID", "message": "GUI cannot load the exporter",
                   "retryable": False, "details": {}}
        self.store.report(run_id, integration["attempt_id"], "w1", "failed", error=failure)
        self.store.return_from_integration(run_id, "T4", "T2", failure["message"])
        rework = self.store.claim(run_id, "w1")[0]
        evidence = {"feedback": "T4 集成退回：GUI cannot load the exporter", "commits": {"OUT-01": SHA}}
        self.assertEqual(rework["upstream_rework"], evidence)
        returned = next(item for item in self.store.events(run_id)["items"] if item["type"] == "artifact.rejected")
        self.assertEqual(returned["task_id"], "T2")
        self.assertEqual(returned["payload"]["integration_task_id"], "T4")
        self.assertEqual(returned["payload"]["versions"], {"OUT-01": 1})
        self.assertEqual(returned["payload"]["note"], evidence["feedback"])

        failure["message"] = "new draft has a syntax error"
        self.store.report(run_id, rework["attempt_id"], "w1", "failed", error=failure)
        self.store.retry(run_id, "T2")
        rework = self.store.claim(run_id, "w1")[0]
        self.assertEqual(rework["retry_feedback"], failure["message"])
        self.assertEqual(rework["upstream_rework"], evidence)

        self.succeed(run_id, rework, commit="b" * 40)
        self.store.review(run_id, "T2", "reject", {"OUT-01": 2}, note="缺少内容检查")
        self.store.retry(run_id, "T2")
        rework = self.store.claim(run_id, "w1")[0]
        self.assertEqual(rework["retry_feedback"], "缺少内容检查")
        self.assertEqual(rework["upstream_rework"], evidence)
        self.succeed(run_id, rework, commit="c" * 40)
        self.store.review(run_id, "T2", "approve", {"OUT-01": 3})
        self.assertIsNone(self.store._pending_upstream_rework(self.store.db, run_id, "T2"))

    def test_revise_creates_next_version_and_downstream_reads_it(self):
        run_id = self.reach_review()
        run = self.store.review(run_id, "T2", "revise", {"OUT-01": 1},
                                revisions={"OUT-01": {"content": "人工修订",
                                                      "commit_sha": "b" * 40}},
                                note="补状态", actor_id="reviewer")
        versions = [item["version"] for item in run["tasks"]["T2"]["artifacts"]]
        self.assertEqual(versions, [1, 2])
        self.assertEqual(run["tasks"]["T2"]["artifacts"][-1]["origin"], "human")
        request = {item["task"]["id"]: item for item in
                   self.store.claim(run_id, "w1")}["T4"]
        self.assertEqual(request["inputs"][0]["version"], 2)
        self.assertEqual(request["inputs"][0]["commit_sha"], "b" * 40)
        saved_attempt = self.store.snapshot(run_id)["tasks"]["T4"]["attempts"][-1]
        self.assertEqual(saved_attempt["input_versions"][0]["version"], 2)

    def test_reject_requires_a_note_and_blocks_downstream(self):
        run_id = self.reach_review()
        with self.assertRaises(InvalidReference):
            self.store.review(run_id, "T2", "reject", {"OUT-01": 1}, note="  ")
        run = self.store.review(run_id, "T2", "reject", {"OUT-01": 1}, note="不合规")
        self.assertEqual(run["tasks"]["T2"]["state"], "failed")
        self.assertEqual(run["tasks"]["T4"]["state"], "blocked")

    def test_stale_expected_version_is_a_conflict(self):
        run_id = self.reach_review()
        with self.assertRaises(VersionConflict) as caught:
            self.store.review(run_id, "T2", "approve", {"OUT-01": 2})
        self.assertEqual(caught.exception.details["current_versions"], {"OUT-01": 1})


class ManualDispatchTest(StoreTestCase):
    def test_claim_without_step_hands_out_nothing(self):
        _, run = self.start(mode="manual")
        self.assertEqual(self.store.claim(run["id"], "w1"), [])

    def test_step_fixes_a_batch_that_claim_consumes(self):
        _, run = self.start(mode="manual", max_parallel=1)
        self.assertEqual(self.store.step(run["id"]), ["T1"])
        with self.assertRaises(InvalidState):
            self.store.step(run["id"])           # the queue is still open
        handed = self.store.claim(run["id"], "w1")
        self.assertEqual([item["attempt_id"] for item in handed], ["T1.1"])
        self.assertEqual(self.store.claim(run["id"], "w1"), [])
        with self.assertRaises(InvalidState):
            self.store.step(run["id"])           # nothing ready while T1 runs

    def test_manual_step_does_not_bypass_the_concurrency_limit(self):
        _, run = self.start(mode="manual", max_parallel=1)
        self.assertEqual(len(self.store.step(run["id"])), 1)

    def test_pausing_clears_unconsumed_slots(self):
        _, run = self.start(mode="manual")
        self.store.step(run["id"])
        self.store.set_dispatch(run["id"], paused=True)
        self.store.set_dispatch(run["id"], paused=False)
        self.assertEqual(self.store.claim(run["id"], "w1"), [])

    def test_auto_mode_needs_no_step(self):
        _, run = self.start(mode="auto")
        with self.assertRaises(InvalidState):
            self.store.step(run["id"])
        self.assertEqual(len(self.store.claim(run["id"], "w1")), 1)


class RestartTest(unittest.TestCase):
    def test_state_survives_reopening_the_database(self):
        path = Path(__file__).with_name("_run_state.db")
        if path.exists():
            path.unlink()
        clock = Clock()
        try:
            first = Store(path, now=clock)
            first.create_project("PROJECT-01")
            spec = make_spec()
            first.save_spec("PROJECT-01", spec)
            plan = first.create_plan("PROJECT-01", spec, SHA, 2, make_tasks())
            run = first.create_run("PROJECT-01", plan["id"], plan["version"], "auto")
            request = first.claim(run["id"], "w1")[0]
            first.close()

            second = Store(path, now=clock)
            reopened = second.snapshot(run["id"])
            self.assertEqual(reopened["tasks"]["T1"]["state"], "running")
            self.assertEqual(reopened["revision"], run["revision"] + 1)
            done = second.report(run["id"], request["attempt_id"], "w1", "succeeded",
                                 artifacts=[{"output_id": "OUT-01", "kind": "git_commit",
                                             "commit_sha": SHA}])
            self.assertEqual(done["tasks"]["T1"]["state"], "done")
            second.close()
        finally:
            for leftover in path.parent.glob("_run_state.db*"):
                leftover.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
