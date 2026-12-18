"""Exercise provider transports without an account or a call to a real model."""

import json
import os
import sys
import tempfile
import threading
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from se_agent.agent_client import AgentError
from se_agent.cli_adapters import PROVIDERS, Reader, arguments
from se_agent.cli_registry import SUPPORTED, Registry, discover, event_paths
from se_agent.codebuddy_runtime import cli_node
from se_agent.outcome.capabilities import probe
from se_agent.outcome.executors import factory
from se_agent.studio.usage import UsageIndex, provider_name
from se_agent.workbench import make_server

STUB = r"""
import sys,json,hashlib
from pathlib import Path
key=sys.argv[1]
stdin=sys.stdin.buffer.read().decode("utf8")
def emit(**values):
 print(json.dumps(values),flush=True)
marker=Path(__file__).parent/(key+".request")
marker.write_text(json.dumps({"argv":sys.argv[2:],"prompt":stdin,"cwd":str(Path.cwd())}),"utf8")
if stdin.startswith("fail-process"):
 print("signed out",flush=True)
 sys.exit(2)
if stdin.startswith("tool-only"):
 emit(type="tool_use",tool_name="read_file",tool_id="tool",parameters={"path":"x"})
 sys.exit(0)
if "隔离能力检查" in stdin:
 answer=Path("input.txt").read_text("utf8")
 Path("answer.txt").write_text(answer,"utf8")
elif stdin.startswith("echo"):
 answer=hashlib.sha256(stdin.encode()).hexdigest()
else:
 answer=json.dumps({"ok":True})
tokens={"input_tokens":342,"output_tokens":49}
if key=="opencode":
 emit(type="step_start")
 emit(type="tool_use",part={"tool":"read","callID":"a","state":{"status":"completed","input":{"path":"x"}}})
 emit(type="text",part={"text":answer})
 emit(type="step_finish",part={"reason":"stop","tokens":{"input":342,"output":49}})
elif key=="trae":
 emit(type="thread.started",thread_id="abc")
 emit(type="item.started",item={"type":"command_execution","id":"test"})
 emit(type="item.completed",item={"type":"agent_message","text":answer})
 emit(type="turn.completed",usage=tokens)
elif key=="gemini":
 emit(type="tool_use",tool_name="read_file",tool_id="a",parameters={})
 emit(type="message",role="assistant",content=answer[:5],delta=True)
 emit(type="message",role="assistant",content=answer[5:],delta=True)
 emit(type="result",status="success",stats=tokens)
elif key=="copilot":
 emit(type="tool.execution_start",data={"toolName":"view","toolCallId":"a"})
 emit(type="assistant.message",data={"content":answer})
 emit(type="session.idle",usage=tokens)
elif key in ("qwen","claude"):
 emit(type="assistant",message={"content":[{"type":"tool_use","id":"a","name":"Read","input":{}}]})
 emit(type="result",subtype="success",result=answer,usage=tokens)
else: sys.exit(5)
"""


def executable(home, key):
    name = PROVIDERS[key][1][0]
    p = home / (name + (".cmd" if os.name == "nt" else ""))
    stub = home / "fake.py"
    stub.write_text(STUB, encoding="utf8")
    if os.name == "nt":
        p.write_text(
            '@echo off\n"' + sys.executable + '" -B "%~dp0fake.py" ' + key + " %*\n", encoding="utf8"
        )
    else:
        p.write_text(
            '#!/bin/sh\nexec "' + sys.executable + '" -B "' + str(stub) + '" ' + key + ' "$@"\n',
            encoding="utf8",
        )
        p.chmod(0o700)
    return p


