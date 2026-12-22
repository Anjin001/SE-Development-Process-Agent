import json
import unittest
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
from se_agent.cli_registry import Registry, TOOLS
from se_agent.codex_runtime import Codex
from se_agent.codebuddy_runtime import cli_node


class MainCodexTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name)/"project.sqlite3"
        self.exe = self.db.with_name("codex.exe")
        self.exe.touch()
        self.cli = Codex(self.db, self.exe)

    def test_selection(self):
        registry = Registry(self.db)
        data = registry.handle(dict(action="select",key="codex",path=str(self.exe)),None)
        self.assertEqual([tool["key"] for tool in data["tools"]],list(TOOLS))
        self.assertTrue({"trae","opencode","qwen"}.issubset({r["key"] for r in data["tools"] if r["supported"]}))
        self.assertEqual(data["active"],"api")
        self.assertEqual(Registry(self.db).state["default"],"codex")
        with self.assertRaises(ValueError):
            registry.handle(dict(action="select",key="qwen",path=str(self.exe)),None)

    def test_permissions(self):
        for mode, permission in [("ask","read-only"),("craft","workspace-write")]:
            args,_ = self.cli._arguments(mode=mode)
            self.assertEqual(args[args.index("--sandbox")+1],permission)

    def test_windows_preference_keeps_role_permissions_and_explicit_settings(self):
        from se_agent.cli_workbench import codex_windows_flags

        with mock.patch("se_agent.cli_workbench.os") as platform:
            platform.name = "nt"
            platform.getenv.return_value = ""
            for mode, policy in (("ask", "read-only"), ("craft", "workspace-write")):
                args, _ = self.cli._arguments(mode=mode)
                self.assertIn("features.prefer_mxc=true", args[:args.index("exec")])
                self.assertEqual(policy, args[args.index("--sandbox") + 1])
            for backend in ("mxc", "elevated", "unelevated"):
                platform.getenv.return_value = backend
                self.assertEqual(["-c", f'windows.sandbox="{backend}"'], codex_windows_flags())
            for backend in ("inherit", "unknown"):
                platform.getenv.return_value = backend
                self.assertEqual([], codex_windows_flags())
            platform.name = "posix"
            platform.getenv.return_value = ""
            self.assertEqual([], codex_windows_flags())

    def test_large_commands_are_compact_in_storage_and_in_both_history_views(self):
        from types import SimpleNamespace
        from se_agent.cli_records import MAX_COMMAND_CHARS, command_line, command_record
        from se_agent.studio.portal import transcript
        from se_agent.studio.usage import UsageIndex

        target = ("task", "RUN-01", "T1")
        text = "outside.txt\n" * (MAX_COMMAND_CHARS // 10)
        record = dict(type="item.completed", item=dict(type="command_execution", command="list",
                                                       exit_code=1, aggregated_output=text))
        original = json.dumps(record)
        # Simulate a row written by an older build. Reading it must not rewrite the database.
        self.cli._query("INSERT INTO node_events(scope,owner,node,kind,body) VALUES (?,?,?,?,?)",
                        (*target, "cli", original))
        self.cli._record(target, "cli", record)
        server = SimpleNamespace(usage_index=UsageIndex({"codex": self.db}))
        query = dict(provider="codex", node="T1", scope="task", stream="tools")
        page = transcript(server, dict(run_id="RUN-01"), query)
        self.assertEqual(["error", "error"], [row["kind"] for row in page["events"]])
        for view in (self.cli.events(target), page):
            self.assertEqual(2, len(view["events"]))
            self.assertNotIn("outside.txt", str(view))
            for row in view["events"]:
                item = row["body"]["item"]
                self.assertEqual(("list", 1, len(text)), (item["command"], item["exit_code"], item["output_omitted_chars"]))
        old, new = self.cli._query("SELECT body FROM node_events ORDER BY seq")
        self.assertEqual(old[0], original)
        self.assertNotIn("outside.txt", new[0])
        self.assertEqual(text, record["item"]["aggregated_output"])
        self.assertNotIn("outside.txt", command_line("cli", original))
        self.assertEqual(original, command_line("prompt", original))
        blank = dict(item=dict(record["item"], aggregated_output=" " * len(text)))
        self.assertEqual("", command_record(blank)["item"]["aggregated_output"])

    def test_ordinary_output_full_prompts_replies_and_usage_remain_intact(self):
        from se_agent.cli_records import MAX_COMMAND_CHARS, command_record

        output = "文" * MAX_COMMAND_CHARS
        for event in (dict(item=dict(type="command_execution", aggregated_output=output)),
                      dict(type="turn.completed", usage=dict(input_tokens=2000000)),
                      dict(type="result", result=output + "末尾")):
            self.assertIs(event, command_record(event))
        target = ("task", "RUN-01", "T2")
        self.cli._record(target, "prompt", output + "任务")
        self.cli._record(target, "cli", dict(type="result", result=output + "回答"))
        self.assertEqual([output + "任务", output + "回答"],
                         [row["body"] for row in self.cli.conversation(target)["events"]])

    def test_standalone_cli_uses_own_runtime_and_preserves_restrictions(self):
        embedded = self.db.with_name("embedded.exe")
        env = dict(CODEX_APP_RUNTIME_CLI_PATH=str(embedded), CODEX_APP_TOOLS_PIPE_PATH="app",
                   CODEX_WINDOWS_REGISTERED_CORE="app", CODEX_MCP_PARENT_BINDING="app",
                   CODEX_SESSION_ID="parent", CODEX_PERMISSION_PROFILE="profile",
                   CODEX_SANDBOX_NETWORK_DISABLED="1", CODEX_HOME="user", SE_AGENT_API_KEY="local")
        with mock.patch.dict(os.environ, env, clear=True):
            child = self.cli._environment(self.exe)
            self.assertEqual(child, dict(CODEX_PERMISSION_PROFILE="profile",
                                         CODEX_SANDBOX_NETWORK_DISABLED="1", CODEX_HOME="user"))
            self.assertEqual(self.cli._environment(embedded), {k:v for k,v in env.items() if k!="SE_AGENT_API_KEY"})
            self.assertEqual(os.environ["CODEX_SESSION_ID"], "parent")

    def test_history(self):
        stream = [json.dumps(e) + "\n" for e in [
            dict(type="thread.started",thread_id="a"*32),
            dict(type="item.completed",item=dict(type="agent_message",text="已完成")),
            dict(type="turn.completed")]]
        with mock.patch("se_agent.codebuddy_runtime.subprocess.Popen") as popen:
            proc = popen.return_value.__enter__.return_value
            proc.stdout=stream
            proc.wait.return_value=0
            with cli_node("task","RUN-01","T1"):
                self.assertEqual(self.cli.run("测试"),"已完成")
        history=self.cli.conversation(("task","RUN-01","T1"))
        self.assertEqual([e["body"] for e in history["events"]],["测试","已完成"])

    def test_plain_reconnect_notification_in_a_live_task_preserves_the_stream(self):
        from se_agent.codebuddy_runtime import ShellAccess

        notice = dict(type="error", message="Reconnecting... 2/5 (workspace routing discovery failed)")
        ShellAccess().observe(notice)
        progress = []
        events = [
            dict(type="thread.started", thread_id="run"),
            notice,
            dict(type="diagnostic", message={"content": None}),
            dict(type="item.started", item=dict(type="command_execution", command="python test.py")),
            dict(type="item.completed", item=dict(type="agent_message", text="继续执行")),
            dict(type="turn.completed"),
        ]
        with mock.patch("se_agent.codebuddy_runtime.subprocess.Popen") as popen:
            proc = popen.return_value.__enter__.return_value
            proc.stdout = [json.dumps(row) for row in events]
            proc.wait.return_value = 0
            with cli_node("task", "RUN-01", "T1"):
                answer = self.cli.run("核对当前分支", workdir=self.db.parent, mode="craft", progress=progress.append)
        self.assertEqual(answer, "继续执行")
        self.assertTrue(progress)
        self.assertEqual(popen.call_count, 1)

    def test_unrecovered_disconnect_never_promotes_a_partial_answer(self):
        from se_agent.outcome.protocol import category

        message = "workspace routing discovery failed"
        for payload in [dict(error=message), dict(error={"message": message}), dict(error=None, message=message)]:
            stream = [dict(type="item.completed",item=dict(type="agent_message",text="partial")),
                      dict(type="turn.failed", **payload)]
            event = json.loads(list(self.cli._events(map(json.dumps, stream)))[-1])
            self.assertTrue(event["is_error"])
            self.assertEqual(event["result"], message)
            self.assertEqual(category(self.cli._failure_message(1, event)), "network")
        self.assertEqual(category("unauthorized: " + message), "login")
        self.assertEqual(category("usage limit: " + message), "quota")

    def test_incomplete_turn(self):
        event = json.loads(list(self.cli._events(['{"type":"turn.failed","error":{"message":"failed"}}']))[-1])
        self.assertTrue(event["is_error"])
        self.assertEqual(event["result"],"failed")

class RegistryBrowserTest(TestCase):
    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"),"requires Edge")
    def test_configuration(self):
        from threading import Thread
        from playwright.sync_api import sync_playwright
        from se_agent.workbench import make_server
        with TemporaryDirectory() as directory:
            db = Path(directory)/"local.sqlite3"
            server = make_server(0,str(db),codex=True)
            Thread(target=server.serve_forever,daemon=True).start()
            try:
                with sync_playwright() as pw:
                    browser=pw.chromium.launch(channel="msedge",headless=True,chromium_sandbox=True)
                    page=browser.new_page(viewport={"width":1440,"height":900})
                    errors=[]
                    page.on("pageerror",lambda e:errors.append(str(e)))
                    page.goto(f"http://127.0.0.1:{server.server_port}/?new=1")
                    page.locator("#cli-settings").click(timeout=6000)
                    modal=page.locator("#cli-registry")
                    modal.get_by_text("DeepSeek",exact=True).wait_for(timeout=5000)
                    self.assertEqual(modal.locator("section").count(),len(TOOLS))
                    row=modal.locator("section").first
                    row.get_by_role("button",name="设为默认").click()
                    row.get_by_text("已保存",exact=False).wait_for(timeout=4000)
                    self.assertEqual(Registry(db).state["default"],"codex")
                    modal.get_by_role("button",name="关闭").click()
                    self.assertFalse(errors,errors)
                    browser.close()
            finally:
                server.shutdown()
                server.workspace.dispatch.close()
                server.server_close()
                server.workspace.database.close()


@unittest.skipUnless(os.name == "nt" and os.getenv("SE_AGENT_CODEX_SANDBOX_TEST") == "1",
                     "opt in to a local Codex Windows sandbox check without a model")
class WindowsDirectoryTests(TestCase):
    def test_real_shell_starts_in_project_and_respects_each_role(self):
        import shutil
        import subprocess
        from se_agent.cli_workbench import codex_cli, codex_environment, codex_windows_flags

        client, shell = codex_cli(), shutil.which("pwsh.exe") or shutil.which("powershell.exe")
        self.assertTrue(client and shell, "需要本机 Codex CLI 和 PowerShell")
        # Never run a relative command if PowerShell and the native cwd disagree.
        probe = r"""
        $ErrorActionPreference = "Stop"
        if ($PWD.Path -ne [Environment]::CurrentDirectory) { exit 41 }
        if ((Get-Content -Raw -LiteralPath './input.txt') -ne 'project') { exit 42 }
        $files = git ls-files -- input.txt
        if ($LASTEXITCODE -ne 0 -or $files -ne 'input.txt') { exit 43 }
        try { Set-Content -LiteralPath './answer.txt' -Value 'written' -Encoding ASCII }
        catch { Write-Output 'WRITE_REJECTED' }
        Write-Output 'READ_OK'
        """
        for profile, writable in ((":workspace", True), (":read-only", False)):
            with self.subTest(profile=profile), TemporaryDirectory() as directory:
                root = Path(directory).resolve() / "project data" / "source"
                root.mkdir(parents=True)
                (root / "input.txt").write_text("project", encoding="ascii")
                subprocess.run(["git", "init", "-q"], cwd=root, check=True)
                subprocess.run(["git", "add", "--", "input.txt"], cwd=root, check=True)
                result = subprocess.run(
                    [client, *codex_windows_flags(), "sandbox", "--include-managed-config",
                     "--permission-profile", profile, "--cd", str(root), "--", shell,
                     "-NoProfile", "-NonInteractive", "-Command", probe],
                    cwd=root, env=codex_environment(client), stdin=subprocess.DEVNULL,
                    capture_output=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW,
                )
                self.assertEqual(0, result.returncode, result.stderr[-512:])
                self.assertIn(b"READ_OK", result.stdout)
                self.assertEqual(not writable, b"WRITE_REJECTED" in result.stdout)
                self.assertEqual(writable, (root / "answer.txt").is_file())


class ManagedExecutionTests(TestCase):
    def setUp(self):
        import subprocess
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        subprocess.run(["git","init","-q"],cwd=self.root,check=True)
        self.cli=Codex(self.root/"events.sqlite3", "codex.exe")
        self.cli._tools_ready=False
        self.task={"outputs":[{"path":"src/demo.py","kind":"git_commit"}]}

    def test_missing_file_tool_uses_harness_and_steward(self):
        answer=json.dumps({"files":{"src/demo.py":"def value(): return 2"},"summary":"done"})
        events=[]
        with mock.patch.object(self.cli,"run",side_effect=["check source",answer]) as cli:
            self.cli.develop('{"repair_notes":"expected 2"}',self.root,self.task,events.append)
            self.assertIn("check source",cli.call_args.args[0])
        self.assertIn("return 2",(self.root/"src/demo.py").read_text())
        self.assertTrue(any("主理人" in msg for msg in events))

    def test_integration_can_request_upstream_correction(self):
        from se_agent.worker import UpstreamRepairRequired
        import subprocess
        (self.root/"service.py").write_text("resource = '/bookings'")
        subprocess.run(["git","add","service.py"],cwd=self.root,check=True)
        reply = json.dumps({"upstream_path":"service.py","observed":"'/bookings'","reason":"client calls reservations"})
        with mock.patch.object(self.cli,"run",return_value=reply), self.assertRaises(UpstreamRepairRequired):
            self.cli.develop("{}",self.root,dict(self.task,phase="integration"),lambda _:None)
        self.assertFalse((self.root/"src/demo.py").exists())

    def test_preflight_reports_real_failure_before_submission(self):
        task = {"phase":"development","outputs":[{"path":"tests/test_demo.py","kind":"git_commit"}]}
        def reply(value):
            source = "import unittest\nclass Demo(unittest.TestCase):\n    def test_sum(self): self.assertEqual(2,"+value+")"
            return json.dumps({"files":{"tests/test_demo.py":source}})
        with mock.patch.object(self.cli,"run",side_effect=[reply("3"),"repair",reply("2")]) as cli:
            self.cli.develop("{}",self.root,task,lambda _:None)
            self.assertIn("2 != 3",cli.call_args.args[0])
        self.assertIn("2,2", (self.root/"tests/test_demo.py").read_text())

    def test_rejects_extra_file_without_partial_writes(self):
        from se_agent.agent_client import AgentError
        answer=json.dumps({"files":{"src/demo.py":"x","extra":"y"}})
        with mock.patch.object(self.cli,"run",return_value=answer):
            with self.assertRaises(AgentError):
                self.cli.develop('{}',self.root,self.task,lambda _:None)
        self.assertFalse((self.root/"src/demo.py").exists())

    def test_profile_without_cli_keyword(self):
        from se_agent.project_profile import project_profile
        self.assertEqual(project_profile({"markdown":"在 Windows 使用无参数命令导出一份文件。"}),"cli")

    def test_refresh_restores_direct_tools_on_repair(self):
        from se_agent.cli_registry import Registry
        def run(prompt, workdir, **kwargs):
            folder = Path(workdir)
            if folder==self.root:
                (folder/"src").mkdir()
                (folder/"src/demo.py").write_text("value=1")
                return "direct"
            (folder/"result.txt").write_bytes((folder/"probe.txt").read_bytes())
            return "ok"
        with mock.patch.object(self.cli,"run",side_effect=run):
            result=Registry(self.root/"test.sqlite3").handle({"action":"permissions"},self.cli)
            self.assertIn("读写通过",result["status"])
            self.assertEqual("direct",self.cli.develop('{"repair_notes":"fix"}',self.root,self.task,lambda _:None))

    def test_probe_checks_file_not_claim(self):
        self.cli._tools_ready=None
        with mock.patch.object(self.cli,"run",return_value="成功"):
            self.assertFalse(self.cli._check_tools(lambda _:None))

    def test_sample_from_archived_code(self):
        from se_agent.cli_sample import generate_sample
        from types import SimpleNamespace
        import subprocess
        app=self.root/"app"
        app.mkdir()
        (app/"cli.py").write_text("from pypdf import PdfWriter\nw=PdfWriter()\nw.add_blank_page(595,842)\nw.write('sample.pdf')\n")
        subprocess.run(["git","add","app"],cwd=self.root,check=True)
        subprocess.run(["git","-c","user.name=Unit","-c","user.email=test@example.org","commit","-qm","fixture"],cwd=self.root,check=True)
        data,path,pages=generate_sample(SimpleNamespace(repo=self.root),"HEAD")
        self.assertEqual((path,pages),("sample.pdf",1))
        self.assertTrue(data.startswith(b"%PDF-"))
        self.assertFalse((self.root/"sample.pdf").exists())
