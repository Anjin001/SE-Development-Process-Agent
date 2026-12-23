"""The evaluator must measure the committed delivery, including missing evidence."""
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from eval import paired, runner


class EvaluationReceipt(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.case = self.root / "eval/cases/fixture"
        (self.case / "hidden_tests").mkdir(parents=True)
        self.definition = dict(id="fixture", hidden_tests=["hidden_tests/inspect_result.py"],
                               expected=dict(files=["root.txt"], forbidden=["web/"]))
        (self.case / "case.json").write_text(json.dumps(self.definition))
        (self.case / "requirement.md").write_text("input")
        (self.case / "hidden_tests/inspect_result.py").write_text(
            "import os\nfrom pathlib import Path\n"
            "root=Path(os.environ['CASE_WORKSPACE'])\n"
            "assert (root / 'root.txt').read_text() == 'OK'\n"
            "assert 'SE_AGENT_API_KEY' not in os.environ\n"
            "(root / 'web').mkdir(exist_ok=True)\n"
        )

    def run_fake(self, swapped=False, missing=False):
        def submit(base, method, path, payload):
            # No network or project generation. The test supplies a local receipt.
            self.assertEqual(method, "POST")
            self.output = Path(payload["settings"]["delivery_directory"])
            return {"id": "job"}

        def wait(*args):
            archive = self.output / "source.zip"
            with ZipFile(archive, "w") as z:
                z.writestr("docs/index.html", "Not the root")
                z.writestr("root.txt", "OK")
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            self.output.joinpath("receipt.txt").touch()
            if missing:
                archive.unlink()
            elif swapped:
                with ZipFile(archive, "a") as z:
                    z.writestr("extra.txt", "changed")
            return dict(status="completed", resource_usage={"calls": 8}, delivery={
                "release_directory": str(self.output), "hashes": {"source.zip":digest}}), 1.2

        file = self.root / "result.json"
        with patch.object(runner, "ROOT", self.root), patch.object(runner, "request", submit), \
                patch.object(runner, "wait_for_job", wait), patch.dict(os.environ, SE_AGENT_API_KEY="dummy"), \
                patch.object(runner.sys, "argv", ["runner", "--case", "fixture", "--report", str(file)]):
            code = runner.main()
        self.assertFalse(self.output.exists())
        return code, json.loads(file.read_text())

    def test_nested_page_cannot_hide_the_root_and_generated_outputs_do_not_change_scope(self):
        code, result = self.run_fake()
        self.assertEqual(code, 0, result["checks"])
        self.assertTrue(result["metrics"]["hidden_tests_passed"])
        self.assertFalse(result["metrics"]["scope_violation"])
        self.assertEqual(paired.delivery_costs([result])["qualified_deliveries"], 1)

    def test_declared_but_absent_observer_is_not_an_empty_success(self):
        self.definition["hidden_tests"].append("hidden_tests/missing.py")
        (self.case / "case.json").write_text(json.dumps(self.definition))
        code, result = self.run_fake()
        self.assertNotEqual(code, 0)
        self.assertEqual([c["status"] for c in result["checks"]], ["passed", "unobserved"])
        self.assertEqual(paired.delivery_costs([result])["qualified_deliveries"], 0)

    def test_swapped_source_cannot_run_the_hidden_observer(self):
        with patch.object(runner, "run_checks") as check:
            code, result = self.run_fake(swapped=True)
        check.assert_not_called()
        self.assertNotEqual(code, 0)
        self.assertEqual(result["checks"][0]["status"], "unobserved")

    def test_missing_archive_cannot_fall_back_to_the_release_folder(self):
        with patch.object(runner, "run_checks") as check:
            code, result = self.run_fake(missing=True)
        check.assert_not_called()
        self.assertNotEqual(code, 0)
        self.assertEqual(paired.delivery_costs([result])["qualified_deliveries"], 0)
