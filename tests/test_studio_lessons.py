"""Reproduced failures can inform future workers without ever becoming a task gate."""

import json
import time
import unittest
from types import SimpleNamespace

from se_agent.contracts import InvalidReference, InvalidState
from se_agent.outcome.protocol import dump
from se_agent.store import Store
from se_agent.studio import lessons
from se_agent.studio import working_memory
from se_agent.studio.briefing import Reading
from test_studio_knowledge import seed


class Lessons(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.addCleanup(self.store.close)
        self.db, self.board = self.store.db, self.store.board
        self.aid = seed(self.store)
        seed(self.store, "other", "run2")
        self.spec = dict(kind="test", argv=["local", "dedup"], expect="one")
        self.guidance = dict(symptom="并发请求造成重复预约", when="同一时段", action="将检查与写入放入事务",
                             avoid="先读后写", exception="只读请求", tags="并发冲突")

    def learn(self, num=1, *, changed=False, same=False, proposal=True, reviewed=True, altered=False, first=False,
              trials=None, related=False, workspace=None):
        aid = self.aid if num == 1 else f"R-a{num}"
        if num != 1:
            self.db.execute("INSERT INTO attempts(id,run_id,task_id,number,state,created_at) "
                            "VALUES(?,'R','T1',?,'running','now')", (aid, num))
        sha = "before" if same else f"after-{num}"
        def put(kind, value):
            return self.board.put("R", "T1", aid, kind, value)
        failed = dict(check_id=f"failed-{num}", kind="test", status="failed", detail="重复预约 password=private",
                      spec=self.spec, tool="workbench", commit_sha="before")
        if trials is None:
            put("check", failed)
        put("diagnosis", dict(problem="发现重复", strategy="只检查缓存"))
        change = dict(summary="执行项目", commit=sha, lesson=self.guidance if proposal else None)
        if trials:
            change["trials"] = trials
        put("change", change)
        new = dict(self.spec, expect=None) if changed else self.spec
        if changed:
            put("test_change", dict(reason="断言调整", previous=[self.spec], replacement=[new]))
        passed = dict(check_id=f"passed-{num}", kind="test", status="passed", detail="one",
                      spec=new, tool="workbench", commit_sha=sha)
        receipts = []
        if related:
            extra = dict(self.spec, argv=["local", "another"])
            put("test_change", dict(reason="增加一组覆盖", previous=[self.spec], replacement=[extra, self.spec]))
            other = dict(passed, check_id="unrelated", spec=extra)
            put("check", other)
            receipts.append(other)
        if workspace:
            passed["spec"] = dict(new, workspace=workspace)
        receipts.append(passed)
        if altered:
            passed["test_inputs"] = {"local": "changed"}
        if first:
            put("check", dict(passed, check_id="first-pass"))
            put("change", dict(commit=sha, summary="最终恢复"))
        put("check", passed)
        if reviewed:
            put("verified", dict(commit=sha, summary="完成"))
        self.db.execute("INSERT INTO outcome_attempts VALUES(?,'R','T1','stamp',?)",
                        (aid, dump(dict(verified=sha, verified_checks=receipts))))
        self.db.execute("UPDATE attempts SET state='succeeded' WHERE id=?", (aid,))
        self.db.execute("INSERT INTO artifacts(id,run_id,task_id,attempt_id,output_id,version,kind,origin,status,"
                        "commit_sha,created_at) VALUES('out','R','T1',?,'out',?,'git_commit','agent','approved',?,'now')",
                        (aid, num, sha))
        self.board.settle(self.db, "R", "T1", aid, True)
        return failed

    def rows(self, project="P"):
        return lessons.listing(self.store, project)["lessons"]

    def test_diagnosis_and_rebrief_match_failed_methods_only_within_the_live_episode(self):
        def event(kind, **value):
            return self.board.put("R", "T1", self.aid, kind, value)

        failed = dict(status="failed", spec=self.spec, tool="workbench",
                      check_id="now", commit_sha="b", detail="重复登记 password=private")
        event("change", commit="closed", strategy="旧做法")
        event("check", **dict(failed, check_id="a0", commit_sha="closed"))
        event("check", **dict(failed, check_id="a1", status="passed"))
        event("change", commit="a", strategy="尝试刷新本地缓存 password=private")
        event("check", **dict(failed, check_id="a2", commit_sha="a"))
        event("diagnosis", strategy="仅供讨论的建议")
        event("change", commit="mismatch", strategy="不属于该提交")
        event("check", **dict(failed, check_id="a3", commit_sha="elsewhere"))
        event("change", commit="b", strategy="这次重新读取")
        event("check", **failed)
        trace = lessons.earlier_methods(self.store, "R", "T1", [failed])
        self.assertEqual(len(trace), 1)
        self.assertIn("尝试刷新本地缓存", trace[0]["tried"])
        self.assertNotIn("private", dump(trace))
        self.assertEqual(trace[0]["check"], "now")
        self.assertFalse(lessons.earlier_methods(self.store, "run2", "T1", [failed]))
        self.assertFalse(lessons.earlier_methods(self.store, "R", "T1", [dict(failed, spec={"unknown": 1})]))
        r = Reading(SimpleNamespace(supports_references=True), "登记问题").bind(self.board, "R", "T1")
        packet, note = r.repair_notes([failed], "登记失败")
        self.assertEqual(packet["earlier_attempts"], trace)
        self.assertIn("同项检查", note)
        prompt, _ = r.task_prompt("guide", dict(action="diagnosis"), dict(evidence=[failed]), {})
        self.assertEqual(json.loads(prompt.splitlines()[-1])["earlier_attempts"], trace)
        event("verified", commit="b")
        self.assertFalse(lessons.earlier_methods(self.store, "R", "T1", [failed]))

    def test_remember_cause_and_unsuccessful_approach_without_promoting_a_guess(self):
        self.guidance.pop("avoid")
        self.guidance["cause"] = "事务边界漏掉冲突检查"
        self.board.put("R", "T1", self.aid, "change", dict(commit="before", strategy="重置缓存后重放并发请求"))
        failed = self.learn()
        row = self.rows()[0]
        self.assertEqual(row["guidance"]["cause"], self.guidance["cause"])
        self.assertEqual(row["evidence"]["failed_methods"][0]["tried"], "重置缓存后重放并发请求")
        reading = Reading(SimpleNamespace(supports_references=True)).bind(self.board, "R", "T1")
        packet, _ = reading.repair_notes([failed], "并发预约")
        lesson, = packet["lessons"]
        self.assertEqual(lesson["previously_failed"], ["重置缓存后重放并发请求"])
        self.assertEqual(lesson["cause"], self.guidance["cause"])
        self.assertNotIn("只检查缓存", dump(lesson))
        self.assertNotIn("password=private", dump(lesson))
        self.assertTrue(reading.lesson_signals)
        self.assertFalse(packet.get("earlier_attempts"))
        self.apply("disable", row)
        again = Reading(SimpleNamespace(supports_references=True)).bind(self.board, "R", "T1")
        self.assertEqual(again.repair_notes([failed], "并发预约"), ({}, ""))

    def test_working_memory_folds_repeats_scopes_notes_and_expires_closed_faults(self):
        for strategy in ("探测窗口", "核对运行环境"):
            self.board.put("R", "T1", self.aid, "diagnosis",
                           dict(problem="输入窗口不可用 password=private", strategy=strategy))
        self.board.put("R", "T1", self.aid, "change", dict(working_note="输入窗口需交互桌面", commit="tested"))
        self.assertEqual(working_memory.recent(self.db, "run2"), [])
        rows = working_memory.recent(self.db, "R")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1]["occurrences"], 2)
        self.assertEqual(rows[-1]["tried"], ["核对运行环境", "探测窗口"])
        self.assertNotIn("private", dump(rows))
        self.assertFalse(working_memory.relevant("T2", "填写预约表单", rows, []))
        self.assertEqual(len(working_memory.relevant("T2", "处理输入窗口", rows, [])), 2)
        call = Reading(SimpleNamespace(supports_references=True), topic="输入窗口").bind(self.board, "R", "T1")
        prompt, _ = call.task_prompt("guide", dict(action="repair"), {}, {})
        self.assertIn("核对运行环境", prompt)
        self.assertFalse(call.recalled)
        self.board.put("R", "T1", self.aid, "verified", dict(commit="tested"))
        left, = working_memory.recent(self.db, "R")
        self.assertEqual(left["commit"], "tested")

    def test_verified_handoff_keeps_notes_searchable_without_repeating_old_status(self):
        note = "导入窗口的保存对话框尚待复验"
        self.board.put("R", "T1", self.aid, "change", dict(working_note=note, commit="start"))
        self.board.put("R", "T1", self.aid, "verified", dict(commit="ok"))
        proof = self.db.execute("SELECT MAX(seq) FROM outcome_journal WHERE run='R'").fetchone()[0]

        def brief(lookup=True, checks=None):
            agent = SimpleNamespace(supports_references=lookup)
            call = Reading(agent, topic="导入窗口").bind(self.board, "R", "T1")
            prompt, _ = call.task_prompt("guide", dict(action="implement"),
                                         dict(evidence=checks or []), {})
            return call, prompt

        call, sent = brief()
        self.assertNotIn(note, sent)
        self.assertFalse(call.memory)
        source = json.loads(call.sources["working_memory"])
        self.assertEqual(source["observation"], note)
        self.assertEqual(source["verified_after"], proof)
        # No reference tool means the matching context needs its original inline fallback.
        inline, sent = brief(False)
        self.assertIn(note, sent)
        self.assertEqual(inline.memory[0]["verified_after"], proof)
        passed, _ = brief(checks=[dict(status="passed", detail="保存对话框已打开")])
        self.assertFalse(passed.memory)
        failed, sent = brief(checks=[dict(status="failed", detail="保存对话框未打开")])
        self.assertEqual(failed.memory[0]["observation"], note)
        self.assertIn("verified_after", sent)
        # A later change can make the exact same observation relevant again.
        self.board.put("R", "T1", self.aid, "change", dict(working_note=note, commit="next"))
        fresh, sent = brief()
        self.assertIn(note, sent)
        self.assertEqual(fresh.memory[0]["commit"], "next")
        self.assertNotIn("verified_after", fresh.memory[0])
        self.assertEqual(fresh.memory[0]["occurrences"], 1)

    def test_other_tasks_pick_up_new_notes_and_preserve_each_verification_boundary(self):
        for version in ("first", "second"):
            self.board.put("R", "T1", self.aid, "change",
                           dict(working_note="导入窗口 " + version, commit=version))
            self.board.put("R", "T1", self.aid, "verified", dict(commit=version))
        self.board.put("R", "T1", self.aid, "change", dict(working_note="导入窗口重开", commit="new"))
        notes = working_memory.recent(self.db, "R")
        closed = [n for n in notes if n.get("verified_after")]
        self.assertEqual(len(closed), 2)
        self.assertGreater(closed[0]["verified_after"], closed[1]["verified_after"])
        sent = working_memory.relevant("T2", "导入窗口", notes, [], lookup=True)
        self.assertEqual([item["commit"] for item in sent], ["new"])
        self.assertFalse(working_memory.relevant(
            "T2", "导入窗口", closed, [], lookup=True,
            failures=[dict(status="failed", detail="服务端认证异常")]))

    def test_candidate_supplies_only_matching_private_symptoms_and_never_an_action(self):
        failed = self.learn(changed=True)
        incident, = lessons.incident_index(self.db, "P")
        self.assertNotIn("private", dump(incident))
        self.assertNotIn(self.guidance["action"], dump(incident))
        self.assertFalse(list(lessons.incident_index(self.db, "other")))
        self.assertFalse(working_memory.relevant("T1", "重复预约", [], [incident]))
        self.assertFalse(working_memory.relevant(
            "T1", "重复预约", [], [incident], failures=[dict(failed, status="passed")]))
        clues = working_memory.relevant("T1", "重复预约", [], [incident], failures=[failed])
        self.assertEqual(clues[0]["layer"], "unverified")
        self.assertFalse(lessons.recall(self.store, "R", "T1", "重复预约", failed=[failed]))
        self.apply("disable", self.rows()[0])
        self.assertFalse(list(lessons.incident_index(self.db, "P")))

    def apply(self, op, row=None, project="P", **kwargs):
        return lessons.manage(self.store, project,
                              dict(operation=op, id=row and row["id"], version=row and row["version"], **kwargs))

    def test_legacy_repair_advice_reads_verified_explanation_without_editing_the_candidate(self):
        self.learn(changed=True, proposal=False)
        row, = self.rows()
        proof = row["evidence"]
        self.assertEqual(row["state"], "candidate")
        reason = "增加输入以后要复核每组断言，不能只看累计数。"
        change = dict(reason=reason, other="过往证据" * 190)
        raw = str(change)
        # Older versions stored a clipped Python display string, not necessarily valid JSON.
        lost = dict(row["guidance"], action=lessons.clean(raw))
        self.db.execute("UPDATE studio_lessons SET guidance=? WHERE id=?", (dump(lost), row["id"]))
        def event(offset, item):
            self.db.execute("UPDATE outcome_journal SET body=? WHERE seq=?", (dump(item), proof["change_seq"] + offset))

        event(proof["failed_seq"] - proof["change_seq"], dict(
            kind="test", check_id=proof["failed_id"], status="failed", exit_code=0, spec=self.spec,
            failure_stage="expectation", detail="setup finished\n输出未包含预期内容 'one'"
        ))
        event(0, dict(strategy=raw, commit=proof["fix"]))
        event(1, dict(reason=dump(change), commit=proof["fix"]))
        loaded, = self.rows()
        self.assertEqual(loaded["guidance"]["action"], reason)
        self.assertIn("预期", loaded["headline"])
        self.assertIn("one", loaded["headline"])
        self.assertEqual((loaded["state"], loaded["version"]), ("candidate", 1))
        self.assertEqual(self.db.execute("SELECT guidance FROM studio_lessons WHERE id=?",
                                         (row["id"],)).fetchone()[0], dump(lost))
        event(1, dict(reason="其他提交", commit="elsewhere"))
        self.assertEqual(self.rows()[0]["guidance"], lost)
        event(1, dict(reason=reason, commit=proof["fix"]))
        self.assertEqual(self.rows()[0]["guidance"]["action"], reason)
        # An edited lesson or a different project must not be replaced from the original entry.
        self.db.execute("UPDATE studio_lessons SET version=2 WHERE id=?", (row["id"],))
        self.assertEqual(self.rows()[0]["guidance"], lost)
        self.db.execute("UPDATE studio_lessons SET project='other', version=1 WHERE id=?", (row["id"],))
        self.assertEqual(self.rows("other")[0]["guidance"], lost)
        self.assertFalse(self.rows("other")[0]["headline"])

    def test_two_distinct_receipts_and_the_first_fix_are_visible_and_recall_is_measured(self):
        failed = self.learn(first=True)
        row = self.rows()[0]
        self.assertEqual(row["state"], "active")
        self.assertEqual(row["guidance"]["action"], self.guidance["action"])
        self.assertNotIn("password=private", str(row))
        self.assertEqual(row["evidence"]["tried"], ["只检查缓存"])
        self.assertEqual(self.apply("rebuild")["added"], 0)
        detail = lessons.detail(self.store, "P", row["id"])
        self.assertEqual([s["kind"] for s in detail["sources"]], ["check", "change", "check", "check", "verified"])
        self.assertEqual(lessons.recall(self.store, "R", "T1", "绘制气象图"), [])
        self.assertFalse(lessons.recall(self.store, "run2", "T1", "重复预约", failed=[failed]))
        reading = Reading(SimpleNamespace(supports_references=True), "并发请求造成重复预约").bind(self.board, "R", "T1")
        text, meta = reading.task_prompt("guide", dict(action="repair"), dict(recent=[dict(checks=[failed])]), {})
        self.assertIn(self.guidance["action"], text)
        self.assertEqual(self.rows()[0]["stats"], {})
        self.board.put("R", "T1", self.aid, "prompt", dict(text=text, **reading.trace(meta)))
        self.assertEqual(self.rows()[0]["stats"], {"presented": 1})
        self.board.put("R", "T1", self.aid, "check", dict(failed, check_id="second"))
        self.assertEqual(self.rows()[0]["stats"], {"recurred": 1})
        self.assertFalse(lessons.recall(self.store, "R", "T1", "重复预约", failed=[failed]))

    def test_in_call_recovery_is_a_lead_not_a_recommendation_even_with_a_lesson(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from se_agent.outcome.project_tools import call

        with TemporaryDirectory() as folder:
            out = Path(folder)
            root = out / "project"
            root.mkdir()
            target = root / "case.py"
            command = ["python", "case.py"]
            params = dict(name="project_command", arguments=dict(argv=command))
            target.write_text("print('duplicate password=private')\nraise SystemExit(1)", "utf-8")
            self.assertTrue(call(root, out, 0, params)["isError"])
            target.write_text("print('one')", "utf-8")
            self.assertFalse(call(root, out, 0, params)["isError"])
            records = [json.loads(f.read_text("utf8")) for f in out.glob("*.result")]
        self.spec = dict(kind="test", argv=command)
        trials = lessons.observations(list(reversed(records)), [self.spec])
        self.assertEqual(len(trials), 1)
        self.assertIn("duplicate", trials[0]["problem"])
        self.assertNotIn("private", str(trials))
        self.assertFalse(lessons.observations(records, [dict(self.spec, expect="one")]))
        self.assertFalse(lessons.observations(records, [dict(self.spec, cwd="other")]))
        self.assertFalse(lessons.observations(records, [dict(self.spec, kind="inspect")]))
        self.assertFalse(lessons.observations([dict(v, started=0) for v in records], [self.spec]))
        self.assertFalse(lessons.observations(records[:1], [self.spec]))
        self.learn(trials=trials, first=True)
        row, = self.rows()
        self.assertEqual(row["state"], "candidate")
        self.assertEqual(row["evidence"]["trial"], trials[0])
        self.assertFalse(row["evidence"]["comparable"])
        self.assertEqual(self.apply("rebuild")["added"], 0)
        self.assertFalse(lessons.recall(self.store, "R", "T1", "并发请求造成重复预约"))
        with self.assertRaises(InvalidState):
            self.apply("enable", row)

    def test_interactive_receipts_need_both_formal_replay_and_review(self):
        from se_agent.outcome.protocol import digest
        trials = [dict(signature=digest(self.spec), failed="a", recovered="b", problem="repeat")]
        self.learn(trials=trials, reviewed=False)
        self.assertFalse(self.rows())
        self.learn(num=2, trials=trials, changed=True)
        self.assertFalse(self.rows())

    def test_the_same_test_with_a_different_error_is_not_counted_as_a_repeat(self):
        failed = self.learn()
        changed = dict(failed, detail="启动失败，数据库文件不存在", check_id="startup")
        tips = lessons.recall(self.store, "R", "T1", "启动时缺少文件", failed=[changed])
        self.assertFalse(tips)
        reading = Reading(SimpleNamespace(supports_references=True), "并发请求造成重复预约").bind(self.board, "R", "T1")
        text, meta = reading.task_prompt("guide", dict(action="repair"), dict(evidence=[failed]), {})
        self.board.put("R", "T1", self.aid, "prompt", dict(text=text, **reading.trace(meta)))
        self.board.put("R", "T1", self.aid, "check", changed)
        self.assertEqual(self.rows()[0]["stats"], {"presented": 1})
        self.board.put("R", "T1", self.aid, "check", dict(failed, check_id="again"))
        self.assertEqual(self.rows()[0]["stats"], {"recurred": 1})
        lesson = self.rows()[0]
        self.assertEqual(lesson["current_stats"], {"recurred": 1})
        project = self.store.db.execute("SELECT project_id FROM runs WHERE id='R'").fetchone()[0]
        past = lessons.detail(self.store, project, lesson["id"])["counterexamples"]
        self.assertEqual([item["check"] for item in past], ["again"])
        clue = lessons.recall(self.store, "R", "T2", "并发请求造成重复预约", failed=[failed])[0]
        self.assertIn("同类故障", clue["caution"])
        self.assertEqual("same_fault", clue["match"])
        self.apply("edit", lesson, guidance=dict(self.guidance, action="先核对并发条件"))
        revised = self.rows()[0]
        self.assertNotEqual(lesson["version"], revised["version"])
        self.assertFalse(revised["current_stats"])
        text, meta = reading.task_prompt("guide", dict(action="repair"), dict(evidence=[failed]), {})
        self.board.put("R", "T1", self.aid, "prompt", dict(text=text, **reading.trace(meta)))
        self.board.put("R", "T1", self.aid, "check", dict(failed, check_id="after-edit"))
        later = lessons.detail(self.store, project, lesson["id"])["counterexamples"]
        self.assertEqual([(x["check"], x["version"]) for x in later],
                         [("after-edit", revised["version"]), ("again", lesson["version"])])

    def test_only_the_receiving_projects_own_failure_can_suppress_a_shared_tip(self):
        self.learn()
        public = dict(symptom="相同资源被重复预订", when="并发写入", action="添加唯一性约束")
        self.apply("publish", self.rows()[0], guidance=public, sanitized=True)
        self.apply("shared", project="other", enabled=True)
        failed = dict(spec=dict(argv=["test", "resource"]), status="failed", detail="相同资源被重复预订",
                      check_id="remote-local", kind="test", commit_sha="unique")
        reading = Reading(SimpleNamespace(supports_references=True), "并发写入").bind(self.board, "run2", "T1")
        text, meta = reading.task_prompt("guide", dict(action="repair"), dict(evidence=[failed]), {})
        self.assertIn(public["action"], text)
        self.assertNotIn(self.guidance["action"], text)
        self.board.put("run2", "T1", "run2-a", "prompt", dict(text=text, **reading.trace(meta)))
        self.board.put("run2", "T1", "run2-a", "check", dict(failed, detail="文件找不到"))
        self.assertTrue(lessons.recall(self.store, "run2", "T1", "并发写入", failed=[failed]))
        self.board.put("run2", "T1", "run2-a", "check", dict(failed, check_id="retry"))
        self.assertFalse(lessons.recall(self.store, "run2", "T1", "并发写入", failed=[failed]))
        self.assertEqual(self.rows()[0]["stats"], {})

    def test_a_malformed_historical_entry_does_not_stop_the_current_task(self):
        failed = self.learn()
        self.db.execute("UPDATE studio_lessons SET evidence='bad historical payload'")
        self.assertEqual(self.rows()[0]["state"], "superseded")
        reading = Reading(SimpleNamespace(supports_references=True), "并发请求造成重复预约").bind(self.board, "R", "T1")
        text, meta = reading.task_prompt("guide", dict(action="repair"), dict(evidence=[failed]), {})
        self.assertFalse(reading.recalled)
        self.assertNotIn(self.guidance["action"], text)
        self.board.put("R", "T1", self.aid, "check", dict(failed, check_id="still-running"))

    def test_no_review_changed_tests_same_sha_or_missing_explanation_do_not_promote(self):
        self.learn(reviewed=False)
        self.assertFalse(self.rows())
        self.learn(2, changed=True)
        self.learn(3, same=True)
        self.learn(4, proposal=False)
        self.learn(5, altered=True)
        self.assertEqual([r["state"] for r in self.rows()], ["candidate"] * 4)
        for row in self.rows():
            with self.assertRaises(InvalidState):
                self.apply("enable", row)
        self.assertFalse(lessons.recall(self.store, "R", "T1", "并发请求造成重复预约"))
        self.assertEqual(self.apply("rebuild")["added"], 0)

    def test_original_retest_takes_priority_over_earlier_sibling_in_reviewed_batch(self):
        self.learn(related=True, altered=True, first=True)
        record, = self.rows()
        proof = record["evidence"]
        self.assertEqual(proof["passed_id"], "passed-1")
        self.assertEqual(record["state"], "candidate")
        sources = lessons.detail(self.store, "P", record["id"])["sources"]
        self.assertEqual([s["data"]["check_id"] for s in sources if s["kind"] == "check"],
                         ["failed-1", "first-pass", "passed-1"])
        self.assertEqual(self.apply("rebuild")["added"], 0)
        # A rebuild after an upgrade must not duplicate or rewrite a historic entry.
        proof.update(passed_id="unrelated", passed_seq=30)
        self.db.execute("UPDATE studio_lessons SET id='historic',evidence=?", (dump(proof),))
        self.assertEqual(self.apply("rebuild")["added"], 0)
        self.assertEqual(self.rows()[0]["id"], "historic")

    def test_workspace_transition_remains_a_clue_even_if_the_commit_is_unchanged(self):
        self.spec = dict(kind="browser", argv=["test"], path="/", steps=[dict(action="visible", selector="#ok")])
        self.learn(workspace="shared", same=True, first=True)
        record, = self.rows()
        proof = record["evidence"]
        self.assertEqual(proof["passed_id"], "passed-1")
        self.assertEqual(record["state"], "candidate")
        self.assertIn("工作区", proof["note"])
        self.assertFalse(proof["comparable"])
        self.assertEqual(self.apply("rebuild")["added"], 0)
        with self.assertRaises(InvalidState):
            self.apply("enable", record)
        self.assertFalse(lessons.recall(self.store, "R", "T1", "并发请求造成重复预约"))

    def test_conflicting_approaches_are_paused_and_a_human_can_select_one(self):
        self.learn()
        self.guidance["action"] = "使用唯一性约束"
        self.learn(2)
        a, b = self.rows()
        self.assertEqual([a["state"], b["state"]], ["conflict", "conflict"])
        self.assertFalse(lessons.recall(self.store, "R", "T1", "并发请求造成重复预约"))
        self.apply("choose", a)
        self.assertEqual({r["state"] for r in self.rows()}, {"active", "disabled"})
        winner = next(r for r in self.rows() if r["state"] == "active")
        self.apply("edit", winner, guidance=dict(self.guidance, action="原子操作"))
        with self.assertRaises(InvalidState):
            self.apply("disable", winner)
        self.apply("disable", self.rows()[0])
        self.assertFalse(lessons.recall(self.store, "R", "T1", "并发请求造成重复预约"))
        self.assertEqual(self.apply("rebuild")["added"], 0)
        self.assertTrue(all(r["state"] == "disabled" for r in self.rows()))

    def test_shared_advice_requires_both_sides_only_contains_new_text_and_is_revocable(self):
        self.learn()
        item = self.rows()[0]
        for text in ("password=QWERTY", "https://example.org/path", r"C:\Users\someone\doc", "user@company.net"):
            with self.assertRaises(InvalidReference):
                self.apply("publish", item, guidance=dict(self.guidance, action=text), sanitized=True)
        public = dict(symptom="同一资源被重复预订", when="并发写入", action="检查唯一性约束")
        self.apply("publish", item, guidance=public, sanitized=True)
        self.assertEqual(self.rows("other"), [])
        self.apply("shared", project="other", enabled=True)
        other = self.rows("other")[0]
        self.assertEqual(other["guidance"], public)
        self.assertNotIn("evidence", other)
        self.assertNotEqual(item["id"], other["id"])
        with self.assertRaises(InvalidReference):
            lessons.detail(self.store, "other", item["id"])
        with self.assertRaises(InvalidState):
            self.apply("edit", item, project="other", guidance=public)
        self.apply("disable", item)
        self.assertEqual(self.rows("other"), [])
        self.apply("enable", self.rows()[0])
        self.assertEqual(self.rows("other"), [])

    def test_stale_or_superseded_evidence_is_not_injected(self):
        self.learn()
        self.db.execute("UPDATE studio_lessons SET tested=0")
        self.assertEqual(self.rows()[0]["state"], "stale")
        self.db.execute("UPDATE studio_lessons SET tested=?", (time.time(),))
        self.db.execute("UPDATE artifacts SET status='superseded'")
        self.assertEqual(self.rows()[0]["state"], "superseded")
        self.assertFalse(lessons.recall(self.store, "R", "T1", "并发请求造成重复预约"))
