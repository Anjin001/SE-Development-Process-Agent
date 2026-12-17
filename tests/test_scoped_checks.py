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


class ScopedRun(unittest.TestCase):
    def setUp(self):
        f = self.fixture = flow.RealFlow()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.work = configure(f.cli)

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
