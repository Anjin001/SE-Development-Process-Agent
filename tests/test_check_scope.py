import unittest

from se_agent.outcome import acceptance, regression


def command(name, **fields):
    return {"kind": "test", "argv": ["python", name], **fields}


class CheckScope(unittest.TestCase):
    def setUp(self):
        self.probe = command("probe.py", workspace="clean")
        self.previous = command("defect.py", workspace="clean")
        self.setup = command("prepare.py", kind="setup")
        self.build = command("pack.py", produces=["release.zip"])
        self.browser = dict(kind="browser", argv=[], file="index.html")
        self.manifest = [self.setup, self.build, self.browser, self.probe, self.previous]

    def test_development_retry_keeps_both_counterexamples_and_explains_pending_work(self):
        chosen = regression.selection(self.manifest, [self.probe], [self.previous], allow_defer=True)
        self.assertEqual(chosen, [self.probe, self.previous])
        plan = regression.plan_summary(chosen, self.manifest, [self.previous], False)
        rows = regression.rationale(self.manifest, chosen, [self.probe], [self.previous], [], plan)
        self.assertEqual([r["when"] for r in rows], ["deferred"] * 3 + ["planned"] * 2)
        self.assertIn("上次失败", rows[-1]["reason"])
        self.assertIn("最终验收", rows[0]["reason"])
        self.assertEqual(len(set(r["key"] for r in rows)), 5)
        self.assertEqual(self.manifest, regression.selection(self.manifest, [self.probe], [self.previous],
                                                            allow_defer=False))

    def test_uncertain_inputs_and_test_edits_keep_shared_preparation(self):
        for extra, change in (([command("fixture.py", workspace="shared")], []), ([], ["test.py"])):
            checks = regression.selection(self.manifest + extra, [self.probe], [self.previous],
                                          allow_defer=True, changed=change)
            self.assertIn(self.setup, checks)
            self.assertIn(self.build, checks)
        failed = command("other.py", workspace="isolated")
        self.assertIn(self.setup, regression.selection(self.manifest + [failed], [self.probe], [failed],
                                                       allow_defer=True))

    def test_final_repair_uses_clean_probe_first_and_retains_all_remaining_tests(self):
        batch = acceptance.plan_batch(self.manifest, [self.probe], [self.previous], [], repairing=True)
        self.assertEqual(batch.focused, 2)
        self.assertEqual(batch.checks, [self.probe, self.previous, self.setup, self.build, self.browser])
        self.assertFalse(regression.matches(self.manifest, [dict(spec=i) for i in batch.checks[:2]]))
        self.assertTrue(regression.matches(self.manifest, [dict(spec=i) for i in batch.checks]))
        preserved = acceptance.plan_batch(self.manifest, [self.probe], [self.previous], [], repairing=True,
                                          preserve=True)
        self.assertEqual(self.manifest, preserved.checks)

    def test_named_zip_cannot_lose_its_producer_even_with_another_requested_build(self):
        unrelated = command("another.py", produces=["elsewhere.zip"])
        open_zip = command("app.py", kind="entry", package="release.zip", cwd="bin")
        original = [unrelated, self.build, command("other.py"), open_zip]
        batch = acceptance.plan_batch(original, [unrelated, open_zip], [open_zip], [], repairing=True)
        self.assertEqual(batch.checks[:batch.focused], [unrelated, self.build, open_zip])
        self.assertEqual(batch.checks[-1], original[2])
