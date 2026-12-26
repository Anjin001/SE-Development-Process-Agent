import json
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from se_agent.codebuddy_runtime import CodeBuddy
from se_agent.outcome.branches import git
from se_agent.outcome.evidence import missing_proof
from se_agent.outcome.execution import normalize_checks
from se_agent.outcome.project_tools import collect_results, flags, respond, session
from se_agent.outcome.runner import run_check


class ProjectTools(unittest.TestCase):
    def setUp(self):
        td = TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.folder = Path(td.name).resolve()
        self.project = self.folder / "demo"
        self.project.mkdir()

    def ask(self, name, **args):
        req = {"id": 3, "method": "tools/call", "params": {"name": name, "arguments": args}}
        return respond(req, self.project, self.folder, 0)["result"]

    @unittest.skipUnless(os.name == "nt", "Windows restricted process")
    def test_commands_and_their_children_cannot_open_a_sibling_project(self):
        sibling = self.folder / "other"
        sibling.mkdir()
        marker = sibling / "private.txt"
        marker.write_text("private", encoding="utf8")
        code = """from pathlib import Path
import os,sys,subprocess,sqlite3
outside=Path(__file__).resolve().parent.parent/"other"/"private.txt"
for mode in ("r","a"):
    try:
        with outside.open(mode): pass
    except PermissionError:
        continue
    raise RuntimeError("unexpected access")
assert sqlite3.connect("own.db").execute("select 42").fetchone()[0]==42
if len(sys.argv)==1:
    Path("local.txt").write_text("works")
    subprocess.run([sys.executable,"worker.py","child"],check=True)
print("completed", len(sys.argv))
"""
        (self.project / "worker.py").write_text(code, encoding="utf8")
        result = self.ask("project_command", argv=["python", "worker.py"])
        self.assertFalse(result["isError"], result)
        text = json.loads(result["content"][0]["text"])["detail"]
        self.assertIn("completed 1", text)
        self.assertIn("completed 2", text)
        self.assertEqual((self.project / "local.txt").read_text(), "works")
        self.assertEqual(marker.read_text("utf8"), "private")

    @unittest.skipUnless(os.name == "nt", "Windows restricted process")
    def test_private_process_does_not_outlive_its_parent(self):
        import time

        (self.project / "fork.py").write_text(
            "import subprocess,sys\nsubprocess.Popen([sys.executable,'timer.py'])\n"
        )
        (self.project / "timer.py").write_text(
            "import time,pathlib\ntime.sleep(1.2)\npathlib.Path('late').touch()\n"
        )
        result = self.ask("project_command", argv=["python", "fork.py"])
        self.assertFalse(result["isError"], result)
        time.sleep(1.4)
        self.assertFalse((self.project / "late").exists())

    def test_diagnostic_reads_private_branch_without_mutating_it_or_counting_as_a_test(self):
        git(self.project, "init", "-q")
        name = "练习 卷.html"
        file = self.project / name
        file.write_text("before\n", encoding="utf8")
        git(self.project, "add", "--", name)
        git(self.project, "commit", "-qm", "initial")
        base = git(self.project, "rev-parse", "HEAD")
        file.write_text("after\n", encoding="utf8")
        argv = ["git", "status", "--porcelain"]
        for query, expected in [
            (argv, name),
            (["git", "status", "--short"], name),
            (["git", "log", "-3", "--oneline"], "initial"),
            (["git", "diff", "--", name], "+after"),
            (["git", "log", "--oneline"], "initial"),
            (["git", "log", "--oneline", "-20", "--", "."], "initial"),
            (["git", "log", "--oneline", "--all", "-20"], "initial"),
            (["git", "log", "--oneline", "--graph", "-8", "--all"], "initial"),
            (["git", "log", "--graph", "--decorate", "--topo-order"], "initial"),
            (["git", "log", "-1", "--format=%H %s"], base + " initial"),
            (["git", "diff", "--", "./"], "+after"),
            (["git", "ls-files", "--", ".\\"], name),
            (["git.exe", "-C", ".", "rev-parse", "HEAD"], base),
            (["git", "ls-files"], name),
            (["git", "branch", "--show-current"], git(self.project, "branch", "--show-current")),
            (["git", "ls-tree", "-r", "--name-only", base], name),
            (["git", "show", f"{base}:{name}"], "before"),
            (["git", "show", "--stat", "HEAD"], name),
            (["git", "cat-file", "-t", base], "commit"),
            (["git", "cat-file", "-p", f"HEAD:{name}"], "before"),
        ]:
            with self.subTest(query=query):
                result = self.ask("project_command", argv=query)
                self.assertFalse(result["isError"], result)
                self.assertIn(expected, json.loads(result["content"][0]["text"])["detail"])
        combined = self.ask("project_command", argv=["git", "status", "--short", "&&", "git", "log", "-3", "--oneline"])
        self.assertTrue(combined["isError"])
        self.assertIn("分开调用", combined["content"][0]["text"])
        for tokens in [
            ["add", name],
            ["-C", "..", "status"],
            ["diff", "--output=x"],
            ["log", "--format=%G? %s"],
            ["log", "--format=%s", "--output=x"],
            ["diff", "--", "../other"],
            ["log", "--", ".", "../other"],
            ["log", "--", ".", ".env"],
            ["ls-files", "--", ".git/config"],
            ["diff", "--", "./../other"],
            ["log", "--", ".\\..\\other"],
            ["show", "HEAD:."],
            ["status", "--porcelain", "-c"],
            ["branch", "new"],
            ["show", "--output=x", "HEAD"],
            ["show", "HEAD:../x"],
            ["show", "HEAD:.env"],
            ["cat-file", "--filters", "HEAD"],
            ["cat-file", "-p", "HEAD:.git/config"],
        ]:
            with self.subTest(tokens=tokens):
                self.assertTrue(self.ask("project_command", argv=["git", *tokens])["isError"])
        self.assertFalse((self.project / "x").exists())
        self.assertFalse(git(self.project, "diff", "--cached", "--name-only"))
        git(self.project, "commit", "-am", "candidate")
        sha = git(self.project, "rev-parse", "HEAD")
        copy = self.folder / "export"
        copy.mkdir()
        specs = normalize_checks(dict(checks=[{"kind": "test", "argv": argv}]))
        self.assertEqual(specs, [dict(kind="inspect", argv=argv)])
        for i, query in enumerate([argv, ["git", "diff"]]):
            record = run_check(copy, query, self.folder / f"proof-{i}", git_repo=self.project, baseline=base)
            self.assertEqual(record["status"], "passed", record)
            self.assertIn(name, record["detail"])
            self.assertEqual(record["kind"], "inspect")
            self.assertEqual(record["spec"]["kind"], "inspect")
            self.assertIn(
                "功能检查",
                missing_proof(
                    dict(phase="development"), {}, [dict(record, commit_sha=sha, tool="workbench")], sha
                ),
            )
        denied = run_check(copy, ["git", "add", "."], self.folder / "denied", git_repo=self.project)
        self.assertEqual(denied["status"], "failed")
        self.assertIn("直接修改分支文件", denied["detail"])
        no_repo = run_check(copy, argv, self.folder / "nonrepo")
        self.assertEqual(no_repo["status"], "failed")
        self.assertNotIn(name, no_repo["detail"])
        self.assertEqual(git(self.project, "rev-parse", "HEAD"), sha)

    def test_shell_wrapper_returns_a_correctable_diagnostic(self):
        result = run_check(
            self.project, dict(argv=["bash", "-c", "python -V"], kind="inspect"), self.folder / "error"
        )
        self.assertEqual(result["status"], "failed")
        self.assertIn("argv", result["detail"])
        for name in ("cmd", "CMD.exe"):
            answer = self.ask("project_command", argv=[name, "/c", "dir", "/b"])
            self.assertTrue(answer["isError"])
            self.assertIn("argv", answer["content"][0]["text"])
            self.assertNotIn("路径", answer["content"][0]["text"])

    def test_stdio_is_scoped_to_a_single_invocation(self):
        cli = CodeBuddy(self.folder / "cli.db", executable="buddycn.cmd")
        (self.project / "main.py").write_text("print(7*9)")
        with collect_results() as proof, session(self.project, self.folder):
            args = flags()
            allowed = [args[i+1] for i, arg in enumerate(args) if arg == "--allowedTools"]
            expected = ["project_command", "project_browser", "project_discover", "project_output"]
            self.assertCountEqual(allowed, ["mcp__se_project__" + name for name in expected])
            self.assertIn("--mcp-config", cli._arguments(mode="craft")[0])
            self.assertNotIn("--mcp-config", cli._arguments(mode="ask")[0])
            cfg = Path(args[args.index("--mcp-config") + 1])
            server = json.loads(cfg.read_text("utf8"))["mcpServers"]["se_project"]
            payload = [
                {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
                {"method": "notifications/initialized"},
                {"id": 2, "method": "tools/list"},
                {
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "project_command",
                        "arguments": {"argv": ["python", "main.py"], "root": ".."},
                    },
                },
            ]
            p = subprocess.run(
                [server["command"], *server["args"]],
                cwd=self.project,
                input="".join(json.dumps(r) + "\n" for r in payload),
                encoding="utf8",
                capture_output=True,
                timeout=20,
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            first, tools, answer = [json.loads(line)["result"] for line in p.stdout.splitlines()]
            self.assertEqual(first["protocolVersion"], "2025-03-26")
            self.assertCountEqual([tool["name"] for tool in tools["tools"]], expected)
            output = next(tool for tool in tools["tools"] if tool["name"] == "project_output")
            self.assertTrue(output["annotations"]["readOnlyHint"])
            self.assertNotIn("argv", output["inputSchema"]["properties"])
            self.assertFalse(answer["isError"], answer)
            self.assertEqual(json.loads(answer["content"][0]["text"])["detail"], "63")
        self.assertEqual(len(proof), 1)
        self.assertEqual(proof[0]["exit_code"], 0)
        token = json.loads(answer["content"][0]["text"])["replay"]
        spec = normalize_checks({"checks": [dict(replay=token, expect="63")]}, proof)[0]
        self.assertEqual(spec, dict(kind="test", argv=["python", "main.py"], expect="63"))
        (self.project / "main.py").write_text("print(123)")
        changed = run_check(self.project, spec, self.folder / "rerun")
        self.assertEqual(changed["status"], "failed", changed)
        with self.assertRaises(ValueError):
            normalize_checks({"checks": [dict(replay=token)]})
        self.assertFalse(flags())
        self.assertFalse(any(self.project.glob("*.result")))

    def test_replay_preserves_full_scenario_and_rejects_ambiguous_or_unrecorded_work(self):
        from se_agent.outcome.replay import remember

        steps = [
            dict(action="visible", selector="#title"),
            dict(action="contains", selector="#title", value="欢迎"),
            dict(action="click", selector="#start"),
            dict(action="hidden", selector="#title"),
        ]

        def receipt(**kwargs):
            request = {
                "kind": "browser",
                "file": "index.html",
                "expect_no_external": True,
                "steps": steps,
                **kwargs,
            }
            ok = {"status": "passed"}
            return dict(ok, **remember(request, ok))

        full, shorter = receipt(), receipt(steps=steps[:2])
        text = "project_browser: file=index.html, expect_no_external=true, steps=[visible #title, click #start, hidden #title]"
        checks = normalize_checks(dict(checks=[dict(command=text, result="passed")]), [shorter, full])
        self.assertEqual(checks, [{**full["request"], "argv": []}])
        brief = dict(command="project_browser: file=index.html")
        with self.assertRaisesRegex(ValueError, "多个"):
            normalize_checks(brief, [shorter, full])
        with self.assertRaises(ValueError):
            normalize_checks(
                dict(command='project_browser: file=index.html, steps=[contains #title "别的"]'), [full]
            )
        with self.assertRaises(ValueError):
            normalize_checks({"replay": full["replay"], "steps": steps[:2]}, [full])
        with self.assertRaises(ValueError):
            normalize_checks(dict(command="node something-else.js"), [full])
        ok = dict(status="passed")
        cmd = {"kind": "inspect", "argv": ["node", "test.js"]}
        a = dict(ok, **remember(cmd, ok))
        b = dict(ok, **remember({**cmd, "cwd": "."}, ok))
        self.assertEqual(
            normalize_checks({"command": "node test.js"}, [a, b])[0]["argv"], ["node", "test.js"]
        )
        self.assertFalse(remember({"argv": ["python", "auth", "api_key=example"]}, {"status": "passed"}))
        self.assertFalse(remember({"argv": ["python", "a.py"]}, {"status": "failed"}))

    def test_error_is_real_and_path_stays_project_relative(self):
        self.assertTrue(self.ask("project_command", argv=["python", "../outside.py"])["isError"])
        self.assertTrue(self.ask("project_command", argv=["python", "-V"], cwd="../")["isError"])
        self.assertTrue(self.ask("unknown")["isError"])
        r = self.ask("project_command", argv=["python", "-c", "raise SystemExit(7)"])
        self.assertTrue(r["isError"])
        self.assertEqual(json.loads(r["content"][0]["text"])["exit_code"], 7)
        self.assertTrue(self.ask("project_browser", file="../secret.html", steps=[])["isError"])

    @unittest.skipUnless(os.environ.get("SE_AGENT_CLI_UI_TEST") == "1", "需要本地浏览器")
    def test_actual_file_mode_and_keyboard(self):
        (self.project / "app.js").write_text(
            "onkeydown=e=>document.querySelector('p').textContent=location.protocol+e.key"
        )
        (self.project / "index.html").write_text('<p>waiting</p><script src="app.js"></script>')
        spec = {
            "file": "index.html",
            "steps": [
                {"action": "press", "value": "ArrowRight"},
                {"action": "contains", "selector": "p", "value": "file:ArrowRight"},
            ],
        }
        r = self.ask("project_browser", **spec)
        self.assertFalse(r["isError"], r)
        observed = json.loads(r["content"][0]["text"])["browser"]
        self.assertEqual(observed["protocol"], "file")
        self.assertEqual(observed["steps_done"], 2)
        self.assertEqual(observed["blocked_requests"], 0)
        self.assertEqual(observed["screenshot"], "screen.png")
        check = normalize_checks({"checks": [{"kind": "browser", **spec}]})[0]
        self.assertEqual(check["file"], "index.html")
        self.assertTrue(any(self.folder.glob("*/screen.png")))

    def test_project_shell_denial_redirects_only_unavailable_tool(self):
        from se_agent.codebuddy_runtime import RepeatedToolDenial, ShellAccess
        from se_agent.studio.activity import completion, describe

        access = ShellAccess()

        def attempt(tool, text, error):
            req = {"type": "tool_use", "name": tool, "id": "r"}
            reply = {"type": "tool_result", "tool_use_id": "r", "is_error": error, "content": text}
            for part in [req, reply]:
                access.observe({"message": {"content": [part]}})

        denied = "```\nPermission denied\n```"
        attempt("Bash", denied, True)
        attempt("Bash", "Permission denied: some.txt", True)
        attempt("Bash", "ok", False)
        attempt("Bash", denied, True)
        attempt("PowerShell", denied, True)
        with self.assertRaises(RepeatedToolDenial):
            attempt("Bash", denied, True)
        self.assertEqual(
            describe({"name": "Edit", "input": {"file_path": "C:/user/code/demo.py"}}), "修改文件 · demo.py"
        )
        self.assertIn(
            "用浏览器",
            describe(
                {
                    "name": "DeferExecuteTool",
                    "input": {
                        "toolName": "mcp__se_project__project_browser",
                        "params": {"file": "test.html"},
                    },
                }
            ),
        )
        self.assertIn("未获授权", completion({"is_error": True, "content": denied}))

    @unittest.skipUnless(os.environ.get("SE_AGENT_CLI_UI_TEST") == "1", "需要本地浏览器")
    def test_download_is_saved_once_and_external_requests_are_observed(self):
        from se_agent.outcome.runner import run_check

        page = self.project / "index.html"
        page.write_text('<a download="report.csv" href="data:text/csv,hi">Get</a>', encoding="utf8")
        target = self.folder / "evidence"
        check = run_check(
            self.project,
            {
                "kind": "browser",
                "steps": [{"action": "download", "selector": "a"}],
                "produces": ["report.csv"],
            },
            target,
        )
        self.assertEqual(check["status"], "passed", check)
        self.assertEqual(check["browser"]["protocol"], "http")
        self.assertEqual((target / "report.csv").read_text(), "hi")
        self.assertFalse((self.project / "report.csv").exists())
        page.write_text(
            "<p>waiting</p><img src=\"http://127.0.0.1:1/example\" onerror=\"document.querySelector('p').textContent='unavailable'\">",
            encoding="utf8",
        )
        check = run_check(
            self.project,
            {
                "kind": "browser",
                "file": "index.html",
                "expect_no_external": True,
                "steps": [{"action": "contains", "selector": "p", "value": "unavailable"}],
            },
            self.folder / "network",
        )
        self.assertEqual(check["status"], "failed", check)
        self.assertEqual(check["browser"]["blocked_requests"], 1, check)
        self.assertEqual(check["browser"]["protocol"], "file")