class Adapters(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "CLI 接口"
        self.root.mkdir()
        self.db = self.root / "local.sqlite3"
        self.config = Registry(self.db)

    def select(self, key):
        exe = executable(self.root, key)
        response = self.config.handle(
            dict(action="select", path=str(exe), key=key, model="org/test-v1"), None
        )
        self.assertEqual(key, response["default"])
        return exe

    def test_ask_write_modes_and_empty_defaults(self):
        self.assertEqual(set(PROVIDERS), set(SUPPORTED) - {"codebuddy", "codex"})
        for key in PROVIDERS:
            ask = arguments(key, "ask")
            craft = arguments(key, "craft")
            self.assertNotEqual(ask, craft)
            self.assertNotIn("--model", ask)
            self.assertNotIn("--yolo", craft)
            self.assertNotIn("--allow-all-tools", craft)
        self.assertIn("auto-edit", arguments("qwen", "craft"))
        self.assertIn("auto_edit", arguments("gemini", "craft"))
        self.assertIn("workspace-write", arguments("trae", "craft"))
        self.assertIn("read-only", arguments("trae", "ask"))
        self.assertEqual("plan", arguments("opencode", "ask")[-1])
        self.assertNotIn("Write", str(arguments("claude", "ask")))
        self.assertIn("--deny-tool=write", arguments("copilot", "ask"))

    def test_long_utf8_prompt_stays_on_stdin_and_usage_matches_each_client(self):
        message = "echo 中文\n" + ('"%TEMP%&< >^ @$| ; 计算🎨"\n' * 2700)
        import hashlib

        fingerprint = hashlib.sha256((message + "\n").replace("\n", os.linesep).encode()).hexdigest()
        for key in PROVIDERS:
            with self.subTest(key=key):
                exe = self.select(key)
                with patch.dict(os.environ, {"PATH": str(self.root) + os.pathsep + os.environ["PATH"]}):
                    self.assertEqual(exe, Path(discover(key)))
                reg = Registry(self.db)
                cli = factory(reg, str(self.db), key)
                self.assertEqual(key, provider_name(cli.execution_backend))
                progress = []
                with cli_node("task", "RUN-01", "T1"):
                    reply = cli.run(message, workdir=self.root, mode="craft", progress=progress.append)
                self.assertEqual(fingerprint, reply)
                actual = json.loads((self.root / (key + ".request")).read_text("utf8"))
                self.assertEqual(actual["argv"], arguments(key, "craft", "org/test-v1"))
                self.assertTrue(progress)
                self.assertEqual("org/test-v1", reg.model(key))
                self.assertTrue(reg.handle(dict(action="probe", key=key), None)["ok"])
                self.assertEqual("org/test-v1", reg.model(key))
                self.assertEqual(Path(cli.database_path), event_paths(self.db)[key])
        calls = UsageIndex(event_paths(self.db)).calls([("task", "RUN-01")])
        self.assertEqual(set(PROVIDERS), {c["provider"] for c in calls})
        self.assertEqual(len(PROVIDERS), len(calls))
        self.assertTrue(all(c["reported"]["input"] == 342 and c["reported"]["output"] == 49 for c in calls))

    def test_codex_effort_persists_for_selected_and_fallback_clients(self):
        from se_agent.outcome.executors import bound_client
        from types import SimpleNamespace

        exe = self.root / ("codex.exe" if os.name == "nt" else "codex")
        exe.touch()
        model = "gpt-6.2-sol"
        self.config.handle(dict(action="save", key="codex", path=str(exe), model=model, effort="medium"), None)
        saved = Registry(self.db)
        self.assertIsNone(saved.state.get("default"))
        self.assertEqual("medium", next(t for t in saved.tools() if t["key"] == "codex")["effort"])
        self.assertEqual("", saved.effort("qwen"))
        with self.assertRaises(ValueError):
            saved.handle(dict(action="save", key="codex", effort="medium --extra"), None)
        with patch.dict(os.environ, {"SE_AGENT_CODEX_REASONING_EFFORT": "low"}):
            pool = SimpleNamespace(runtime_factory=lambda key: factory(saved, str(self.db), key))
            cli = bound_client(pool, dict(provider="codex", authorized=True, model=model))
            for mode, sandbox in [("ask", "read-only"), ("craft", "workspace-write")]:
                args = cli._arguments(mode=mode)[0]
                self.assertIn('model_reasoning_effort="medium"', args)
                self.assertEqual(model, args[args.index("--model") + 1])
                self.assertEqual(sandbox, args[args.index("--sandbox") + 1])
            saved.handle(dict(action="select", key="codex"), None)
            if all(find_spec(name) for name in ("langgraph", "autogen_agentchat")):
                server = make_server(0, str(self.db))
                try:
                    self.assertIn('model_reasoning_effort="medium"', server.agent._arguments(mode="craft")[0])
                finally:
                    server.workspace.dispatch.close()
                    server.server_close()
                    server.workspace.database.close()
            saved.handle(dict(action="save", key="codex", effort=""), None)
            reset = factory(Registry(self.db), str(self.db), "codex")
            self.assertIn('model_reasoning_effort="low"', reset._arguments(mode="ask")[0])

    def test_paths_models_and_recovery_from_removed_program(self):
        for key in PROVIDERS:
            self.select(key)
        with self.assertRaises(ValueError):
            self.config.handle(dict(action="save", model="bad&argument", key="qwen"), None)
        with self.assertRaises(ValueError):
            self.config.handle(dict(action="select", key="trae", path=self.config.state["qwen"]), None)
        key = "qwen"
        self.select(key).unlink()
        server = make_server(0, str(self.db))
        try:
            self.assertIsNone(server.codebuddy)
            self.assertEqual(key, server.registry.state["default"])
        finally:
            server.workspace.dispatch.close()
            server.server_close()
            server.workspace.database.close()

    def test_project_probe_and_reopen_default(self):
        for key in PROVIDERS:
            with self.subTest(key=key):
                self.select(key)
                # Minimal installations can reopen an adapter and run a probe, but must
                # explain which packages are needed to start the collaborative runtime.
                if not all(find_spec(name) for name in ("langgraph", "autogen_agentchat")):
                    with self.assertRaisesRegex(AgentError, "requirements-workbench"):
                        make_server(0, str(self.db))
                    saved = Registry(self.db)
                    agent = factory(saved, str(self.db), saved.state["default"])
                else:
                    server = make_server(0, str(self.db))
                    try:
                        agent = server.agent
                        self.assertEqual(key, server.registry.state["default"])
                    finally:
                        server.workspace.dispatch.close()
                        server.server_close()
                        server.workspace.database.close()
                self.assertEqual(key, agent.execution_backend)
                self.assertEqual("org/test-v1", agent.model_id)
                report = probe(agent, refresh=True, browser=bool(os.getenv("SE_AGENT_CLI_UI_TEST")))
                self.assertTrue(report["ready"], report.get("error"))
                self.assertTrue(report["read"] and report["write"] and report["terminal"])
                if os.getenv("SE_AGENT_CLI_UI_TEST"):
                    self.assertTrue(report["browser"], report.get("browser_error"))

    def test_refuse_partial_empty_and_failed_events(self):
        for key in PROVIDERS:
            self.select(key)
            cli = factory(self.config, str(self.db), key)
            for question in ("tool-only", "fail-process"):
                with self.assertRaises(AgentError):
                    cli.run(question, workdir=self.root)
            reader = Reader(key)
            reader.feed(dict(type="error", message="quota exceeded"))
            reader.feed(dict(type="result", result="ok"))
            self.assertTrue(reader.finish()["is_error"])

    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires a local Playwright browser")
    def test_switch_provider_without_losing_a_draft_and_test_only_the_chosen_stub(self):
        from playwright.sync_api import sync_playwright

        self.select("qwen")
        api = make_server(0, str(self.db))
        thread = threading.Thread(target=api.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as runtime:
                browser = runtime.chromium.launch(
                    channel=os.environ.get("SE_AGENT_BROWSER", "msedge"), headless=True, chromium_sandbox=True
                )
                p = browser.new_page(viewport={"width": 1440, "height": 940})
                errors = []
                p.on("pageerror", lambda e: errors.append(str(e)))
                p.set_default_timeout(12000)
                p.goto(f"http://127.0.0.1:{api.server_port}/desktop#settings")
                p.locator(".clienttile").first.wait_for()
                self.assertEqual(len(SUPPORTED), p.locator(".clienttile").count())
                self.assertEqual("org/test-v1", p.locator("form:visible [name=model]").input_value())

                def tab(key):
                    p.locator('.clienttile[data-key="' + key + '"]').click()

                tab("trae")
                p.locator("form:visible [name=model]").fill("try-me")
                tab("opencode")
                p.locator("form:visible [name=path]").fill(str(executable(self.root, "opencode")))
                p.locator("form:visible [name=model]").fill("test/provider")
                p.locator("form:visible [data-action=connectTest]").click()
                p.locator("form:visible .configresult").filter(has_text="已收到").wait_for()
                self.assertEqual("qwen", Registry(self.db).state["default"])
                self.assertFalse((self.root / "qwen.request").exists())
                tab("trae")
                self.assertEqual("try-me", p.locator("form:visible [name=model]").input_value())
                tab("opencode")
                p.locator("form:visible [data-action=prefer]").click()
                p.locator(".clienttile[data-key=opencode]").filter(has_text="默认").wait_for()
                self.assertEqual("test/provider", Registry(self.db).model("opencode"))
                self.assertEqual("qwen", api.agent.execution_backend)
                tab("codex")
                form = p.locator("form:visible")
                form.locator('[name=model]').fill("gpt-6.2-sol")
                form.locator('[name=effort]').select_option("medium")
                form.locator('[type=submit]').click()
                p.get_by_text("已保存设置，重启应用后生效。", exact=True).wait_for()
                p.reload()
                tab("codex")
                self.assertEqual("medium", form.locator("[name=effort]").input_value())
                self.assertEqual("gpt-6.2-sol", form.locator("[name=model]").input_value())
                self.assertEqual("opencode", Registry(self.db).state["default"])
                tab("qwen")
                self.assertFalse(form.locator("[name=effort]").count())
                p.set_viewport_size({"width": 900, "height": 700})
                self.assertTrue(p.locator(".clientlist").evaluate("e=>e.scrollWidth<=e.clientWidth+1"))
                self.assertFalse(errors, errors)
                browser.close()
        finally:
            api.shutdown()
            thread.join(5)
            api.workspace.dispatch.close()
            api.server_close()
            api.workspace.database.close()
