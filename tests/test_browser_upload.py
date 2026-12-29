"""Browser file selection uses only pre-launch project samples."""
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from se_agent.outcome import runner
from se_agent.outcome.protocol import Blocked


def upload(*paths, **extra):
    return dict(action="upload", selector="input[type=file]", files=list(paths), **extra)


class BrowserUpload(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "project"
        self.root.mkdir()
        self.file = self.root / "a.txt"
        self.file.write_bytes(b"first")

    def test_only_ordinary_nonprivate_files_in_the_selected_working_directory(self):
        outer = self.root.parent / "outside.txt"
        outer.write_bytes(b"outside")
        os.link(outer, self.root / "linked")
        for path in ["../outside.txt", str(outer), ".git/config", "nested/.env",
                     ".se-local/upload.txt", "linked", "c:/tmp.txt", "a.txt:stream"]:
            with self.subTest(path=path), self.assertRaises(Blocked):
                runner._upload_samples(self.root, [upload(path)])
        with self.assertRaisesRegex(ValueError, "样本"), patch.object(runner, "process") as launch:
            runner.browser_check(self.root, dict(steps=[upload("missing")]), {}, None, None, None, {})
        launch.assert_not_called()

    def test_bad_shape_caught_before_launch_and_file_selection_never_counts_as_proof(self):
        for step in [upload(), upload("a.txt", dialog="yes"), dict(upload("a.txt"), files="a.txt"),
                     dict(upload("a.txt"), selector="")]:
            with self.subTest(step=step), self.assertRaises(runner.CommandDeclarationError):
                runner.validate_browser_specs([dict(kind="browser", steps=[step])])
        self.assertFalse(runner.observed_steps([upload("a.txt")]))

    def test_snapshot_is_in_memory_and_size_limit_applies_to_the_whole_scene(self):
        steps = [upload("a.txt")]
        samples = runner._upload_samples(self.root, steps)
        self.file.write_bytes(b"changed")
        self.assertEqual(samples["a.txt"], dict(name="a.txt", mimeType="text/plain", buffer=b"first"))
        with self.file.open("wb") as fp:
            fp.truncate(50 * 1024 * 1024)
        with self.assertRaisesRegex(ValueError, "50 MiB"):
            runner._upload_samples(self.root, steps)

    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires Playwright and a local browser")
    def test_real_browser_multiple_files_confirm_cancel_and_receipt(self):
        (self.root / "b.txt").write_text("second", encoding="utf8")
        (self.root / "index.html").write_text("""
            <input type=file multiple><output>empty</output>
            <script>
            const el = document.querySelector("output");
            document.querySelector("input").onchange = async e => {
              if (!confirm("Replace?")) { el.textContent = "cancelled"; return }
              const files = Array.from(e.target.files);
              el.textContent = (await Promise.all(files.map(f => f.text()))).join("/");
            };
            </script>""", encoding="utf8")
        spec = dict(kind="browser", file="index.html", expect_no_external=True, steps=[
            upload("a.txt", "b.txt", dialog="accept"),
            dict(action="contains", selector="output", value="first/second"),
            upload("b.txt", dialog="dismiss"),
            dict(action="contains", selector="output", value="cancelled"),
        ])
        check = runner.run_check(self.root, spec, self.root.parent / "results")
        self.assertEqual(check["status"], "passed", check.get("detail"))
        trace = check["browser"]
        self.assertEqual(trace["steps_done"], 4)
        self.assertEqual([t["step"] for t in trace["uploads"]], [1, 3])
        self.assertEqual(trace["uploads"][0]["files"][0], dict(
            name="a.txt", size=5, sha256=hashlib.sha256(b"first").hexdigest()))
        self.assertEqual(trace["blocked_requests"], 0)
