"""Executor contract tests using a fake CLI process."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from v2.domain.models import OutputSpec, TaskContract
from v2.runtime.base import ExecutionContext
from v2.runtime.claude_code import ClaudeCodeExecutor


def git_repo(root: Path) -> str:
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "eval@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "eval"], cwd=root, check=True)
    (root / "README.md").write_text("seed\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(["git", "commit", "-m", "seed"], cwd=root, check=True, capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True,
                          capture_output=True, text=True).stdout.strip()


def task(paths: list[str]) -> TaskContract:
    return TaskContract(
        id="T1",
        title="写文件",
        phase="development",
        role="develop",
        write_paths=paths,
        outputs=[OutputSpec(id="OUT-01", path=paths[0])],
        completion_condition="产物存在",
    )


class ClaudeCodeExecutorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.base = git_repo(self.root)
        self.script_temp = tempfile.TemporaryDirectory()
        self.script_root = Path(self.script_temp.name)

    def tearDown(self):
        self.script_temp.cleanup()
        self.temp.cleanup()

    def script(self, body: str) -> Path:
        path = self.script_root / "fake_agent.py"
        path.write_text(body, encoding="utf-8")
        return path

    def test_success(self):
        script = self.script(
            "from pathlib import Path\n"
            "Path('index.html').write_text('Hello Todo', encoding='utf-8')\n"
        )
        result = ClaudeCodeExecutor([sys.executable, str(script)]).execute(
            task(["index.html"]),
            ExecutionContext(worktree=self.root, base_commit=self.base),
        )
        self.assertTrue(result.ok, result.stderr)
        self.assertEqual(result.status, "succeeded")
        self.assertIn("index.html", result.changed_paths)
        self.assertEqual(result.scope_violations, [])

    def test_scope_violation(self):
        script = self.script(
            "from pathlib import Path\n"
            "Path('index.html').write_text('ok', encoding='utf-8')\n"
            "Path('bad.txt').write_text('bad', encoding='utf-8')\n"
        )
        result = ClaudeCodeExecutor([sys.executable, str(script)]).execute(
            task(["index.html"]),
            ExecutionContext(worktree=self.root, base_commit=self.base),
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "SCOPE_VIOLATION")
        self.assertIn("bad.txt", result.scope_violations)

    def test_missing_output(self):
        script = self.script("print('done')\n")
        result = ClaudeCodeExecutor([sys.executable, str(script)]).execute(
            task(["index.html"]),
            ExecutionContext(worktree=self.root, base_commit=self.base),
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "MISSING_OUTPUT")
        self.assertEqual(result.missing_outputs, ["index.html"])

    def test_timeout(self):
        script = self.script("import time\ntime.sleep(10)\n")
        started = time.time()
        result = ClaudeCodeExecutor([sys.executable, str(script)]).execute(
            task(["index.html"]),
            ExecutionContext(worktree=self.root, base_commit=self.base, timeout_seconds=1),
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "TIMEOUT")
        self.assertLess(time.time() - started, 8)


if __name__ == "__main__":
    unittest.main()
