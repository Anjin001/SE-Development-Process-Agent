"""No paid CLI calls. Exercise the real runner, Git branches, approval and delivery."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import test_outcome_flow as flow

from se_agent.outcome import regression, subtasks
from se_agent.outcome.evidence import check_report
from se_agent.outcome.planning import normalize


class Scheduling(unittest.TestCase):
    def test_explicit_shared_commands_only_promote_matching_inherited_defaults(self):
        from se_agent.outcome.execution import declare_shared

        original = dict(kind="test", argv=["pack"], produces=["out.bin"], expect="built")
        shared = dict(original, workspace="shared")
        launch = dict(kind="entry", argv=["open"], desktop="isolated", network="offline")
        read = dict(launch, workspace="shared")
        old = [original, launch]
        self.assertEqual(declare_shared(old, [shared, read]), [shared, read])
        self.assertNotIn("workspace", original)
        self.assertEqual(declare_shared(old, [shared, original]), old)
        self.assertEqual(declare_shared([shared], [original]), [shared])
        self.assertEqual(declare_shared([original, shared], [shared]), [original, shared])
        variants = [dict(original, **change) for change in (
            dict(produces=["different"]), dict(expect="other"), dict(timeout_seconds=30),
            dict(cwd="src"), dict(workspace="clean"), dict(workspace="isolated"),
            dict(desktop="isolated"), dict(network="offline"), dict(kind="entry"),
        )]
        self.assertEqual(declare_shared(variants, [shared]), variants)
        for kind in ("browser", "setup", "inspect"):
            item = dict(kind=kind, argv=["go"])
            self.assertEqual(declare_shared([item], [dict(item, workspace="shared")]), [item])

    def test_unrun_steps_keep_request_order_and_omit_unrelated_historical_entries(self):
        from se_agent.outcome.assertions import normalized
        from se_agent.outcome.execution import regression_checks
        from se_agent.outcome.protocol import digest

        build = dict(kind="test", argv=["build"], produces=["output"])
        old = dict(kind="entry", argv=["old"])
        failed = dict(kind="entry", argv=["import"])
        second = dict(kind="entry", argv=["open"], expect="loaded")
        third = dict(kind="entry", argv=["rename"])
        required = [build, old, third, second, failed]
        pending = [digest(normalized(s)) for s in [second, third]]
        plan = regression_checks([failed], required, priority=[failed], unrun=pending)
        self.assertEqual(plan, [build, failed, second, third, old])
        selected = regression.selection(plan, [failed, second, third], [failed], allow_defer=True)
        self.assertEqual(selected, [build, failed, second, third])
        stronger = dict(second, expect=["loaded", "visible"])
        self.assertEqual(regression_checks([failed, stronger], required, unrun=pending),
                         [build, failed, stronger, third, old])

    def test_shared_repair_keeps_one_producer_and_defers_unrelated_prefix_until_delivery(self):
        from se_agent.outcome.execution import declare_shared, regression_checks

        primer = dict(kind="test", argv=["prepare"], produces=["input.dat"])
        other = [dict(kind="test", argv=["regression", suite]) for suite in ("a", "b", "c")]
        chain = [dict(kind="test", argv=["pack"], produces=["bundle"]),
                 dict(kind="test", argv=["probe"], expect="ready"),
                 dict(kind="entry", argv=["launch"], network="offline")]
        current = [dict(s, workspace="shared") for s in chain]
        inherited = [primer, *other, *chain]
        updated = declare_shared(inherited, current)
        plan = regression_checks(current, updated)
        focused = regression.selection(plan, current, [], allow_defer=True)
        self.assertEqual(focused, [primer, *current])
        self.assertEqual(regression.selection(plan, current, [], allow_defer=False), [primer, *current, *other])
        self.assertEqual(regression_checks(current, updated, preserve=True), [primer, *other, *current])

    def test_only_an_intermediate_test_can_defer_unrelated_trailing_builds(self):
        setup = dict(kind="setup", argv=["prepare"])
        unit = dict(kind="test", argv=["test"])
        build = dict(kind="test", argv=["assemble"], produces=["out/app"])
        launch = dict(kind="entry", argv=["out/app"])
        manifest = [setup, unit, build, launch]
        select = regression.selection
        partial = dict(allow_defer=True, intermediate=True)
        self.assertEqual([setup, unit], select(manifest, [unit], [], changed=["unit"], **partial))
        self.assertEqual(manifest, select(manifest, [unit], [], allow_defer=True))
        self.assertEqual(manifest, select(manifest, [unit], [], allow_defer=False, intermediate=True))
        for focus in (build, launch):
            self.assertEqual(manifest, select(manifest, [focus], [], **partial))
            self.assertEqual(manifest, select(manifest, [unit], [focus], **partial))
        # A script can consume a generated fixture without naming it. A build
        # preceding a selected test must stay in the same batch, in order.
        self.assertEqual([setup, build, unit], select([setup, build, unit, launch], [unit], [], **partial))
        clean = dict(unit, workspace="clean")
        self.assertEqual([clean], select([setup, build, clean], [clean], [], **partial))
        self.assertEqual([setup, build, clean], select([setup, build, clean], [clean], [build], **partial))

    def test_old_empty_placeholder_never_drops_assertions_or_real_commands(self):
        blank = dict(kind="test", argv=[])
        self.assertTrue(regression.legacy_placeholder(blank))
        for spec in [
            dict(blank, expect="x"),
            dict(blank, argv=["python"]),
            dict(blank, kind="browser"),
            dict(blank, produces=["file"]),
        ]:
            self.assertFalse(regression.legacy_placeholder(spec))

    def test_summary_does_not_invent_commands_or_browser_results(self):
        from se_agent.outcome.execution import normalize_checks
        from se_agent.outcome.replay import remember

        ok = dict(status="passed")
        command = dict(kind="inspect", argv=["node", "check.js"])
        scene = dict(
            kind="browser", argv=["node", "app", "--db", "fixtures"], path="/", steps=[{"action": "reload"}]
        )
        results = [dict(ok, **remember(recipe, ok)) for recipe in (command, scene)]
        summary = dict(
            checks=[
                dict(cmd="node check.js", exit=0),
                dict(name="场景", db="fixtures", result="passed"),
                dict(name="自报", result="11/11"),
            ]
        )
        self.assertEqual([dict(command, kind="test"), scene], normalize_checks(summary, results))
        self.assertEqual([], normalize_checks(dict(checks=[dict(result="ok")])))
        with self.assertRaises(ValueError):
            normalize_checks(summary, results[:1])
        with self.assertRaises(ValueError):
            normalize_checks(dict(cmd="node wrong.js"), results)

    def test_delay_only_independent_scenes_preserving_each_earlier_tree(self):
        browser = dict(kind="browser", file="page.html")
        work = dict(kind="test", argv=["python", "make.py"])
        failure = dict(browser, steps=["failed"])
        specs = [
            dict(kind="setup"),
            browser,
            work,
            dict(browser, workspace="shared"),
            dict(browser, steps=["b"]),
            failure,
            dict(browser, steps=["c"]),
        ]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            seen, observed = [], {}
            with regression.schedule(root, specs, [failure]) as order:
                for i, tree in order:
                    seen.append(i)
                    if i in (0, 2, 3):
                        (tree / "page.html").write_text(str(i))
                    else:
                        observed[i] = (tree / "page.html").read_text()
            self.assertEqual([0, 2, 3, 5, 1, 4, 6], seen)
            self.assertEqual({1: "0", 4: "3", 5: "3", 6: "3"}, observed)
            with patch.object(regression, "_snapshot", return_value=None):
                with regression.schedule(root, specs, [failure]) as order:
                    self.assertEqual([0, 1, 2, 3, 5, 4, 6], [i for i, _ in order])

    def test_previously_green_scenes_move_to_the_end_but_still_measure_their_own_fixture(self):
        def scene(label):
            return dict(kind="browser", argv=["run"], path="/" + label)
        first, second, broken, pending = [scene(v) for v in ("one", "two", "fixed", "new")]
        prep = dict(kind="test", argv=["prepare"])
        steps = [prep, first, dict(prep, argv=["build"]), second, broken, pending, dict(prep, argv=["cleanup"])]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            measured, seen = {}, []
            with regression.schedule(root, steps, [broken], later={1, 3}) as order:
                for i, folder in order:
                    seen.append(i)
                    if i in (0, 2, 6):
                        (folder / "fixture.txt").write_text(str(i))
                    else:
                        measured[i] = (folder / "fixture.txt").read_text()
            self.assertEqual(seen, [0, 2, 4, 5, 6, 1, 3])
            self.assertEqual(measured, {1: "0", 3: "2", 4: "2", 5: "2"})
            with patch.object(regression, "_snapshot", return_value=None):
                with regression.schedule(root, steps, [broken], later={1, 3}) as order:
                    indexes = [i for i, _ in order]
                self.assertEqual(sorted(indexes), list(range(len(steps))))
                self.assertLess(indexes.index(1), indexes.index(2))
                self.assertLess(indexes.index(3), indexes.index(6))

    def test_history_changes_order_only_for_independent_inherited_checks_of_the_exact_commit(self):
        from se_agent.outcome.protocol import digest

        browser = dict(kind="browser", argv=["run"], path="/")
        made = dict(browser, produces=["file"])
        shared = dict(browser, workspace="shared")
        new = dict(browser, path="/new")
        explicit = dict(browser, argv=["verify"])
        stale = dict(browser, path="/expired")
        modified = dict(browser, path="/edited")
        external = dict(browser, path="/other")
        checks = [browser, made, shared, new, explicit, stale, modified, external]
        base = dict(status="passed", commit_sha="one", tool="workbench", workspace_mode="isolated")
        prior = [dict(base, spec=x) for x in (browser, made, shared, explicit, stale)]
        prior.extend([dict(base, spec=stale, status="failed"), dict(base, spec=modified, commit_sha="two"),
                      dict(base, spec=external, tool="cli")])
        later = regression.recheck_tail(checks, "one", prior, {digest(explicit)})
        self.assertEqual(later, {0})
        self.assertFalse(regression.recheck_tail(checks, "three", prior, set()))
        with TemporaryDirectory() as directory:
            with regression.schedule(Path(directory), checks, [browser], later=later) as order:
                self.assertEqual([i for i, _ in order], list(range(len(checks))))
            with regression.schedule(Path(directory), checks, [new], later=later) as order:
                self.assertEqual([i for i, _ in order], [1, 2, 3, 4, 5, 6, 7, 0])

    def test_keep_prerequisites_and_declared_outputs_no_deferral_without_real_final(self):
        a = dict(kind="test", argv=["a"])
        b = dict(kind="browser")
        c = dict(kind="test", argv=["c"], produces=["asset"])
        d = dict(kind="browser", workspace="shared")
        e = dict(kind="entry", argv=["e"])
        steps = [a, b, c, d, e]
        self.assertEqual([a, c, d], regression.selection(steps, [a], [], allow_defer=True))
        self.assertEqual([a, b, c, d], regression.selection(steps, [a], [b], allow_defer=True))
        self.assertEqual(steps, regression.selection(steps, [a], [], allow_defer=False))
        tasks = [
            dict(id="A", phase="development", depends_on=[]),
            dict(id="B", phase="integration", depends_on=["A"]),
            dict(id="C", phase="verification", depends_on=["B"]),
        ]
        self.assertTrue(regression.downstream_acceptance(tasks, tasks[0]))
        self.assertFalse(regression.downstream_acceptance(tasks, tasks[-1]))
        tasks[-1]["depends_on"] = []
        self.assertFalse(regression.downstream_acceptance(tasks, tasks[0]))

    def test_shared_evidence_requires_an_explicit_new_step_on_the_identical_snapshot(self):
        batch = dict(fingerprint=("tree", "sha", "checks", "operator"), scope=["T1.1"])
        response = dict(completed_subtasks=["T1.2"], summary="已覆盖空行和空格两种边界")
        self.assertTrue(subtasks.shareable(batch, batch["fingerprint"], ["T1.2"], response))
        for key in range(4):
            other = list(batch["fingerprint"])
            other[key] = "new"
            self.assertFalse(subtasks.shareable(batch, tuple(other), ["T1.2"], response))
        for change in [dict(strategy="更换环境"), dict(test_change="另测"), dict(summary=""),
                       dict(completed_subtasks=[]), dict(completed_subtasks=["T1.1"])]:
            self.assertFalse(subtasks.shareable(batch, batch["fingerprint"], ["T1.2"], {**response, **change}))
        self.assertFalse(subtasks.shareable(batch, batch["fingerprint"], ["T1.1"],
                                           dict(summary="重复", completed_subtasks="T1.1")))

    def test_subtasks_are_optional_stable_and_separate_from_attempts(self):
        tasks = normalize(
            dict(
                tasks=[
                    dict(title="登录", subtasks=["注册", dict(title="会话", tests="到期后失效")]),
                    "展示内容",
                ]
            ),
            {"items": []},
            {},
        )
        steps = tasks[0]["subtasks"]
        self.assertNotIn("subtasks", tasks[1])
        self.assertEqual(["T1.1", "T1.2"], [s["id"] for s in steps])
        current = subtasks.focus(steps, [])
        linked = subtasks.related(steps, current, dict(completed_subtasks=["T1.2", "T2.1"]))
        subtasks.receipt(linked, [dict(status="passed", check_id="one")], "sha", ["code"], "T1.8", "ok", "")
        self.assertEqual(["T1.2"], current["shared_with"])
        self.assertIsNone(subtasks.focus(steps, []))
        focus = subtasks.focus(steps, [dict(payload=dict(subtask="T1.1"))])
        self.assertEqual("T1.1", focus["id"])
        self.assertEqual("checked", steps[1]["state"])


def configure(team, third=False):
    original = team.run

    def run(prompt, *args, **kw):
        if prompt.startswith("你是项目主理人。阅读已确认"):
            return json.dumps(
                dict(
                    tasks=[
                        dict(
                            title="数量汇总",
                            subtasks=[
                                dict(title="计算边界", acceptance="保留整数精度", tests="验证接近边界的输入"),
                                dict(title="格式展示", acceptance="显示有效数量", tests="验证显示结果"),
                            ]
                            + ([dict(title="空输入与异常提示", tests="逐项核实输入边界")] if third else []),
                        )
                    ],
                    entry="运行计算",
                )
            )
        return original(prompt, *args, **kw)

    team.run = run

    def work(tid, folder, payload):
        if tid == "T1":
            if payload.get("current_subtask") == "T1.1":
                (folder / "value.py").write_text("def value(): return 10000000000000001\n")
                (folder / "numeric").write_text("from value import value\nassert value()==10000000000000001")
                return dict(summary="整数逻辑自测", checks=[["python", "numeric"]])
            if payload.get("current_subtask") == "T1.3":
                (folder / "valid.py").write_text("def valid(s): return bool(s.strip())")
                (folder / "empty").write_text(
                    "from valid import valid\nassert not valid('   ') and valid('100')"
                )
                return dict(summary="空输入自测", checks=[["python", "empty"]])
            assert (folder / "value.py").exists()
            (folder / "show.py").write_text(
                "from value import value\nprint(value())" if payload["action"] == "repair" else "print(0)"
            )
            return dict(
                summary="输出验证",
                checks=[dict(argv=["python", "show.py"], kind="entry", expect="10000000000000001")],
            )
        if tid == "T2":
            (folder / "view").write_text("import show")
            return dict(summary="联调", checks=[["python", "view"]])
        return dict(
            summary="验收", checks=[dict(kind="entry", argv=["python", "view"], expect="10000000000000001")]
        )

    team.fail = work
    return work


def share_cases(f, other):
    calls = []

    def work(tid, folder, payload):
        if tid != "T1":
            return other(tid, folder, payload)
        step = payload["current_subtask"]
        calls.append(step)
        if step == "T1.1":
            (folder / "value.py").write_text("def value(): return 10000000000000001\n")
            (folder / "show.py").write_text("from value import value\nprint(value())\n")
            (folder / "both").write_text(
                "import subprocess,sys\nfrom value import value\n"
                "assert value()==10000000000000001\n"
                "assert subprocess.check_output([sys.executable,'show.py']).strip()==b'10000000000000001'\n"
            )
        return dict(summary="核对整数和终端显示的每一位", completed_subtasks=[step],
                    checks=[["python", "both"]])

    f.cli.fail = work
    return calls


class ScopedRun(unittest.TestCase):
    def setUp(self):
        f = self.fixture = flow.RealFlow()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.work = configure(f.cli)

    def test_handoff_keeps_build_outputs_when_the_next_agent_only_repeats_the_command(self):
        f = self.fixture
        build = ["python", "generate.py"]

        def work(tid, folder, data):
            if tid == "T1" and data.get("current_subtask") == "T1.2":
                (folder / "show.py").write_text("from value import value\nprint(value())\n")
                return dict(summary="生成并检查结果", checks=[
                    build, dict(kind="entry", argv=["python", "show.py"], expect="10000000000000001")
                ])
            reply = self.work(tid, folder, data)
            if tid == "T1":
                (folder / "generate.py").write_text(
                    "from value import value\nwith open('out.txt', 'x') as f: f.write(str(value()))\n"
                )
                reply["checks"].append(dict(kind="test", argv=build, produces=["out.txt"]))
            return reply

        f.cli.fail = work
        job = f.wait(f.begin(), "completed")
        journal = f.store.board.journal(job["run_id"], "T1")
        builds = [r["body"] for r in journal if r["kind"] == "check" and r["body"]["command"] == build]
        self.assertEqual([b["subtask_ids"] for b in builds], [["T1.1"], ["T1.2"]])
        for record in builds:
            self.assertEqual(record["status"], "passed")
            self.assertEqual(record["spec"]["produces"], ["out.txt"])
            self.assertIn("out.txt", [file["name"] for file in record["files"]])
        self.assertTrue(any("沿用已有输出声明" in r["body"]["summary"] for r in journal if r["kind"] == "check_plan"))

    def test_shared_handoff_builds_one_copy_and_opens_that_copy_in_each_batch(self):
        f = self.fixture
        build = dict(kind="test", argv=["python", "pack.py"], produces=["out.txt"])
        read = dict(kind="entry", argv=["python", "check.py"], expect="10000000000000001")

        def work(tid, folder, data):
            if tid == "T1" and data.get("current_subtask") == "T1.2":
                (folder / "show.py").write_text("from value import value\nprint(value())\n")
                return dict(summary="用本批的同一份输出核对数值",
                            checks=[dict(spec, workspace="shared") for spec in (build, read)])
            reply = self.work(tid, folder, data)
            if tid == "T2":
                # A later integration agent can omit the now explicit default.
                # Keep the inherited chain instead of rebuilding over its output.
                reply["checks"][0:0] = [build, read]
            if tid == "T1":
                (folder / "pack.py").write_text(
                    "from value import value\nwith open('out.txt', 'x') as out: out.write(str(value()))\n"
                )
                (folder / "check.py").write_text("print(open('out.txt').read())\n")
                reply["checks"].extend([build, read])
            return reply

        f.cli.fail = work
        job = f.wait(f.begin(), "completed")
        for tid in ("T1", "T2", "T3"):
            rows = f.store.board.journal(job["run_id"], tid)
            relevant = [r["body"] for r in rows if r["kind"] == "check"
                        and r["body"]["command"] in (build["argv"], read["argv"])]
            self.assertEqual([r["command"] for r in relevant],
                             [build["argv"], read["argv"]] * (2 if tid == "T1" else 1))
            self.assertTrue(all(r["status"] == "passed" for r in relevant))
            self.assertTrue(all(r["spec"].get("workspace") == "shared" for r in relevant[-2:]))

    def test_sibling_keeps_the_build_for_node_close_and_final_acceptance(self):
        f = self.fixture
        ordinary = configure(f.cli, third=True)
        build = dict(kind="test", argv=["python", "make.py"], produces=["out.txt"])

        def work(tid, folder, data):
            step = data.get("current_subtask")
            if step == "T1.2":
                (folder / "show.py").write_text("from value import value\nprint(value())\n")
                return dict(summary="显示整数", checks=[dict(kind="test", argv=["python", "show.py"],
                                                      expect="10000000000000001")])
            answer = ordinary(tid, folder, data)
            if step == "T1.1":
                (folder / "make.py").write_text(
                    "from pathlib import Path\nfrom value import value\nPath('out.txt').write_text(str(value()))\n"
                )
                answer["checks"].append(build)
            return answer

        f.cli.fail = work
        job = f.wait(f.begin(), "completed")
        rid = job["run_id"]
        board = f.store.board
        builds = [r["body"] for r in board.journal(rid, "T1") if r["kind"] == "check"
                  and r["body"]["spec"].get("produces") == ["out.txt"]]
        self.assertEqual([x["subtask_ids"] for x in builds], [["T1.1"], ["T1.3"]])
        final = [r["body"] for r in board.journal(rid, "T3") if r["kind"] == "check"]
        self.assertTrue(any(c["status"] == "passed" and c["spec"].get("produces") == ["out.txt"] for c in final))

    def test_first_failure_does_not_silently_defer_the_rest_of_an_explicit_batch(self):
        f = self.fixture
        ordinary = self.work
        tries = []

        def work(tid, folder, data):
            if tid != "T1" or data.get("current_subtask") != "T1.1":
                return ordinary(tid, folder, data)
            tries.append(data["action"])
            value = 0 if len(tries) == 1 else 10000000000000001
            (folder / "value.py").write_text(f"def value(): return {value}\n")
            (folder / "numeric").write_text("from value import value\nassert value()==10000000000000001")
            checks = [dict(kind="test", argv=["python", "numeric"])]
            if len(tries) == 1:
                (folder / "display").write_text("from value import value\nprint(value())")
                checks.append(dict(kind="entry", argv=["python", "display"], expect="10000000000000001"))
            return dict(summary="保留整数精度", checks=checks)

        f.cli.fail = work
        job = f.wait(f.begin(), "completed")
        log = [r for r in f.store.board.journal(job["run_id"], "T1")
               if r["body"].get("subtask_ids") == ["T1.1"]]
        self.assertEqual(tries, ["implement", "repair"])
        self.assertEqual([(r["body"]["command"][-1], r["body"]["status"])
                          for r in log if r["kind"] == "check"],
                         [("numeric", "failed"), ("numeric", "passed"), ("display", "passed")])
        plans = [r["body"] for r in log if r["kind"] == "check_plan"]
        self.assertEqual(plans[-1]["continued"], 1)
        self.assertEqual(plans[-1]["deferred"], 0)

    def test_a_reopened_or_replaced_step_cannot_supply_its_previous_repair(self):
        note = dict(subtask="T1.1", commit="v1", action="check the input")
        earlier = dict(id="T1.1", state="checked", commit="v1", repair_note=note)
        current = dict(id="T1.2")
        steps = [earlier, current]
        self.assertEqual(note, subtasks.context(steps, current)["previous_repair"])
        self.assertNotIn("previous_repair", subtasks.context(steps, earlier))
        self.assertNotIn("previous_repair", subtasks.context(steps, None))
        for update in [dict(state="pending"), dict(commit="v2"), dict(id="T2.1")]:
            self.assertNotIn("previous_repair", subtasks.context([dict(earlier, **update), current], current))
        self.assertNotIn("repair_note", subtasks.brief(steps)[0])

    def test_next_sibling_receives_only_a_short_local_note_after_a_real_repair(self):
        f = self.fixture
        work = configure(f.cli, third=True)
        calls = []
        reason = "改用已核实的整数计算，保留原精度断言。"

        def task(tid, folder, payload):
            calls.append((tid, payload.get("current_subtask"), payload.get("previous_repair")))
            answer = work(tid, folder, payload)
            if tid == "T1" and payload["action"] == "repair":
                answer.update(strategy=dict(reason=reason, private="不要传递原始上下文"))
            return answer

        f.cli.fail = task
        job = f.wait(f.begin(), "completed")
        notes = [(node, step, info) for node, step, info in calls if info]
        self.assertEqual(len(notes), 1, [(n, k, bool(v)) for n, k, v in calls])
        node, step, advice = notes[0]
        self.assertEqual((node, step), ("T1", "T1.3"))
        self.assertEqual(advice["subtask"], "T1.2")
        self.assertIn(reason, advice["action"])
        self.assertNotIn("不要传递原始上下文", str(advice))
        self.assertTrue(advice["symptom"])
        self.assertLess(len(json.dumps(advice, ensure_ascii=False)), 700)
        journal = f.store.board.journal(job["run_id"], "T1")
        self.assertTrue(any(e["kind"] == "check" and e["body"]["status"] == "passed"
                            and e["body"]["commit_sha"] == advice["commit"] for e in journal))
        self.assertTrue(any(e["kind"] == "check" and e["body"]["status"] == "failed" for e in journal))

    def test_two_steps_cite_one_real_batch_then_retest_integration_and_delivery(self):
        f = self.fixture
        calls = share_cases(f, self.work)
        job = f.wait(f.begin(), "completed")
        rid = job["run_id"]
        records = f.store.board.journal(rid, "T1")
        checks = [c["body"] for c in records if c["kind"] == "check"]
        self.assertEqual(["T1.1", "T1.2"], calls)
        self.assertEqual(1, len(checks))
        first, second = [c["body"] for c in records if c["kind"] == "subtask_result"]
        self.assertEqual(first["checks"], second["checks"])
        self.assertEqual(["T1.1"], second["evidence_from"])
        self.assertEqual(first["commit"], second["commit"])
        self.assertIn("没有重复运行", second["summary"])
        review = next(c["body"]["text"] for c in records if c["kind"] == "prompt"
                      and c["body"]["action"] == "review")
        self.assertIn("evidence_from", json.loads(review.splitlines()[-1])["subtasks"][1])
        final = [c["body"] for c in f.store.board.journal(rid, "T3") if c["kind"] == "check"]
        self.assertTrue(any(c["kind"] == "entry" for c in final))
        self.assertTrue(any(c["spec"].get("argv") == ["python", "both"] for c in final))
        self.assertFalse(set(first["checks"]).intersection(c["check_id"] for c in final))

    def test_failure_retries_only_the_second_step_and_delivery_rechecks_all(self):
        f = self.fixture
        job = f.wait(f.begin(), "completed")
        rid = job["run_id"]
        run = f.server.workspace.run(job["project_id"], rid)
        board = f.store.board
        data = [board.get(t["attempts"][-1]["id"]) for t in run["tasks"].values()]
        first, merged, final = data
        self.assertEqual(["checked", "checked"], [s["state"] for s in first["subtasks"]])
        self.assertEqual(["show.py"], first["subtasks"][1]["paths"])
        self.assertEqual(2, len(first["regression_manifest"]))
        self.assertEqual(1, len(merged["verified_checks"]))
        self.assertEqual(2, merged["check_plan"]["deferred"])
        self.assertEqual(4, len(final["verified_checks"]))
        self.assertTrue(regression.matches(final["regression_manifest"], final["verified_checks"]))
        self.assertFalse(regression.matches(final["regression_manifest"], final["verified_checks"][1:]))
        records = [e["body"] for e in board.journal(rid, "T1") if e["kind"] == "check"]
        self.assertEqual([["T1.1"], ["T1.2"], ["T1.2"]], [e["subtask_ids"] for e in records])
        self.assertEqual(["passed", "failed", "passed"], [e["status"] for e in records])
        spec = f.store.plan_tasks(job["project_id"], run["plan_ref"]["id"], run["plan_ref"]["version"])[-1]
        item = run["tasks"]["T3"]["artifacts"][-1]
        attempt = f.store.db.execute("SELECT * FROM attempts WHERE id=?", (item["attempt_id"],)).fetchone()
        reject = check_report(
            f.store, run, spec, attempt, [item], final["verified_checks"][1:], attempt["checkout_commit"]
        )
        self.assertIn("最终验收", reject["message"])
        self.assertEqual("completed", run["state"])
