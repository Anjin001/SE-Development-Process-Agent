"""Repair direction is advisory. Evidence and signed decisions stay authoritative."""
import copy
import json
import os
import sqlite3
from threading import RLock
import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from se_agent.agent_client import AgentError
from se_agent.codebuddy_runtime import CodeBuddyRecoveryRequired
from se_agent.codex_runtime import Codex
from se_agent.outcome import project_tools, rebrief, references
from se_agent.outcome.board import Board
from se_agent.outcome.diagnostics import diagnostic_excerpt
from se_agent.outcome.protocol import Blocked, dump, retry_excerpt
from se_agent.studio import assignment, repair
from se_agent.studio.briefing import Reading


class RecoveryDirection(unittest.TestCase):
    def setUp(self):
        task = dict(id="T1", title="保存设置", completion_condition="关机后仍可读取")
        self.task = task
        self.step = dict(id="T1.2", title="重开", tests="重新打开后读取")
        self.note = assignment.prepare(dict(task_briefs=assignment.capture(
            {"tasks": [dict(brief="规划阶段的完整说明")]}, [task])), task, step=self.step)
        failure = dict(status="failed", check_id="run-c", exit_code=2, commit_sha="abc",
                       spec=dict(kind="test", argv=["python", "reopen.py"]), detail="读到旧值")
        self.details = dict(recent=[dict(strategy="重启后读取", checks=[failure],
                                         problem="重开失败\n读到旧值", commit="abc")])
        self.state = {}
        self.worker = Mock(task=task, tid="T1", aid="T1.1", run="run", stamp="scope", project="p",
                           current=self.step)
        self.worker.record.side_effect = lambda **fields: self.state.update(fields)
        self.worker.policy = dict(task_briefs=assignment.capture(
            {"tasks": [dict(brief="规划阶段的完整说明")]}, [task]))
        self.worker.previous = None
        self.worker.board.entries.return_value = []
        self.worker.log.return_value = 12
        self.worker.board.get.return_value = self.state
        self.worker.board.pending.return_value = []
        self.worker.board.reserve.return_value = True
        self.worker.board.info.return_value = dict(max_seconds=200, seconds=12)
        self.worker.cli.supports_repair_briefs = self.worker.cli.supports_references = True
        self.worker.cli.run.return_value = "先复现写入，再验证重开时读的路径。"
        for edit in (patch("se_agent.studio.knowledge.snapshot", return_value=({"product": "产品原文"}, {})),
                     patch("se_agent.studio.knowledge.audit", return_value=None),
                     patch("se_agent.studio.decisions.effective", return_value=[])):
            edit.start()
            self.addCleanup(edit.stop)

    def ask(self):
        return rebrief.prepare(self.worker, self.details, {})

    def test_task_observation_invalidates_only_the_receiving_brief(self):
        self.ask()
        entries = self.worker.board.info.return_value["evidence_inputs"] = []
        entries.append(dict(task="T2", note="其他节点的观察", sha256="f"*64))
        self.assertTrue(self.ask()["reused"])
        for i in range(4):
            entries.append(dict(task="T1", note=f"观察{i} password=private-value " + "甲"*180, sha256=str(i)*64))
        self.ask()
        self.assertEqual(self.worker.cli.run.call_count, 2)
        prompt = self.worker.cli.run.call_args.args[0]
        recent = json.loads(prompt.splitlines()[-1])["observations"]
        self.assertEqual([r["path"] for r in recent],
                         [".se-local/evidence/" + str(i)*24 + ".zip" for i in (1, 2, 3)])
        self.assertIn("evidence_notes", prompt)
        self.assertNotIn("其他节点", prompt)
        self.assertNotIn("private-value", prompt)
        self.assertNotIn("甲"*120, prompt)
        self.assertTrue(self.ask()["reused"])

    def review_journal(self):
        db = self.worker.board.db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        self.worker.board.store._lock = RLock()
        db.execute("create table outcome_journal(seq integer primary key,run,task,attempt,kind,body)")

        def write(number, message, *, attempt="T1.1", task="T1", run="run", kind="diagnosis", **fields):
            body = dict(problem=message, commit=str(number), **fields)
            db.execute("insert into outcome_journal values(?,?,?,?,?,?)",
                       (number, run, task, attempt, kind, dump(body)))
            return body

        return write

    def test_review_returns_when_commands_are_green_stay_local_and_short(self):
        log = self.review_journal()
        log(1, "旧的反馈", review=True)
        log(2, "通过", kind="verified")
        log(3, "别的项目", run="other", review=True)
        log(4, "别的任务", task="other", review=True)
        log(5, "别的尝试", attempt="other", review=True)
        log(6, "别的子任务", subtask_ids=["T1.1"], review=True)
        log(7, "独立复核反馈：伪装成退回", review=False)
        log(8, "命令错误")
        log(9, "独立复核反馈：重开时丢失原文件 password=redaction-test" + " 测试" * 900)
        for n in range(10, 27):
            log(n, f"写入失败后丢失旧数据 {n}", review=True)
        current = log(27, "最后的反例", review=True)
        log(28, "晚到的意见", review=True)
        self.state.update(pending_diagnosis=27)
        self.details["recent"] = [dict(current, checks=[dict(status="passed", command="test")])]
        budget = dict(calls=73, max_calls=101, seconds=540.5, max_seconds=600)
        self.worker.board.info.return_value = budget
        self.ask()
        prompt = self.worker.cli.run.call_args.args[0]
        data = json.loads(prompt.splitlines()[-1])
        trail = data["prior_returns"]
        self.assertEqual(trail["count"], 18)
        self.assertFalse(trail["limited"])
        self.assertEqual([e["seq"] for e in trail["examples"]], [9, 26])
        self.assertLess(len(dump(trail)), 640)
        self.assertNotIn("redaction-test", prompt)
        self.assertEqual(data["run_budget"], dict(calls_left=28, seconds_left=59))
        self.assertIn("重开时丢失原文件", prompt)
        self.assertEqual(prompt.count("最后的反例"), 1)
        budget.update(calls=79)
        self.assertTrue(self.ask()["reused"])
        self.worker.cli.run.assert_called_once()

    def test_review_trend_uses_only_the_restored_frontier_and_not_another_task_seed(self):
        from se_agent.studio.transfer import prior_returns

        log = self.review_journal()
        log(1, "原方案有问题", review=True)
        live = log(2, "请复核", review=True)
        prior = dict(attempt="T1.1")

        def read(latest=live, **fields):
            return prior_returns(self.worker.board, "run", "T1", "resumed", dict(prior, **fields), 2, latest)

        self.assertEqual(read()["count"], 1)
        self.assertIsNone(read(dict(live, commit="changed")))
        self.assertIsNone(read(dict(live, problem="different")))
        self.assertIsNone(read(dict(live, subtask_ids=["T1.2"])))
        self.assertIsNone(read(verified=True))
        self.assertIsNone(read(seed={"task": "other"}))
        self.assertIsNone(read(attempt="other"))
        for i in range(3, 138):
            log(i, "独立复核反馈：旧记录")
        last = log(138, "本次", review=True)
        trail = prior_returns(self.worker.board, "run", "T1", "T1.1", None, 138, last)
        self.assertTrue(trail["limited"])
        self.assertEqual(trail["count"], 128)
        self.assertEqual(len(trail["examples"]), 1)

    def test_opt_in_stop_uses_matched_review_numbers_without_a_second_call(self):
        log = self.review_journal()
        log(1, "退出后旧请求把草稿写回", review=True)
        log(2, "相似标题", task="other", review=True)
        latest = log(7, "切换登录状态后旧回复仍回填原文", review=True)
        self.details["recent"] = [dict(latest, checks=[dict(status="passed", command="test")])]
        self.state["pending_diagnosis"] = 7
        self.worker.policy.update(job="job", delivery_focus=dict(
            job="job", run="run", seq=4, scope="保留成果", stop_on_repeat=True))
        self.worker.cli.run.return_value = '{"repeat_of":1,"reason":"两次都在会话结束后写回原稿"}'
        with self.assertRaises(Blocked) as raised:
            self.ask()
        self.assertEqual(raised.exception.category, "closeout")
        self.assertIn("#1", str(raised.exception))
        self.worker.cli.run.assert_called_once()
        self.assertIn("repeat_of", self.worker.cli.run.call_args.args[0])
        self.assertNotIn("repair_brief", self.state)
        self.worker.policy["delivery_focus"]["seq"] = 9
        self.assertNotIn("repeat_of", self.ask())
        self.assertNotIn("repeat_of", self.worker.cli.run.call_args.args[0])

    def test_steward_can_stop_a_shared_desktop_fault_only_with_a_matching_control(self):
        log = self.review_journal()
        receipt = dict(tool="workbench", execution="windows-isolated-desktop", failure_stage="command",
                       status="failed", detail="窗口加载失败 0x800700ab", spec=dict(kind="test", desktop="isolated"))
        def check(seq, **fields):
            return log(seq, "核对", kind="check", **dict(receipt, check_id=f"id{seq}", **fields))
        check(1, task="other", attempt="other.1")
        check(2, run="other")
        check(3, task="other", spec=dict(receipt["spec"], network="offline"))
        check(4, task="other", detail="无关记录 0x800700AB9")
        check(5, task="other", failure_stage="expectation")
        check(6, task="other", tool="model")
        current = check(7, detail="窗口报告0x800700AB错误", environment_probed=True,
                        environment_controls={"view": "0x800700AB"})
        latest = log(8, "未打开", review=False, failed_check="id7")
        self.details["recent"] = [dict(latest, checks=[current])]
        self.state["pending_diagnosis"] = 8
        self.worker.policy.update(job="job", delivery_focus=dict(
            job="job", run="run", seq=5, scope="核对成品", stop_on_repeat=True))
        self.worker.cli.run.return_value = '{"repeat_of":1,"reason":"两个窗口均在首次导航时失败"}'
        with self.assertRaises(Blocked) as raised:
            self.ask()
        self.assertEqual(raised.exception.category, "closeout")
        self.worker.cli.run.assert_called_once()
        prompt = self.worker.cli.run.call_args.args[0]
        match = json.loads(prompt.splitlines()[-1])["prior_desktop_failure"]
        self.assertEqual((match["seq"], match["task"], match["component"]), (1, "other", "WebView2 页面"))
        self.assertNotIn("无关记录", prompt)
        self.worker.cli.run.return_value = '{"repeat_of":4,"reason":"不适用"}'
        self.assertNotIn("repeat_of", self.ask())
        self.state.pop("repair_brief")
        current.pop("environment_probed")
        self.assertNotIn("repeat_of", self.ask())
        self.assertNotIn("prior_desktop_failure", self.worker.cli.run.call_args.args[0])

    def test_repeat_needs_opt_in_explicit_reason_and_same_task_receipt(self):
        answer = {"repeat_of": 7, "reason": "同一问题"}
        self.assertNotIn("repeat_of", rebrief._interpret(answer))
        for value in [dict(answer, repeat_of=3), dict(answer, repeat_of=True),
                      dict(answer, reason=" "), dict(answer, brief="冲突"),
                      "记录如下\n" + json.dumps(answer)]:
            self.assertNotIn("repeat_of", rebrief._interpret(value, repeat_candidates=(1, 7)))

    def test_structured_advice_is_optional_and_only_a_whole_request_can_refer(self):
        text = '日志里写着 {"coordinate":"派工"}，先核对实际结果。'
        self.assertEqual(rebrief._interpret(text), dict(text=text))
        self.assertEqual(rebrief._interpret(dict(coordinate=True, answer="只作建议")), dict(text="只作建议"))
        note = rebrief._interpret('```json\n{"brief":"查异步保存","read_also":["B","B"]}\n```')
        self.assertEqual(note, dict(text="查异步保存", read_also=["B"]))
        self.worker.cli.run.return_value = dict(coordinate="需要先约定存储边界")
        self.assertTrue(self.ask()["coordinate"])
        self.assertTrue(self.ask()["reused"])
        self.worker.board.pending.return_value = [
            dict(request_id="new", owner="steward", intent="repair", payload=dict(text="从持久化层修复"))
        ]
        active = self.ask()
        self.assertEqual(active["source"], "directed")
        self.assertFalse(active.get("coordinate"))
        self.worker.cli.run.assert_called_once()

    def test_output_expectation_guidance_follows_the_measured_failure_stage(self):
        check = self.details["recent"][-1]["checks"][-1]
        check.update(exit_code=0, failure_stage="expectation", detail="版本名不匹配")
        self.ask()
        prompt = self.worker.cli.run.call_args.args[0]
        self.assertIn("稳定", prompt)
        self.assertIn("原行为", prompt)
        self.assertEqual(repair.incident(self.details)["failure_stage"], "expectation")
        check.update(failure_stage="command", exit_code=1)
        self.ask()
        self.assertNotIn("原行为", self.worker.cli.run.call_args.args[0])
        self.assertEqual(self.worker.cli.run.call_count, 2)

    def test_inflight_coordination_yields_to_a_new_request(self):
        def late(*args, **kwargs):
            self.worker.board.pending.return_value = [dict(request_id="user", payload=dict(text="有新证据"))]
            return dict(coordinate="退回上游")
        self.worker.cli.run.side_effect = late
        active = self.ask()
        self.assertEqual(active["source"], "superseded")
        self.assertFalse(active.get("coordinate"))

    def test_actual_failure_changes_assignment_but_not_the_original_or_its_authority(self):
        original = copy.deepcopy(self.note)
        result = self.ask()
        prompt = self.worker.cli.run.call_args.args[0]
        self.assertIn("读到旧值", prompt)
        self.assertIn("T1.2", prompt)
        self.assertEqual("ask", self.worker.cli.run.call_args.kwargs["mode"])
        self.assertEqual("steward", result["source"])
        changed = repair.dispatch(self.note, result, lookup=True)
        self.assertIn("先复现写入", changed["message"])
        self.assertNotIn("规划阶段的完整说明", changed["message"])
        self.assertIn("规划阶段的完整说明", changed["original"])
        self.assertNotEqual(changed["version"], self.note["version"])
        self.assertEqual(self.note, original)
        self.assertIn(self.note["message"], repair.dispatch(self.note, result, lookup=False)["message"])
        self.worker.board.charge.assert_called_once()
        self.assertTrue(self.ask()["reused"])
        self.worker.cli.run.assert_called_once()
        self.details["recent"][-1].update(problem="独立复核反馈：核对另一入口", checks=[])
        self.worker.cli.run.return_value = "补查第二个入口。"
        second = self.ask()
        self.assertNotEqual(result["key"], second["key"])
        self.assertEqual("补查第二个入口。", second["text"])
        self.assertEqual(2, self.worker.cli.run.call_count)

    def test_automatic_repair_keeps_the_last_relevant_dialogue_once(self):
        def entry(name, text, **kw):
            return dict(task="T1", owner="steward", state="attempted", intent="repair", request_id=name,
                        payload=dict(text=text), **kw)

        prior = entry("q1", "已替换旧意见", from_dialogue=True)
        advice = entry("q2", "请核对同一份成品", from_dialogue=True)
        other = dict(advice, payload=dict(text="仅在另一子任务", subtask="T1.5"))
        auto = entry("auto", "先纠正工具调用参数")
        history = [prior, advice, other, auto]
        self.worker.board.entries.return_value = history
        changed = self.ask()
        self.assertIn("请核对同一份成品", self.worker.cli.run.call_args.args[0])
        def handoff(items):
            return assignment.prepare(self.worker.policy, self.task, entries=items, step=self.step)
        brief = handoff(history)
        for lookup in (False, True):
            message = repair.dispatch(brief, changed, lookup=lookup)["message"]
            self.assertEqual(1, message.count("请核对同一份成品"))
            self.assertEqual(1, message.count("先纠正工具调用参数"))
            self.assertNotIn("已替换旧意见", message)
            self.assertNotIn("仅在另一子任务", message)
        self.assertEqual(1, handoff([prior, advice])["message"].count("请核对同一份成品"))
        for end in [dict(auto, state="verified"), dict(advice, state="withdrawn"),
                    dict(advice, state="queued", payload=dict(text="请核对新材料"))]:
            note = handoff(history+[end])
            self.assertNotIn("请核对同一份成品", note["message"])
            self.assertNotIn("已替换旧意见", note["message"])
            self.assertIsNone(assignment.directions(history + [end], "T1", self.step)[1])
        self.assertIsNone(assignment.directions([dict(auto, from_dialogue=False)], "T1", self.step)[1])

    def test_same_excerpt_different_middle_or_new_direction_renews_the_brief(self):
        last = self.details["recent"][-1]
        last["problem"] = "重开失败"
        last["checks"][0]["detail"] = "前" * 1000 + "甲" + "末" * 1000
        first = self.ask()
        last["checks"][0]["detail"] = "前" * 1000 + "乙" + "末" * 1000
        second = self.ask()
        self.assertEqual(first["issue"], second["issue"])
        self.assertNotEqual(first["key"], second["key"])
        self.worker.board.pending.return_value = [dict(request_id="new", payload={"text": "保留旧格式"})]
        third = self.ask()
        self.assertNotEqual(second["key"], third["key"])
        self.assertIn("保留旧格式", self.worker.cli.run.call_args.args[0])
        self.worker.board.consume.assert_not_called()

    def test_successful_commands_remain_identifiable_without_their_output(self):
        checks = self.details["recent"][-1]["checks"]
        checks.insert(0, dict(status="passed", spec=dict(argv=["python", "save.py"]), detail="huge-output" * 500))
        issue = self.ask()["issue"]
        self.assertEqual((2, 1, 1), (issue["ran"], issue["passed"], issue["failed"]))
        self.assertEqual(["python save.py"], issue["passed_commands"])
        prompt = self.worker.cli.run.call_args.args[0]
        self.assertIn("python save.py", prompt)
        self.assertNotIn("huge-output", prompt)

    def test_instruction_includes_what_changed_and_clips_only_a_duplicate_retry(self):
        self.state.update(summary="已经换了保存路径", paths=["settings.py"])
        latest = self.details["recent"][-1]
        latest["problem"] = "重开错误" * 960
        self.details["feedback"] = retry_excerpt(latest["problem"])
        advice = self.ask()
        packet = json.loads(self.worker.cli.run.call_args.args[0].splitlines()[-1])
        self.assertEqual("已经换了保存路径", packet["last_summary"])
        self.assertIn("settings.py", packet["changed"])
        self.assertEqual("规划阶段的完整说明", packet["assignment"][0]["text"])
        self.assertNotIn("feedback", packet)
        view, _ = repair.focused(self.details, advice, {})
        self.assertNotIn("feedback", view)
        self.details["feedback"] += "\n需要支持旧配置文件"
        self.details["recent"][-1]["checks"][0]["check_id"] = "another"
        self.assertNotEqual(advice["key"], self.ask()["key"])
        view, _ = repair.focused(self.details, advice, {})
        self.assertIn("需要支持旧配置文件", view["feedback"])

    def test_resume_after_draft_restores_actual_problem_and_reuses_without_a_model_call(self):
        latest = self.details["recent"][-1]
        first = self.ask()
        prior = dict(pending_diagnosis=84, failure="已暂停", last_results=latest["checks"])
        self.worker.board.journal.return_value = [dict(kind="diagnosis", body=dict(latest, has_checks=True))]
        row = rebrief.restore(self.worker, prior, dict(diagnosis="已暂停", resumed_after="suspended"))
        self.assertEqual(latest["problem"], row["problem"])
        self.assertEqual(latest["checks"], row["checks"])
        self.details["recent"] = [row]
        again = self.ask()
        self.assertTrue(again["reused"])
        self.assertEqual(first["seq"], again["seq"])
        self.worker.cli.run.assert_called_once()
        self.assertEqual({}, rebrief.restore(self.worker, dict(prior, verified=True), {}))
        self.assertEqual({}, rebrief.restore(self.worker, {}, {}))
        self.worker.board.journal.return_value = [dict(kind="diagnosis", body=dict(
            problem="复核未通过", commit="c", has_checks=False))]
        row = rebrief.restore(self.worker, prior, dict(checks=latest["checks"]))
        self.assertEqual(row["problem"], "复核未通过")
        self.assertEqual([], row["checks"])

    def test_review_only_links_the_prior_batch_not_the_current_check_or_a_review_return(self):
        rows = copy.deepcopy(self.details["recent"])
        rows[-1]["checks"][0]["detail"] = "第一行\n" + "排查依据" * 700 + "\n最后一行"
        sources = {}
        prior = repair.review_history(rows, sources)
        self.assertEqual("previous", prior[0]["reference"])
        self.assertIn("最后一行", prior[0]["observation"])
        self.assertEqual(rows, json.loads(sources["previous"]))
        self.assertLess(len(dump(prior)), len(sources["previous"]))
        rows[-1]["checks"][0]["status"] = "passed"
        rows[-1]["problem"] = "独立复核反馈：未覆盖离线场景"
        self.assertIsNone(repair.review_history(rows, {}))

    def test_new_message_supersedes_an_inflight_draft(self):
        self.worker.board.pending.side_effect = [[], [dict(request_id="later", payload=dict(text="新要求"))]]
        note = self.ask()
        self.assertEqual(("superseded", ""), (note["source"], note["text"]))
        self.worker.board.consume.assert_not_called()

    def test_one_lookup_reads_only_the_failed_check_in_all_three_roles(self):
        rows = self.details["recent"]
        failed = rows[-1]["checks"][0]
        failed["detail"] = '读取 "文件" 😀\n' * 240 + 'AssertionError: 值过期'
        rows[-1].update(problem="失败\n" + failed["detail"], earlier="更早的操作")
        rows[-1]["checks"].insert(0, dict(status="passed", detail="已通过，不用重复", check_id="other"))
        rows.insert(0, dict(checks=[dict(failed, check_id="older")]))
        sources = {}
        result = self.ask()
        prompt = self.worker.cli.run.call_args.args[0]
        self.assertIn(repair.READ_HINT, prompt)
        lead = json.loads(prompt.splitlines()[-1])["incident"]
        dev = repair.focused(self.details, result, sources)[0]["recent"][0]
        review = repair.review_history(rows, sources)[0]
        for issue in (lead, dev, review):
            args = issue["read_check"]
            self.assertEqual(issue["reference"], args["source"])
            with references.attached(sources):
                hit = references.read(references.current(), args)
            self.assertEqual(failed, json.loads(hit["text"]))
            self.assertLess(len(hit["text"]), len(sources[args["source"]]))
            self.assertEqual(rows, json.loads(sources[args["source"]]))
        self.assertNotIn("read_check", result["issue"])

        # The reviewer must be able to follow the locator after serializing
        # the actual prompt, even with another source for archived checks.
        reader = Reading(SimpleNamespace(supports_references=True))
        reader.board = object()
        text, _ = reader.task_prompt("核查", dict(action="review"), dict(previous=rows), {})
        self.assertIn(repair.READ_HINT, text)
        args = json.loads(text.splitlines()[-1])["previous"][0]["read_check"]
        self.assertEqual(failed, json.loads(references.read(reader.sources, args)["text"]))

    def test_no_range_guess_for_inline_short_or_mismatched_records(self):
        rows = self.details["recent"]
        issue = repair.incident(self.details)
        self.assertNotIn("read_check", repair.locate_check(issue, rows, "previous", dump(rows)))
        rows[-1]["checks"][0]["detail"] = "故障" * 20000
        long_issue = repair.incident(self.details)
        self.assertNotIn("read_check", repair.locate_check(long_issue, rows, "previous", "[]"))
        self.assertNotIn("read_check", repair.locate_check(dict(long_issue, check="other"), rows,
                                                           "previous", dump(rows)))
        raw = dump(rows)
        args = repair.locate_check(long_issue, rows, "previous", raw)["read_check"]
        self.assertEqual(references.MAX_READ, args["length"])
        first = references.read({"previous": raw}, args)
        self.assertEqual(first["next_start"], args["start"] + references.MAX_READ)
        self.worker.cli.supports_references = False
        self.ask()
        prompt = self.worker.cli.run.call_args.args[0]
        self.assertNotIn("read_check", prompt)
        self.assertNotIn("project_reference", prompt)

    def test_exact_handoff_duplicates_can_be_removed_without_changing_the_checkpoint(self):
        raw = dict(next="用户目标", summary="本次改动", open_failures=[{"check": "w"}])
        reader = Reading(SimpleNamespace(supports_references=True))
        reader.board = object()
        reader.transfer = copy.deepcopy(raw)
        reader.sources = {"transfer": dump(raw)}
        common = dict(action="review", task={"completion_condition": "用户目标"})

        def body(summary, enabled=True):
            reader.enabled = enabled
            text, _ = reader.task_prompt("核查", common, {"summary": summary}, {})
            return json.loads(text.splitlines()[-1])

        sent = body(raw["summary"])
        self.assertEqual({"open_failures": raw["open_failures"]}, sent["handoff"])
        self.assertEqual(raw["summary"], sent["summary"])
        self.assertEqual(common["task"], sent["task"])
        self.assertEqual(raw, reader.transfer)
        self.assertEqual(raw, json.loads(reader.sources["transfer"]))
        self.assertEqual(raw["summary"], body("本次改动，但有补充")["handoff"]["summary"])
        self.assertEqual(raw, body(raw["summary"], enabled=False)["handoff"])

    def test_previous_attempt_echo_does_not_reopen_a_different_failure(self):
        old = dict(problem="上一项检查" * 1000, checks=[], strategy="先检查原文件")
        self.details["recent"].insert(0, old)
        self.details["feedback"] = retry_excerpt(old["problem"])
        advice = self.ask()
        view, _ = repair.focused(self.details, advice, {})
        self.assertNotIn("上一项检查", dump(view))
        self.assertNotIn("上一项检查", self.worker.cli.run.call_args.args[0])
        self.assertIn("先检查原文件", self.worker.cli.run.call_args.args[0])
        self.details["feedback"] += "附加要求"
        self.assertIn("附加要求", repair.distinct_feedback(self.details))

    def test_human_retargeting_does_not_brief_the_wrong_step(self):
        self.details["recent"][-1]["subtask_ids"] = ["T1.1"]
        self.assertIsNone(self.ask())
        self.worker.cli.run.assert_not_called()
        self.details["recent"][-1].update(subtask_ids=["T1.1", "T1.2"], resumed_after="context", restored=["work"])
        view, _ = repair.focused(self.details, self.ask(), {})
        self.assertEqual("context", view["recent"][0]["resumed_after"])
        self.assertEqual(["work"], view["recent"][0]["restored"])

    def test_continuations_do_not_spend_a_new_call(self):
        for row in (dict(reason="先处理补充"), dict(diagnostics=[dict(status="passed")]),
                    dict(consultations=[{"answer": "检查配置"}]), dict(diagnosis="上次已暂停")):
            self.assertIsNone(repair.incident(dict(recent=[*self.details["recent"], row])))
        self.worker.cli.supports_repair_briefs = False
        fallback = self.ask()
        self.assertEqual(self.note["message"], repair.dispatch(self.note, fallback, lookup=True)["message"])
        payload, _ = repair.focused(self.details, fallback, {})
        self.assertEqual("读到旧值", payload["recent"][0]["observation"])
        self.worker.cli.run.assert_not_called()

    def test_draft_is_optional_and_not_a_repeated_protocol_check(self):
        self.worker.board.reserve.return_value = False
        note = self.ask()
        self.assertEqual("budget", note["source"])
        self.worker.cli.run.assert_not_called()
        self.worker.board.charge.assert_not_called()
        self.worker.board.reserve.return_value = True
        self.state.clear()
        self.worker.cli.run.side_effect = AgentError("No assistant text")
        self.assertEqual("unavailable", self.ask()["source"])
        self.assertTrue(self.ask()["reused"])
        self.worker.board.charge.assert_called_once()
        self.state.clear()
        self.worker.cli.run.side_effect = None
        self.worker.cli.run.return_value = " "
        self.assertEqual("empty", self.ask()["source"])

    def test_optional_call_cannot_mask_quota_pause_or_human_control(self):
        for exc in (Blocked("suspended", "已暂停"), AgentError("usage limit exceeded"),
                    CodeBuddyRecoveryRequired("已人工停止")):
            self.worker.cli.run.side_effect = exc
            with self.assertRaises(type(exc)):
                self.ask()
            self.assertFalse(self.state)
        self.assertEqual(3, self.worker.board.charge.call_count)

    def test_budget_reserves_room_atomically(self):
        db = Mock()
        board = Mock()
        board.store.tx.side_effect = lambda: nullcontext(db)
        board.info.return_value = dict(max_calls=11, calls=9, stop_reason="", seconds=0, max_seconds=100)
        self.assertFalse(Board.reserve(board, "run", leave_calls=2))
        db.execute.assert_not_called()
        board.info.return_value["calls"] -= 1
        self.assertTrue(Board.reserve(board, "run", leave_calls=2))
        db.execute.assert_called_once()

    def test_clipping_never_replaces_signed_content_or_drops_raw_evidence(self):
        data = dict(self.details, confirmed=dict(goal="完整目标", decisions=["不可降低"] * 35),
                    instructions=["刚补充的要求"], priority_checks=[{"argv": ["python", "x"]}],
                    failed_assertion="值不符", test_revisions=[{"reason": "核对"}], review_feedback="仍缺边界",
                    handoff=dict(changed=["prefs.py"], completed=["T1.1"], summary="已试" * 300),
                    working_memory=[dict(observation="重启实测" * 120)], specification="具体要求" * 90,
                    blackboard=dict(tasks=[{"title": "上游任务" * 100}]))
        original = copy.deepcopy(data)
        sources = {"specification": data["specification"], "working_memory": "既有独立记录"}
        sent, moved = repair.focused(data, self.ask(), sources)
        for key in ("confirmed", "instructions", "priority_checks", "test_revisions", "failed_assertion", "review_feedback"):
            self.assertEqual(data[key], sent[key])
        self.assertLess(len(dump(sent)), len(dump(data)))
        self.assertEqual(data, original)
        self.assertEqual(sources["working_memory"], "既有独立记录")
        self.assertEqual(sent["handoff"]["changed"], ["prefs.py"])
        self.assertIn("recent", moved)
        self.assertEqual(json.loads(sources["repair_evidence"]), data["recent"])
        self.assertEqual(json.loads(sources["repair_context"])["blackboard"], data["blackboard"])
        self.assertIn("读到旧值", dump(sent["recent"]))

