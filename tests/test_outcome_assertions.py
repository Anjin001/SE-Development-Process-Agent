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
