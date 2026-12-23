"""Use a real archive, a process and a held-out observer. No model or network access."""

import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile
from contextlib import closing

from eval import paired, released, runner


def sha(value):
    return hashlib.sha256(value).hexdigest()


class ProductObservation(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "hidden_tests").mkdir()
        self.observer = self.root / "hidden_tests/read.py"
        self.observer.write_text(
            "from pathlib import Path\nimport os\n"
            "root=Path(os.environ['CASE_WORKSPACE'])\n"
            "assert Path(os.environ['CASE_ENTRY'])==root/'build/tool.py'\n"
            "assert Path(os.environ['CASE_STDOUT']).read_text().strip()=='7,9,12'\n"
            "assert not (root/'source.zip').exists()\n"
        )
        self.release = self.root / "delivery"
        self.release.mkdir()
        self.key = "result-3-1-pkg.zip"
        self.file = self.release / self.key
        self.script = b"from pathlib import Path\nprint(Path('build/table').read_text())\n"
        self.definition = dict(product=dict(package="pkg.zip", entry="build/tool.py",
                                            command=["{python}", "{entry}"], checks=["hidden_tests/read.py"]))
        self.pack()

    def pack(self, contents="7,9,12"):
        with ZipFile(self.file, "w") as z:
            z.writestr("build/tool.py", self.script)
            z.writestr("build/table", contents)
        digest = sha(self.file.read_bytes())
        launch = dict(entry="build/tool.py", entry_sha256=sha(self.script), archive=True,
                      commit="c01", product="pkg.zip", check_id="proof", sha256=digest)
        self.receipt = dict(release_id="delivery-id", git_commit="c01", hashes={self.key: digest},
                            products={self.key: "pkg.zip"}, result_meta={
                                self.key: dict(kind="product", sha256=digest, launches=[launch])})

    def observe(self, calls=3, total=0, label=None):
        final = dict(run_id="RUN-01", resource_usage=dict(calls=calls), operator_activity=dict(
            complete=total is not None, total=total, kinds={"note": total} if total else {},
            human_edits=0, human_approvals=0, product_changes=0))
        report = dict(delivery=self.receipt, checks=[dict(status="passed")], elapsed_seconds=5,
                      held_out_label=label, metrics=dict(**runner.observed_metrics(final),
                      release=True, hidden_tests_passed=True, scope_violation=False))
        runner.check_product(report, self.definition, self.root, self.release)
        return report

    def test_same_executable_changed_assets_and_a_new_unseen_input(self):
        first = self.observe(label="ready")
        self.assertTrue(first["metrics"]["qualified_product"], first)
        self.assertTrue(paired.observed_product(first))
        old = self.receipt
        self.pack("7,9")
        bad = self.observe(label="defect")
        self.assertFalse(paired.observed_product(bad))
        self.assertEqual(bad["product"]["status"], "failed")
        self.receipt = old
        with patch("eval.product.subprocess.Popen") as start:
            swapped = self.observe(label="unobserved")
        start.assert_not_called()
        self.assertEqual(swapped["product"]["status"], "unobserved")
        self.assertFalse(swapped["metrics"]["qualified_product"])
        stats = paired.delivery_costs([first, bad, swapped])
        self.assertEqual(stats["qualified_deliveries"], 1)
        self.assertEqual(stats["quality"]["missed"], [0, 1])
        self.assertEqual(stats["quality"]["untested_pass"], [0, 1])
        self.assertEqual(stats["product_costs"]["per_delivery"]["calls"], 9)

    def test_missing_check_or_changed_entry_must_not_run(self):
        self.observer.unlink()
        with patch("eval.product.subprocess.Popen") as start:
            result = self.observe()
            self.assertIn("missing", result["product"]["error"])
            self.receipt["result_meta"][self.key]["launches"][0]["entry_sha256"] = "changed"
            mismatch = self.observe()
            self.assertIn("different", mismatch["product"]["error"])
        start.assert_not_called()
        self.assertIsNone(paired.delivery_costs([result])["product_costs"]["per_delivery"]["calls"])

    def test_unattended_denominator_includes_failed_and_unknown_runs(self):
        reports = [self.observe(total=v) for v in (0, 1, None, 0)]
        self.assertIsNone(reports[2]["metrics"]["unattended_delivery"])
        stats = paired.delivery_costs(reports)
        self.assertEqual(stats["confirmed_rounds"], 4)
        self.assertEqual(stats["unattended"], dict(deliveries=2, rate=0.5, changed=0, assisted=1, unknown=1))
        self.assertIsNone(stats["product_costs"]["total"]["interventions"])
        self.assertIsNone(stats["quality"]["missed"])
        reports[-1]["metrics"]["release"] = False
        stats = paired.delivery_costs(reports)
        self.assertEqual(stats["unattended"]["rate"], 0.25)
        self.assertEqual(stats["product_costs"]["per_delivery"]["calls"], 4)
        reused = dict(reports[0], job_id="job")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            paired.delivery_costs([reused, reused])
        self.assertIsNone(paired.delivery_costs([])["unattended"]["rate"])

    def test_historical_claim_or_replaced_receipt_cannot_establish_delivery(self):
        report = self.observe()
        report["product"]["commit"] = "old"
        self.assertFalse(paired.observed_product(report))
        report["product"]["commit"] = "c01"
        report["delivery"]["hashes"][self.key] = "replaced"
        self.assertFalse(paired.observed_product(report))
        del report["product"]
        self.assertEqual(paired.delivery_costs([report])["qualified_deliveries"], 0)

    def test_archived_release_uses_only_that_jobs_files_and_keeps_unknown_history(self):
        with ZipFile(self.release / "source.zip", "w") as z:
            z.writestr("app.py", self.script)
        self.receipt.update(run_id="r", project_id="p", release_directory=str(self.release))
        self.receipt["hashes"]["source.zip"] = sha((self.release / "source.zip").read_bytes())
        job = dict(id="j", project_id="p", run_id="r", created=10, activity_at=40, status="completed",
                   delivery=self.receipt)
        db = self.root / "snapshot.db"
        with closing(sqlite3.connect(db)) as conn:
            conn.executescript("CREATE TABLE steward_jobs(id,payload);"
                               "CREATE TABLE outcome_runs(run,settings,calls,seconds);")
            conn.execute("INSERT INTO steward_jobs VALUES('j',?)", (json.dumps(job),))
            conn.execute("INSERT INTO outcome_runs VALUES('r',?,4,10)", (json.dumps(dict(job="j")),))
            conn.commit()
        (self.root / "hidden_tests/check_source.py").write_text(
            "import os, pathlib\nassert (pathlib.Path(os.environ['CASE_WORKSPACE'])/'app.py').is_file()\n")
        case = dict(self.definition, checks=["hidden_tests/check_source.py"])
        (self.root / "case.json").write_text(json.dumps(case))
        before = sha(db.read_bytes())
        report = released.observe(db, "j", self.root, self.release)
        self.assertEqual(sha(db.read_bytes()), before)
        self.assertTrue(report["metrics"]["qualified_product"])
        self.assertEqual(report["elapsed_seconds"], 30)
        self.assertEqual(paired.delivery_costs([report])["unattended"]["unknown"], 1)
        with self.assertRaisesRegex(ValueError, "job not found"):
            released.observe(db, "other", self.root, self.release)
        wrong = released.observe(db, "j", self.root, self.root / "other")
        self.assertFalse(wrong["metrics"]["qualified_product"])
