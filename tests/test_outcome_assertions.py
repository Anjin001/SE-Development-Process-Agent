"""Agent-requested assertion amendments retain the rest of the user journey."""

import os
import unittest
from copy import deepcopy

import test_outcome_flow as flow

from se_agent.outcome.assertions import focus, revise
from se_agent.outcome.protocol import digest
from se_agent.studio.history import task_issues


def scene(arg):
    return dict(
        kind="browser",
        argv=["python", "-m", "http.server", "{port}", "--bind", "127.0.0.1", *arg],
        path="/index.html",
        expect_no_external=True,
        steps=[
            dict(action="visible", selector="h1"),
            dict(action="contains", selector="#old", value="Coming soon"),
            dict(action="click", selector="button"),
            dict(action="contains", selector="output", value="Confirmed"),
        ],
    )


def proposal(**extra):
    return dict(
        reason="原功能已上线，核对真实空状态并继续确认",
        assertion={"step": 2, "selector": "#empty", "value": "None scheduled", **extra},
    )


class AssertionChange(unittest.TestCase):
    def setUp(self):
        one = scene([])
        self.failed = [one]
        self.required = [
            one,
            scene(["--directory", "."]),
            dict(one, path="/other"),
            dict(one, expect_no_external=False),
            dict(one, steps=one["steps"][:2]),
        ]
        self.results = [
            dict(
                spec=one, check_id="failed-scene", status="failed", browser=dict(steps_total=4, steps_done=1)
            )
        ]
        self.hint = focus(self.failed, self.required, self.results)

    def change(self, edit):
        return revise(edit, self.failed, self.required, self.hint)

    def test_preserve_exact_actions_ports_and_network_limits_for_explicit_variants(self):
        before = deepcopy(self.required)
        self.assertEqual(2, self.hint["same_steps"])
        self.assertEqual(2, self.hint["step"])
        self.assertEqual(1, len(self.change(proposal())))
        mapped = self.change(proposal(include_variants=True))
        self.assertEqual(2, len(mapped))
        for s in self.required[:2]:
            expected = deepcopy(s)
            expected["steps"][1].update(selector="#empty", value="None scheduled")
            self.assertEqual(expected, mapped[digest(s)])
        self.assertEqual(before, self.required)

    def test_edit_using_the_diagnostic_field_also_keeps_companion_commands(self):
        from se_agent.outcome.execution import proposed_checks, regression_checks

        original = self.failed[0]
        request = proposal()
        renamed = dict(reason=request["reason"], failed_assertion=request["assertion"], check_id="failed-scene")
        extra = dict(kind="test", argv=["python", "additional.py"])
        reply, checks = proposed_checks(dict(test_change=renamed, checks=[extra]), [], self.failed, self.results)
        fixed = revise(reply["test_change"], self.failed, self.required, self.hint, self.results)
        self.assertEqual(fixed, revise(request, self.failed, self.required, self.hint, self.results))
        required = [fixed.get(digest(c), c) for c in self.required]
        measured = regression_checks(checks, required, priority=self.failed)
        self.assertIn(extra, measured)
        self.assertIn(fixed[digest(original)], measured)
        self.assertNotIn(original, measured)
        self.assertEqual(fixed[digest(original)]["steps"][2:], original["steps"][2:])
        self.assertNotIn("assertion", renamed)

    def test_ambiguous_or_stale_assertion_edits_do_not_remove_the_original_scene(self):
        req = proposal()
        old = deepcopy(self.required)
        for invalid in (dict(req, failed_assertion=dict(req["assertion"], value="alternative")),
                        dict(req, check_id="older-scene"), dict(reason="invalid", failed_assertion={"step": 7})):
            with self.assertRaises(ValueError):
                revise(invalid, self.failed, self.required, self.hint, self.results)
        self.assertEqual(old, self.required)

    def test_implicit_defaults_of_a_replaced_check_remain_in_the_revision_history(self):
        from se_agent.outcome.assertions import replaced
        from se_agent.outcome.runner import DEFAULT_CHECK_TIMEOUT

        original = dict(kind="test", argv=["local", "report"], expect="initial")
        twin = dict(original, cwd=".", timeout_seconds=DEFAULT_CHECK_TIMEOUT)
        others = [dict(twin, timeout_seconds=30), dict(original, expect="different"),
                  dict(original, produces=["summary"]), dict(twin, workspace="isolated")]
        self.assertEqual(replaced([original, twin, *others], [original]), [original, twin])
        self.assertEqual(replaced(others, [original]), [original])
        self.assertEqual(replaced(others, []), [])
        old = self.failed[0]
        variant = dict(old, timeout_seconds=DEFAULT_CHECK_TIMEOUT)
        self.required.extend([variant, dict(old, cwd="sub")])
        amended = self.change(proposal())
        self.assertEqual(set(amended), {digest(old), digest(variant)})
        self.assertEqual(amended[digest(old)]["steps"], amended[digest(variant)]["steps"])

    def test_unknown_steps_or_actions_never_relax_the_receipt(self):
        self.assertEqual({}, self.change("普通修改理由"))
        for item in (
            proposal(step=1),
            proposal(value=""),
            proposal(step=True),
            proposal(action="click"),
            proposal(include_variants="false"),
            dict(proposal(), reason=""),
            proposal(argv=["echo", "ok"]),
        ):
            with self.subTest(item=item), self.assertRaises(ValueError):
                self.change(item)
        for key, val in (
            ("status", "passed"),
            ("browser", {}),
            ("browser", dict(steps_done=2, steps_total=4)),
        ):
            self.assertIsNone(focus(self.failed, self.required, [{**self.results[0], key: val}]))
        self.assertIsNone(focus([], self.required, []))
        self.assertIsNone(focus(self.failed, [], self.results))

    def test_correct_an_earlier_target_without_rewriting_assertions_or_inputs(self):
        from se_agent.studio.history import _assertion_updates

        spec = self.failed[0]
        results = [dict(self.results[0], browser=dict(steps_total=4, steps_done=3))]
        hint = focus(self.failed, self.required, results)
        before = deepcopy(spec)
        edit = dict(reason="页面调整了排序，按标题定位目标", assertion=dict(step=3, selector="[data-id=target]"))
        actual = revise(edit, self.failed, self.required, hint)[digest(spec)]
        expected = deepcopy(before)
        expected["steps"][2]["selector"] = "[data-id=target]"
        self.assertEqual(actual, expected)
        self.assertEqual(before, spec)
        changed = _assertion_updates([spec], [actual])[digest(spec)]
        self.assertEqual(changed["step"], 3)
        self.assertNotIn("data-id", changed["action"])
        for arg in (dict(step=0), dict(step=5), dict(value="override"), dict(action="fill"), dict(save_as="x")):
            with self.subTest(arg=arg), self.assertRaises(ValueError):
                revise(dict(edit, assertion={**edit["assertion"], **arg}), self.failed, self.required, hint)

    def test_locating_a_failed_form_field_does_not_echo_or_overwrite_entered_data(self):
        spec = self.failed[0]
        spec["steps"][2] = dict(action="fill", selector="input", value="private input")
        trace = dict(steps_total=4, steps_done=2, matches_on_failure=2)
        hint = focus(self.failed, self.required, [dict(self.results[0], browser=trace)])
        self.assertTrue(hint["selector_only"])
        self.assertNotIn("private input", str(hint))
        edit = dict(reason="表单存在两个同名输入框", assertion=dict(step=3, selector="form input"))
        result = revise(edit, self.failed, self.required, hint)[digest(spec)]
        self.assertEqual(result["steps"][2], dict(spec["steps"][2], selector="form input"))
        with self.assertRaises(ValueError):
            revise(dict(edit, assertion=dict(edit["assertion"], value="different")), self.failed, self.required, hint)

    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires local Playwright")
    def test_wrong_row_on_click_can_be_corrected_when_a_later_check_detects_it(self):
        f = flow.RealFlow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        original = scene([])
        original["steps"] = [dict(action="click", selector="button:first-child"),
                             dict(action="visible", selector="output"),
                             dict(action="contains", selector="output", value="Selected B")]
        attempts = []

        def work(tid, folder, payload):
            if tid != "T4":
                return
            if payload["action"] == "implement":
                (folder / "index.html").write_text(
                    '<main><button>A</button><button id="pick">B</button><output>None</output></main>'
                    '<script>document.querySelector("main").onclick=e=>{'
                    'document.querySelector("output").textContent="Selected "+e.target.textContent}</script>',
                    encoding="utf8",
                )
                return dict(summary="核对选中记录的详情", checks=[original])
            if payload["action"] == "repair":
                attempts.append(payload["failed_assertion"]["step"])
                return dict(summary="按目标记录点击，保留详情检查",
                            test_change=dict(reason="记录顺序会变，按标识定位", assertion=dict(step=1, selector="#pick")))

        f.cli.fail = work
        job = f.wait(f.begin(), "completed", seconds=150)
        self.assertEqual([3], attempts)
        rows = f.store.board.journal(job["run_id"], "T4", limit=300)
        seen = [r["body"] for r in rows if r["kind"] == "check" and r["body"]["kind"] == "browser"]
        self.assertEqual([("failed", 2), ("passed", 3)],
                         [(r["status"], r["browser"]["steps_done"]) for r in seen])
        self.assertEqual(seen[0]["spec"]["steps"][1:], seen[1]["spec"]["steps"][1:])
        self.assertEqual(seen[0]["commit_sha"], seen[1]["commit_sha"])
        self.assertEqual(job["delivery"]["git_commit"], seen[1]["commit_sha"])
        issue, = task_issues(f.store, job["run_id"], "T4")
        self.assertEqual([3, 3], issue["checks"][0]["position"])
        self.assertEqual(1, issue["adjustment"]["step"])

    def test_full_replacement_can_travel_with_its_explanation_or_in_checks(self):
        from se_agent.outcome.assertions import expand_replacement
        from se_agent.outcome.execution import normalize_checks, proposed_checks

        revised = deepcopy(self.failed[0])
        revised["steps"][0]["selector"] = "#title"
        change = dict(reason="按记录定位", check_id="failed-scene", replacement=revised)
        for payload in (change, dict(change, replacement=[revised])):
            answer = dict(test_change=payload, checks=[])
            actual = expand_replacement(answer, self.failed, self.results)
            self.assertEqual([revised], normalize_checks(actual))
            self.assertEqual(change["reason"], actual["test_change"])
            self.assertEqual([], answer["checks"])
        for other in (dict(change, check_id="superseded"), dict(change, reason="")):
            with self.assertRaises(ValueError):
                expand_replacement(dict(test_change=other), self.failed, self.results)
        prose = dict(test_change=dict(change, replacement="解释替代方案"))
        self.assertIs(prose, expand_replacement(prose, self.failed, self.results))
        extra = dict(kind="test", argv=["python", "suite.py"])
        for more in (dict(commands=[extra]), dict(checks=[extra, revised]), dict(tests=[extra])):
            answer = dict(test_change=change, **more)
            response, checks = proposed_checks(answer, [], self.failed, self.results)
            self.assertEqual(checks, [revised, extra])
            self.assertEqual(response["test_change"], change["reason"])
            self.assertEqual(checks, response["checks"])

    def test_edit_one_command_literal_before_failure_preserves_other_evidence(self):
        from se_agent.outcome.runner import DEFAULT_CHECK_TIMEOUT

        check = dict(kind="entry", argv=["python", "report.py"], expect=["wrote", "draft"],
                     network="offline", workspace="shared", produces=["summary.txt"])
        alias = dict(check, cwd=".", timeout_seconds=DEFAULT_CHECK_TIMEOUT)
        other = dict(check, argv=["python", "preview.py"])
        required = [check, alias, other]
        original = deepcopy(required)
        edit = {"from": "draft", "to": "published"}
        request = dict(reason="确认发布和文件写入", replace_expect=edit)
        with self.assertRaises(ValueError):
            revise(request, [], required, None)
        edit["argv"] = check["argv"]
        changes = revise(request, [], required, None)
        self.assertEqual(required, original)
        self.assertEqual(set(changes), {digest(check), digest(alias)})
        for amended in changes.values():
            self.assertEqual(amended, dict(check, expect=["wrote", "published"]))
        self.assertEqual(revise("同时补充发布验收", [], required, None), {})

    def test_invalid_or_unbound_output_changes_do_not_retire_an_assertion(self):
        original = dict(kind="test", argv=["python", "report.py"], expect=["draft", "wrote"])
        edit = {"from": "draft", "to": "published"}
        payload = dict(reason="发布已确认", replace_expect=edit)
        for props in ({"to": ""}, {"to": "draft"}, {"to": "wrote"}, {"from": "missing"},
                      {"to": 42}, {"argv": ["python", "other"]}):
            with self.subTest(props=props), self.assertRaises(ValueError):
                revise(dict(payload, replace_expect={**edit, **props}), [], [original], None)
        for change in (dict(payload, reason=""), dict(payload, assertion={}), dict(payload, replace_expect=[]),
                       dict(payload, check_id="superseded")):
            with self.assertRaises(ValueError):
                revise(change, [], [original], None)
        with self.assertRaises(ValueError):
            revise(payload, [], [dict(original, kind="browser")], None)

    def test_companion_changes_are_explicit_scoped_and_stale_safe(self):
        from se_agent.outcome.assertions import change_choices, change_targets, replaced
        from se_agent.outcome.execution import proposed_checks
        from se_agent.outcome.runner import DEFAULT_CHECK_TIMEOUT

        stale = dict(kind="test", argv=["python", "old.py", "--a"])
        other = dict(stale, argv=["python", "old.py", "--b"])
        shared = dict(other, workspace="shared")
        different = dict(other, expect="another result")
        setup = dict(kind="setup", argv=["python", "prepare.py"])
        initial = [setup, stale, other, shared, different]
        original = deepcopy(initial)
        self.assertIs(change_choices(initial, []), initial)
        choice = change_choices(initial, [stale])
        self.assertFalse(any("change_id" in c for c in choice[:2]))
        key = choice[2]["change_id"]
        self.assertEqual(3, len({c["change_id"] for c in choice[2:]}))
        new = dict(kind="test", argv=["python", "new.py", "--both"])
        spec = dict(also_replace=[key], reason="旧入口改名，两个模式都保留", replacement=new)
        answer, checks = proposed_checks(dict(test_change=spec), [], [stale])
        self.assertEqual(checks, [new])
        self.assertNotIn("change_id", proposed_checks(dict(checks=[choice[2]]), [])[1][0])
        reordered = [different, stale, shared, dict(other, cwd=".", timeout_seconds=DEFAULT_CHECK_TIMEOUT)]
        targets = change_targets(answer["test_change"], reordered, [stale], checks, {})
        self.assertEqual(replaced(initial, targets), [stale, other, reordered[-1]])
        self.assertEqual(change_targets("旧方法已失效", initial, [stale], checks, {}), [stale])
        self.assertEqual(change_targets({"also_replace": []}, initial, [], checks, {}), [])
        for change in [dict(spec, reason=" "), dict(spec, also_replace=[key, "absent"]),
                       dict(spec, also_replace=key), dict(spec, also_replace=[{}])]:
            with self.assertRaises(ValueError):
                change_targets(change, initial, [stale], checks, {})
        for plan, failed, replacement, edits in [
            (initial, [], checks, {}), ([stale, shared], [stale], checks, {}),
            (initial, [stale], [dict(new, kind="inspect")], {}), (initial, [stale], checks, {"x": new}),
        ]:
            with self.assertRaises(ValueError):
                change_targets(spec, plan, failed, replacement, edits)
        self.assertEqual(initial, original)

    def test_renamed_checks_run_together_without_dropping_a_companion_obligation(self):
        f = flow.RealFlow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        variants = [dict(kind="test", argv=["python", "old.py", mode], expect=mode) for mode in ("a", "b")]
        unchanged = dict(kind="test", argv=["python", "other.py"], expect="unrelated")
        entry = dict(kind="entry", argv=["python", "launch.py"], expect="published")

        def work(tid, folder, payload):
            if tid == "T3":
                (folder / "old.py").write_text("import sys; print(sys.argv[1])", "utf8")
                (folder / "other.py").write_text("print('unrelated')", "utf8")
                return dict(summary="核对两种访问方式", checks=[*variants, unchanged])
            if tid != "T4":
                return
            if payload["action"] == "implement":
                (folder / "old.py").rename(folder / "renamed.py")
                (folder / "launch.py").write_text("print('published')", "utf8")
                return dict(summary="更换入口", checks=[entry])
            also = [s["change_id"] for s in payload["regression"]
                    if "old.py" in s["argv"] and "change_id" in s]
            self.assertTrue(also)
            checks = [dict(v, argv=["python", "renamed.py", v["expect"]]) for v in variants]
            return dict(summary="验证改名后的两种启动方式", checks=checks,
                        test_change=dict(reason="原脚本已改名，两个参数分别复验", also_replace=also))

        f.cli.fail = work
        job = f.wait(f.begin(), "completed", seconds=150)
        rows = f.store.board.journal(job["run_id"], "T4", limit=300)
        revision, = [r for r in rows if r["kind"] == "test_change" and r["body"]["previous"]]
        self.assertCountEqual(revision["body"]["previous"], variants)
        after = [r["body"] for r in rows if r["kind"] == "check" and r["seq"] > revision["seq"]]
        self.assertTrue(all(r["status"] == "passed" for r in after))
        self.assertCountEqual([r["spec"]["expect"] for r in after if "expect" in r["spec"]],
                              ["a", "b", "unrelated", "published"])
        self.assertCountEqual([r["spec"]["argv"][-1] for r in after if "expect" not in r["spec"]],
                              ["check-page", "check-service"])
        self.assertTrue(all("change_id" not in r["spec"] for r in after))
        self.assertIn(("T4", "review"), f.cli.events)

    def test_delivery_can_revise_a_known_old_output_on_its_first_attempt(self):
        f = flow.RealFlow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        initial = dict(kind="test", argv=["python", "check.py"], expect="draft", workspace="shared")
        other = dict(kind="test", argv=["python", "verify.py"], expect="intact")

        def work(tid, folder, payload):
            if tid == "T3":
                (folder / "check.py").write_text("print('draft')", "utf8")
                (folder / "verify.py").write_text("print('intact')", "utf8")
                return dict(summary="核对草稿", checks=[initial, other])
            if tid == "T4":
                (folder / "check.py").write_text("print('published')", "utf8")
                (folder / "launch.py").write_text("print('entry')", "utf8")
                return dict(summary="发布后检查实测输出",
                            test_change=dict(reason="发布后现应显示已发布，同时保留完整性检查",
                                             replace_expect={"from": "draft", "to": "published"}),
                            checks=[dict(kind="entry", argv=["python", "launch.py"], expect="entry")])

        f.cli.fail = work
        job = f.wait(f.begin(), "completed", seconds=145)
        rows = f.store.board.journal(job["run_id"], "T4", limit=300)
        revision, = [r["body"] for r in rows if r["kind"] == "test_change"]
        self.assertEqual(revision["previous"], [initial])
        self.assertEqual(revision["replacement"], [dict(initial, expect="published")])
        checks = [r["body"] for r in rows if r["kind"] == "check"]
        self.assertTrue(all(c["status"] == "passed" and c["exit_code"] == 0 for c in checks))
        self.assertCountEqual([c["spec"]["expect"] for c in checks if "expect" in c["spec"]],
                              ["published", "intact", "entry"])
        self.assertNotIn(("T4", "repair"), f.cli.events)
        self.assertIn(("T4", "review"), f.cli.events)
        from se_agent.outcome.execution import REVISION_REVIEW
        from se_agent.outcome.assertions import OUTPUT_GUIDE

        prompts = {r["body"]["action"]: r["body"]["text"] for r in rows if r["kind"] == "prompt"}
        self.assertIn(OUTPUT_GUIDE.strip(), prompts["implement"])
        self.assertIn(REVISION_REVIEW, prompts["review"])
        self.assertNotIn(REVISION_REVIEW, prompts["implement"])
        self.assertFalse(any(REVISION_REVIEW in r["body"]["text"]
                             for r in f.store.board.journal(job["run_id"], "T3", limit=300)
                             if r["kind"] == "prompt"))

    def test_explicit_amendment_cannot_be_undone_by_a_cached_alias(self):
        from se_agent.outcome.runner import DEFAULT_CHECK_TIMEOUT

        f = flow.RealFlow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        initial = dict(kind="entry", argv=["python", "verify.py"], expect="before")
        alias = dict(initial, timeout_seconds=DEFAULT_CHECK_TIMEOUT, cwd=".")
        additional = dict(initial, expect="source is intact")
        corrections = []

        def work(tid, folder, payload):
            if tid != "T4":
                return
            if payload["action"] == "implement":
                (folder / "verify.py").write_text("print('after, source is intact')", "utf8")
                return dict(summary="检查真实输出", checks=[initial, alias, additional])
            if payload["action"] == "repair":
                corrections.append(payload["priority_checks"])
                return dict(summary="保留其余断言", test_change="本项目已更新为 after，其他行为不变",
                            checks=[dict(initial, expect="after")])

        f.cli.fail = work
        job = f.wait(f.begin(), "completed", seconds=145)
        self.assertEqual(len(corrections), 1)
        rows = f.store.board.journal(job["run_id"], "T4", limit=300)
        revision, = [r["body"] for r in rows if r["kind"] == "test_change"]
        self.assertEqual(revision["previous"], [initial, alias])
        checks = [r["body"] for r in rows if r["kind"] == "check" and r["body"]["spec"]["argv"] == initial["argv"]]
        self.assertEqual([(c["status"], c["spec"]["expect"]) for c in checks],
                         [("failed", "before"), ("passed", "after"), ("passed", "source is intact")])

    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires local Playwright")
    def test_variants_are_both_measured_again_before_actual_delivery(self):
        f = flow.RealFlow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        corrections = []
        scenes = self.required[:2]

        def work(tid, folder, payload):
            if tid != "T4":
                return
            if payload["action"] == "implement":
                (folder / "index.html").write_text(
                    "<h1>Room</h1><div id=empty>None scheduled</div>"
                    "<button onclick=\"document.querySelector('output').textContent='Confirmed'\">"
                    "Confirm</button><output></output>",
                    encoding="utf8",
                )
                return dict(summary="核对设备预约", checks=scenes)
            if payload["action"] == "repair":
                corrections.append(payload["failed_assertion"])
                return dict(summary="核对空状态", test_change=proposal(include_variants=True))

        f.cli.fail = work
        job = f.wait(f.begin(), "completed", seconds=145)
        self.assertEqual(1, len(corrections))
        self.assertEqual(2, corrections[0]["same_steps"])
        run = job["run_id"]
        rows = f.store.board.journal(run, "T4", limit=300)
        browsers = [m["body"] for m in rows if m["kind"] == "check" and m["body"]["kind"] == "browser"]
        self.assertEqual(["failed", "passed", "passed"], [c["status"] for c in browsers])
        self.assertEqual([1, 4, 4], [c["browser"]["steps_done"] for c in browsers])
        self.assertEqual([c["argv"] for c in scenes], [c["spec"]["argv"] for c in browsers[1:]])
        self.assertEqual({job["delivery"]["git_commit"]}, {c["commit_sha"] for c in browsers[1:]})
        (problem,) = task_issues(f.store, run, "T4")
        self.assertEqual([2, 4], problem["checks"][0]["position"])
        self.assertEqual(proposal()["reason"], problem["change"]["note"])
        self.assertEqual("节点已通过", problem["follow"])
