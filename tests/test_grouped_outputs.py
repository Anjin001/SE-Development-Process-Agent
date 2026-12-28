"""Conservative replay of inherited literal assertions at the workbench boundary."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from se_agent.outcome.protocol import digest
from se_agent.outcome.regression import group_outputs, group_views, observed_outputs, selection
from se_agent.outcome.runner import verify_output


class InheritedOutputs(TestCase):
    def setUp(self):
        self.a = dict(kind="test", argv=["python", "check.py"], expect="one")
        self.b = dict(self.a, expect=["two", "one"])
        self.specs = [self.a, self.b]
        self.rows = [
            dict(tool="workbench", spec=s, exit_code=0, status="passed", commit_sha="42", batch=3,
                 inputs=[{"task_id": "source", "version": 2}], workspace_mode="isolated",
                 files=[dict(name="output.log", size=9, sha256="1"*64)]) for s in self.specs
        ]
        self.seen = observed_outputs(self.rows, "upstream")

    def test_all_literals_are_still_enforced_on_the_new_output(self):
        before = deepcopy(self.specs)
        checks, sources = group_outputs(self.specs, [], self.seen)
        self.assertEqual(before, self.specs)
        self.assertEqual(checks, [dict(self.a, expect=["one", "two"])])
        self.assertEqual(sources[digest(checks[0])], before)
        with TemporaryDirectory() as home:
            logfile = Path(home) / "output.log"
            logfile.write_text("one", encoding="utf8")
            with self.assertRaisesRegex(ValueError, "two"):
                verify_output(logfile, checks[0]["expect"])
            logfile.write_text("two one", encoding="utf8")
            verify_output(logfile, checks[0]["expect"])

    def test_only_verified_prefixes_of_adjacent_inherited_captures_can_fold(self):
        small = dict(self.a, workspace="shared", desktop="isolated", screenshots=["a.png"])
        large = dict(small, screenshots=["a.png", "b.png"])
        specs = [small, large]
        a, b = [
            dict(row, spec=s, carried_from=str(i), workspace_mode="shared", screenshots=s["screenshots"],
                 files=[*row["files"], *(dict(name=n, size=8, sha256="2"*64) for n in s["screenshots"])])
            for i, (s, row) in enumerate(zip(specs, self.rows))
        ]
        original = deepcopy([a, b])
        self.assertEqual(group_views(specs, [], [a, b]), ([large], {digest(large): specs}))
        self.assertEqual([a, b], original)
        for update in (dict(status="failed"), dict(tool="other"), dict(carried_from=a["carried_from"]),
                       dict(runtime_inputs={}), dict(batch=2), dict(plan_seq=9), dict(commit_sha="old"),
                       dict(inputs=[]), dict(skipped_screenshots=["b.png"]), dict(screenshots=["a.png"]),
                       dict(files=a["files"]), dict(test_inputs={"entry": "new"}),
                       dict(files=[dict(f, sha256="3"*64) for f in b["files"]])):
            self.assertEqual(group_views(specs, [], [a, dict(b, **update)]), (specs, {}))
        for protected in ([small], [large]):
            self.assertEqual(group_views(specs, protected, [a, b]), (specs, {}))
        self.assertEqual(group_views(specs, [], [a, {}, b]), (specs, {}))
        self.assertEqual(group_views(specs, [], [a, b, dict(a, status="failed")]), (specs, {}))
        ordered = [small, dict(kind="entry"), large]
        self.assertEqual(group_views(ordered, [], [a, b]), (ordered, {}))

    def test_current_request_failed_or_pending_must_remain_separate(self):
        for protected in [self.a, self.b, dict(self.a, expect="new")]:
            self.assertEqual((self.specs, {}), group_outputs(self.specs, [protected], self.seen))

    def test_no_group_across_different_inputs_log_workspace_or_actor(self):
        for update in [
            dict(tool="manual"), dict(commit_sha="43"), dict(batch=4), dict(status="failed"), dict(exit_code=1),
            dict(workspace_mode="shared"), dict(inputs=[]), dict(test_inputs={"path": "x"}),
            dict(runtime_inputs={}), dict(files=[]), dict(files=[dict(name="output.log", size=9, sha256="2"*64)]),
            dict(files=[*self.rows[0]["files"], dict(name="reference.png")]),
        ]:
            with self.subTest(update=update):
                rows = [self.rows[0], dict(self.rows[1], **update)]
                self.assertEqual((self.specs, {}), group_outputs(self.specs, [], observed_outputs(rows, "upstream")))
        distinct = {**observed_outputs(self.rows[:1], "a"), **observed_outputs(self.rows[1:], "b")}
        self.assertEqual((self.specs, {}), group_outputs(self.specs, [], distinct))
        newest = observed_outputs([*self.rows, dict(self.rows[0], status="failed")], "upstream")
        self.assertEqual((self.specs, {}), group_outputs(self.specs, [], newest))

    def test_no_group_across_setups_browsers_or_non_literal_conditions(self):
        for split in [dict(kind="setup"), dict(kind="browser"), dict(kind="inspect"), dict(kind="entry")]:
            pending = [self.a, split, self.b]
            self.assertEqual((pending, {}), group_outputs(pending, [], self.seen))
        for update in [dict(timeout_seconds=9), dict(cwd="other"), dict(workspace="shared"),
                       dict(produces=["report"]), dict(screenshots=["out.png"]), dict(expect=[])]:
            alternative = [self.a, dict(self.b, **update)]
            receipts = [self.rows[0], dict(self.rows[1], spec=alternative[1])]
            self.assertEqual((alternative, {}), group_outputs(alternative, [], observed_outputs(receipts, "same")))

    def test_only_a_local_intermediate_edit_can_defer_the_remaining_checks(self):
        setup = dict(kind="setup", argv=["python", "prepare.py"])
        driver = dict(self.a, argv=["python", "suite/check.py"])
        other = dict(self.a, argv=["python", "suite/other.py"], workspace="isolated")
        manifest = [setup, driver, other]
        def pick(changed, intermediate=True, allow=True):
            return selection(manifest, [driver], [driver], allow_defer=allow,
                             changed=changed, intermediate=intermediate)
        self.assertEqual([setup, driver], pick(["suite/check.py"]))
        self.assertEqual(manifest, pick(["suite/check.py", "app.py"]))
        self.assertEqual(manifest, pick(["suite/check.py"], intermediate=False))
        self.assertEqual(manifest, pick(["suite/check.py"], allow=False))
