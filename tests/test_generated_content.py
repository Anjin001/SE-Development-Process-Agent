import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from se_agent.worker import OutputContentError, checked_content, package_lock_content


class GeneratedContentTest(unittest.TestCase):
    def test_strips_trailing_output_sentinel(self):
        body = checked_content("const a = 1;\n</output>\n", "src/a.js", "git_commit")
        self.assertNotIn("</output>", body)
        self.assertIn("const a = 1;", body)

    def test_extracts_fenced_block_and_drops_prose(self):
        body = checked_content("说明文字\n\n```js\nconst a = 1;\n```\n", "src/a.js", "git_commit")
        self.assertEqual(body.strip(), "const a = 1;")

    def test_strips_dsml_token(self):
        body = checked_content("const a = 1;\n</｜｜DSML｜｜ parameter>\n", "src/a.js", "git_commit")
        self.assertNotIn("DSML", body)
        self.assertIn("const a = 1;", body)

    def test_package_lock_uses_npm(self):
        def fake_run(args, cwd=None, **kwargs):
            Path(cwd, "package-lock.json").write_text(
                '{"name":"x","lockfileVersion":3}', encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch("se_agent.worker.shutil.which", return_value="npm.cmd"), \
             patch("se_agent.worker.subprocess.run", side_effect=fake_run):
            body = package_lock_content('{"name":"x"}')
        self.assertIn("lockfileVersion", body)

    def test_package_lock_requires_npm(self):
        with patch("se_agent.worker.shutil.which", return_value=None):
            with self.assertRaises(OutputContentError):
                package_lock_content('{"name":"x"}')


if __name__ == "__main__":
    unittest.main()
