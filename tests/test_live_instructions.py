"""Real Git, test commands, metering and prompt delivery, with the external model stubbed."""

import json
import sqlite3
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_outcome_flow as flow

from se_agent.outcome import execution
from se_agent.outcome.operations import dispatch, manual
from se_agent.outcome.portal import _task_actions, detail
from se_agent.studio.usage import UsageIndex


class OlderReceipts(unittest.TestCase):
    def test_link_only_unambiguous_delivered_text_in_the_correct_attempt(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE outcome_journal(run,task,attempt,seq,created,kind,body)")
        entries = [
            dict(request_id=str(i), attempt="T1.2", intent="note", task="T1", owner="w", state="attempted",
                 payload=dict(text=text), created=2)
            for i, text in enumerate(["核对重启", "同一句", "同一句", "仅作历史参考", "没发出", "有编号"])
        ]
        board = SimpleNamespace(entries=lambda *args: entries, db=db)

        def add(n, attempt, notes, **extra):
            prompt = "核对重启\n" + json.dumps(dict(instructions=notes, previous_instructions=["仅作历史参考"]))
            body = json.dumps(dict(action="repair", text=prompt, **extra))
            db.execute("INSERT INTO outcome_journal VALUES('r','T1',?,?,?,'prompt',?)", (attempt, n, n, body))

        add(1, "T1.2", ["没发出"])
        add(3, "T1.1", ["核对重启"])
        add(4, "T1.2", ["核对重启", "同一句"])
        add(5, "T1.2", [], instruction_ids=["5"])
        links = _task_actions(board, "r", "T1", "w")
        self.assertEqual([4, None, None, None, None, 5], [x.get("prompt_seq") for x in links])
        self.assertTrue(links[0]["matched_text"])
        self.assertNotIn("matched_text", links[-1])
        add(6, "T1.2", ["核对重启"])
        self.assertNotIn("prompt_seq", _task_actions(board, "r", "T1", "w")[0])


class LiveInstructions(unittest.TestCase):
    def setUp(self):
        f = self.f = flow.RealFlow()
        self.addCleanup(f.doCleanups)
        f.setUp()

    def barriers(self):
        entered, resume = threading.Event(), threading.Event()
        self.addCleanup(resume.set)

        def block():
            entered.set()
            if not resume.wait(90):
                raise RuntimeError("missing test release")

        return entered, resume, block

    def exercise(self, stage, node="T3"):
        f = self.f
        first, release, block = self.barriers()
        second, resume, answer = self.barriers()
        received = []

        def implement(tid, folder, context):
            if tid != node:
                return
            received.append(context)
            if node == "T4":
                entry = dict(kind="entry", argv=["python", "accept"], expect="booked")
                if context["action"] == "implement":
                    (folder / "accept").write_text("import flow")
                    (folder / "extra.py").write_text("print('original acceptance')")
                    if stage == "call":
                        block()
                    return dict(summary="完整验收", checks=[entry, ["python", "extra.py"]])
                answer()
                return dict(summary="保留原要求并核对入口", checks=[entry])
            if context["action"] == "implement":
                (folder / "page.py").write_text("path='/booking'\n")
                (folder / "flow.py").write_text(
                    "import page,service\nassert service.routes.get(page.path)=='ok'\nprint('booked')\n"
                )
                (folder / "extra.py").write_text("print('original acceptance')\n")
                if stage == "call":
                    block()
                return dict(
                    summary="测试预约的完整流程", checks=[["python", "flow.py"], ["python", "extra.py"]]
                )
            answer()
            # Omitting an earlier command does not remove it from acceptance.
            return dict(summary="已查阅刚补充的验收条件", checks=[["python", "flow.py"]])

        real = execution.run_check

        def check(tree, spec, *args, **kwargs):
            receipt = real(tree, spec, *args, **kwargs)
            if (
                stage == "check"
                and not first.is_set()
                and spec.get("argv") == ["python", "accept" if node == "T4" else "flow.py"]
            ):
                block()
            return receipt

        f.cli.fail = implement
        with patch.object(execution, "run_check", check):
            key = f.begin()
            f.wait_entered(key, first)
            job = f.pipeline.public(key)
            pid, rid = job["project_id"], job["run_id"]

            def status():
                return detail(f.pipeline, pid, rid, node, None, "op", 0, tail=True)["actions"][-1]

            try:
                dispatch(
                    f.pipeline,
                    pid,
                    rid,
                    node,
                    dict(intent="note", owner="op", request_id="new", text="核对登录后的预约入口"),
                )
                self.assertEqual("queued", status()["state"])
                self.assertNotIn("prompt_seq", status())
            finally:
                release.set()
            f.wait_entered(key, second)
            try:
                self.assertEqual(2, len(received))
                self.assertEqual(["核对登录后的预约入口"], received[1]["instructions"])
                prior = received[1]["recent"][-1]
                if stage == "check":
                    self.assertEqual([c["command"] for c in prior["checks"]],
                                     [["python", "accept" if node == "T4" else "flow.py"]])
                    self.assertEqual(prior["checks"][0]["status"], "passed")
                else:
                    self.assertFalse(prior.get("checks"))
                self.assertIn(["python", "extra.py"], [x.get("argv") for x in received[1]["regression"]])
                sent = status()
                self.assertEqual("queued", sent["state"])
                self.assertEqual(node + ".1", sent["prompt_attempt"])
                self.assertGreater(sent["prompt_seq"], 0)
            finally:
                resume.set()
            f.wait(key, "completed")
        self.assertEqual("verified", status()["state"])
        rows = f.store.board.journal(rid, node, limit=200)
        yields = [x for x in rows if x["kind"] == "instructions_pending"]
        self.assertEqual(1, len(yields))
        before = [x for x in rows if x["kind"] == "check" and x["seq"] < sent["prompt_seq"]]
        self.assertEqual(0 if stage == "call" else 1, len(before))
        self.assertEqual(len(before), yields[0]["body"]["completed"])
        self.assertFalse(any(x["kind"] == "verified" and x["seq"] < sent["prompt_seq"] for x in rows))
        after = [x["body"]["command"] for x in rows if x["kind"] == "check" and x["seq"] > sent["prompt_seq"]]
        if node == "T3":
            # The integration step may defer independent coverage to its downstream acceptance.
            self.assertEqual([["python", "flow.py"]], after)
        batch = [
            x["body"]
            for x in f.store.board.journal(rid, "T4", limit=200)
            if x["kind"] == "check" and x["seq"] > sent["prompt_seq"]
        ]
        final = [c["command"] for c in batch]
        extra = next(c for c in batch if c["command"] == ["python", "extra.py"])
        self.assertEqual(1 if node == "T3" else 2, extra["batch"])
        self.assertEqual("上游节点 T3" if node == "T3" else "本次尝试的第 1 批", extra["carried_from"])
        self.assertNotIn("carried_from", next(c for c in batch if c["command"] == ["python", "accept"]))
        for name in ("extra.py", "flow.py", "accept"):
            self.assertEqual(1, final.count(["python", name]), final)
        self.assertEqual(1, len([x for x in rows if x["kind"] == "verified"]))

    def test_new_requirement_arriving_during_generation_goes_first(self):
        self.exercise("call")

    def test_new_requirement_during_check_yields_only_after_the_command(self):
        self.exercise("check")

    def test_final_acceptance_rechecks_everything_even_when_interrupted(self):
        self.exercise("check", "T4")

    def test_final_acceptance_skips_superseded_plan_without_losing_coverage(self):
        self.exercise("call", "T4")

    def test_read_only_question_is_billed_separately_and_does_not_conflict_with_writer(self):
        f = self.f
        wire = f.wire()
        wire.disputed = False
        first, release, block = self.barriers()
        writer = []

        def implement(tid, folder, context):
            if tid == "T3" and context["action"] == "implement":
                (folder / "partial.py").write_text("preview")
                writer.append(folder)
                block()

        f.cli.fail = implement
        original = wire._execute

        def respond(workdir, prompt, on_event, **kwargs):
            if prompt.startswith("用户选择了问节点") or prompt == "请依据当前文件核实等待原因并答复。":
                self.assertEqual("ask", kwargs["mode"])
                self.assertNotEqual(workdir, writer[0])
                self.assertEqual("preview", (workdir / "partial.py").read_text())
                self.assertIn(("task", rid, "T3"), wire.active)
                if prompt.startswith("用户选择了问节点"):
                    self.assertIn(("task", rid, "T3:question:steward"), wire.active)
                    draft = json.dumps({"ask_node": "请依据当前文件核实等待原因并答复。"})
                    on_event("cli", dict(type="result", result=draft, usage={"input_tokens": 34, "output_tokens": 14}))
                    return draft, None
                self.assertIn(("task", rid, "T3:question"), wire.active)
                on_event(
                    "cli",
                    dict(type="result", result="已核实", usage={"input_tokens": 57, "output_tokens": 7}),
                )
                return "已核实", None
            return original(workdir, prompt, on_event, **kwargs)

        wire._execute = respond
        key = f.begin()
        f.wait_entered(key, first)
        row = f.pipeline.public(key)
        pid, rid = row["project_id"], row["run_id"]
        try:
            aid = f.store.snapshot(rid)["tasks"]["T3"]["attempts"][-1]["id"]
            before = f.store.board.info(rid)["calls"]

            def ask():
                return manual(
                    f.pipeline,
                    pid,
                    rid,
                    "T3",
                    dict(
                        intent="question",
                        owner="op",
                        request_id="q1",
                        text="为什么还在等待？",
                        attempt_id=aid,
                    ),
                )

            result = ask()
            self.assertEqual("已核实", result["text"])
            self.assertEqual("node", result["answered_by"])
            self.assertTrue(ask()["duplicate"])
            self.assertEqual(before + 2, f.store.board.info(rid)["calls"])
            calls = UsageIndex({"codebuddy": f.home / "offline.sqlite3"}).calls([("task", rid)])
            drafting = [c for c in calls if c["node"] == "T3:question:steward"]
            self.assertEqual([34], [c["reported"]["input"] for c in drafting])
            questions = [c for c in calls if c["node"] == "T3:question"]
            self.assertEqual(1, len(questions))
            self.assertEqual(57, questions[0]["reported"]["input"])
            self.assertFalse([c for c in calls if c["node"] == "T3" and c.get("interrupted")])
            self.assertFalse(f.store.board.pending(rid, "T3"))
        finally:
            release.set()
        f.wait(key, "completed")
