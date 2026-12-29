"""Repairs may change an agreed sequence, but must not silently change the input under test."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from se_agent.outcome import assertions, desktop_support, execution
from se_agent.outcome.protocol import Blocked, file_sha256
from se_agent.outcome.supplements import RestoredFiles


class Recheck(unittest.TestCase):
    def test_partial_replacement_is_detected_before_mutating(self):
        prep = dict(kind="setup", argv=["installer"])
        old = dict(kind="test", argv=["old"])
        bad = dict(kind="entry", argv=["bad"])
        original = [prep, old, bad]
        new = [dict(kind="test", argv=["new"], produces=["dist/file"])]
        menu = assertions.change_choices(original, [bad])
        ids = [menu[0]["setup_id"], menu[1]["change_id"]]
        self.assertEqual(execution.normalize_checks(dict(checks=menu)), original)
        for change in ([{"change_id": ids}], {"change_id": ids}, [{"also_replace": ids}],
                       {"reason": "old", "also_replace": [ids[0], "c" * 32]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                assertions.change_targets(change, original, [bad], new, {})
        proposed = dict(also_replace=ids, reason="same scope, same artifacts")
        with self.assertRaises(ValueError):
            assertions.change_targets(proposed, original, [bad], [bad], {})
        items = assertions.change_targets(proposed, original, [bad], new, {})
        self.assertEqual(assertions.replaced(original, items), original)
        prior = dict(required=new, test_revisions=[dict(previous=items, explanation_source="test_change")])
        self.assertEqual(execution._resume_checks(original, prior)[0], new)
        self.assertNotIn("change_id", old)
        self.assertNotIn("setup_id", prep)

    def test_restore_and_rebuild_are_not_the_same_input(self):
        restore = dict(kind="setup", argv=["prepare", ".se-local/evidence/example.zip"])
        producer = dict(kind="test", argv=["build"], produces=["file.zip", "extra.dat"])
        other = dict(kind="test", argv=["read", "file.zip"])
        bound = RestoredFiles([restore, producer, other])
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"extra.dat").write_bytes(b"previous")
            pending = bound.before(root, restore)
            target = root/"file.zip"
            target.write_bytes(b"tested")
            self.assertEqual(bound.after(root, pending), {"file.zip": file_sha256(target)})
            self.assertEqual(bound.before(root, other), ())
            with self.assertRaisesRegex(Blocked, "覆盖"):
                bound.before(root, producer)
            self.assertEqual(target.read_bytes(), b"tested")
            target.write_bytes(b"different")
            with self.assertRaisesRegex(Blocked, "变化"):
                bound.after(root, ())
            with self.assertRaises(Blocked):
                bound.before(root, other)
            target.unlink()
            with self.assertRaises(Blocked):
                bound.verify(root)
            self.assertEqual(RestoredFiles([producer]).before(root, producer), ())

    def test_focused_shared_replacement_preserves_current_writer_before_launch(self):
        run = dict(kind="entry", argv=["open", "dist"], workspace="shared")
        restore = dict(kind="test", argv=["verify"], produces=["dist/app.zip"], workspace="shared")
        history = [run, restore]
        self.assertEqual(execution.regression_checks([restore, run], history, preserve=True), history)
        batch = execution.regression_checks([restore, run], history, priority=[run], preserve=True,
                                            current_order=True)
        self.assertEqual(batch, [restore, run])
        self.assertEqual(history, [run, restore])

    def test_desktop_control_is_fresh_for_each_failed_command(self):
        failed = dict(status="failed", execution="windows-isolated-desktop", failure_stage="command",
                      spec=dict(kind="entry", desktop="isolated"))
        report = dict(ok=False, detail="busy", results=dict(view="0x800700AA"))
        with patch.object(desktop_support.sys, "platform", "win32"), \
             patch.object(desktop_support, "measure", side_effect=[report, dict(ok=True)]) as measure:
            one, two = failed.copy(), failed.copy()
            desktop_support.explain(one, {}, probe=True)
            desktop_support.explain(two, {}, probe=True)
        self.assertEqual(measure.call_count, 2)
        self.assertTrue(one["environment_probed"])
        self.assertNotIn("environment_controls", two)
        self.assertEqual(two["status"], "failed")

    def test_offline_result_is_bound_and_does_not_pass_project(self):
        sample = json.dumps(dict(marker="r", resources="0x8007000E", forms="0x8007000E"))
        report = desktop_support.describe(sample, "r", offline=True)
        with self.assertRaises(ValueError):
            desktop_support.describe(sample, "another", offline=True)
        with self.assertRaises(ValueError):
            desktop_support.describe(sample, "r")
        failed = dict(status="failed", execution="windows-isolated-desktop", failure_stage="command",
                      spec=dict(kind="entry", desktop="isolated", network="offline"))
        desktop_support.explain(failed, {"desktop_runtime":report})
        self.assertNotIn("environment_note", failed)
        desktop_support.explain(failed, {"offline_desktop_runtime":report})
        self.assertEqual(failed["status"], "failed")
        self.assertIn("0x8007000E", failed["environment_note"])
        self.assertIn("离线", failed["environment_note"])
        self.assertEqual(failed["environment_controls"], report["results"])
