"""Dispatch should save attention without losing the user's words or the evidence."""

import copy
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from se_agent.outcome import instructions, references
from se_agent.studio import assignment, context_budget, obligations, revisions
from se_agent.outcome.protocol import dump
from se_agent.outcome.planning import normalize
from se_agent.studio.briefing import Reading


def decision(key, choice=None):
    return dict(id=key, scope="如何处理" + key + "？", choice=choice or ("用户选择" + key),
                reason="为什么选择它" * 80, draft_ids=["A"], requirement_ids=["R1"])


class PromptViews(unittest.TestCase):
    def test_returned_review_survives_long_failure_history_with_full_text_available(self):
        from se_agent.studio.transfer import with_review

        finding = dict(commit="base", problem="独立复核反馈：" + "重新打开后再看结果。" * 600 + "核对末尾的边界条件")
        original = dict(recent=[dict(finding)])
        self.assertIs(original, with_review(original, finding))
        restored = dict(recent=[dict(diagnosis=finding["problem"])])
        self.assertIs(restored, with_review(restored, finding))
        details = dict(previous=[dict(problem="new failure"), dict(problem="later failure")])
        view = with_review(details, finding)
        self.assertNotIn("review_feedback", details)
        reading = Reading(SimpleNamespace(supports_references=True), "重新打开")
        clipped = reading.task(view, None)["review_feedback"]
        self.assertEqual(clipped["commit"], "base")
        self.assertEqual(reading.sources[clipped["problem"]["reference"]], finding["problem"])
        self.assertLess(len(dump(clipped)), len(finding["problem"]))
        self.assertEqual(Reading(SimpleNamespace()).task(view, None)["review_feedback"], finding)

    def test_restoring_reviews_stays_with_the_selected_attempt_and_ignores_completed_work(self):
        import sqlite3
        from contextlib import closing, nullcontext
        from se_agent.studio.transfer import retained_review

        with closing(sqlite3.connect(":memory:")) as db:
            board = SimpleNamespace(store=SimpleNamespace(_lock=nullcontext()), db=db)
            db.execute("CREATE TABLE outcome_journal(seq INTEGER PRIMARY KEY,run,task,attempt,kind,body)")
            for i, keys in enumerate([("run", "task", "a")] * 2 +
                                     [("other", "task", "a"), ("run", "task", "b"), ("run", "other", "a")]):
                item = dict(commit=str(i), problem=f"独立复核反馈：核对记录 {i}")
                db.execute("INSERT INTO outcome_journal VALUES(NULL,?,?,?,'diagnosis',?)", (*keys, dump(item)))
            db.execute("INSERT INTO outcome_journal VALUES(NULL,'run','task','a','diagnosis',?)",
                       (dump(dict(problem="其他诊断")),))
            def fetch(**fields):
                return retained_review(board, "run", "task", dict(attempt="a", **fields))
            self.assertEqual(fetch()["commit"], "1")
            current = dict(commit="latest", problem="新意见")
            self.assertEqual(fetch(review_feedback=current), current)
            self.assertIsNone(fetch(review_feedback=None))
            self.assertIsNone(fetch(seed={"task": "another"}))
            self.assertIsNone(fetch(verified="commit"))

    def test_duplicate_log_keeps_one_visible_copy_and_exact_original_sources(self):
        from se_agent.studio.transfer import failure_text

        detail = "错误位置\n" + "运行过程" * 244 + "\n最后的错误"
        failed = dict(check_id="a3", commit_sha="c1", status="failed", detail=detail)
        line = dict(check="a3", commit="c1", problem=failure_text(failed))
        checked = dict(reference="recent_1", unresolved_or_unknown=[dict(index=3, record=failed)])
        material = dict(recent=[dict(problem="保持用户要求\n" + detail + "\n解释尚待验证", checks=checked)],
                        handoff=dict(next="对照原要求", open_failures=[line, dict(line, commit="c2"),
                            dict(line, check="b4"), dict(line, problem="同一提交上的另一个判断")]))
        original = copy.deepcopy(material)
        source = {}
        sent, stats = context_budget.fit(material, source, 700, 0, enabled=True)
        self.assertEqual(material, original)
        self.assertEqual(json.loads(source["recent"]), original["recent"])
        self.assertEqual(json.loads(source["handoff"]), original["handoff"])
        short = sent["recent"]["summary"][0]
        self.assertEqual(short["checks"], checked)
        self.assertEqual(short["problem"], "保持用户要求\n见检查 a3\n解释尚待验证")
        open_items = sent["handoff"]["open_failures"]
        self.assertIn("recent", open_items[0]["problem"])
        self.assertEqual(open_items[1:], original["handoff"]["open_failures"][1:])
        self.assertEqual(dump(sent).count("最后的错误"), 3)
        self.assertGreater(stats["saved"], len(detail))
        self.assertEqual(context_budget.fit(material, {}, 50000, 0, enabled=True)[0], original)
        self.assertEqual(context_budget.fit(material, {}, 1, 0, enabled=False)[0], original)

    def test_dedup_uses_the_original_log_before_the_two_views_are_clipped(self):
        from se_agent.studio.briefing import _check

        sources, rows = {}, []
        for seq in (1, 2):
            detail = f"日志开头 {seq} " + "输出" * 1100 + f" 错误行 {seq}"
            step = dict(check_id=f"c{seq}", status="failed", commit_sha=f"sha{seq}", detail=detail,
                        timing=dict(prepare_seconds=30, command_seconds=18, limit_seconds=90))
            name = f"recent_{seq}"
            sources[name] = dump([step])
            view = dict(reference=name, unresolved_or_unknown=[dict(record=_check(step), index=1)])
            rows.append(dict(problem="其他诊断\n" + detail + "\n保留原断言", checks=view))
        original = copy.deepcopy(rows)
        view, _ = context_budget.fit(dict(recent=rows), sources, 800, 0, enabled=True)
        previous, current = view["recent"]["summary"]
        self.assertEqual(current["problem"], "其他诊断\n见检查 c2\n保留原断言")
        self.assertEqual(current["checks"], rows[-1]["checks"])
        self.assertEqual(current["checks"]["unresolved_or_unknown"][0]["record"]["timing"], step["timing"])
        self.assertLess(len(dump(previous)), len(dump(current)))
        for n, row in enumerate([previous, current], 1):
            self.assertEqual(dump(row).count(f"错误行 {n}"), 1)
            self.assertIn(f"日志开头 {n}", dump(row))
        self.assertEqual(rows, original)
        self.assertEqual(json.loads(sources["recent"]), original)
        self.assertIn(detail, json.loads(sources["recent_2"])[0]["detail"])
        # Never cross-reference an unseen or differently bound log.
        for replacement in ("not json", dump([dict(step, commit_sha="other")]),
                            dump([dict(step, check_id="different")]), dump([dict(step, status="passed")]),
                            dump([dict(step, detail=detail.replace("输出", "改变", 1))])):
            sources = {"recent_2": replacement}
            prompt, _ = context_budget.fit(dict(recent=rows[-1:]), sources, 10, 0, enabled=True)
            self.assertNotIn("见检查 c2", dump(prompt))
            self.assertIn("保留原断言", dump(prompt))

    def test_repair_keeps_decisions_and_live_instructions_before_navigation_hints(self):
        live = dict(action="repair", instructions=["复测时保留这个边界"], confirmed={"goal": "原目标" * 120},
                    coordination=["最新协作结论"], priority_checks=[dict(argv=["tool", "entry"])])
        material = dict(live, initial_agreements=["早期的技术建议" * 90],
                        working_memory=[dict(observation="之前见过的现象" * 110, tried="实测过的替代办法")],
                        repository_index=dict(commit="sha", files=30, hints=["可按需查阅的路径" * 130]))
        sources = {"working_memory": "先前的索引"}
        sent, _ = context_budget.fit(material, sources, 700, 0, enabled=True)
        self.assertEqual({k: sent[k] for k in live}, live)
        for name in ("working_memory", "initial_agreements", "repository_index"):
            self.assertEqual(json.loads(sources[sent[name]["reference"]]), material[name])
        self.assertIn("实测过的替代办法", dump(sent["working_memory"]))
        self.assertEqual(sent["repository_index"]["commit"], "sha")
        self.assertEqual(sources["working_memory"], "先前的索引")
        self.assertEqual(context_budget.fit(material, {}, 1, 0, enabled=False)[0], material)
        self.assertEqual(context_budget.fit(material, {}, 50000, 0, enabled=True)[0], material)

    def test_unrelated_failure_notes_survive_similar_or_unidentified_checks(self):
        detail = "保留原因" * 90
        records = [dict(problem=detail, checks=[dict(status=status, detail=detail, check_id=key)])
                   for status, key in [("passed", "p"), ("failed", None), ("failed", [])]]
        records.append(dict(problem=detail, checks=[dict(status="failed", detail=detail + "!", check_id="other")]))
        snapshot, _ = context_budget.fit(dict(recent=records), {}, 50, 0, enabled=True)
        rows = snapshot["recent"]
        if isinstance(rows, dict):
            rows = rows["summary"]
        self.assertTrue(all(r["problem"] == detail for r in rows))

    def test_latest_inspection_answer_stays_inline_and_snapshot_keeps_previous_output(self):
        def record(key, state):
            cmd = ["tool", key]
            return dict(spec={"argv": cmd}, command=cmd, status=state, detail=key * 800,
                        cwd="disposable/location", files=[{"name": "output.log"}], exit_code=0)

        records = [dict(diagnostics=[record("earlier", "passed"), record("error", "failed")]),
                   dict(diagnostics=[record("requested", "passed")])]
        original = copy.deepcopy(records)
        sources = {}
        view, stats = context_budget.fit(dict(recent=records), sources, 600, 0, enabled=True)
        self.assertEqual(records, original)
        self.assertIn("recent", stats["moved"])
        self.assertEqual(json.loads(sources[view["recent"]["reference"]]), original)
        older, current = view["recent"]["summary"]
        self.assertEqual(current["diagnostics"][0]["detail"], "requested" * 800)
        self.assertNotIn("cwd", current["diagnostics"][0])
        self.assertNotIn("command", current["diagnostics"][0])
        self.assertEqual(current["diagnostics"][0]["spec"]["argv"], ["tool", "requested"])
        self.assertEqual(older["diagnostics"][1]["detail"], "error" * 800)
        self.assertLess(len(older["diagnostics"][0]["detail"]), 500)

    def test_planner_only_replaces_reproducible_copies_and_keeps_human_notes(self):
        from se_agent.synthesis import render_spec_markdown

        text = "保留可迁移的项目资源。" * 60
        notes = "只在用户明确操作时覆盖。"
        decisions = [decision("D1", text), decision("D2")]
        requirement = "编辑离线项目"
        plan = render_spec_markdown(dict(markdown=requirement), decisions, [], notes)
        changes = [text, text + "另有例外。"]
        original = dict(requirement=requirement, plan=plan, decisions=decisions, answers=[],
                        iteration=dict(changes=changes, reason="用户修订"))
        untouched = copy.deepcopy(original)
        sources = {}
        view = obligations.planning_view(original, notes, sources)
        self.assertEqual(view["plan"]["notes"], notes)
        self.assertEqual(view["decisions"], decisions)
        self.assertEqual(view["iteration"]["changes"], [{"see_choice": "D1"}, changes[1]])
        self.assertEqual(sources[view["plan"]["reference"]], plan)
        self.assertEqual(json.loads(sources["iteration"]), original["iteration"])
        self.assertEqual(original, untouched)
        self.assertIs(obligations.planning_view(original, notes, None), original)
        edited = dict(original, plan=plan + "\n额外交互约定")
        self.assertEqual(obligations.planning_view(edited, notes, {})["plan"], edited["plan"])
        for another in (decision("D1"), decision("D3", text)):
            ambiguous = dict(original, decisions=decisions + [another])
            self.assertEqual(obligations.planning_view(ambiguous, notes, {})["iteration"], original["iteration"])
        legacy = dict(original, decisions=[{"id": "old"}])
        self.assertEqual(obligations.planning_view(legacy, notes, {}), legacy)

    def test_planning_and_review_use_their_own_remaining_document_space(self):
        docs = dict(product="# 项目\n" + "需要离线编辑。\n\n" * 1600, technology="原型可替换。")
        context = dict(requirement="离线编辑", decisions=[decision("A")], answers=[])
        proposal = {"tasks": [{"brief": "完整交接" * 1300}]}
        review = dict(confirmed=context, proposal=proposal)
        reader = Reading(SimpleNamespace(supports_references=True, prompt_char_budget=8700), topic="离线编辑")
        prompt = reader.planning_prompt("拆分", context, docs)
        checked = reader.planning_prompt("审查", review, docs, review=True)
        a, b = (json.loads(s.splitlines()[-1]) for s in (prompt, checked))
        self.assertEqual(a["documents"]["technology"], docs["technology"])
        self.assertEqual(b["proposal"], proposal)
        self.assertEqual(b["confirmed"]["decisions"], context["decisions"])
        self.assertLess(len(dump(b["confirmed"]["documents"])), len(dump(a["documents"])))
        self.assertEqual(reader.sources["product"], docs["product"])
        self.assertNotIn("documents", context)
        inline = Reading(SimpleNamespace()).planning_prompt("拆分", context, docs)
        self.assertEqual(json.loads(inline.splitlines()[-1])["documents"], docs)

    def test_serialized_budget_protects_live_facts_and_keeps_oversize_text_retrievable(self):
        important = dict(action="repair", confirmed=dict(goal="保持全部功能", decisions=["支持离线"]),
                         task=dict(id="T9", depends_on=["T8"]), instructions=["用户补充"],
                         current_subtask="T9.2", priority_checks=[dict(argv=["check", "actual"])])
        material = dict(important,
            blackboard=dict(tasks=[dict(id=f"T{i}", title="长标题"*10) for i in range(70)]),
            recent=[dict(problem="启动失败" + "过程"*5000 + "关键错误",
                         checks=[dict(status="failed", detail="启动失败")])],
            product_proposal="原始企划" * 5000,
            checks=[dict(status="passed", detail="通过"*100) for _ in range(30)] +
                   [dict(status="failed", detail="仍然失败")])
        source = {}
        sent, stats = context_budget.fit(material, source, 2450, 320, enabled=True)
        self.assertEqual(stats["used"], 320 + len(dump(sent)))
        self.assertLessEqual(stats["used"], 2450)
        self.assertEqual([r["id"] for r in sent["blackboard"]["tasks"]], ["T8", "T9"])
        for k, v in important.items():
            self.assertEqual(sent[k], v)
        self.assertIn("关键错误", dump(sent))
        self.assertIn("仍然失败", dump(sent))
        self.assertEqual(json.loads(source["recent"]), material["recent"])
        self.assertEqual(source["product_proposal"], material["product_proposal"])
        inline, limited = context_budget.fit(material, {}, 200, 100, enabled=False)
        self.assertEqual(inline, material)
        self.assertGreater(limited["over"], 0)
        oversize, stats = context_budget.fit(important, {}, 30, 200, enabled=True)
        self.assertEqual(oversize, important)
        self.assertTrue(stats["over"])

    def test_revision_preserves_surrounding_promises_and_historical_version(self):
        original = decision("DEC-01", "资源随包。依赖自带。退出干净。")
        question = dict(id="OPEN-01", question=original["scope"], resolution=original["choice"], decision_id="DEC-01")
        review = dict(specification=dict(decisions=[original], open_items=[question]), requirement=dict(items=[]))
        def revision(fragment):
            return revisions.reconcile(review, json.dumps(dict(changes=[dict(
                replaces="DEC-01", previous_text=fragment, choice="复用系统环境。"
            )])), dict(reason="修订依赖"))
        revised = revision("依赖自带。")
        self.assertEqual(len(revised["decisions"]), 1)
        self.assertEqual(revised["decisions"][0]["choice"], "资源随包。复用系统环境。退出干净。")
        self.assertEqual(revised["open_items"][0]["resolution"], revised["decisions"][0]["choice"])
        self.assertEqual(original["choice"], "资源随包。依赖自带。退出干净。")
        for ambiguous in ("。", "已不存在的文字"):
            self.assertEqual(revision(ambiguous)["decisions"][0], original)
        changes = obligations.history(revised["decisions"], [original])
        self.assertEqual(changes["revised"][0]["previous"], original)
        later = decision("DEC-02", "仅修改 DEC-01 的资源行为，无关 DEC-010。")
        related = obligations.links([original, later], [dict(earlier="DEC-01", later="invented", scope="放宽")])
        self.assertEqual(obligations.precedence({}, related, changes),
                         dict(revised=["DEC-01"], read_together={"DEC-02": ["DEC-01"]}))
        pairs = obligations.links([original, later], [dict(earlier="DEC-01", later="DEC-02", scope="仅改资源")])
        self.assertEqual(pairs, [dict(earlier="DEC-01", later="DEC-02", scope="仅改资源", source="planner")])
        self.assertEqual(obligations.precedence(dict(resolutions=[dict(uid="user")]), pairs)["user_updates"], ["user"])

    def test_planner_dispatch_tracks_scope_and_only_the_targeted_steward_note(self):
        proposal = dict(tasks=[dict(id="clock", title="拖动指针", brief="接着已有时钟验证越界拖动。")],
                        integration_brief="联调时间轴", acceptance_brief="从成品测试")
        tasks = normalize(proposal, dict(items=[]), {})
        policy = dict(task_briefs=assignment.capture(proposal, tasks))
        self.assertEqual(policy["task_briefs"]["T3"]["text"], "从成品测试")
        focus = dict(id="T1.1", title="拖到开头")
        before = assignment.prepare(policy, tasks[0], step=focus)
        self.assertEqual(before["origin"], "planner")
        self.assertIn("越界拖动", before["message"])
        self.assertEqual(before, assignment.prepare(policy, tasks[0], step=dict(focus, state="failed")))
        note = dict(owner="steward", request_id="s", state="applied", intent="repair",
                    payload=dict(text="保留上次修复", subtask="T1.1"))
        entries = [note, dict(note, payload=dict(text="别的分支", subtask="T1.2"))]
        after = assignment.prepare(policy, tasks[0], entries=entries, step=focus)
        self.assertNotEqual(before["version"], after["version"])
        self.assertIn("保留上次修复", after["message"])
        self.assertNotIn("别的分支", after["message"])
        self.assertEqual(before, assignment.prepare(policy, tasks[0], entries=[dict(note, state="withdrawn")], step=focus))
        revised = assignment.prepare(policy, dict(tasks[0], completion_condition="改成选择时间范围"))
        self.assertEqual(revised["origin"], "task")
        self.assertNotIn("越界拖动", revised["message"])
        self.assertIn("resolutions", assignment.prepare(policy, tasks[0], resolutions=[dict(uid="confirmed")])["message"])
        reader = Reading(SimpleNamespace(supports_references=True))
        reader.assignment = after
        sent, _ = reader.task_prompt("guide", dict(action="implement"), dict(), {})
        self.assertIn("保留上次修复", sent)
        self.assertEqual(reader.selection["assignment"], after)

    def test_roles_and_inline_fallback(self):
        def guide(phase, **kwargs):
            return instructions.work(dict(phase=phase), browser=False, **kwargs)
        developer = guide("development", repairing=False, references=True)
        self.assertIn(instructions.DEVELOP, developer)
        self.assertNotIn(instructions.ACCEPT, developer)
        self.assertNotIn(instructions.TOOL_DETAILS, developer)
        self.assertIn(instructions.DELIVER, guide("integration", repairing=False, references=True))
        repair = guide("verification", repairing=True, references=False)
        self.assertIn(instructions.TOOL_DETAILS, repair)
        self.assertIn(instructions.REPAIR, repair)
        self.assertIn(instructions.ACCEPT, repair)
        self.assertNotIn("project_reference", repair)

    def test_lookup_finds_terms_from_worker_and_extended_command_help(self):
        sources = {"tool_help": instructions.TOOL_HELP}
        for word in ("checks", "setup", "inspect", "test_change", "desktop", "network", "workspace", "consult"):
            with self.subTest(word=word):
                reply = references.read(sources, {"source": "tool_help", "query": word})
                self.assertTrue(reply["found"])
                self.assertIn(word, reply["text"])

    def test_repair_guidance_keeps_full_order_override_in_optional_tool_help(self):
        task = dict(phase="verification")
        guide = instructions.work(task, repairing=True, references=True, browser=False)
        self.assertIn("默认按你列出的先后顺序", guide)
        self.assertIn("单独复现出错的一段", guide)
        self.assertIn("局部排查用 strategy", guide)
        self.assertIn("替换上次失败项", guide)
        self.assertNotIn("check_order", guide)
        detail = references.read({"tool_help": instructions.TOOL_HELP},
                                 {"source": "tool_help", "query": "顺序"})
        self.assertIn('check_order:"replay_all"', detail["text"])
        self.assertIn("关闭优先复测与时限合并", detail["text"])
        self.assertIn('check_order:"replay_all"', instructions.work(
            task, repairing=True, references=False, browser=False
        ))

    def test_codex_terminal_hint_tracks_only_the_current_worktree_or_readonly_snapshot(self):
        cli = SimpleNamespace(execution_backend="codex")
        with TemporaryDirectory() as temp, patch.object(instructions.sys, "platform", "win32"):
            branch = Path(temp) / "分支 01"
            review = Path(temp) / "评审副本"
            branch.mkdir()
            review.mkdir()
            info, help_text = instructions.terminal_context(cli, branch, write=True)
            self.assertEqual(info, {"workspace_root": branch.resolve().as_posix()})
            self.assertIn("$PWD", help_text)
            self.assertIn("停止该命令串", help_text)
            self.assertIn("git -C", help_text)
            self.assertIn("项目相对路径", help_text)
            snapshot, review_hint = instructions.terminal_context(cli, review, write=False)
            self.assertEqual(snapshot, {"workspace_root": review.resolve().as_posix()})
            self.assertNotIn(branch.name, str(snapshot))
            self.assertNotIn("git -C", review_hint)
            self.assertIn("没有 .git", review_hint)
            self.assertEqual(instructions.terminal_context(SimpleNamespace(), branch, write=True), ({}, ""))
        with patch.object(instructions.sys, "platform", "linux"):
            self.assertEqual(instructions.terminal_context(cli, branch, write=True), ({}, ""))

    def test_only_literal_question_answer_pairs_become_local_references(self):
        d = decision("D")
        answered = dict(id="Q1", decision_id="D", resolution=d["choice"], question=d["scope"], blocking=True)
        other = dict(answered, id="Q2", resolution="不同的承诺")
        pending = dict(id="Q3", resolution=None, question="是否导入？")
        raw = dict(decisions=[d], answers=[answered, other, pending], goal="保留原话")
        before = copy.deepcopy(raw)
        reader = Reading(SimpleNamespace(supports_references=True))
        text, _ = reader.task_prompt("guide", dict(confirmed=raw, action="repair"), {}, {})
        sent = json.loads(text.splitlines()[-1])["confirmed"]
        self.assertEqual(sent["goal"], raw["goal"])
        self.assertEqual(sent["decisions"][0]["choice"], d["choice"])
        self.assertEqual(sent["answers"][0]["see"], "D")
        self.assertTrue(sent["answers"][0]["blocking"])
        self.assertEqual(sent["answers"][1:], [other, pending])
        self.assertNotIn(d["reason"], text)
        self.assertEqual(json.loads(references.read(reader.sources, dict(source="agreements"))["text"]), before)
        self.assertEqual(raw, before)
        self.assertEqual(obligations.concise(raw, None)[0]["decisions"], [d])
        raw["decisions"].append(decision("D", "另一个答案"))
        self.assertEqual(obligations.concise(raw, {})[0], raw)
