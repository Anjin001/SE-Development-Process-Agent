"""The desktop edits routing and resource scope and renders actual tool receipts."""

import os
import threading
import unittest

import test_studio_documents as docs
import test_studio_ui as studio
from test_visual_chat import fixture_png
from se_agent.outcome import source_tools, sourcing, resource_files


@unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires Playwright and a local browser")
class ResourcesUI(unittest.TestCase):
    setUp = studio.StudioUI.setUp
    window = studio.StudioUI.window
    button = studio.StudioUI.button
    visit = studio.StudioUI.visit
    tap = studio.StudioUI.tap

    def test_assign_one_future_task_without_changing_the_rest_of_the_run(self):
        from se_agent.outcome import task_models

        f, p = self.fixture, self.page
        cli = docs.StudioFlow.studio_wire(f)
        cli.execution_backend = "codex"
        execute = cli._execute
        entered, unblock = threading.Event(), threading.Event()
        self.addCleanup(unblock.set)
        actual = {}

        def observe(workdir, prompt, on_event, **kwargs):
            # Offline Team parses the final JSON line; tool availability is appended after it.
            prompt = prompt.split("\n本轮资料工具限本地")[0].split("\n可用 se_project")[0]
            return execute(workdir, prompt, on_event, **kwargs)

        def pause(tid, root, payload):
            if payload["action"] == "implement":
                actual[tid] = task_models.arguments()
                if tid in ("T1", "T2"):
                    entered.set()
                    unblock.wait(60)

        cli._execute = observe
        f.cli.fail = pause
        job = docs.StudioFlow.start(f)
        ready = f.wait(job, "gate")
        f.pipeline.chat(job, "确认", "continue", confirmation=ready["confirmation"])
        f.wait_entered(job, entered)
        try:
            self.visit("w/" + job + "/graph")
            p.locator(".tile[data-taskid=T3] .nodetitle").click()
            controls = p.locator("#panel .src-direct")
            for effort in ("max", "persistent"):
                controls.locator("summary").click()
                controls.locator("[name=nodeModel]").fill("gpt-6.3-astra")
                controls.locator("[name=nodeEffort]").select_option(effort)
                self.tap("modelDirect")
                controls.locator("[data-action=modelReset]").wait_for()
                self.assertEqual(controls.locator("[name=nodeEffort]").input_value(), effort)
                self.assertEqual(f.pipeline.public(job)["individual_models"], 1)
                if effort == "max":
                    self.tap("modelReset")
                    controls.locator("[data-action=modelReset]").wait_for(state="detached")
                    self.assertEqual(f.pipeline.public(job)["individual_models"], 0)
            self.assertFalse(f.pipeline.public(job)["settings"].get("task_models"))
        finally:
            unblock.set()
        f.wait(job, "completed", seconds=135)
        self.assertEqual(actual["T3"]["model"], "gpt-6.3-astra")
        self.assertEqual(actual["T3"]["effort"], "persistent")
        self.assertEqual(actual["T3"]["source"], "operator")
        self.assertFalse(actual["T1"] or actual["T2"] or actual["T4"])
        self.assertEqual(self.errors, [])

    def test_sources_and_task_profiles(self):
        f, p = self.fixture, self.page
        cli = docs.StudioFlow.studio_wire(f)
        cli.execution_backend = "codex"
        job = docs.StudioFlow.start(f)
        gate = f.wait(job, "gate")
        self.assertEqual(gate["gate"], "spec")
        home = f.home / "files"
        home.mkdir()
        (home / "sketch.png").write_bytes(fixture_png(134))
        for i in range(31):
            source_tools.record(
                home, dict(kind="read", title="技术资料 " + str(i), url="https://example.org/docs/" + str(i))
            )
        source_tools.record(
            home,
            dict(
                kind="search",
                source="tools",
                query="图表工具",
                results=[dict(title="示例", url="https://example.org")],
            ),
        )
        source_tools.record(
            home, dict(kind="tool", programs=[dict(command="svg-editor", source="unselected")])
        )
        source_tools.record(
            home, dict(kind="issue", tool="project_research", detail="来源不可用，已换用本地资料。")
        )
        source_tools.record(
            home,
            resource_files.register(
                home,
                dict(path="sketch.png", method="按草图制作", credit="设计小组", license="内部样例"),
                mode="local",
            ),
        )
        sourcing.Scope(f.store, job, "implement", "T1", "", True).collect(home)
        self.visit("w/" + job + "/home")
        p.locator(".src-card [data-action=modelSetup]").click()
        panel = p.locator("#panel")
        panel.locator("[name=auto_models]").check()
        self.assertEqual(panel.locator("[name=deep_effort]").input_value(), "max")
        panel.locator("[name=deep_effort]").select_option("persistent")
        panel.locator("[name=model_focus]").fill("复杂几何计算")
        panel.locator("button[type=submit]").click()
        panel.wait_for(state="hidden")
        settings = f.pipeline._read(job)["settings"]["task_models"]
        self.assertEqual(settings["focus"], "复杂几何计算")
        self.assertEqual(settings["deep"]["model"], "gpt-6.3-astra")
        self.assertEqual(settings["deep"]["effort"], "persistent")
        p.locator(".src-card [data-action=sources]").click()
        p.locator(".src-entry").nth(29).wait_for()
        self.assertEqual(p.locator(".src-entry").first.locator("h4").inner_text(), "sketch.png")
        self.tap("resourcePreview")
        p.locator(".src-entry img").wait_for()
        p.wait_for_function("document.querySelector('.src-entry img').naturalWidth>0")
        self.tap("earlierSources")
        p.locator(".src-entry").nth(34).wait_for()
        for kind, count in (("issue", 1), ("read", 30), ("tool", 1), ("search", 1), ("file", 1)):
            p.locator(".src-nav [data-kind=" + kind + "]").click()
            p.locator(".src-hub[data-kind=" + kind + "]").wait_for()
            self.assertEqual(p.locator(".src-entry").count(), count)
        p.set_viewport_size({"width": 775, "height": 680})
        self.assertTrue(panel.evaluate("p=>p.scrollWidth<=p.clientWidth+2"))
        p.locator(".src-policy summary").click()
        p.locator(".src-policy select").select_option("read")
        p.locator(".src-policy button[type=submit]").click()
        p.locator(".src-hub .src-hub-top strong", has_text="查阅公开资料").wait_for()
        self.assertEqual(f.pipeline._read(job)["settings"]["research_mode"], "read")
        self.assertEqual(f.pipeline.public(job)["confirmation"], gate["confirmation"])
        self.assertFalse(self.errors)
        self.assertNotIn("undefined", p.locator(".src-hub").inner_text())
