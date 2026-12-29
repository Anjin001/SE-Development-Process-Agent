"""Offline integration fixtures. The runner, child, archive and (when enabled) Edge are real."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from se_agent.outcome import execution, launch_evidence, runner
from se_agent.outcome.evidence import missing_proof
from se_agent.outcome.protocol import file_sha256


class Packaging(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name).resolve()
        self.tree = self.path / "workspace"
        self.tree.mkdir()
        self.archive = self.tree / "release.zip"
        self.serial = 0
        self.spec = dict(kind="entry", argv=["python", "app.py"], package="release.zip", cwd="bin",
                         expect="ready:42")
        self.task = {"phase": "verification"}
        self.sha = "a" * 40

    def check(self, spec):
        self.serial += 1
        normalized = execution.normalize_checks(dict(checks=[spec]))[0]
        result = runner.run_check(self.tree, normalized, self.path / str(self.serial))
        return dict(result, tool="workbench", commit_sha=self.sha)

    def build(self, name="release.zip"):
        (self.tree / "build.py").write_text(
            'from zipfile import ZipFile\n'
            'with ZipFile("release.zip","w") as z:\n'
            ' z.writestr("bin/app.py", "print(\'ready:42\')")\n'
            ' z.writestr("bin/version.html", "<button onclick=\\"this.innerText=42\\">check</button>")\n'
            ' z.writestr("index.html", "<p>Not the tested entry</p>")\n', "utf8")
        result = self.check(dict(kind="test", argv=["python", "build.py"], produces=[name]))
        self.assertEqual("passed", result["status"], result["detail"])
        return result

    def test_runner_extracts_fresh_archive_and_records_both_hashes(self):
        built = self.build()
        (self.tree / "bin").mkdir()
        (self.tree / "bin" / "app.py").write_text("raise Exception('wrong workspace')", "utf8")
        measured = self.check(self.spec)
        self.assertEqual("passed", measured["status"], measured["detail"])
        self.assertEqual(file_sha256(self.archive), measured["launch"]["sha256"])
        self.assertEqual("bin/app.py", measured["launch"]["entry"])
        self.assertFalse(Path(measured["cwd"]).exists())
        self.assertFalse(missing_proof(self.task, {}, [built, measured], self.sha))
        pairs, problem = launch_evidence.index([built, measured], self.sha)
        self.assertFalse(problem)
        self.assertEqual(measured["check_id"], pairs["release.zip"][0]["check_id"])
        self.assertTrue(missing_proof(self.task, {}, [built, dict(measured, launch={})], self.sha))
        self.assertTrue(missing_proof(self.task, {}, [measured], self.sha))
        self.assertTrue(missing_proof(self.task, {}, [built, dict(measured, commit_sha="other")], self.sha))
        self.assertFalse(launch_evidence.index([built, dict(measured, tool="agent")], self.sha)[0])

    def test_swapping_archive_with_identical_entry_does_not_certify_the_delivery(self):
        built = self.build()
        with ZipFile(self.archive, "a") as z:
            z.writestr("new.dat", "different")
        launch = self.check(self.spec)
        self.assertEqual("passed", launch["status"], launch["detail"])
        self.assertIn("不一致", missing_proof(self.task, {}, [built, launch], self.sha))

    def test_missing_page_reports_only_unambiguous_zip_path_and_never_opens_it(self):
        spec = dict(kind="browser", package="release.zip", file="指南.html",
                    steps=[dict(action="contains", selector="body", value="guide")])
        for pages in (["文档/指南.html"], ["文档/指南.html", "其他/指南.html"]):
            with ZipFile(self.archive, "w") as z:
                for page in pages:
                    z.writestr(page, "<html><body>guide</body></html>")
            result = self.check(spec)
            self.assertEqual("failed", result["status"])
            self.assertNotIn("launch", result)
            self.assertIn("未找到包内实际入口", result["detail"])
            self.assertEqual(len(pages) == 1, "文档/指南.html" in result["detail"])

    def test_zip_preflight_before_launch_and_no_fallback_to_workspace(self):
        with ZipFile(self.archive, "w") as z:
            z.writestr("../bad.txt", "x")
            z.writestr("bin/app.py", "print('ready:42')")
        failed = self.check(self.spec)
        self.assertNotIn("launch", failed)
        self.assertNotEqual("passed", failed["status"])
        self.assertFalse((self.tree / "bad.txt").exists())
        with ZipFile(self.archive, "w") as z:
            z.writestr("index.html", "missing")
        failed = self.check(self.spec)
        self.assertIsNone(failed["exit_code"])
        self.assertNotIn("launch", failed)
        with self.assertRaises(ValueError):
            execution.normalize_checks(dict(checks=[dict(self.spec, package=["release.zip"])]))

    def test_mutated_entry_or_failed_assertion_is_not_a_proof(self):
        with ZipFile(self.archive, "w") as z:
            z.writestr("bin/app.py", "open(__file__,'w').close();print('ready:42')")
        changed = self.check(self.spec)
        self.assertEqual("failed", changed["status"])
        self.assertIn("改变了", changed["detail"])
        self.build()
        failed = self.check(dict(self.spec, expect="other"))
        self.assertEqual("failed", failed["status"])
        self.assertFalse(launch_evidence.index([failed], self.sha)[0])

    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires Playwright and a local browser")
    def test_edge_clicks_real_nested_html_in_zip(self):
        built = self.build()
        check = self.check(dict(kind="browser", file="bin/version.html", package="release.zip",
                                steps=[dict(action="click", selector="button"),
                                       dict(action="contains", selector="button", value="42")]))
        self.assertEqual("passed", check["status"], check["detail"])
        self.assertEqual(2, check["browser"]["steps_done"])
        self.assertEqual("bin/version.html", check["launch"]["entry"])
        self.assertFalse(missing_proof(self.task, dict(browser=True), [built, check], self.sha))
