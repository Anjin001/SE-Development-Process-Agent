"""Regression for multi-line evidence from a clean checkout of a project."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from se_agent.outcome.execution import check_tree, normalize_checks, regression_checks
from se_agent.outcome.runner import run_check, verify_output


class OutputExpectations(unittest.TestCase):
    def test_version_probe_in_a_real_batch_keeps_its_assertion_without_functional_credit(self):
        version = dict(kind="test", argv=["python", "--version"], expect="Python ")
        launch = dict(kind="entry", argv=["python", "main.py"], expect="ready")
        probe, check = normalize_checks({"checks": [version, launch]})
        self.assertEqual(probe, dict(version, kind="inspect"))
        self.assertEqual(check, launch)
        self.assertEqual(version["kind"], "test")
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            root = base / "src"
            root.mkdir()
            (root / "main.py").write_text("print('ready')", encoding="utf8")
            ok = run_check(root, probe, base / "version")
            self.assertEqual(ok["status"], "passed", ok["detail"])
            bad = run_check(root, dict(probe, expect="no-such-version"), base / "wrong")
            self.assertEqual((bad["status"], bad["failure_stage"]), ("failed", "expectation"))
            actual = run_check(root, check, base / "entry")
            self.assertEqual(actual["status"], "passed", actual["detail"])

    def test_version_queries_never_replace_launches_or_change_complex_checks(self):
        version = dict(kind="test", argv=["tool", "--version"])
        launch = dict(kind="entry", argv=["tool", "start"])
        for item in (dict(version, kind="entry"), dict(version, kind="setup"),
                     dict(version, workspace="shared"), dict(version, argv=["tool", "test", "--version"])):
            self.assertEqual(normalize_checks({"checks": [item, launch]}), [item, launch])
        self.assertEqual(normalize_checks({"checks": [version]}), [version])

    def test_all_literals_are_required_even_when_the_process_exits_successfully(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            root = base / "source"
            root.mkdir()
            (root / "report.py").write_text("print('汇总\\ntests 24\\npass 24\\nfail 0')\n", encoding="utf8")
            spec = {"argv": ["python", "report.py"], "expect": ["fail 0", "tests 24", "pass 24"]}
            (strong,) = normalize_checks({"checks": [spec]})
            result = run_check(root, strong, base / "all")
            self.assertEqual("passed", result["status"], result["detail"])
            self.assertGreaterEqual(result["timing"]["prepare_seconds"], 0)
            self.assertGreaterEqual(result["timing"]["command_seconds"], 0)
            self.assertEqual(spec["expect"], result["spec"]["expect"])
            weak = dict(strong, expect="tests 24")
            self.assertIn(strong, regression_checks([weak], [strong]))
            missing = dict(strong, expect=["tests 24", "pass 25", "fail 0", "新断言"])
            no = run_check(root, missing, base / "partial")
            self.assertEqual(0, no["exit_code"])
            self.assertEqual("expectation", no["failure_stage"])
            self.assertEqual("failed", no["status"])
            failure = no["detail"].split("输出未包含预期内容")[-1]
            self.assertIn("pass 25", failure)
            self.assertIn("新断言", failure)
            self.assertNotIn("tests 24", failure)
            bad = dict(strong, argv=["python", "-c", "print('fail 0');exit(1)"], expect=["fail 0"])
            self.assertEqual("failed", run_check(root, bad, base / "error")["status"])

    def test_output_literals_do_not_turn_into_patterns_or_empty_checks(self):
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "output.log"
            log.write_bytes(b"ready\r\nall good")
            verify_output(log, "ready\nall good")
            verify_output(log, ["ready\nall", "good"])
            for bad in ("r.*dy", ["absent"], [None], [""], ["ready", 42], {"contains": "ready"}, True):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    verify_output(log, bad)

    def test_fill_omitted_browser_steps_without_losing_distinct_scenarios(self):
        from se_agent.outcome.execution import complete_scenes

        blank = dict(kind="browser", file="dist/index.html", argv=[], expect_no_external=True)
        first = dict(blank, steps=[dict(action="visible", selector="#one")])
        other = dict(blank, steps=[dict(action="contains", selector="h1", value="标题")])
        different = dict(blank, file="other.html")
        proposed, required, fixes = complete_scenes([first], [other, blank])
        self.assertEqual([first, other], regression_checks(proposed, required))
        self.assertEqual([(blank, first)], fixes)
        proposed, required, fixes = complete_scenes([blank], [first, other])
        self.assertEqual([first, other], regression_checks(proposed, required))
        self.assertNotIn("steps", blank)
        incomplete = dict(blank, steps=[dict(action="click", selector=".choose")])
        self.assertEqual([incomplete], complete_scenes([incomplete], [first])[0])
        for mismatch in (
            different,
            dict(blank, cwd="sub"),
            dict(blank, argv=["tool"]),
            dict(blank, expect_no_external=False),
        ):
            with self.subTest(mismatch=mismatch), self.assertRaisesRegex(ValueError, "步骤|steps"):
                complete_scenes([first], [mismatch])
        with self.assertRaises(ValueError):
            complete_scenes([blank], [incomplete])
        receipt = dict(request=first, status="passed", replay="one")
        self.assertEqual([first], complete_scenes([blank], [], [receipt])[0])
        with self.assertRaises(ValueError):
            complete_scenes([blank], [], [dict(receipt, status="failed")])
        with self.assertRaises(ValueError):
            complete_scenes([blank], [], [])

    def test_all_output_assertions_are_kept_across_inherited_regressions(self):
        weak = dict(kind="test", argv=["python", "report.py"], expect="done")
        strict = dict(weak, expect=["done", "passed"])
        more = dict(weak, expect=["done", "complete"])
        self.assertEqual([strict, more], regression_checks([strict], [weak, more]))
        self.assertEqual([weak, strict], regression_checks([weak], [strict]))

    def test_single_terminal_run_must_contain_each_historical_literal(self):
        from se_agent.outcome.protocol import digest

        weak = dict(kind="test", argv=["python", "report.py"], expect="PASS report")
        strict = dict(weak, expect="PASS report: 0 skipped")
        other = dict(weak, expect="PASS signature")
        self.assertEqual(regression_checks([strict], [weak, other]), [strict, other])
        self.assertEqual(regression_checks([strict], [dict(weak, expect=["PASS", "report"])]), [strict])
        for opts in (dict(preserve=True), dict(priority=[weak]), dict(unrun=[digest(weak)])):
            self.assertEqual(regression_checks([strict], [weak], **opts), [strict, weak])
        for spec in (dict(strict, expect=["PASS", "report"]), dict(strict, timeout_seconds=17),
                     dict(strict, workspace="clean"), dict(strict, cwd="alternate")):
            self.assertEqual(regression_checks([spec], [weak]), [spec, weak])
        self.assertEqual(regression_checks([weak], [strict]), [weak, strict])
        self.assertEqual(regression_checks([weak, strict], []), [weak, strict])

    def test_replay_collapses_equivalent_defaults_but_runs_the_actual_command(self):
        from se_agent.outcome.replay import operation, remember
        from se_agent.outcome.runner import DEFAULT_CHECK_TIMEOUT

        def proof(**kw):
            return dict(status="passed", **remember(kw, {"status": "passed"}))

        spec = dict(kind="inspect", argv=["python", "sample.py"])
        left = proof(**spec)
        right = proof(**spec, cwd=".", timeout_seconds=DEFAULT_CHECK_TIMEOUT)
        self.assertNotEqual(left["replay"], right["replay"])
        self.assertEqual(operation(left["request"]), operation(right["request"]))
        item = dict(command="python sample.py", status="passed", detail="reported success", expect="current")
        for proofs in ([left, right, right], [right, left]):
            check, = normalize_checks(dict(checks=[item]), proofs)
            self.assertEqual(check["argv"], spec["argv"])
            self.assertEqual(check["kind"], "test")
            self.assertEqual(check["expect"], "current")
            self.assertNotIn("status", check)
            self.assertNotIn("detail", check)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "source"
            root.mkdir()
            (root / "sample.py").write_text("print('wrong')")
            self.assertEqual("failed", run_check(root, check, Path(td) / "failed")["status"])
            (root / "sample.py").write_text("print('current')")
            self.assertEqual("passed", run_check(root, check, Path(td) / "done")["status"])

    def test_explicit_replay_cross_checks_the_command_and_keeps_distinct_checks(self):
        from se_agent.outcome.replay import remember
        from se_agent.outcome.runner import DEFAULT_CHECK_TIMEOUT

        spec = dict(kind="inspect", argv=["python", "run.py"])

        def proof(**kw):
            return dict(status="passed", **remember({**spec, **kw}, {"status": "passed"}))

        default, distinct = proof(), proof(timeout_seconds=DEFAULT_CHECK_TIMEOUT + 1)
        summary = dict(command="python run.py", detail="replay " + default["replay"])
        for different in [distinct, proof(cwd="sub"), proof(expect="other"), proof(produces=["data"])]:
            with self.assertRaisesRegex(ValueError, "多个"):
                normalize_checks(dict(checks=[summary]), [default, different])
        selected = dict(summary, replay=distinct["replay"], expect="run")
        result, = normalize_checks(dict(checks=[selected]), [default, distinct])
        self.assertEqual(result, dict(kind="test", argv=spec["argv"],
                                      timeout_seconds=DEFAULT_CHECK_TIMEOUT + 1, expect="run"))
        for command in ("", None):
            self.assertEqual([result], normalize_checks(dict(checks=[dict(selected, command=command)]), [distinct]))
        for invalid in (dict(selected, command="python different.py"),
                        dict(selected, command="python run.py && echo extra"),
                        dict(selected, argv=["python", "other.py"]),
                        dict(selected, replay="unknown")):
            with self.assertRaises(ValueError):
                normalize_checks(dict(checks=[invalid]), [default, distinct])
        with self.assertRaises(ValueError):
            normalize_checks(dict(checks=[selected]), [default, dict(distinct, status="failed")])

    def test_implicit_and_explicit_defaults_share_one_recheck_without_losing_behavior(self):
        from se_agent.outcome.runner import DEFAULT_CHECK_TIMEOUT

        basic = dict(argv=["parser", "test.cases"], kind="test")
        original = dict(basic, cwd=".", timeout_seconds=DEFAULT_CHECK_TIMEOUT)
        self.assertEqual(regression_checks([basic], [original]), [basic])
        self.assertEqual(regression_checks([], [original, basic]), [original])
        self.assertEqual(regression_checks([], [original, basic], priority=[basic]), [basic])
        stronger = dict(basic, expect="specific result")
        self.assertEqual(regression_checks([], [stronger, original]), [stronger, original])
        self.assertEqual(regression_checks([original], [basic]), [original])
        # The submitted sequence may be deliberate. Only deduplicate carry-over.
        self.assertEqual(regression_checks([original, basic], []), [original, basic])
        for item in [dict(basic, timeout_seconds=30), dict(basic, cwd="module"),
                     dict(basic, workspace="shared"), dict(basic, expect="specific result"),
                     dict(basic, produces=["report.csv"]), dict(basic, kind="entry")]:
            self.assertEqual(regression_checks([original], [item]), [original, item])
        self.assertEqual(original["timeout_seconds"], DEFAULT_CHECK_TIMEOUT)

    def test_services_start_with_fixtures_but_not_previous_scene_writes(self):
        from contextlib import closing

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            with closing(sqlite3.connect(base / "data.db")) as db:
                db.execute("CREATE TABLE customers (name TEXT)")
                db.execute("INSERT INTO customers VALUES ('before')")
                db.commit()
            spec = dict(kind="browser", argv=["server"])
            for _ in range(2):
                with check_tree(base, spec) as root:
                    self.assertNotEqual(base, root)
                    with closing(sqlite3.connect(root / "data.db")) as db:
                        self.assertEqual("before", db.execute("SELECT name FROM customers").fetchone()[0])
                        db.execute("UPDATE customers SET name='after'")
                        db.commit()
                self.assertFalse(root.exists())
            shared = normalize_checks({"checks": [dict(spec, workspace="shared")]})[0]
            with check_tree(base, shared) as root:
                (root / "step1").write_text("ready")
            with check_tree(base, shared) as root:
                self.assertEqual("ready", (root / "step1").read_text())
            with check_tree(base, dict(kind="test", workspace="isolated")) as root:
                self.assertNotEqual(root, base)
                self.assertTrue((root / "step1").exists())
            with self.assertRaises(ValueError):
                normalize_checks({"checks": [dict(spec, workspace="../other")]})

    def test_file_browser_expect_is_verified_against_real_visible_text_not_action_names(self):
        import os

        if not os.getenv("SE_AGENT_CLI_UI_TEST"):
            self.skipTest("local browser")
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            root = base / "source"
            root.mkdir()
            (root / "local.html").write_text(
                '<meta charset=utf-8><h2>第一屏</h2><div hidden>不可见</div><input><button id="target" '
                "onclick=\"document.querySelector('h2').innerText='复验已完成'\">继续</button>",
                encoding="utf8",
            )
            steps = [
                dict(action="contains", selector="h2", value="第一屏"),
                dict(action="fill", selector="input", value="我自己输入"),
                dict(action="click", selector="#target"),
                dict(action="visible", selector="button"),
            ]
            spec = dict(kind="browser", file="local.html", steps=steps, expect=["第一屏", "复验已完成"])
            done = run_check(root, spec, base / "matched")
            self.assertEqual("passed", done["status"], done["detail"])
            self.assertEqual(spec["expect"], done["browser"]["matched_text"])
            negative = dict(spec, expect=["第一屏", "不可见", "我自己输入", "target"])
            missing = run_check(root, negative, base / "failed")
            self.assertEqual("failed", missing["status"])
            self.assertEqual(["第一屏"], missing["browser"]["matched_text"])
            self.assertEqual("expectation", missing["failure_stage"])
            self.assertIn("不可见", missing["detail"])
