from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from se_agent.revalidation import reusable_outputs
from se_agent.worktree import WorktreeAdapter


class RevalidateSourceTest(unittest.TestCase):
    def test_docs_and_tests_on_a_fresh_checkout(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            workspace = WorktreeAdapter(repo)
            workspace.path = repo
            def git(*args):
                return subprocess.run(
                    ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", *args],
                    cwd=repo, capture_output=True, check=True, text=True).stdout.strip()
            git("init")
            (repo / "app.py").write_text("version = 1\n", encoding="utf-8", newline="\n")
            git("add", "app.py")
            git("commit", "-m", "base")
            checkout = git("rev-parse", "HEAD")
            (repo / "tests").mkdir()
            (repo / "tests/test_app.py").write_text("import unittest\n", encoding="utf-8", newline="\n")
            (repo / "build.md").write_text("Run the build.\n", encoding="utf-8", newline="\n")
            git("add", ".")
            git("commit", "-m", "sources")
            submitted = git("rev-parse", "HEAD")
            git("checkout", "--detach", checkout)
            def candidate(path):
                return {"task": {"review_required": True, "write_paths": [path], "phase": "verification",
                        "outputs": [{"id": "out", "path": path, "kind": "git_commit"}]},
                        "revalidate_source": {"checkout": checkout, "was_approved": True,
                                              "commits": {"out": submitted}}}
            docs = candidate("build.md")
            self.assertEqual(reusable_outputs(workspace, docs, lambda *_: None), {"out": "Run the build.\n"})
            (repo / "app.py").write_text("version = 2\n", encoding="utf-8", newline="\n")
            git("add", "app.py")
            git("commit", "-m", "fixed upstream")
            self.assertIsNone(reusable_outputs(workspace, docs, lambda *_: None))
            self.assertEqual(docs["rework_files"]["build.md"], "Run the build.\n")
            tests = candidate("tests/test_app.py")
            with patch("se_agent.revalidation.os") as config:
                config.environ = {}
                self.assertIsNone(reusable_outputs(workspace, tests, lambda *_: None))
                config.environ["SE_AGENT_TEST_IMAGE"] = "installed"
                self.assertEqual(reusable_outputs(workspace, tests, lambda *_: None), {"out":"import unittest\n"})
                (repo / "tests").mkdir()
                (repo / "tests/test_app.py").write_text("upstream_changed = True\n", encoding="utf-8", newline="\n")
                git("add", "tests/test_app.py")
                git("commit", "-m", "upstream owns changed test")
                self.assertIsNone(reusable_outputs(workspace, tests, lambda *_: None))
