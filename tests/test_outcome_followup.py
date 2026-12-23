"""Retries, relaunches, and uncertain requests are different operator outcomes."""

from pathlib import Path
import tempfile
import unittest

from se_agent.contracts import InvalidReference, InvalidState
from se_agent.outcome.followup import claim
from se_agent.store import Store


class RequestReceipts(unittest.TestCase):
    def test_same_id_is_scoped_to_run_and_signature_then_survives_relaunch(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "library.db"
            args = ("RUN-01", "local", "coordinate", ["question", "T1"])
            with Store(path) as store:
                with claim(store.board, *args) as accepted:
                    self.assertTrue(accepted)
                    with claim(store.board, *args) as repeated:
                        self.assertFalse(repeated)
                    with self.assertRaises(InvalidReference):
                        with claim(store.board, *args[:3], ["changed"]):
                            self.fail("must not execute a different command")
            with Store(path) as store:
                with claim(store.board, *args) as again:
                    self.assertFalse(again)
                with claim(store.board, "RUN-02", *args[1:]) as new_run:
                    self.assertTrue(new_run)

    def test_missing_external_receipt_after_restart_does_not_replay(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "library.db"
            args = ("RUN-01", "interrupt", "continue", ["resume"])
            with Store(path) as store, self.assertRaises(OSError):
                with claim(store.board, *args) as ok:
                    self.assertTrue(ok)
                    raise OSError("external call disconnected")
            with Store(path) as store:
                with self.assertRaisesRegex(InvalidState, "结果不明"):
                    with claim(store.board, *args):
                        self.fail("no implicit retries")
                with claim(store.board, "RUN-01", "after-review", "continue", args[-1]) as new:
                    self.assertTrue(new)
