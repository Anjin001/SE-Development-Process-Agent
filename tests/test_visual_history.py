"""Consultation, same-job revisions and repair of pre-index visual libraries."""

import base64
from copy import deepcopy
import json
import os
import unittest
from unittest.mock import patch

import test_visual_chat as visuals
import test_design_studio as studio

from se_agent.contracts import InvalidReference, InvalidState, VersionConflict
from se_agent.outcome import toolchain, sourcing
from se_agent.studio import design, documents, spec_questions, visual_history, visual_brief, revisions


def answer_only(wire, seen):
    execute = wire._execute

    def respond(workdir, prompt, on_event, **options):
        if not prompt.startswith((spec_questions.GUIDE, spec_questions.OWNER)):
            return execute(workdir, prompt, on_event, **options)
        seen.append((toolchain.researching(), sourcing.current() is not None, prompt))
        reply = "找到了候选工具，还需要实际运行才能确认。"
        on_event("cli", dict(type="result", result=reply))
        return reply, None

    wire._execute = respond


def lose_index(f, key):
    before = f.pipeline._read(key)
    old = before["design"]
    new = design.carry({}, old["binding"], old["mode"])
    new.update(step="choose", serial=old["serial"] + 1, directions=[], remote=[], recommended=[], results=[])
    f.pipeline._update(key, design=new)
    return visual_history.export(before)


