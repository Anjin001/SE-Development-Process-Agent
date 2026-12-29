"""Pause exactly at a call boundary or between checks, using real Git, commands and SQLite."""

import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_outcome_flow as flow

from se_agent.outcome import continuation, execution
from se_agent.outcome.operations import dispatch


class ResumeCandidate(unittest.TestCase):
    def setUp(self):
        self.f = f = flow.RealFlow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.entered, self.handoff = threading.Event(), threading.Event()
        self.addCleanup(self.handoff.set)
        self.payloads = []

    def pause(self, at="reply", *, review_reply=None):
        f = self.f
        real = execution.run_check

        def block():
            if not self.entered.is_set():
                self.entered.set()
                self.handoff.wait(70)

        def start(tid, folder, payload):
            if tid != "T3" or payload["action"] not in ("implement", "repair"):
                return
            self.payloads.append(payload)
            if review_reply and payload["action"] == "repair":
                with (folder / "dedup.py").open("w") as f:
                    f.write("def unique_orders(keys): return list(dict.fromkeys(keys))\n")
                    f.write("assert unique_orders(['A','B','A']) == ['A','B']\n")
                return dict(summary="增加去重键验证，保留原检查", checks=[
                    ["python", "dedup.py"], ["python", "flow.py"], ["python", "check-page"]])
            if payload["action"] == "implement":
                (folder / "page.py").write_text("path='/booking'\n")
                (folder / "flow.py").write_text(
                    "import page,service\nassert service.routes.get(page.path)=='ok'\nprint('booked')\n"
                )
            if at == "reply":
                block()
            return dict(summary="核对预约与查询", checks=[["python", "flow.py"], ["python", "check-page"]])

        def run(tree, spec, *args, **kwargs):
            result = real(tree, spec, *args, **kwargs)
            if at == "check" and spec.get("argv") == ["python", "flow.py"]:
                block()
            return result

        f.cli.fail = start
        previous = f.cli.run

        def intercept(*args, **kwargs):
            reply = previous(*args, **kwargs)
            if at == "review" and ("T3", "review") in f.cli.events:
                block()
                if review_reply is not None:
                    return review_reply
            return reply

        with patch.object(execution, "run_check", run), patch.object(f.cli, "run", intercept):
            self.key = f.begin()
            f.wait_entered(self.key, self.entered)
            try:
                f.pipeline.chat(self.key, "暂停", "pause")
                self.assertEqual(
                    "paused", f.store.snapshot(f.pipeline.public(self.key)["run_id"])["dispatch"]
                )
            finally:
                self.handoff.set()
            job = f.wait(self.key, "paused")
        self.run_id, self.pid = job["run_id"], job["project_id"]
        self.first = f.store.snapshot(self.run_id)["tasks"]["T3"]["attempts"][-1]["id"]
        return f.store.board.get(self.first)

    def resume(self):
        f = self.f
        f.pipeline.chat(self.key, "继续", "continue")
        job = f.wait(self.key, "completed")
        self.assertEqual(self.run_id, job["run_id"])
        with f.store._lock:
            sources = [(kind, json.loads(payload).get("origin")) for kind, payload in f.store.db.execute(
                "SELECT type,payload FROM events WHERE run_id=? AND type IN ('run.paused','run.resumed') ORDER BY seq",
                (self.run_id,),
            )]
        self.assertIn(("run.paused", "operator"), sources)
        self.assertIn(("run.resumed", "operator"), sources)
        rows = f.store.board.journal(self.run_id, "T3", limit=200)
        latest = [row for row in rows if row["attempt"] != self.first]
        verified = next(row for row in latest if row["kind"] == "verified")
        checks = [row["body"] for row in latest if row["kind"] == "check"]
        self.assertTrue(any(c["spec"]["argv"] == ["python", "flow.py"] for c in checks))
        self.assertTrue(
            all(c["commit_sha"] == verified["body"]["commit"] and c["status"] == "passed" for c in checks)
        )
        self.assertTrue(any(row["kind"] == "prompt" and row["body"]["action"] == "review" for row in latest))
        return [row["body"] for row in latest if row["kind"] == "continue_checks"]

    def test_resume_does_not_reimport_failed_preparation_from_upstream(self):
        f = self.f
        previous = f.cli.run
        setup = dict(kind="setup", argv=["python", "-c", "import page; assert page.path=='/reserve'"])

        def invoke(prompt, **options):
            request = flow.task_request(prompt)
            tid = request.get("task", {}).get("id")
            if tid == "T3" and request["action"] in ("implement", "repair"):
                self.payloads.append(request)
                root = options["workdir"]
                (root / "page.py").write_text("path='/booking'\n")
                (root / "flow.py").write_text("import page,service\nassert service.routes[page.path]=='ok'\nprint('booked')")
                return json.dumps(dict(summary="验证新路径", checks=[["python", "flow.py"]]))
            response = previous(prompt, **options)
            if tid == "T1" and request["action"] == "implement":
                answer = json.loads(response)
                answer["checks"].insert(0, setup)
                return json.dumps(answer)
            return response

        fail = execution.Attempt.fail

        def interrupt(worker, problem, **options):
            if worker.tid == "T3" and not self.entered.is_set():
                self.entered.set()
                self.handoff.wait(70)
            return fail(worker, problem, **options)

        with patch.object(f.cli, "run", invoke), patch.object(execution.Attempt, "fail", interrupt):
            self.key = f.begin()
            f.wait_entered(self.key, self.entered)
            try:
                f.pipeline.chat(self.key, "暂停", "pause")
            finally:
                self.handoff.set()
            job = f.wait(self.key, "paused")
            self.run_id = job["run_id"]
            self.first = f.store.snapshot(self.run_id)["tasks"]["T3"]["attempts"][-1]["id"]
            self.resume()
        checks = [row["body"] for row in f.store.board.journal(self.run_id, "T3", limit=200)
                  if row["kind"] == "check"]
        self.assertEqual([c["status"] for c in checks if c["command"] == setup["argv"]], ["failed"])
        resumed = [spec["argv"] for spec in self.payloads[-1]["regression"]]
        self.assertNotIn(setup["argv"], resumed)
        self.assertIn(["python", "check-page"], resumed)
        self.assertIn(["python", "check-service"], resumed)

    def test_pause_after_complete_reply_checks_current_branch_without_second_implementation(self):
        prior = self.pause()
        self.assertEqual("suspended", prior["category"])
        self.assertFalse(prior.get("last_results"))
        reused = self.resume()
        self.assertEqual(1, len(self.payloads))
        self.assertEqual(self.first, reused[0]["source"])

    def test_pause_between_commands_performs_fresh_checks_without_stalling(self):
        prior = self.pause("check")
        self.assertTrue(prior["last_results"])
        used = self.resume()
        self.assertEqual(1, len(self.payloads))
        self.assertEqual(1, len(used))

    def test_new_instructions_override_the_saved_check_request(self):
        self.pause()
        dispatch(
            self.f.pipeline,
            self.pid,
            self.run_id,
            "T3",
            dict(intent="note", text="另外核对修改", request_id="a1"),
        )
        self.assertFalse(self.resume())
        self.assertEqual(["另外核对修改"], self.payloads[-1]["instructions"])

    def test_local_edit_preserves_files_but_invalidates_the_saved_command(self):
        self.pause()
        (self.f.cli.roots["T3"] / "追加说明.md").write_text("review this", encoding="utf8")
        self.assertFalse(self.resume())
        self.assertEqual(2, len(self.payloads))
        self.assertEqual("review this", (self.f.cli.roots["T4"] / "追加说明.md").read_text(encoding="utf8"))

    def test_review_returning_while_paused_needs_new_evidence_and_a_fresh_verdict(self):
        prior = self.pause("review")
        self.assertNotIn("verified", prior)
        used = self.resume()
        self.assertEqual(1, len(used))
        self.assertEqual(1, len(self.payloads))
        self.assertEqual(2, self.f.cli.events.count(("T3", "review")))

    def test_review_rejection_arriving_during_pause_goes_to_repair_before_retesting(self):
        reason = "未通过。重复提交会生成两张预约单，先查去重键。"
        prior = self.pause("review", review_reply=reason)
        self.assertEqual(prior["review_feedback"]["commit"], prior["candidate"])
        self.assertIn(reason, prior["review_feedback"]["problem"])
        self.assertTrue(prior["pending_diagnosis"])
        self.assertFalse(prior.get("unfinished_checks"))
        self.assertNotIn("verified", prior)
        self.assertFalse(self.resume())
        self.assertEqual(self.payloads[-1]["action"], "repair")
        self.assertIn("去重键", json.dumps(self.payloads[-1], ensure_ascii=False))
        self.assertEqual(self.f.cli.events.count(("T3", "review")), 2)

    def test_old_paused_mixed_verdict_reopens_original_receipts_without_a_writer(self):
        with patch.object(execution, "unclear_review", return_value=False):
            old = self.pause("review", review_reply="**预约流程核验通过。**\n\n详见验证记录。")
        self.assertTrue(old["pending_diagnosis"])
        self.f.pipeline.chat(self.key, "继续", "continue")
        self.f.wait(self.key, "completed")
        rows = self.f.store.board.journal(self.run_id, "T3", limit=200)
        latest = [row for row in rows if row["attempt"] != self.first]
        relay, = [r["body"] for r in latest if r["kind"] == "review_relay"]
        self.assertTrue(relay["clarify_verdict"])
        self.assertNotIn("check", [r["kind"] for r in latest])
        self.assertEqual(self.f.cli.events.count(("T3", "review")), 2)
        self.assertEqual(len(self.payloads), 1)

    def test_rereview_after_evidence_changed_requires_new_checks(self):
        from pathlib import Path
        from se_agent.outcome import closeout

        old = self.pause("review")
        row = next(c for c in old["last_results"] if c["files"])
        evidence = Path(old["workspace"]).parent / "evidence" / row["folder"] / row["files"][0]["name"]
        raw = evidence.read_bytes()
        self.assertTrue(raw)
        evidence.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
        closeout.authorize(self.f.store, self.pid, self.run_id, self.key,
                           request="按原件独立复核", scope="检查预约路径", review_again=["T3"])
        self.assertTrue(self.resume())
        self.assertFalse(any(r["kind"] == "review_relay"
                             for r in self.f.store.board.journal(self.run_id, "T3", limit=200)))

    def test_explicit_rereview_checks_receipts_then_gets_new_verdict_without_a_rebuild(self):
        from se_agent.outcome import closeout

        old = self.pause("review")
        closeout.authorize(self.f.store, self.pid, self.run_id, self.key,
                           request="按原件独立复核", scope="检查预约路径", review_again=["T3"],
                           stop_on_repeat=True)
        self.f.pipeline.chat(self.key, "继续", "continue")
        self.f.wait(self.key, "completed")
        rows = self.f.store.board.journal(self.run_id, "T3", limit=200)
        latest = [row for row in rows if row["attempt"] != self.first]
        self.assertNotIn("check", [r["kind"] for r in latest])
        relay, = [r["body"] for r in latest if r["kind"] == "review_relay"]
        self.assertTrue(relay["paused_review"])
        self.assertEqual(relay["receipts"], [c["check_id"] for c in old["last_results"]])
        verified, = [r["body"] for r in latest if r["kind"] == "verified"]
        self.assertEqual(verified["commit"], old["candidate"])
        self.assertEqual(self.f.cli.events.count(("T3", "review")), 2)
        self.assertEqual(len(self.payloads), 1)


