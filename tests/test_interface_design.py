"""The same proposed design across planning, actual review, offline use and delivery."""
import json
import unittest
from pathlib import Path
from types import SimpleNamespace

import test_studio_documents as docs
from test_outcome_flow import task_request
from se_agent.contracts import InvalidState
from se_agent.studio import documents, ui_design
from se_agent.studio.briefing import Reading


SKETCH = """# 预约确认
确认区在右侧，失败保留填写内容。
~~~se-ui
<style>.layout {display:grid;grid-template-columns:1fr 260px;padding:16px}
@media(max-width:600px){.layout{grid-template-columns:1fr}}</style>
<section id="book" data-page="预约" data-state="正常" data-note="输入用途，提交后看本次编号">
<div class="layout"><label>用途<input name="memo" /></label>
<button data-go="error">提交预约</button></div></section>
<section id="empty" data-page="预约" data-state="空白"><p>没有可用时段</p><button data-go="book">更换日期</button></section>
<section id="error" data-page="预约" data-state="出错"><p>时段已占用</p><span data-show="memo">保留用途</span>
<button data-go="book">重新选择</button><button data-go="done">换到次日</button></section>
<section id="done" data-page="预约结果" data-state="正常"><p>编号 E-42</p><span data-show="memo"></span>
<button data-go="book" data-clear>新预约</button></section>
~~~"""


def wire_ui(f, marker=True):
    wire = docs.StudioFlow.studio_wire(f)
    old = wire._execute
    def simulate(workdir, prompt, on_event, **kwargs):
        if prompt.startswith(documents.OVERVIEW + ui_design.GUIDE):
            output = SKETCH
            if "编号要换颜色" in prompt:
                output = output.replace("编号 E-42", '<strong style="color: navy">编号 E-42</strong>')
        elif marker and prompt.startswith(documents.OVERVIEW + documents.GUIDES["product"]):
            output = "# 预约企划\n\n预约后能看到本人的预约编号。\n<!--se-ui-->"
        else:
            return old(workdir, prompt, on_event, **kwargs)
        wire.prompts.append(prompt)
        on_event("cli", dict(type="result", result=output))
        return output, None
    wire._execute = simulate
    return wire


class Parser(unittest.TestCase):
    def test_linked_screens_do_not_become_programs(self):
        view = ui_design.parse(SKETCH)
        self.assertEqual(["正常", "空白", "出错"], view["index"]["预约"])
        self.assertEqual(len(view["pages"]), 4)
        self.assertEqual(len(view["warnings"]), 1)
        self.assertNotIn("section", view["notes"])
        malicious = """<section data-page="清单" id="first" onclick="bad()">
        <script>bad()</script><iframe src="https://invalid/">x</iframe><form action="x">
        <svg onload="bad()"></svg><img src="file:///tmp/data" onerror="bad()">
        <input type="file"><a href="https://invalid/">外部</a></form>
        <button data-go="gone">不存在</button></section><section id="first" data-page="覆盖"></section>"""
        result = ui_design.parse(malicious)
        self.assertEqual(len(result["pages"]), 1)
        for token in ("onclick", "bad()", "iframe", "onerror", "https:", "file", "svg", "src"):
            self.assertNotIn(token, json.dumps(result["pages"]))
        self.assertIn("gone", str(result["warnings"]))
        self.assertIn("缺少唯一", str(result["warnings"]))
        self.assertTrue(ui_design.parse("只有设计说明")["warnings"])
        repeat = ui_design.standalone(SKETCH)
        self.assertEqual(repeat, ui_design.standalone(SKETCH.replace("\n", "\r\n")))
        self.assertIn("script-src 'sha256-", repeat.replace("&#x27;", "'"))
        self.assertNotIn("</script><script>bad()", ui_design.standalone("</script><script>bad()</script>" + SKETCH))

    def test_iteration_reuses_the_scene_map_and_preserves_the_original_for_redraw(self):
        for lookup in (False, True):
            r = Reading(SimpleNamespace(supports_references=lookup))
            material = dict(prior_interface=SKETCH)
            overview = r.chapters(material)["prior_interface"]
            self.assertNotIn("grid-template", str(overview))
            self.assertIn("出错", str(overview))
            if lookup:
                self.assertEqual(r.sources["previous_interface"], SKETCH)
            self.assertEqual(r.chapters(material, drawing=True)["prior_interface"], SKETCH)

    def test_summary_is_useful_without_pasting_markup(self):
        for lookup in (False, True):
            r = Reading(SimpleNamespace(supports_references=lookup))
            r.catalog["interface"] = SKETCH
            prompt, _ = r.task_prompt("实现预约", dict(action="implement"), {}, {})
            self.assertIn("输入用途", prompt)
            self.assertNotIn("grid-template", prompt)
            if lookup:
                self.assertEqual(r.sources["interface"], SKETCH)
            self.assertIn("出错", r.planning_prompt("规划", {}, {"interface": SKETCH}))


