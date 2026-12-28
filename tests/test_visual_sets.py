"""Exercise grouped visual proposals using isolated SQLite jobs and the image CLI fixture."""

from copy import deepcopy
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import test_visual_chat as visuals
from test_visual_history import lose_index

from se_agent.contracts import InvalidReference, InvalidState
from se_agent.studio import design


def proposal():
    return dict(
        action="views",
        title="馆藏台",
        brief="同一组紧凑的场景",
        views=[
            dict(title="总览", prompt="查看目录"),
            dict(title="操作", prompt="登记入库"),
            dict(title="异常", prompt="无权限时的提示"),
        ],
    )


class Sets(unittest.TestCase):
    setUp = visuals.StudioConversation.setUp
    close_server = visuals.StudioConversation.close_server
    wait = visuals.StudioConversation.wait
    wire = visuals.StudioConversation.wire
    action = visuals.StudioConversation.action
    view = visuals.StudioConversation.view
    prepare = visuals.StudioConversation.prepare
    add = visuals.StudioConversation.add
    submit = visuals.StudioConversation.submit

    def art(self):
        return self.view()["design"]

    def generate(self, draft, n):
        self.action("make_views", draft=draft, draws=n)
        return self.wait(self.key, "gate")

    def test_recommend_review_replace_only_one_then_adopt_the_complete_set(self):
        self.prepare()
        # Even a mistaken request to draw from a suggestion call cannot start generation.
        self.submit("先想一套图", dict(proposal(), action="draw", sequence=True), suggest_views=True)
        plan = self.art()["view_plan"]
        self.assertEqual(len(plan["views"]), 3)
        self.assertFalse(self.fake.draws)
        plan["views"].append(dict(title="结果", prompt="入库成功"))
        calls = self.pipeline._read(self.key)["planning_calls"]
        self.action("save_views", draft=plan)
        self.assertEqual(self.pipeline._read(self.key)["planning_calls"], calls)
        self.assertEqual(self.art()["view_plan"], plan)
        with self.assertRaises(InvalidReference):
            self.action("make_views", draft=plan, draws=3)
        self.assertFalse(self.fake.draws)
        ready = self.generate(plan, 4)
        self.assertEqual(ready["gate"], "design")
        self.assertEqual(len(self.fake.draws), 4)
        self.assertEqual([data for _, data in self.fake.draws[1:]], [[visuals.fixture_png(101)]] * 3)
        first = self.art()["view_sets"][0]
        self.assertEqual([v["number"] for v in first["views"]], [1, 2, 3, 4])
        second = deepcopy(first)
        second["based_on"] = first["number"]
        view = second["views"][1]
        view.update(replace=view.pop("number"), prompt="重新设计表单，保留布局")
        ready = self.generate(second, 1)
        self.assertEqual(len(self.fake.draws), 5)
        self.assertEqual(self.fake.draws[-1][1], [visuals.fixture_png(101), visuals.fixture_png(102)])
        self.assertIn("重新设计表单", self.fake.draws[-1][0])
        old, new = self.art()["view_sets"]
        self.assertEqual(old, first)
        self.assertEqual([v["number"] for v in new["views"]], [1, 5, 3, 4])
        self.assertEqual(new["views"][1]["replaced"], 2)
        self.assertFalse(self.art().get("winner"))
        self.action("propose_views", group=2)
        pending = self.pipeline.public(self.key)
        self.assertEqual(pending["gate"], "design")
        self.assertIsNone(pending["run_id"])
        self.assertEqual([r["number"] for r in pending["visual_chat"]["proposed"]], [1, 5, 3, 4])
        self.action("adopt_set", refs=pending["visual_chat"]["proposed"])
        signed = self.wait(self.key, "gate")
        self.assertEqual(signed["gate"], "spec")
        self.assertIsNone(signed["run_id"])
        self.assertEqual(signed["visual_chat"]["view_sets"]["adopted"]["number"], 2)
        unchanged = self.art()["view_sets"]
        self.pipeline.chat(self.key, "新增撤销操作", "revise", confirmation=signed["confirmation"])
        v2 = self.wait(self.key, "gate")
        self.assertEqual(v2["gate"], "spec")
        self.assertEqual(self.art()["view_sets"], unchanged)
        self.assertEqual(v2["visual_chat"]["view_sets"]["adopted"]["number"], 2)

    def test_keep_only_assemble_resume_history_and_restore(self):
        self.prepare()
        self.add(1)
        self.add(2)
        initial = dict(title="方向 A", views=[dict(title="入口", number=2), dict(title="操作", number=1)])
        with patch.object(self.pipeline, "_spawn", side_effect=AssertionError("unexpected dispatch")):
            self.action("make_views", draft=initial, draws=0)
        self.assertFalse(self.fake.draws)
        initial["views"] += [dict(title="补充一"), dict(title="补充二")]
        self.fake.fail = 2
        self.generate(initial, 2)
        self.assertEqual(self.art()["batches"][0]["state"], "partial")
        with self.assertRaises(InvalidState):
            self.action("propose_views", group=2)
        self.submit("先画一张别的", dict(action="draw", count=1, title="独立方向", refs=[]))
        self.action("resume_batch", batch=1)
        self.wait(self.key, "gate")
        self.assertEqual(self.fake.draws[-1][1], [visuals.fixture_png(2)])
        self.assertEqual(len(self.art()["view_sets"]), 2)
        self.assertEqual([v.get("number") for v in self.art()["view_sets"][1]["views"]], [2, 1, 3, 5])
        index = lose_index(self, self.key)
        self.add(8)
        self.action("restore_history", index=index)
        self.assertEqual([v.get("number") for v in self.art()["view_sets"][1]["views"]], [3, 2, 4, 6])
        lose_index(self, self.key)
        self.action("restore_history", checkpoint=True)
        self.assertEqual([v.get("number") for v in self.art()["view_sets"][1]["views"]], [3, 2, 4, 6])
        self.assertNotIn("task", self.art())

    def test_two_groups_with_the_same_assets_keep_the_chosen_direction(self):
        self.prepare()
        self.add(1)
        self.add(2)
        for direction in ("清晰布局", "插画优先"):
            self.action(
                "make_views",
                draws=0,
                draft=dict(
                    title="候选",
                    brief=direction,
                    keep="相同字体",
                    views=[dict(number=1, title="入口"), dict(number=2, title="详情")],
                ),
            )
        self.submit("选第一套", dict(action="adopt", group=1))
        self.assertEqual(self.art()["proposed_view_set"], 1)
        self.submit("对比后试试第二套", dict(action="adopt", group=2))
        self.assertEqual(self.art()["proposed_view_set"], 2)
        self.assertFalse(self.art().get("winner"))
        self.action("propose_views", group=1)
        self.action("adopt_set", refs=self.pipeline.public(self.key)["visual_chat"]["proposed"])
        confirmed = self.wait(self.key, "gate")
        self.assertEqual(confirmed["visual_chat"]["view_sets"]["adopted"]["number"], 1)
        self.assertIsNone(confirmed["run_id"])
        art = self.art()
        self.assertIn("清晰布局", art["basis"])
        self.assertIn("相同字体", art["basis"])
        self.assertNotIn("插画优先", art["basis"])
        self.assertFalse(self.fake.draws)
        self.assertFalse(design.same_choice(dict(art, reselect=True), art["winner"], design.selected(art), 2))
        self.assertTrue(design.same_choice(dict(art, reselect=True), art["winner"], design.selected(art), 1))

    def test_mapping_group_history_keeps_lineage_and_identical_images_in_distinct_directions(self):
        from se_agent.studio import visual_sets

        art = {"cards": [dict(number=n, id=str(n), image={"sha": str(n)}, title=str(n)) for n in (2, 4)]}
        record = dict(title="同名", views=[dict(title="首页", number=2, replaced=1)])
        records = [dict(record, brief="方向一"), dict(record, brief="方向二", based_on=1)]
        for _ in range(2):
            self.assertEqual(visual_sets.restore(art, records, {1: 2, 2: 4}), {1: 1, 2: 2})
            self.assertEqual(len(art["view_sets"]), 2)
            self.assertEqual(art["view_sets"][1]["views"][0]["replaced"], 2)
            self.assertEqual(art["view_sets"][1]["views"][0]["number"], 4)
            self.assertEqual(art["view_sets"][1]["based_on"], 1)
        self.assertIsNone(visual_sets.preview(art)["adopted"])

    def test_group_reference_errors_are_atomic(self):
        self.prepare()
        self.add(1)
        before = self.art()
        with self.assertRaises(InvalidReference):
            self.action("make_views", draft=dict(views=[{"number": 90}]), draws=0)
        with self.assertRaises(InvalidReference):
            self.action("make_views", draft=dict(views=[{"number": 1, "replace": 1}]), draws=0)
        with self.assertRaises(InvalidReference):
            self.action("propose_views", group=9)
        self.assertEqual(self.art(), before)
        self.submit("只聊", proposal(), command="visual_ask")
        self.assertNotIn("view_plan", self.art())
        self.assertFalse(self.fake.draws)

    def test_only_the_adopted_set_is_exported(self):
        self.prepare()
        original = self.fake.original
        packets = []

        def observe(workdir, prompt, on_event, **options):
            # Read the actual branch files before the isolated checkout is released.
            line = prompt.splitlines()[-1]
            if '"design_context":' in line:
                ctx = json.loads(line)["design_context"]
                folder = Path(workdir)
                index = json.loads((folder / ctx["reference_index"]).read_bytes())
                images = [(v["number"], (folder / v["path"]).read_bytes()) for v in index["assets"]]
                packets.append((ctx, index["primary"], images))
            return original(workdir, prompt, on_event, **options)

        self.fake.original = observe
        for i in range(1, 4):
            self.add(i)
        self.action(
            "make_views",
            draft=dict(title="方向", views=[dict(title="主视图", number=3), dict(title="展开", number=1)]),
            draws=0,
        )
        self.action("propose_views", group=1)
        self.action("adopt_set", refs=self.pipeline.public(self.key)["visual_chat"]["proposed"])
        ready = self.wait(self.key, "gate")
        self.pipeline.chat(self.key, "确认", "continue", confirmation=ready["confirmation"])
        result = self.wait(self.key, "completed", seconds=230)
        release = Path(result["delivery"]["release_directory"])
        audit = json.loads((release / "design-record.json").read_text("utf8"))
        self.assertEqual([v["number"] for v in audit["view_set"]["views"]], [3, 1])
        self.assertEqual((release / "concept-reference.png").read_bytes(), visuals.fixture_png(3))
        self.assertEqual([c["card"]["number"] for c in audit["companions"]], [1])
        self.assertEqual((release / audit["companions"][0]["file"]).read_bytes(), visuals.fixture_png(1))
        self.assertTrue(packets)
        for ctx, primary, images in packets:
            self.assertEqual(ctx["primary_number"], 3)
            self.assertEqual((ctx["ready_images"], ctx["expected_images"]), (2, 2))
            self.assertTrue(ctx["reference_index"].endswith("/manifest.json"))
            self.assertEqual(primary, 3)
            self.assertEqual(images, [(3, visuals.fixture_png(3)), (1, visuals.fixture_png(1))])
            self.assertNotIn("reference_issues", ctx)
        self.assertFalse(any(".se-local" in f.parts for f in release.rglob("*")))

    def test_add_views_to_an_existing_choice_without_promoting_drafts_or_starting_development(self):
        self.prepare()
        for i in range(1, 6):
            self.add(i)
        self.action("make_views", draft=dict(title="资料详情", views=[
            dict(title="空白页", number=5), dict(title="出错页", number=3)]), draws=0)
        self.submit("采用 2，以 4 为辅助", dict(action="adopt", refs=[2,4]))
        first = self.submit("确认", dict(action="adopt"))
        self.action("open_visual", confirmation=first["confirmation"])
        self.action("propose_views", group=1, keep_primary=True)
        proposed = self.pipeline.public(self.key)["visual_chat"]
        self.assertEqual([v["number"] for v in proposed["adopted"]], [2,4])
        self.assertEqual([v["number"] for v in proposed["proposed"]], [2,4,5,3])
        self.action("picks", refs=proposed["picks"])
        self.assertFalse(self.art().get("proposed"))
        self.submit("把整套详情附在原主稿后面", dict(action="adopt", group=1, keep_primary=True))
        self.action("adopt_set",refs=self.pipeline.public(self.key)["visual_chat"]["proposed"])
        signed = self.wait(self.key, "gate")
        self.assertEqual(signed["gate"], "spec")
        self.assertIsNone(signed["run_id"])
        self.assertEqual([v["number"] for v in signed["visual_chat"]["adopted"]], [2,4,5,3])
        self.assertFalse(self.fake.draws)


@unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires local Playwright")
class SetUI(unittest.TestCase):
    setUp = visuals.VisualDesk.setUp
    window = visuals.VisualDesk.window
    button = visuals.VisualDesk.button
    goto = visuals.VisualDesk.goto
    seed = visuals.VisualDesk.seed

    def test_recommend_edit_add_replace_and_use_group(self):
        self.seed()
        p = self.page
        p.set_viewport_size({"width": 1500, "height": 940})
        self.fake.answers.append(proposal())
        p.locator("[data-action=vsSuggest]").click()
        p.locator("[data-action=vsPlan]").click()
        p.locator(".vs-editor").wait_for()
        self.assertFalse(self.fake.draws)
        self.assertEqual(p.locator(".vs-row").count(), 3)
        p.locator("#vsAdd").click()
        p.locator(".vs-title").last.fill("结果")
        p.locator(".vs-prompt").last.fill("入库成功")
        p.locator("#vsSave").click()
        p.locator(".vs-editor").wait_for(state="hidden")
        p.reload()
        p.locator("[data-action=vsPlan]").click()
        p.locator(".vs-editor").wait_for()
        self.assertEqual(p.locator(".vs-row").count(), 4)
        self.assertEqual(p.locator("#vsMake").inner_text(), "确认绘制 4 张")
        p.set_viewport_size({"width": 390, "height": 840})
        self.assertTrue(p.locator("#vsMake").is_visible())
        self.assertLessEqual(p.locator(".vs-editor .diabody").evaluate("n=>n.scrollWidth-n.clientWidth"), 1)
        p.set_viewport_size({"width": 1500, "height": 940})
        p.locator("#vsMake").click()
        p.locator(".vs-group [data-action=vsPropose]").first.wait_for(timeout=22000)
        self.assertEqual(len(self.fake.draws), 4)
        p.locator(".vs-group[open] .vs-thumb [data-action=vsReplace]").nth(1).click()
        self.assertEqual(p.locator("#vsMake").inner_text(), "确认绘制 1 张")
        p.locator(".vs-prompt").nth(1).fill("窗口变窄")
        p.locator("#vsMake").click()
        p.locator(".vs-group[data-group='2'] [data-action=vsPropose]").wait_for(timeout=22000)
        self.assertEqual(len(self.fake.draws), 5)
        self.assertEqual(p.locator(".vs-group").count(), 2)
        p.locator(".vs-group[open] .vs-thumb [data-action=vsOpen]").nth(1).click()
        p.locator("#va-save[download='SE-Agent-5.png']").wait_for()
        p.keyboard.press("ArrowRight")
        p.locator("#va-save[download='SE-Agent-3.png']").wait_for()
        p.keyboard.press("Escape")
        p.locator(".vs-group[open] [data-action=vsPropose]").click()
        p.locator(".vs-confirm img").nth(3).wait_for()
        self.assertEqual(self.fixture.pipeline.public(self.job)["gate"], "design")
        p.locator("[data-action=vsAdopt]").click()
        p.locator("[data-action=dsReselect]").wait_for(timeout=22000)
        self.goto("home")
        p.locator(".vs-adopted [data-action=vsOpen]").click()
        p.locator("#va-save[download='SE-Agent-1.png']").wait_for()
        p.keyboard.press("Escape")
        row = self.fixture.pipeline.public(self.job)
        self.assertEqual(row["gate"], "spec")
        self.assertIsNone(row["run_id"])
        self.assertEqual(
            [v["number"] for v in row["visual_chat"]["view_sets"]["adopted"]["views"]], [1, 5, 3, 4]
        )
        self.goto("atelier")
        p.locator("[data-action=dsReselect]").click()
        p.locator(".vs-group[data-group='1'] summary").click()
        p.locator("[data-append=true]").click()
        self.assertIn("保留主稿 #01", p.locator(".vs-confirm").inner_text())
        p.locator("[data-action=vsAdopt]").click()
        p.locator("[data-action=dsReselect]").wait_for(timeout=22000)
        row = self.fixture.pipeline.public(self.job)
        self.assertIsNone(row["run_id"])
        self.assertEqual([v["number"] for v in row["visual_chat"]["adopted"]], [1, 5, 3, 4, 2])
        self.assertEqual(len(self.fake.draws), 5)
        self.assertFalse(self.errors)