class ContinuationContents(unittest.TestCase):
    def test_old_checkpoint_retires_only_the_exact_failed_setup(self):
        old = dict(kind="setup", argv=["python", "prepare.py"], workspace="shared")
        other = dict(old, argv=old["argv"] + ["--fresh"])
        behavior = dict(old, kind="test")
        inactive = dict(old, workspace="clean")
        inherited = [old, other, behavior, inactive]
        previous = dict(required=[other, behavior], last_results=[
            dict(spec=old, status="failed"), dict(spec=other, status="passed"),
            dict(spec=behavior, status="failed"), dict(spec=inactive, status="not_started"),
        ])
        required, retired = execution._resume_checks(inherited, previous)
        self.assertEqual(required, inherited[1:])
        self.assertEqual(retired, {execution.digest(old)})
        resumed = dict(retired_setups=sorted(retired), last_results=[])
        self.assertEqual(execution._resume_checks(inherited, resumed)[0], required)
        self.assertEqual(execution._resume_checks(inherited, {})[0], inherited)
        self.assertIn(old, execution.regression_checks([old, behavior], required))

    def test_pause_keeps_explicit_full_replay_and_migrates_only_bound_legacy_plans(self):
        checks = [dict(kind="test", argv=["tool", "build"])]
        fake = SimpleNamespace(run="run", tid="job", board=SimpleNamespace(pending=lambda *_: False),
                               log=lambda *_: None)
        with patch.object(continuation, "_scene", return_value="current snapshot"):
            for request in ("preserve", "replay_all", "legacy"):
                continuation.prepare(fake, dict(check_order=request), checks)
                if request == "legacy":
                    fake.unfinished["plan"]["check_order"] = "preserve"
                receipt = continuation.save(fake)
                fake.previous = dict(unfinished_checks=receipt, category="suspended", attempt="previous")
                restored, _ = continuation.read(fake)
                self.assertEqual(restored.get("check_order"), None if request == "preserve" else "replay_all")
                self.assertEqual(restored["checks"], checks)
                if request == "legacy":
                    self.assertEqual(receipt["plan"]["check_order"], "preserve")
                receipt["plan"]["check_order"] = "changed after pause"
                self.assertEqual(continuation.read(fake), (None, None))

    def test_only_resolved_requests_survive_and_never_the_reported_status(self):
        recipe = dict(kind="test", argv=["python", "run.py"], expect="ready")
        proof = dict(request=recipe, replay="exact-match", status="passed")
        target = SimpleNamespace(unfinished=None)
        call = execution.Attempt.remember_plan
        for request in (
            [{}],
            [{"replay": "missing"}],
            [{"kind": "setup", "argv": ["python", "env.py"]}],
            [{"kind": "browser", "argv": ["python", "site.py"]}],
            [{"replay": "exact-match", "argv": ["other"]}],
        ):
            call(target, dict(checks=request), [], [proof])
            self.assertIsNone(target.unfinished)
        call(
            target,
            dict(checks=[dict(replay="exact-match")], status="passed", verdict="approved"),
            [],
            [proof],
        )
        self.assertEqual({"checks": [recipe]}, target.unfinished["plan"])

    def test_do_not_run_a_command_changed_by_redaction(self):
        holder = SimpleNamespace(unfinished=None)
        continuation.prepare(holder, {}, [dict(kind="test", argv=["python", "-c", "token=example"])])
        self.assertIsNone(continuation.save(holder))