class ToolHistoryTests(unittest.TestCase):
    def test_signals_and_locations_in_the_middle_survive_repetitive_noise(self):
        cwd = "C:/sample/work"
        dump_line = "(10124, id=12) " * 160
        lines = [dump_line, '  File "' + cwd + '/src/a.py", line 37, in read',
                 "MissingValueError: value is unset", "MissingValueError: value is unset", dump_line,
                 "src/check.js:22:1", "断言失败。预期 32，实际值 31", dump_line, "exit 1"]
        text = "\n".join(lines)
        preview = diagnostic_excerpt(text, cwd=cwd)
        self.assertLessEqual(len(preview), 980)
        self.assertEqual(preview.count("MissingValueError"), 1)
        for s in ("a.py", "line 37", "src/check.js:22", "预期 32", "实际值 31", "exit 1"):
            self.assertIn(s, preview)
        self.assertNotIn("id=12", preview)
        self.assertNotIn(cwd, preview)
        self.assertEqual("short", diagnostic_excerpt("short"))

    def test_codex_runtime_only_limits_history_and_can_inherit_user_configuration(self):
        with TemporaryDirectory() as tmp:
            cli = Codex(Path(tmp) / "events.sqlite3", Path(tmp) / "codex")
            with patch.dict(os.environ):
                os.environ.pop("SE_AGENT_CODEX_TOOL_OUTPUT_TOKENS", None)
                self.assertIn("tool_output_token_limit=4096", cli._arguments(mode="ask")[0])
            for setting, want in (("2048", 2048), ("1024", 1024), ("0", None), ("inherit", None), ("-1", None)):
                with self.subTest(setting=setting), patch.dict(os.environ, SE_AGENT_CODEX_TOOL_OUTPUT_TOKENS=setting):
                    for mode in ("craft", "ask"):
                        args, _ = cli._arguments(mode=mode)
                        limits = [s for s in args[:args.index("exec")] if s.startswith("tool_output_token_limit=")]
                        self.assertEqual(limits, [] if not want else [f"tool_output_token_limit={want}"])
                        self.assertIn("workspace-write" if mode == "craft" else "read-only", args)

    def test_read_long_output_without_rerunning_or_exposing_files(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "project"
            root.mkdir()
            (root / "show.py").write_text(
                "from pathlib import Path\n"
                "with Path('ran').open('a') as f: f.write('1')\n"
                "print('start'+'A'*2030+'target-in-the-middle'+'Z'*2100+'end')\n"
                "print('password=MASK_THIS')\n", encoding="utf8")
            outputs = {}

            def call(name, args, cache=outputs, readonly=False):
                req = {"id": 4, "method": "tools/call", "params": dict(name=name, arguments=args)}
                answer = project_tools.respond(req, root, base, 0, read_only=readonly, outputs=cache)["result"]
                return answer["isError"], answer["content"][0]["text"]

            err, answer = call("project_command", dict(argv=["python", "show.py"]))
            self.assertFalse(err, answer)
            body = json.loads(answer)
            self.assertEqual(0, body["exit_code"])
            self.assertNotIn("target-in-the-middle", answer)
            self.assertNotIn("MASK_THIS", dump(outputs))
            self.assertIn("start", answer)
            self.assertIn("end", answer)
            detail = dict(output_id=body["output_id"], query="target-in-the-middle")
            err, page = call("project_output", detail)
            self.assertFalse(err)
            self.assertIn("target-in-the-middle", json.loads(page)["text"])
            self.assertTrue(call("project_output", detail, {})[0])
            self.assertTrue(call("project_output", detail, readonly=True)[0])
            self.assertTrue(call("project_output", dict(output_id="../file"))[0])
            self.assertEqual("1", (root / "ran").read_text())
            proof, = base.glob("*.result")
            self.assertIn("target-in-the-middle", json.loads(proof.read_text("utf8"))["detail"])
            self.assertFalse(references.current())