class History(unittest.TestCase):
    setUp = visuals.StudioConversation.setUp
    close_server = visuals.StudioConversation.close_server
    wait = visuals.StudioConversation.wait
    wire = visuals.StudioConversation.wire
    action = visuals.StudioConversation.action
    view = visuals.StudioConversation.view
    prepare = visuals.StudioConversation.prepare
    add = visuals.StudioConversation.add
    submit = visuals.StudioConversation.submit

    def test_ask_then_revise_preserves_choice_over_earlier_reference_without_reapproval(self):
        cli = self.prepare(research_mode="read")
        self.add(1)
        self.submit("参考第一张做一版", dict(action="draw", count=1, refs=[1], title="预约首页"))
        original = self.view()["design"]["cards"]
        self.action("adopt", card=original[-1]["id"])
        a = self.wait(self.key, "gate")
        self.assertEqual(a["gate"], "spec")
        docs = documents.listing(self.pipeline, self.key)
        seen = []
        answer_only(cli, seen)
        asked = self.pipeline.chat(
            self.key, "能否查一下这个工具？", "ask_spec", confirmation=a["confirmation"]
        )
        self.assertEqual(asked["confirmation"], a["confirmation"])
        self.assertEqual(asked["gate"], "spec")
        self.assertIsNone(asked.get("run_id"))
        self.assertEqual(seen[0][:2], (True, True))
        self.assertIn("[参考 #1]", seen[0][2])
        self.assertIn("找到了候选工具", asked["messages"][-1]["text"])
        self.assertEqual(self.view()["design"]["cards"], original)
        self.assertEqual(documents.listing(self.pipeline, self.key)["documents"], docs["documents"])
        with self.assertRaises(InvalidState):
            self.pipeline.chat(self.key, "旧页面", "ask_spec", confirmation={"version": -1})
        self.assertEqual(len(seen), 1)
        direct = self.pipeline.chat(self.key, "把旧的选稿换了会怎么样？")
        self.assertEqual(direct["confirmation"], a["confirmation"])
        # Reproduce a legacy job where references still point to the source of the winner.
        legacy = self.view()["design"]
        legacy["picks"] = [{"id": original[0]["id"], "use": "初始草稿"}]
        self.pipeline._update(self.key, design=legacy)
        self.pipeline.chat(self.key, "新增取消预约", "revise", confirmation=a["confirmation"])
        ready = self.wait(self.key, "gate")
        self.assertEqual(ready["gate"], "spec")
        art = self.view()["design"]
        self.assertEqual(art["cards"], original)
        self.assertEqual(art["previous_choice"], original[-1]["id"])
        self.assertEqual(art["winner"], original[1]["id"])
        self.assertEqual(art["picks"], [dict(id=original[1]["id"], use="")])
        self.assertFalse(art.get("proposed") or art.get("task"))
        self.assertEqual(len(self.fake.draws), 1)
        self.assertIn("本版主稿为方案 #2", art["basis"])
        self.assertNotEqual(ready["confirmation"], a["confirmation"])
        self.assertIsNone(ready.get("run_id"))
        self.assertEqual(ready["visual_chat"]["adopted"][0]["number"], 2)
        updated = documents.listing(self.pipeline, self.key)["documents"]
        self.assertEqual(updated["interface"]["content"], docs["documents"]["interface"]["content"])
        self.assertNotEqual(updated["interface"]["revision"], docs["documents"]["interface"]["revision"])
        with self.assertRaises(VersionConflict):
            self.pipeline.chat(self.key, "旧页点击修改", "revise", confirmation=a["confirmation"])
        self.action("reselect", confirmation=ready["confirmation"])
        self.submit("对比一下", dict(action="reply", reply="保留这两张。"), command="visual_ask")
        self.assertEqual(self.fake.plans[-1]["方案目录"], visual_brief.catalog(art))
        self.assertEqual(self.fake.plans[-1]["正式主稿与辅助稿"][0]["number"], 2)
        self.action("skip")
        self.assertEqual(self.pipeline.public(self.key)["confirmation"], ready["confirmation"])

    def test_requested_reselection_keeps_entire_composition_and_no_implicit_adoption(self):
        wire = self.prepare()
        self.add(1)
        self.add(2)
        refs = [{"number": 2, "use": "主体"}, {"number": 1, "use": "配色"}]
        self.submit("选择主辅", dict(action="adopt", refs=refs))
        self.action("adopt_set", refs=refs)
        self.wait(self.key, "gate")
        old = self.view()["design"]
        execute = wire._execute

        def respond(workdir, prompt, on_event, **opts):
            if prompt.startswith(revisions.DECIDE):
                reply = json.dumps(
                    dict(changes=["变更布局"], revisit_visual="用户要求重新比较"), ensure_ascii=False
                )
                on_event("cli", dict(type="result", result=reply))
                return reply, None
            return execute(workdir, prompt, on_event, **opts)

        wire._execute = respond
        self.pipeline.chat(self.key, "希望重新挑选布局", "revise")
        current = self.wait(self.key, "gate")
        self.assertEqual(current["gate"], "design")
        art = self.view()["design"]
        self.assertEqual(art["previous_set"], old["adopted_set"])
        self.assertEqual(art["picks"], old["adopted_set"])
        self.assertFalse(art.get("winner") or art.get("task"))
        self.submit("比较一下", dict(action="reply", reply="保留两份"), command="visual_ask")
        self.assertEqual([item["number"] for item in self.fake.plans[-1]["前版已选"]], [2, 1])
        self.action("retain", card=old["winner"])
        final = self.wait(self.key, "gate")
        self.assertEqual(final["gate"], "spec")
        self.assertEqual(self.view()["design"]["adopted_set"], old["adopted_set"])
        self.assertIsNone(final.get("run_id"))
        self.assertFalse(self.fake.draws)

    def test_mixed_references_keep_prototype_notes_and_attach_only_real_images(self):
        self.prepare()
        self.action("generate", count=1)
        self.wait(self.key, "gate")
        self.add(3)
        self.submit("参考排版和颜色", dict(action="draw", refs=[dict(number=1, use="排版"), 2]))
        prompt, files = self.fake.draws[0]
        self.assertIn("文字或原型说明", prompt)
        self.assertIn("排版", prompt)
        self.assertIn("所附原图依次为 #2", prompt)
        self.assertEqual(files, [visuals.fixture_png(3)])

    def test_prototype_count_follows_the_budget(self):
        self.prepare()
        row = self.pipeline._read(self.key)
        with self.assertRaises(InvalidReference):
            self.action("generate", count=row["settings"]["max_calls"] + 1)
        with patch.object(self.pipeline, "_spawn"):
            self.action("generate", count=8)
        self.assertEqual(self.view()["design"]["pending"][0]["remaining"], 8)

    def test_local_selection_checkpoint_excludes_pending_work_and_handles_reassigned_numbers(self):
        self.prepare()
        self.add(1)
        self.add(2)
        self.submit("深化", dict(action="draw", count=1, refs=[1]))
        original = self.view()["design"]["cards"]
        self.action("adopt", card=original[-1]["id"])
        ready = self.wait(self.key, "gate")
        self.action("reselect", confirmation=ready["confirmation"])
        self.action("picks", refs=[dict(number=2, use="尝试另一方向")])
        lose_index(self, self.key)
        self.assertTrue(self.view()["recoverable"])
        self.add(5)
        with patch.object(self.pipeline, "_spawn", side_effect=AssertionError):
            self.action("restore_history", checkpoint=True)
        now = self.view()
        self.assertFalse(now["recoverable"])
        self.assertEqual(now["unlisted"], 0)
        art = now["design"]
        self.assertEqual(art["cards"][0]["number"], 1)
        self.assertEqual(art["cards"][3]["number"], 4)
        self.assertEqual(art["cards"][3]["parent"], art["cards"][1]["id"])
        self.assertEqual(art["previous_choice"], art["cards"][3]["id"])
        self.assertEqual(art["picks"][0]["id"], art["cards"][0]["id"])
        self.assertFalse(art.get("task") or art.get("winner"))
        self.assertEqual(self.pipeline.public(self.key)["gate"], "design")

    def test_recovered_baseline_does_not_auto_apply_or_bill(self):
        self.prepare()
        self.add(1)
        self.submit("深化", dict(action="draw", count=1, refs=[1]))
        original = self.view()["design"]["cards"]
        self.action("adopt", card=original[-1]["id"])
        ready = self.wait(self.key, "gate")
        self.action("reselect", confirmation=ready["confirmation"])
        lose_index(self, self.key)
        calls = self.pipeline._read(self.key)["planning_calls"]
        self.action("restore_history", checkpoint=True)
        art = self.view()["design"]
        self.assertEqual(art["cards"], original)
        self.assertEqual(art["picks"][0]["id"], original[-1]["id"])
        self.assertFalse(art.get("winner") or art.get("task"))
        self.assertEqual(self.pipeline._read(self.key)["planning_calls"], calls)

    def test_snapshot_can_be_relinked_without_a_model_or_spec_change(self):
        self.prepare()
        self.add(3)
        self.submit("只做一张", dict(action="draw", count=1, refs=[1], title="新方案"))
        index = lose_index(self, self.key)
        current = self.view()
        self.assertEqual(current["unlisted"], 2)
        self.assertEqual(self.pipeline.public(self.key)["visual_chat"]["unlisted"], 2)
        calls = self.pipeline._read(self.key)["planning_calls"]
        with patch.object(self.pipeline, "_spawn", side_effect=AssertionError):
            result = self.action("restore_history", index=index)
        self.assertEqual((result["added"], result["images"]), (2, 2))
        view = self.view()
        self.assertEqual(view["unlisted"], 0)
        row = self.pipeline._read(self.key)
        self.assertEqual(visual_history.export(row), index)
        self.assertEqual(row["planning_calls"], calls)
        self.assertEqual(row["gate"], "design")
        self.assertFalse(row["run_id"])
        tag = view["design"]["cards"][-1]["id"]
        proof = design.listing(self.pipeline, row, {"receipt": tag})
        self.assertEqual(proof["sha"], index["cards"][-1]["image"])
        with self.assertRaises(InvalidState):
            design.command(
                self.pipeline, self.key, dict(op="restore_history", token=current["token"], index=index)
            )
        with self.assertRaises(InvalidState):
            self.action("restore_history", index=index)

    def test_import_keeps_distinct_annotations_for_one_shared_image(self):
        self.prepare()
        self.add(1)
        row = self.pipeline._read(self.key)
        art = row["design"]
        source = art["cards"][0]
        with self.pipeline.db.tx() as db:
            design._append(
                db, self.key, art, "# 派生原型\n\n沿用图片，修改布局", source["id"], "", "", source["image"]
            )
            design._write(self.pipeline, row, art)
        index = lose_index(self, self.key)
        self.action("restore_history", index=index)
        restored = self.view()["design"]["cards"]
        self.assertEqual(len(restored), 2)
        self.assertEqual(restored[1]["parent"], restored[0]["id"])
        self.assertNotEqual(restored[0]["sha"], restored[1]["sha"])
        self.assertEqual(restored[0]["image"]["sha"], restored[1]["image"]["sha"])

    def test_explicit_design_works_even_if_automatic_preview_is_off(self):
        _, self.key = studio.begin(self, mode="off")
        self.assertEqual(self.wait(self.key, "gate")["gate"], "spec")
        # Explicitly talking about visuals is a deliberate change of preference for this round.
        sign = self.pipeline.public(self.key)["confirmation"]
        self.action("open_visual", confirmation=sign)
        self.add(1)
        card = self.view()["design"]["cards"][0]
        self.action("adopt", card=card["id"])
        self.wait(self.key, "gate")
        row = self.pipeline._read(self.key)
        basis = design.snapshot(self.pipeline.db, row)
        self.assertEqual(basis["card"]["id"], card["id"])
        self.assertEqual(design.snapshot(self.pipeline.db, dict(row, phase=row["phase"] + 1)), {})
        old = dict(row["design"], chosen=[{"id": "sample", "scope": ["develop"]}])
        carried = design.carry(old, "new", "art", new_phase=True)
        self.assertEqual(carried["chosen"], [])
        self.assertEqual(carried["previous_choice"], card["id"])
        self.assertFalse(carried.get("manual"))
        self.assertEqual(carried["step"], "choose")

    def test_bad_manifest_does_not_partially_restore_or_overwrite_new_work(self):
        self.prepare()
        self.add(2)
        self.add(3)
        index = lose_index(self, self.key)
        self.add(4)
        old = self.view()["design"]
        for field, value in [("job", "another"), ("project", "different")]:
            with self.assertRaises(InvalidReference):
                self.action("restore_history", index=dict(index, **{field: value}))
        for field, value in [
            ("text", "0" * 64),
            ("parents", [2]),
            ("image", "../other"),
            ("receipt", "1" * 64),
        ]:
            broken = deepcopy(index)
            broken["cards"][1][field] = value
            with self.assertRaises((InvalidState, InvalidReference)):
                self.action("restore_history", index=broken)
            self.assertEqual(self.view()["design"], old)
        self.action("restore_history", index=index)
        new = self.view()["design"]["cards"]
        self.assertEqual(new[0], old["cards"][0])
        self.assertEqual(new[-1]["number"], 3)
        self.assertEqual(new[-1]["archived_number"], 2)

    def test_original_choice_and_explicit_return_reuse_every_document(self):
        self.prepare()
        self.add(1)
        card = self.view()["design"]["cards"][0]
        with self.assertRaises(InvalidState):
            self.action("return_spec")
        self.action("adopt", card=card["id"])
        ready = self.wait(self.key, "gate")
        calls = self.pipeline._read(self.key)["planning_calls"]
        for op in ("return_spec", "adopt", "adopt_set"):
            with patch.object(self.pipeline, "_spawn", side_effect=AssertionError("should not dispatch")):
                self.action("reselect", confirmation=ready["confirmation"])
                if op == "adopt_set":
                    self.action("propose_set", refs=[dict(number=1, use="")])
                    self.action(op, refs=[dict(number=1, use="")])
                else:
                    self.action(op, card=card["id"])
            after = self.pipeline.public(self.key)
            self.assertEqual(after["confirmation"], ready["confirmation"])
            self.assertEqual(after["gate"], "spec")
            self.assertEqual(after["visual_chat"]["adopted"][0]["number"], 1)
            self.assertEqual(self.pipeline._read(self.key)["planning_calls"], calls)
            self.assertIsNone(after["run_id"])

    def test_old_partial_batch_cannot_silently_continue_after_change(self):
        old = dict(
            binding="a",
            cards=[dict(number=1, id="prev")],
            batches=[dict(state="partial", number=1)],
            task={"batch": 1},
            winner="prev",
            proposed=[dict(id="prev")],
            requests={"sent": "once"},
        )
        current = design.carry(old, "b", "art")
        self.assertNotIn("task", current)
        self.assertNotIn("winner", current)
        self.assertNotIn("proposed", current)
        self.assertEqual(current["batches"][0]["state"], "archived")
        self.assertEqual(old["batches"][0]["state"], "partial")
        self.assertEqual(current["requests"], old["requests"])

    def test_image_only_recovery_never_guesses_titles(self):
        self.prepare()
        self.add(8)
        lose_index(self, self.key)
        self.action("restore_history", images_only=True)
        card = self.view()["design"]["cards"][0]
        self.assertIn("历史原图", card["title"])
        self.assertFalse(card.get("receipt"))


@unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires local Playwright")
class HistoryUI(unittest.TestCase):
    setUp = visuals.VisualDesk.setUp
    window = visuals.VisualDesk.window
    button = visuals.VisualDesk.button
    goto = visuals.VisualDesk.goto

    def test_restore_from_file_then_open_and_reload(self):
        f, p = self.fixture, self.page
        self.cli, self.job = studio.begin(f, mode="art")
        f.wait(self.job, "gate")
        for number in (1, 2):
            row = f.pipeline._read(self.job)
            token = design._token(self.job, row["design"])
            design.command(
                f.pipeline,
                self.job,
                dict(
                    op="reference",
                    token=token,
                    title=f"原稿 {number}",
                    data=base64.b64encode(visuals.fixture_png(number)).decode(),
                ),
            )
        index = lose_index(f, self.job)
        self.goto("home")
        p.get_by_text("候选列表里缺少", exact=False).first.wait_for()
        self.goto("atelier")
        p.locator('[data-action="dsRecover"]').click()
        p.locator('#panel input[type="file"]').set_input_files(
            dict(
                name="SE-Agent-visual-index.json",
                mimeType="application/json",
                buffer=json.dumps(index).encode(),
            )
        )
        p.get_by_role("button", name="按索引找回").click()
        p.locator(".va-card").nth(1).wait_for()
        p.reload()
        p.locator(".va-card").nth(1).wait_for()
        self.assertEqual(p.locator(".va-card").count(), 2)
        p.locator(".va-card .ds-stage").first.click()
        p.locator(".va-display img").wait_for()
        self.assertEqual(f.pipeline.public(self.job)["gate"], "design")

    def test_native_checkpoint_can_be_restored_directly(self):
        f, p = self.fixture, self.page
        self.cli, self.job = studio.begin(f, mode="art")
        f.wait(self.job, "gate")
        row = f.pipeline._read(self.job)
        token = design._token(self.job, row["design"])
        design.command(
            f.pipeline,
            self.job,
            dict(
                op="reference",
                token=token,
                title="本地记录",
                data=base64.b64encode(visuals.fixture_png(7)).decode(),
            ),
        )
        lose_index(f, self.job)
        self.goto("atelier")
        p.locator('[data-action="dsRecover"]').click()
        p.locator('[data-action="dsRestoreLocal"]').click()
        p.locator(".va-card").first.wait_for()
        self.assertEqual(p.locator(".va-card").count(), 1)
        self.assertEqual(f.pipeline._read(self.job)["design"]["cards"][0]["title"], "本地记录")
        self.assertEqual(f.pipeline.public(self.job)["gate"], "design")

    def test_browsing_is_read_only_and_design_discussion_has_a_way_back(self):
        f, p = self.fixture, self.page
        self.cli, self.job = studio.begin(f, mode="art")
        f.wait(self.job, "gate")

        def act(op, **extra):
            art = f.pipeline._read(self.job)["design"]
            design.command(f.pipeline, self.job, dict(op=op, token=design._token(self.job, art), **extra))

        act("reference", title="参考", data=base64.b64encode(visuals.fixture_png(4)).decode())
        art = f.pipeline._read(self.job)["design"]
        act("adopt", card=art["cards"][0]["id"])
        ready = f.wait(self.job, "gate")
        original = f.pipeline._read(self.job)
        self.goto("proposal")
        p.get_by_role("link", name="查看美术稿").click()
        p.locator('[data-action="dsReselect"]').wait_for()
        self.assertEqual(f.pipeline._read(self.job)["design"], original["design"])
        self.assertEqual(f.pipeline.public(self.job)["confirmation"], ready["confirmation"])
        for page in ("home", "proposal", "atelier"):
            self.goto("atelier")
            p.locator('[data-action="dsReselect"]').click()
            p.locator('[data-action="vaBack"]').wait_for()
            self.goto(page)
            back = p.locator('[data-action="vaBack"]')
            back.wait_for()
            back.click()
            p.locator(".signoff [data-action=confirm]").wait_for()
            self.assertEqual(f.pipeline.public(self.job)["confirmation"], ready["confirmation"])
            self.assertEqual(f.pipeline._read(self.job)["planning_calls"], original["planning_calls"])
            self.assertIsNone(f.pipeline.public(self.job)["run_id"])
        self.assertFalse(self.errors)

    def test_dialogue_history_has_pages(self):
        f, p = self.fixture, self.page
        self.cli, self.job = studio.begin(f, mode="auto")
        f.wait(self.job, "gate")
        for n in range(81):
            f.pipeline._message(self.job, "user", f"历史留言 {n:03d}")
        self.goto("home")
        p.locator('[data-action="timeline"]').first.click()
        p.locator('#jobTimeline [data-stream="messages"]').click()
        first = p.locator("#jobTimeline li").first
        first.get_by_text("历史留言 080").wait_for()
        p.locator("#jobTimeline [data-older]").click()
        p.locator("#jobTimeline li").nth(79).wait_for()
        p.locator("#jobTimeline [data-older]").click()
        p.locator("#jobTimeline").get_by_text("历史留言 000").wait_for()
        self.assertEqual(p.locator("#jobTimeline").get_by_text("历史留言 080").count(), 1)

    def test_enter_answers_a_question_and_change_button_explicitly_revises(self):
        f, p = self.fixture, self.page
        self.cli, self.job = studio.begin(f, mode="auto")
        before = f.wait(self.job, "gate")
        seen = []
        answer_only(self.cli, seen)
        self.goto("home")
        p.locator("#compose").fill("能否查一下工具？")
        p.locator("#compose").press("Enter")
        p.get_by_text("找到了候选工具", exact=False).first.wait_for()
        self.assertEqual(f.pipeline.public(self.job)["confirmation"], before["confirmation"])
        self.assertEqual(len(seen), 1)
        p.locator("#compose").fill("只想讨论另一个方向")
        p.locator("#specAsk").click()
        p.locator(".vs-receipt").nth(1).wait_for()
        self.assertTrue(seen[0][2].startswith(spec_questions.OWNER))
        self.assertTrue(seen[1][2].startswith(spec_questions.GUIDE))
        self.assertEqual(f.pipeline.public(self.job)["confirmation"], before["confirmation"])
        p.locator("#compose").fill("请加上取消预约")
        p.locator("#specChange").click()
        p.get_by_text("已收到修改", exact=False).first.wait_for()
        self.assertNotEqual(f.wait(self.job, "gate")["confirmation"], before["confirmation"])
