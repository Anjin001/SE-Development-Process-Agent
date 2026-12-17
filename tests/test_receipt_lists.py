"""CLI receipt summaries may name checks, never executable paths or successful results."""
import unittest

from se_agent.outcome.execution import normalize_checks
from se_agent.outcome.replay import old_displays, remember, restore_displays


def sample(name, seconds=80):
    request = dict(argv=["node", name], kind="inspect", timeout_seconds=seconds)
    result = dict(status="passed", exit_code=0)
    proof = dict(result, **remember(request, result))
    text = f"replay:{proof['replay']} node {name} passed (6 assertions)"
    return proof, text, dict(request, kind="test")


class ReceiptLists(unittest.TestCase):
    def test_multiple_handles_are_kept_separate_for_a_new_execution(self):
        a, line, spec = sample("scripts/build.js")
        b, other, test = sample("tests/widget.js", 120)
        items = [line, other]
        for obj in (items, [items], [{"argv": items}]):
            self.assertEqual([spec, test], normalize_checks({"checks": obj}, [a, b]))
        self.assertEqual([spec], normalize_checks({"checks": line}, [a]))
        self.assertEqual([test], normalize_checks({"checks": ["replay:" + b["replay"]]}, [b]))
        self.assertTrue(all("status" not in s for s in (spec, test)))

    def test_unmatched_reference_cannot_be_executed_as_argv(self):
        proof, text, _ = sample("check.js")
        for value, records in [
            ([text], []), ([text], [dict(proof, status="failed")]),
            ([text.replace("check.js", "other.js")], [proof]),
            ([text.replace("check.js", "check.js --skip")], [proof]),
            ([text, "plain text"], [proof]),
            ([{"argv": [text], "expect": ["required"]}], [proof]),
            (["replay:oops no command"], [proof]),
        ]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_checks({"checks": value}, records)

    def test_recovery_must_bind_all_pending_items_and_keep_stronger_assertions(self):
        _, a, first = sample("build.js")
        _, b, second = sample("test.js")
        old = dict(kind="test", argv=[a, b])
        self.assertTrue(old_displays(old))
        for extra in ({"kind": "browser"}, {"expect": "keep"}, {"workspace": "clean"}, {"produces": ["out"]}):
            self.assertFalse(old_displays(dict(old, **extra)))
        stronger = dict(second, expect=["verified"])
        self.assertEqual([first, stronger], restore_displays([old], [stronger, first], []))
        for incomplete in ([], [first], [second], [first, dict(second, argv=["node"])],
                           [first, dict(second, cwd="other")]):
            with self.subTest(incomplete=incomplete), self.assertRaises(ValueError):
                restore_displays([old], incomplete, [])

    def test_extra_prose_does_not_supply_a_different_command_or_timeout(self):
        proof, label, spec = sample("render.js", 160)
        line = label.replace("passed (6 assertions)", "partial results, one skipped")
        old = dict(kind="test", argv=[line])
        self.assertEqual([spec], normalize_checks(dict(checks=[line]), [proof]))
        self.assertEqual([spec], restore_displays([old], [spec], []))
        self.assertEqual([spec], restore_displays([old], [], [proof]))
        with self.assertRaises(ValueError):
            restore_displays([old], [dict(spec, timeout_seconds=50)], [])

    def test_command_operands_are_not_interpreted_as_receipts(self):
        args = ["node", "print.js", "replay:abcdef012345"]
        expected = [dict(kind="test", argv=args)]
        self.assertEqual(expected, normalize_checks(dict(checks=args)))
        self.assertEqual(expected, normalize_checks(dict(checks=[args])))
        self.assertFalse(old_displays(expected[0]))
