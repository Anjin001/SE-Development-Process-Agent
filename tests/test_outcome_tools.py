"""Local executables only. The CLI double has no subprocess transport."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from se_agent.outcome.capabilities import probe
from se_agent.outcome.protocol import Blocked, project_path, redact, stable_problem
from se_agent.outcome.runner import run_check


class ProbeCLI:
    execution_backend = "simulated"

    def run(self, prompt, *, workdir, mode):
        text = (Path(workdir) / "input.txt").read_text()
        (Path(workdir) / "answer.txt").write_text(text)
        return text


class ToolChecks(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.src = self.root / "src"
        self.src.mkdir()

    def test_real_files_and_command(self):
        cli = ProbeCLI()
        result = probe(cli, browser=False)
        self.assertTrue(all(result[k] for k in ["login", "read", "write", "terminal", "ready"]))
        self.assertIsNone(result["browser"])
        cli.run = lambda *a, **k: "ok"
        self.assertFalse(probe(cli, refresh=True, browser=False)["ready"])

    def test_incomplete_file_probe_explains_the_failure_without_echoing_the_marker(self):
        cli = ProbeCLI()
        markers = []

        def cannot_write(prompt, *, workdir, mode):
            markers.append((Path(workdir) / "input.txt").read_text())
            return "无法创建项目进程\n" + markers[-1]

        cli.run = cannot_write
        result = probe(cli, browser=False)
        self.assertFalse(result["ready"])
        self.assertTrue(result["read"])
        self.assertFalse(result["write"])
        self.assertIn("无法创建项目进程", result["error"])
        self.assertIn("answer.txt", result["error"])
        self.assertNotIn(markers[0], result["error"])

    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "local browser")
    def test_browser(self):
        result = probe(ProbeCLI())
        self.assertTrue(result["browser"], result)
        (self.src / "index.html").write_text('<button onclick="this.textContent=123">start</button>')
        spec = dict(
            kind="browser",
            steps=[
                dict(action="click", selector="button"),
                dict(action="contains", selector="button", value="123"),
            ],
        )
        check = run_check(self.src, spec, self.root / "proof")
        self.assertEqual("passed", check["status"], check)
        self.assertTrue((self.root / "proof" / "screen.png").is_file())

    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "local browser")
    def test_ambiguous_browser_action_reports_count_without_guessing_or_replaying_data(self):
        from se_agent.outcome import runtime_notes
        from se_agent.studio.history import explain

        page = self.src / "index.html"
        page.write_text('<main><button>private-one</button><button>private-two</button></main>', encoding="utf8")
        spec = dict(kind="browser", file="index.html", steps=[
            dict(action="visible", selector="main"),
            dict(action="click", selector="main button"),
            dict(action="contains", selector="main", value="private-one"),
        ])
        result = run_check(self.src, spec, self.root / "ambiguous")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["browser"]["matches_on_failure"], 2)
        self.assertEqual(result["browser"]["steps_done"], 1)
        self.assertIn("2 个元素", result["hint"])
        self.assertIn("第 2 步", explain(result, result["detail"])["actual"])
        notes = runtime_notes.update([], "T1", [result], [])
        brief = str(runtime_notes.briefing(notes))
        self.assertIn("2 个元素", brief)
        self.assertNotIn("private-one", brief)
        self.assertNotIn("main button", brief)
        self.assertFalse(runtime_notes.locator_hint({"matches_on_failure": 1}))
        page.write_text('<main><button>private-one</button></main>', encoding="utf8")
        cleared = run_check(self.src, spec, self.root / "unique")
        self.assertEqual(cleared["status"], "passed")
        self.assertFalse(runtime_notes.update(notes, "T2", [], [cleared]))

    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "local browser")
    def test_hidden_form_value_does_not_become_visible_or_leak_into_repair_notes(self):
        from se_agent.outcome import runtime_notes

        (self.src / "index.html").write_text(
            '<form><input type="hidden" value="private-data"><button>Ready</button></form>', encoding="utf8"
        )
        spec = dict(kind="browser", file="index.html", steps=[
            dict(action="visible", selector="form input"),
        ])
        result = run_check(self.src, spec, self.root / "hidden")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["browser"]["steps_done"], 0)
        self.assertIn("隐藏表单字段", result["hint"])
        brief = str(runtime_notes.briefing(runtime_notes.update([], "T1", [result], [])))
        self.assertIn("隐藏表单字段", brief)
        self.assertNotIn("private-data", brief)
        self.assertNotIn("form input", brief)
        spec["steps"] = [dict(action="visible", selector="form:has(input[value='private-data']) button")]
        fixed = run_check(self.src, spec, self.root / "visible")
        self.assertEqual(fixed["status"], "passed", fixed["detail"])
        self.assertNotIn("hidden_input_on_failure", fixed["browser"])

    def test_empty_tests_and_timeouts_are_not_passes(self):
        for i, code in enumerate(["print('Ran 0 tests in 0.01s')", "import time; time.sleep(12)"]):
            (self.src / "program").write_text(code)
            check = run_check(self.src, ["python", "program"], self.root / str(i), timeout=1)
            self.assertEqual("failed", check["status"])

    def test_isolation(self):
        for path in ["../x", "c:/x", ".git/config", ".env.local", "id_rsa", "a/../../other"]:
            with self.assertRaises(Blocked):
                project_path(self.src, path)
        with self.assertRaises(Blocked):
            run_check(self.src, ["python", "../a.py"], self.root / "bad")
        self.assertNotIn("abcd", redact("Authorization: Bearer abcd"))
        self.assertEqual(stable_problem("duration_ms: 4.03"), stable_problem("duration_ms: 7.2"))
        self.assertEqual(
            stable_problem(r"tmp\se-agent-inspect-abc\source\check: x!=y"),
            stable_problem(r"tmp\se-agent-inspect-9z7\source\check: x!=y"),
        )
        self.assertNotEqual(
            stable_problem("AssertionError: 1 != 2"), stable_problem("AssertionError: 3 != 4")
        )

    def test_partial_output_and_old_file_are_not_generation_proof(self):
        work = self.src / "service"
        work.mkdir()
        (self.src / "stale.txt").write_text("old")
        (work / "test.py").write_text("import time\nprint('running')\ntime.sleep(1.6)\n")
        updates = []
        check = run_check(
            self.src,
            dict(cwd="service", argv=["python", "test.py"], produces=["stale.txt"]),
            self.root / "report",
            updates.append,
        )
        self.assertTrue(any("running" in item for item in updates))
        self.assertEqual("failed", check["status"])
        self.assertIn("未更新", check["detail"])
        with self.assertRaises(Blocked):
            run_check(self.src, dict(cwd="../", argv=["python", "test.py"]), self.root / "bad")

    def test_repair_can_save_a_staged_directory_deletion_and_further_edits(self):
        from se_agent.outcome.branches import Branch, changed, git

        git(self.src, "init", "-q")
        (self.src / "removed").mkdir()
        for name in ("removed/one", "removed/two", "recreated", "extra", "app"):
            (self.src / name).write_bytes(b"before")
        git(self.src, "add", "-A")
        git(self.src, "commit", "-qm", "base")
        branch = Branch(self.src, dict(base_commit=git(self.src, "rev-parse", "HEAD"), run_id="run",
                                      task={"id": "later"}, attempt_id="later.1", inputs=[]))
        branch.init()
        branch.merge(None)
        root = branch.path
        for name in ("removed/one", "removed/two", "recreated"):
            (root / name).unlink()
        git(root, "add", "-A", "--", "removed", "recreated")
        (root / "recreated").write_bytes(b"restored")
        (root / "extra").unlink()
        (root / "app").write_bytes(b"after")
        (root / "new").write_bytes(b"added")
        sha, paths = branch.save("save repaired candidate")
        self.assertEqual(["app", "extra", "new", "recreated", "removed/one", "removed/two"], paths)
        self.assertEqual("restored", git(root, "show", sha + ":recreated"))
        self.assertEqual("after", git(root, "show", sha + ":app"))
        self.assertEqual([], changed(root, sha))
        self.assertTrue((self.src / "removed" / "one").is_file())

    def test_historical_base_is_not_replaced_by_current_tip(self):
        from se_agent.outcome.branches import Branch, git

        git(self.src, "init", "-q")
        data = self.src / "example"
        data.write_text("selected")
        git(self.src, "add", "example")
        git(self.src, "commit", "-qm", "first version")
        selected = git(self.src, "rev-parse", "HEAD")
        data.write_text("newer")
        git(self.src, "commit", "-qam", "unrelated edit")
        newer = git(self.src, "rev-parse", "HEAD")
        branch = Branch(
            self.src,
            dict(
                base_commit=selected,
                run_id="RUN-01",
                task={"id": "T1"},
                attempt_id="T1.1",
                inputs=[],
            ),
        )
        branch.init()
        self.assertEqual(selected, branch.head())
        self.assertEqual("selected", (branch.path / "example").read_text())
        self.assertEqual("newer", data.read_text())
        self.assertNotEqual(git(branch.path, "cat-file", "-e", newer, check=False).returncode, 0)
        self.assertFalse((branch.path / ".git/objects/info/alternates").exists())

    def test_private_copy_imports_each_pinned_tip_without_a_remote_or_shared_objects(self):
        from concurrent.futures import ThreadPoolExecutor
        from se_agent.outcome.branches import Branch, git

        git(self.src, "init", "-q")
        (self.src / "input.txt").write_text("base")
        git(self.src, "add", ".")
        git(self.src, "commit", "-qm", "base")
        base = git(self.src, "rev-parse", "HEAD")
        tips = []
        for name in ("left", "right"):
            git(self.src, "checkout", "-qb", name, base)
            (self.src / name).write_text(name)
            git(self.src, "add", "--", name)
            git(self.src, "commit", "-qm", name)
            tips.append(dict(commit_sha=git(self.src, "rev-parse", "HEAD")))

        def materialize(n):
            branch = Branch(self.src, dict(base_commit=base, run_id="RUN-01",
                            task={"id": "T3"}, attempt_id=f"T3.{n}", inputs=tips))
            branch.init()
            branch.merge(self.fail)
            self.assertEqual(git(branch.path, "remote"), "")
            self.assertFalse((branch.path / ".git/objects/info/alternates").exists())
            for name in ("left", "right"):
                self.assertEqual((branch.path / name).read_text(), name)
            git(branch.path, "fsck", "--no-dangling")
            return branch.path

        with ThreadPoolExecutor(max_workers=3) as pool:
            paths = list(pool.map(materialize, range(3)))
        self.assertEqual(len(set(paths)), 3)
        self.assertFalse((self.src / "left").exists())

    def _three_inputs(self):
        from se_agent.outcome.branches import Branch, git

        git(self.src, "init", "-q")
        (self.src / "common").write_text("base\n", newline="\n")
        (self.src / "config").write_text("base\n", newline="\n")
        git(self.src, "add", ".")
        git(self.src, "commit", "-qm", "base")
        base = git(self.src, "rev-parse", "HEAD")
        inputs = []
        for ref in ("first", "second", "last"):
            git(self.src, "checkout", "-qb", ref, base)
            if ref == "last":
                (self.src / "config").write_text("updated\n", newline="\n")
                (self.src / "added").write_text("incoming\n", newline="\n")
            else:
                (self.src / "common").write_text(ref + "\n")
            git(self.src, "add", "-A")
            git(self.src, "commit", "-qm", ref)
            inputs.append(dict(commit_sha=git(self.src, "rev-parse", "HEAD")))
        branch = Branch(self.src, dict(base_commit=base, run_id="RUN-01",
                        task={"id": "T4"}, attempt_id="T4.1", inputs=inputs))
        branch.init()
        return branch

    def test_resolved_files_overlapping_a_later_input_are_not_left_dirty(self):
        from se_agent.outcome.branches import git

        branch = self._three_inputs()
        calls = []

        def resolve(paths):
            calls.append(paths)
            if paths == ["common"]:
                (branch.path / "common").write_text("both\n", newline="\n")
                (branch.path / "config").write_text("updated\n", newline="\n")
                (branch.path / "added").write_text("local\n", newline="\n")
                (branch.path / "unrelated").write_text("later work\n", newline="\n")
                (branch.path / ".se-local").mkdir()
                (branch.path / ".se-local" / "scratch").write_text("sandbox\n", newline="\n")
            else:
                self.assertEqual(paths, ["added"])
                self.assertEqual(git(branch.path, "show", ":2:added"), "local")
                self.assertEqual(git(branch.path, "show", ":3:added"), "incoming")
                (branch.path / "added").write_text("combined\n", newline="\n")

        tip = branch.merge(resolve)
        self.assertEqual(calls, [["common"], ["added"]])
        self.assertEqual(git(branch.path, "show", tip + ":config"), "updated")
        self.assertEqual(git(branch.path, "show", tip + ":added"), "combined")
        self.assertEqual(git(branch.path, "status", "--porcelain"), "?? unrelated")
        self.assertEqual(git(branch.path, "ls-tree", "--name-only", tip), "added\ncommon\nconfig")
        for sha in branch.commits:
            git(branch.path, "merge-base", "--is-ancestor", sha, tip)

    def test_incoming_overlap_checks_private_content_before_staging(self):
        branch = self._three_inputs()

        def resolve(paths):
            (branch.path / "common").write_text("both\n", newline="\n")
            (branch.path / "added").write_text("-----BEGIN PRIVATE KEY-----\n", newline="\n")

        with self.assertRaisesRegex(Blocked, "私密材料"):
            branch.merge(resolve)

    def test_parallel_allocation_checks_real_parent(self):
        from concurrent.futures import ThreadPoolExecutor

        from se_agent.outcome.branches import Branch

        def allocate(i):
            return Branch(
                self.src,
                dict(
                    base_commit="unused",
                    run_id="RUN-01",
                    task={"id": "T" + str(i)},
                    attempt_id="T" + str(i) + ".1",
                    inputs=[],
                ),
            ).path

        with ThreadPoolExecutor(max_workers=16) as pool:
            paths = list(pool.map(allocate, range(96)))
        self.assertEqual(96, len(set(paths)))
        self.assertTrue(
            all(p.resolve() == p and p.parent.parent == self.src / ".se_agent_worktrees" for p in paths)
        )