class InterfaceFlow(unittest.TestCase):
    setUp = docs.StudioFlow.setUp
    close_server = docs.StudioFlow.close_server
    wait = docs.StudioFlow.wait
    wire = docs.StudioFlow.wire
    start = docs.StudioFlow.start

    def test_redraw_one_document_pins_it_and_delivers_the_reviewed_copy(self):
        wire = wire_ui(self)
        job = self.start()
        ready = self.wait(job, "gate")
        confirm = ready["confirmation"]
        pair = documents.listing(self.pipeline, job)["documents"]
        self.assertEqual(set(pair), {"interface", "product", "technology"})
        self.assertNotIn("se-ui", pair["product"]["content"])
        self.assertEqual(pair["interface"]["content"], SKETCH)
        documents.request_preview(self.pipeline, job, dict(confirmation=confirm, feedback="编号要换颜色"))
        second = self.wait(job, "gate")
        self.assertEqual(second["gate"], "spec")
        self.assertNotEqual(confirm, second["confirmation"])
        for name in documents.TITLES:
            self.assertEqual(confirm["documents"][name], second["confirmation"]["documents"][name])
        with self.assertRaises(InvalidState):
            documents.request_preview(self.pipeline, job, dict(confirmation=confirm))
        with self.assertRaises(InvalidState):
            self.pipeline.chat(job, "确认方案", "continue", confirmation=confirm)
        self.pipeline.chat(job, "确认方案", "continue", confirmation=second["confirmation"])
        result = self.wait(job, "completed")
        release = Path(result["delivery"]["release_directory"])
        design = (release / "interface-design.md").read_text("utf8")
        self.assertIn("color: navy", design)
        self.assertEqual((release / "interface-preview.html").read_bytes(), ui_design.standalone(design).encode())
        received = [p for p in wire.prompts if task_request(p).get("action") == "implement"]
        self.assertTrue(received)
        for prompt in received:
            self.assertNotIn("<section", prompt)
            self.assertIn("输入用途", prompt)
            self.assertEqual(task_request(prompt)["interface_preview"], ui_design.summary(design))
        old = documents.listing(self.pipeline, job, confirm["documents"]["interface"])
        self.assertEqual(old["content"], SKETCH)
        self.assertFalse(result["gate"])

    def test_manual_request_when_auto_missed_visual_scope(self):
        wire_ui(self, marker=False)
        job = self.start()
        first = self.wait(job, "gate")
        self.assertNotIn("interface", first["confirmation"]["documents"])
        documents.request_preview(self.pipeline, job, dict(confirmation=first["confirmation"]))
        second = self.wait(job, "gate")
        self.assertIn("interface", second["confirmation"]["documents"])
        self.assertFalse(second.get("run_id"))

    def test_explicit_skip_does_not_force_a_third_call(self):
        wire = wire_ui(self)
        job = self.pipeline.start("按行汇总", dict(discussion_mode="poker", studio=True, engine="outcome",
                                                     ui_preview="off", delivery_directory=str(self.home / "out")))["id"]
        gate = self.wait(job, "gate")
        self.assertNotIn("interface", gate["confirmation"]["documents"])
        self.assertFalse(any(p.startswith(documents.OVERVIEW + ui_design.GUIDE) for p in wire.prompts))
