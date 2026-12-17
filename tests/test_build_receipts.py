"""Executable build declarations in incoming and inherited checks."""
import tempfile
import unittest
from pathlib import Path

from se_agent.outcome.execution import normalize_checks, regression_checks
from se_agent.outcome.runner import run_check


class BuildDeclarations(unittest.TestCase):
    def test_replay_label_never_implies_success_or_discards_requirements(self):
        original = dict(kind="test", argv=["python", "compile.py"], timeout_seconds=120)
        proof = dict(replay="51b89e8d61d1", status="passed", request=original)
        checks = normalize_checks(
            dict(checks=[dict(kind="build", argv=original["argv"], replay=proof["replay"],
                              expect=["done", "version 2"], produces=["product.txt"])]),
            [proof],
        )
        self.assertEqual(checks, [dict(original, expect=["done", "version 2"], produces=["product.txt"])])
        self.assertEqual(proof["request"]["kind"], "test")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "candidate"
            root.mkdir()
            script = root / "compile.py"
            script.write_text("print('done')\n", encoding="utf8")
            fail = run_check(root, checks[0], root.parent / "bad-assertion")
            self.assertEqual(fail["status"], "failed")
            self.assertIn("version 2", fail["detail"])
            script.write_text("print('version 2 done')\n", encoding="utf8")
            failed = run_check(root, checks[0], root.parent / "no-output")
            self.assertEqual(failed["status"], "failed")
            self.assertIn("product.txt", failed["detail"])

    def test_legacy_receipt_executes_at_current_revision_and_remains_unmodified(self):
        # A prior accepted branch can have a deferred build in its sealed regression manifest.
        legacy = dict(kind="build", argv=["python", "compile.py"], timeout_seconds=120,
                      produces=["package.txt"], expect="assembled")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "source"
            root.mkdir()
            (root / "compile.py").write_text("from pathlib import Path\n"
                                             "Path('package.txt').write_text('current revision')\n"
                                             "print('assembled')\n", encoding="utf8")
            outcome = run_check(root, legacy, root.parent / "proof")
            self.assertEqual(outcome["status"], "passed", outcome["detail"])
            self.assertEqual(outcome["exit_code"], 0)
            self.assertEqual(outcome["kind"], "test")
            self.assertEqual(outcome["spec"], dict(legacy, kind="test"))
            self.assertEqual(legacy["kind"], "build")
            self.assertEqual((root.parent / "proof" / "package.txt").read_text(), "current revision")

    def test_inherited_default_timeout_collapses_only_equivalent_build(self):
        call = ["node", "scripts/build.js"]
        old = dict(kind="build", argv=call, timeout_seconds=120)
        requested = dict(kind="test", argv=call)
        other = [
            dict(old, expect="first"), dict(old, produces=["artifact.bin"]),
            dict(old, cwd="other"), dict(old, timeout_seconds=900), dict(old, workspace="isolated"),
        ]
        result = regression_checks([requested], [old, *other])
        self.assertEqual(result, [requested, *[dict(spec, kind="test") for spec in other]])
        self.assertEqual(regression_checks([], [old]), [dict(old, kind="test")])
        self.assertTrue(all(x["kind"] == "build" for x in [old, *other]))

    def test_invalid_actions_feedback_precedes_attempt_not_a_validated_result(self):
        for item in [
            dict(kind="build", argv=[]), dict(kind="build", argv="python compile.py"),
            dict(kind="build", argv=["python"], steps=[dict(click="sign in")]),
            dict(kind="build", argv=["python"], expect_no_external=True),
            dict(kind="unknown", argv=["python", "compile.py"]),
        ]:
            with self.subTest(item=item), self.assertRaises(ValueError):
                normalize_checks(dict(checks=[dict(argv=["python", "first.py"]), item]))
        for alias in ("command", "build"):
            self.assertEqual(normalize_checks(dict(checks=[dict(kind=alias, argv=["git", "status"])]))[0]["kind"], "inspect")
            self.assertEqual(normalize_checks(dict(checks=[dict(kind=alias, argv=["python", "script.py"])]))[0]["kind"], "test")

    def test_failed_build_exit_is_not_a_test_receipt(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "candidate"
            root.mkdir()
            (root / "bad.py").write_text("raise SystemExit(3)\n", encoding="utf8")
            receipt = run_check(root, dict(kind="build", argv=["python", "bad.py"]), root.parent / "evidence")
            self.assertEqual((receipt["status"], receipt["exit_code"]), ("failed", 3))
