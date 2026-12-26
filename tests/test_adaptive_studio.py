"""Identical user requests can warrant different proof and presentation paths."""

import base64
import json
import unittest

import test_design_studio as studio
import test_interface_design as interfaces
import test_visual_chat as visuals

from se_agent.studio import design, documents, ui_design

VIEW_PLAN = dict(title="移动练习", views=[dict(title="起步"), dict(title="转向")])
EXPERIMENT = dict(question="转向能否及时响应", sample="无材质的操作片段", check="比对输入时间与首次位移")


class Adaptive(unittest.TestCase):
    setUp = studio.Studio.setUp
    close_server = studio.Studio.close_server
    wait = studio.Studio.wait
    wire = studio.Studio.wire
    view = studio.Studio.view
    action = studio.Studio.action

    def start(self, proposal, mode="adaptive", *, revision=None):
        wire = interfaces.wire_ui(self, marker=False)
        execute = wire._execute

        def respond(workdir, prompt, on_event, **kwargs):
            from se_agent.studio import revisions

            if prompt.startswith(design.DISCOVER):
                reply = json.dumps(proposal, ensure_ascii=False)
            elif revision and prompt.startswith(revisions.DECIDE):
                reply = json.dumps(revision, ensure_ascii=False)
            else:
                return execute(workdir, prompt, on_event, **kwargs)
            wire.prompts.append(prompt)
            on_event("cli", dict(type="result", result=reply))
            return reply, None

        wire._execute = respond
        self.prompts = wire.prompts
        self.key = self.pipeline.start(
            "让参加体验的用户预约设备并查看结果",
            dict(
                discussion_mode="poker",
                studio=True,
                engine="outcome",
                delivery_directory=str(self.home / "delivery"),
                ui_preview=mode,
            ),
        )["id"]
        return self.wait(self.key, "gate")

    def has_ui(self):
        return any(p.startswith(documents.OVERVIEW + ui_design.GUIDE) for p in self.prompts)

    def pick(self):
        self.action("reference", title="基准", data=base64.b64encode(visuals.fixture_png(1)).decode())
        (card,) = self.view()["design"]["cards"]
        self.action("adopt", card=card["id"])
        return self.wait(self.key, "gate")

    def test_realtime_study_proposes_art_and_later_operation_without_making_web_pages(self):
        ready = self.start(dict(view_plan=VIEW_PLAN, samples=[EXPERIMENT], interactive=False))
        self.assertEqual("design", ready["gate"])
        art = self.view()["design"]
        self.assertEqual(2, len(art["view_plan"]["views"]))
        self.assertFalse(art["cards"])
        self.assertFalse(art.get("batches"))
        self.assertFalse(documents.listing(self.pipeline, self.key)["documents"])
        self.assertEqual("spec", self.pick()["gate"])
        self.assertFalse(self.has_ui())
        self.assertTrue(any(EXPERIMENT["sample"] in p for p in self.prompts))
        self.assertEqual(EXPERIMENT["check"], self.view()["design"]["samples"][0]["check"])
        data = studio.portal.read(self.server, dict(view="documents", job=self.key))
        self.assertEqual(data["documents"]["interface"]["preview_pages"], 0)

    def test_clickable_without_stills(self):
        ready = self.start(dict(interactive=True, samples=["预约失败后保留输入"]))
        self.assertEqual("spec", ready["gate"])
        self.assertTrue(self.has_ui())
        self.assertIn("interface", ready["confirmation"]["documents"])
        self.assertFalse(self.view()["design"]["cards"])

    def test_both_may_be_useful(self):
        self.assertEqual("design", self.start(dict(view_plan=VIEW_PLAN, interactive=True))["gate"])
        self.assertFalse(self.has_ui())
        self.assertEqual("spec", self.pick()["gate"])
        self.assertTrue(self.has_ui())
        self.assertEqual(1, len(self.view()["design"]["cards"]))
        data = studio.portal.read(self.server, dict(view="documents", job=self.key))
        interface = data["documents"]["interface"]
        self.assertEqual(interface["preview_pages"], 4)
        still = next(
            d
            for d in data["history"]
            if d["kind"] == "interface" and d["revision"] != interface["revision"]
        )
        old = studio.portal.read(
            self.server, dict(view="documents", job=self.key, revision=still["revision"])
        )
        self.assertEqual(old["preview_pages"], 0)

    def test_no_preview_when_a_file_is_the_evidence(self):
        ready = self.start(dict(samples=[dict(sample="试导出单行记录", check="重新读入并核对内容")]))
        self.assertEqual("spec", ready["gate"])
        self.assertEqual({"technology", "product"}, set(ready["confirmation"]["documents"]))
        self.assertFalse(self.has_ui())
        self.assertTrue(any("试导出单行记录" in p for p in self.prompts))

    def test_incomplete_advice_cannot_block_planning_or_create_a_paint_request(self):
        ready = self.start(dict(views=3, view_plan=dict(views=""), interactive="no", samples=[{}, True]))
        self.assertEqual("spec", ready["gate"])
        self.assertFalse(self.has_ui())
        self.assertFalse(self.view()["design"].get("samples"))

    def test_scope_revision_preserves_adopted_card_and_experiments_without_restarting_selection(self):
        self.start(dict(view_plan=VIEW_PLAN, samples=[EXPERIMENT]))
        current = self.pick()["confirmation"]
        baseline = self.view()["design"]
        self.pipeline.chat(self.key, "补充取消预约", "revise", confirmation=current)
        ready = self.wait(self.key, "gate")
        self.assertEqual("spec", ready["gate"])
        self.assertNotEqual(current, ready["confirmation"])
        updated = self.view()["design"]
        for key in ("samples", "view_plan", "winner", "cards"):
            self.assertEqual(baseline[key], updated[key])
        self.assertIsNone(ready.get("run_id"))
        self.assertFalse(self.has_ui())

    def test_user_can_change_what_to_prove_on_a_subsequent_revision(self):
        proposal = dict(interactive=True, samples=["按钮能否找到"])
        revision = dict(
            changes=[dict(choice="提供文件交付结果")],
            approach=dict(interactive=False, samples=[dict(sample="逐项核对导出的记录")]),
        )
        current = self.start(proposal, revision=revision)["confirmation"]
        self.assertIn("interface", current["documents"])
        self.pipeline.chat(self.key, "先导出文件，不做界面了", "revise", confirmation=current)
        changed = self.wait(self.key, "gate")["confirmation"]
        self.assertNotIn("interface", changed["documents"])
        self.assertEqual(self.view()["design"]["samples"][0]["sample"], "逐项核对导出的记录")
        self.assertTrue(any("按钮能否找到" in p and "先导出文件" in p for p in self.prompts))
        self.assertTrue(any("逐项核对导出的记录" in p for p in self.prompts))
        self.assertTrue(
            any(doc["kind"] == "interface" for doc in documents.listing(self.pipeline, self.key)["history"])
        )

    def test_explicit_preference_still_wins(self):
        ready = self.start(dict(view_plan=VIEW_PLAN, interactive=True), mode="off")
        self.assertEqual("spec", ready["gate"])
        self.assertFalse(self.has_ui())
        self.assertFalse(any(p.startswith(design.DISCOVER) for p in self.prompts))
