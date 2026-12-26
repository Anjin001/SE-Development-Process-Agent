"""Real studio lifecycle and CLI event storage with an offline image transport."""

import base64
import binascii
import hashlib
import json
import os
import struct
import threading
import unittest
import uuid
import zlib
from pathlib import Path
from unittest.mock import patch

try:
    from . import test_design_studio as old
    from . import test_run_desk as desk
except ImportError:
    import test_design_studio as old
    import test_run_desk as desk
from se_agent.agent_client import AgentError
from se_agent.codex_runtime import Codex, _image_inputs
from se_agent.contracts import InvalidReference, InvalidState
from se_agent.studio import art_images, design, documents, visual_brief


def fixture_png(n):
    def chunk(kind, body):
        crc = binascii.crc32(kind + body)
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", crc)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes([0, n % 256, 120, 97])))
        + chunk(b"IEND", b"")
    )


def ref(n):
    return dict(number=n, use="取第 " + str(n) + " 份的布局")


class Transport:
    """Leave the production prompt, bytes, event binding and billing in place."""

    def __init__(self, home, wire):
        self.root = Path(home) / "generated_images"
        self.wire = wire
        self.original = wire._execute
        self.draws = []
        self.plans = []
        self.answers = []
        self.eyes = []
        self.fail = self.hold = self.disconnect = None
        self.entered = threading.Event()
        self.release = threading.Event()
        wire._execute = self.run
        wire.image_inputs = Codex.image_inputs.__get__(wire)
        self.fixture = 100

    def run(self, workdir, prompt, on_event, **kwargs):
        def result(text, thread=None):
            on_event("cli", dict(type="result", result=text))
            return text, thread

        if prompt.startswith(visual_brief.GUIDE):
            self.plans.append(json.loads(prompt.splitlines()[-1]))
            if not self.answers:
                raise AgentError("没有安排这次规划")
            body = self.answers.pop(0)
            return result(body if isinstance(body, str) else json.dumps(body, ensure_ascii=False))
        data = [Path(p).read_bytes() for p in _image_inputs.get()]
        if prompt.startswith(visual_brief.LOOK):
            self.eyes.append(data)
            return result("一张更紧凑，一张留白多。")
        if not prompt.startswith(art_images.GUIDE):
            return self.original(workdir, prompt, on_event, **kwargs)
        self.draws.append((prompt, data))
        idx = len(self.draws)
        tid = str(uuid.uuid4())
        folder = self.root / tid
        folder.mkdir(parents=True)
        on_event("cli", dict(type="thread.started", thread_id=tid))
        if self.hold == idx:
            self.entered.set()
            self.release.wait(12)
        if self.fail == idx:
            return result("没有生成图片，请参考其他会话 /private/other.png", tid)
        self.fixture += 1
        (folder / "result.png").write_bytes(fixture_png(self.fixture))
        on_event("cli", dict(type="item.completed", item=dict(type="tool_call", tool="image_generation")))
        if self.disconnect == idx:
            raise AgentError("模拟工具成功后终端中断")
        on_event("cli", dict(type="turn.completed", usage=dict(input_tokens=44)))
        return result("对比原图已调整", tid)


class StudioConversation(unittest.TestCase):
    setUp = old.Studio.setUp
    close_server = old.Studio.close_server
    wait = old.Studio.wait
    wire = old.Studio.wire
    action = old.Studio.action
    view = old.Studio.view

    def prepare(self, mode="art", **settings):
        cli, self.key = old.begin(self, mode=mode, **settings)
        self.fake = Transport(self.home, cli)
        env = patch.dict(os.environ, CODEX_HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.fake.release.set)
        self.assertEqual(self.wait(self.key, "gate")["gate"], "spec" if mode == "auto" else "design")
        return cli

    def submit(self, text, answer, *, command="visual", wait=True, **extra):
        self.fake.answers.append(answer)
        options = dict(token=self.view()["token"], request_id=uuid.uuid4().hex, **extra)
        self.pipeline.chat(self.key, text, command, options)
        if not wait:
            return options
        back = self.wait(self.key, "gate")
        self.assertIsNone(back["run_id"])
        return back

    def add(self, n):
        return self.action("reference", title=f"参考 {n}", data=base64.b64encode(fixture_png(n)).decode())

    def test_multi_reference_batch_followup_comparison_and_adopt(self):
        self.prepare()
        self.add(1)
        self.add(2)
        self.add(1)
        self.assertEqual(len(self.view()["design"]["cards"]), 2)
        back = self.submit(
            "按两张参考做十张独立候选",
            dict(
                action="draw",
                refs=[ref(2), ref(1)],
                count=10,
                keep="左侧导航",
                title="首屏",
                brief="独立构图",
            ),
            command=None,
        )
        art = self.view()["design"]
        self.assertEqual(len(art["cards"]), 12, art.get("notice"))
        self.assertEqual(len(self.fake.draws), 10)
        self.assertEqual(back["gate"], "design")
        self.assertEqual(self.fake.draws[0][1], [fixture_png(2), fixture_png(1)])
        self.assertIn("左侧导航", self.fake.draws[3][0])
        self.assertFalse(_image_inputs.get())
        self.assertNotIn("base64,", json.dumps(art))
        self.assertIsNone(art.get("winner"))
        old_sha = art["cards"][5]["image"]["sha"]
        saved = art["cards"][2]
        self.assertEqual((saved["slot"], saved["batch"]), (1, 1))
        with self.store._lock:
            receipt = design.listing(
                self.pipeline, self.pipeline._read(self.key), {"receipt": saved["id"]}
            )
        self.assertEqual(receipt["inputs"][0], hashlib.sha256(fixture_png(2)).hexdigest())
        self.assertIn("独立构图", receipt["prompt"])
        self.assertEqual(self.fake.draws[0][0], receipt["instruction"])
        self.assertEqual(receipt["sha"], saved["image"]["sha"])
        self.submit("上一批第 4、10 张有什么区别？", dict(action="inspect", refs=[6, 12]))
        self.assertEqual(self.fake.eyes, [[fixture_png(104), fixture_png(110)]])
        self.submit("这两份暂时入围，别定稿", dict(action="select", refs=[ref(6), ref(12)]))
        self.assertFalse(self.view()["design"].get("winner"))
        self.submit(
            "保持导航，画两个连续视图",
            dict(action="draw", count=2, sequence=True, views=["打开列表", "选中一项后进入详情"]),
        )
        self.assertEqual(self.fake.draws[-2][1], [fixture_png(104), fixture_png(110)])
        self.assertEqual(self.fake.draws[-1][1], [fixture_png(111), fixture_png(104), fixture_png(110)])
        self.assertIn("左侧导航", self.fake.draws[-1][0])
        self.assertIn("第1批·第4张", str(self.fake.plans[-1]))
        self.assertEqual(self.view()["design"]["cards"][5]["image"]["sha"], old_sha)
        candidate = self.submit("把 13 和 14 一起采用", dict(action="adopt", refs=[ref(13), ref(14)]))
        self.assertEqual(candidate["gate"], "design")
        self.assertFalse(self.view()["design"].get("winner"))
        ready = self.submit("确认采用，只更新企划", dict(action="adopt"))
        self.assertEqual(ready["gate"], "spec", ready.get("activity"))
        with self.store._lock:
            row = self.pipeline._read(self.key)
            basis = design.snapshot(self.store, row)
        self.assertEqual(basis["card"]["number"], 13)
        self.assertEqual(basis["companions"][0]["card"]["number"], 14)
        self.assertIn(
            "#14", documents.listing(self.pipeline, self.key)["documents"]["interface"]["content"]
        )
        self.assertFalse(row.get("run_id"))
        self.assertEqual(
            ready["resource_usage"]["calls"],
            len(self.fake.wire.prompts)
            + len(self.fake.draws)
            + len(self.fake.plans)
            + len(self.fake.eyes),
        )

    def test_resume_only_unfinished_and_recover_returned_image(self):
        self.prepare()
        self.fake.fail = 2
        self.fake.disconnect = 3
        self.submit("来三份", dict(action="draw", count=3))
        before = self.view()["design"]
        self.assertEqual(len(before["cards"]), 1, before.get("notice"))
        self.assertIn("1/3", before["notice"])
        self.assertEqual(before["batches"][0]["state"], "partial")
        self.action("resume_batch", batch=1)
        self.wait(self.key, "gate")
        after = self.view()["design"]
        self.assertEqual(len(after["cards"]), 3, after.get("notice"))
        self.assertEqual(before["cards"], after["cards"][:1])
        self.assertEqual(len(self.fake.draws), 4)
        self.assertEqual(len(self.fake.plans), 1)
        self.assertEqual(after["batches"][0]["state"], "complete")
        with self.assertRaises(InvalidReference):
            self.action("resume_batch", batch=1)

    def test_resume_earlier_batch_after_other_directions(self):
        self.prepare()
        self.add(1)
        self.fake.fail = 2
        self.submit(
            "同个设计的三张图",
            dict(
                action="draw",
                count=3,
                sequence=True,
                title="主站",
                views=["主画面", "详情页", "结果页"],
                refs=[ref(1)],
            ),
        )
        self.assertEqual(self.view()["design"]["batches"][0]["state"], "partial")
        self.submit("另画一张无关的", dict(action="draw", count=1, refs=[], title="独立备选"))
        self.action("resume_batch", batch=1)
        self.wait(self.key, "gate")
        art = self.view()["design"]
        self.assertEqual([b["state"] for b in art["batches"]], ["complete", "complete"])
        self.assertEqual(art["cards"][-1]["slot"], 3)
        self.assertEqual(art["cards"][-1]["batch"], 1)
        self.assertEqual(self.fake.draws[-1][1], [fixture_png(101), fixture_png(1)])
        self.assertIn("结果页", self.fake.draws[-1][0])
        self.assertIn("取第 1 份的布局", self.fake.draws[-1][0])
        self.assertNotIn("独立备选", self.fake.draws[-1][0])
        self.submit("再来一版", dict(action="draw", refs=[1]))
        self.assertIn("取第 1 份的布局", self.fake.draws[-1][0])

    def observe_document_calls(self):
        calls = []
        original = self.fake.original

        def observe(workdir, prompt, on_event, **options):
            if prompt.startswith(documents.OVERVIEW):
                files = list(map(Path, _image_inputs.get()))
                calls.append((prompt, files, [p.read_bytes() for p in files]))
                if prompt.startswith(documents.OVERVIEW + documents.GUIDES["interface"]):
                    on_event("cli", dict(type="result", result=old.interfaces.SKETCH))
                    return old.interfaces.SKETCH, None
            return original(workdir, prompt, on_event, **options)

        self.fake.original = observe
        return calls

    def test_interface_receives_only_approved_images_in_order_and_only_while_drafting(self):
        self.prepare(mode="concept")
        for n in (1, 2, 3):
            self.add(n)
        chosen = [ref(3), ref(1)]
        self.submit("以第三张为主，第一张只参考布局", dict(action="adopt", refs=chosen))
        calls = self.observe_document_calls()
        self.action("adopt_set", refs=chosen)
        ready = self.wait(self.key, "gate")
        self.assertEqual(ready["gate"], "spec")
        self.assertIsNone(ready["run_id"])
        self.assertEqual([pictures for _, _, pictures in calls], [[], [], [fixture_png(3), fixture_png(1)]])
        prompt, paths, _ = calls[-1]
        self.assertTrue(prompt.startswith(documents.OVERVIEW + documents.GUIDES["interface"]))
        self.assertIn("#03、#01", prompt)
        self.assertIn("取第 1 份的布局", prompt)
        self.assertNotIn("取第 2 份的布局", prompt)
        self.assertNotIn("iVBOR", prompt)
        self.assertNotIn("se-reference-", prompt)
        self.assertFalse(any(p.exists() for p in paths))
        self.assertEqual(len(self.view()["preview"]["pages"]), 4)
        self.assertFalse(self.fake.draws)

    def test_single_adoption_attaches_original_not_other_shortlisted_images(self):
        self.prepare(mode="concept")
        self.add(1)
        self.add(2)
        calls = self.observe_document_calls()
        self.action("adopt", card=self.view()["design"]["cards"][1]["id"])
        self.assertEqual(self.wait(self.key, "gate")["gate"], "spec")
        self.assertEqual([c[2] for c in calls], [[], [], [fixture_png(2)]])
        self.assertIn("#02", calls[-1][0])

    def test_prototype_without_vision_preserves_the_selection_and_says_it_only_used_text(self):
        self.prepare(mode="concept")
        self.add(1)
        self.fake.wire.image_inputs = None
        calls = self.observe_document_calls()
        winner = self.view()["design"]["cards"][0]["id"]
        self.action("adopt", card=winner)
        ready = self.wait(self.key, "gate")
        self.assertEqual(ready["gate"], "spec")
        self.assertIsNone(ready["run_id"])
        self.assertEqual(self.view()["design"]["winner"], winner)
        self.assertEqual([c[2] for c in calls], [[], [], []])
        self.assertIn("当前执行器不接收原图", calls[-1][0])
        self.assertNotIn("本次原型附图顺序", calls[-1][0])
        self.assertFalse(self.fake.draws)

    def test_prototype_attachment_failure_uses_text_once_without_changing_the_choice(self):
        self.prepare(mode="concept")
        self.add(1)
        calls = self.observe_document_calls()
        card = self.view()["design"]["cards"][0]
        with patch.object(art_images, "attached", side_effect=OSError("staging unavailable")):
            self.action("adopt", card=card["id"])
            ready = self.wait(self.key, "gate")
        self.assertEqual(ready["gate"], "spec")
        self.assertEqual(self.view()["design"]["winner"], card["id"])
        self.assertEqual([c[2] for c in calls], [[], [], []])
        self.assertIn("本次未能核对或附上原图", calls[-1][0])
        self.assertNotIn("staging unavailable", calls[-1][0])
        self.assertFalse(self.fake.draws)

    def test_approved_set_follows_only_the_selected_references_to_release(self):
        self.prepare()
        for n in (1, 2, 3):
            self.add(n)
        self.submit("一主三辅，写进企划", dict(action="adopt", refs=[ref(1), ref(3)]))
        self.action("adopt_set", refs=[ref(1), ref(3)])
        ready = self.wait(self.key, "gate")
        self.assertEqual(ready["gate"], "spec")
        self.assertFalse(ready.get("run_id"))
        self.pipeline.chat(self.key, "确认", "continue", confirmation=ready["confirmation"])
        result = self.wait(self.key, "completed", seconds=160)
        release = Path(result["delivery"]["release_directory"])
        audit = json.loads((release / "design-record.json").read_text("utf8"))
        self.assertEqual(audit["selected"]["number"], 1)
        self.assertEqual(audit["primary_use"], "取第 1 份的布局")
        self.assertEqual([c["card"]["number"] for c in audit["companions"]], [3])
        self.assertEqual((release / "concept-reference.png").read_bytes(), fixture_png(1))
        self.assertEqual((release / audit["companions"][0]["file"]).read_bytes(), fixture_png(3))
        self.assertEqual(len(list(release.glob("concept-reference*.png"))), 2)
        self.assertTrue(
            any("visual_anchor" in p and "取第 3 份的布局" in p for p in self.fake.wire.prompts)
        )

    def test_pause_idempotency_and_stale_tab(self):
        self.prepare()
        self.fake.hold = 1
        payload = self.submit("两版", dict(action="draw", count=2), wait=False)
        self.assertTrue(self.fake.entered.wait(15))
        live = self.pipeline.chat(self.key, "两版", "visual", payload)
        with self.assertRaises(InvalidState):
            self.pipeline.chat(self.key, "不同请求", "visual", payload)
        self.action("stop_batch", task=live["visual_chat"]["task"])
        self.fake.release.set()
        self.wait(self.key, "gate")
        self.assertEqual(len(self.fake.draws), 1)
        self.assertEqual(len(self.view()["design"]["cards"]), 1)
        with self.assertRaises(InvalidState):
            self.pipeline.chat(self.key, "更多", "visual", dict(payload, request_id="other"))
        self.submit("继续刚才那批", dict(action="resume", batch=1))
        self.assertEqual(len(self.fake.draws), 2)
        self.assertFalse(self.view()["design"].get("winner"))

    def test_advice_cannot_spend_credits_or_approve(self):
        self.prepare()
        self.add(3)
        self.submit("先别画", dict(action="draw", count=3, reply="先比较"), command="visual_ask")
        self.submit("参考图里哪个更好", "我会先保留留白。")
        self.submit("对照旧稿", dict(action="draw", count=2, refs=[450]))
        self.assertIn("方案", self.view()["design"]["notice"])
        self.submit("生成很多图", dict(action="draw", count=999999999))
        self.assertIn("预算", self.view()["design"]["notice"])
        self.assertFalse(self.fake.draws)
        with self.assertRaises(InvalidReference):
            self.action("picks", refs=["../../foreign"])
        with self.assertRaises(InvalidReference):
            self.action("reference", data="aW52YWxpZA==")
        with self.assertRaises(InvalidState):
            self.pipeline.chat(self.key, "同意", "continue")
        self.assertIsNone(self.view()["design"].get("winner"))

    def test_open_from_ordinary_spec_then_restore_exact_documents(self):
        self.prepare(mode="auto")
        before = self.pipeline.public(self.key)["confirmation"]
        self.action("open_visual", confirmation=before)
        self.assertEqual(self.view()["design"]["mode"], "art")
        self.submit("画张样图", dict(action="draw", count=1))
        art = self.view()["design"]
        self.assertEqual(len(art["cards"]), 1, art.get("notice"))
        self.action("skip")
        self.assertEqual(self.pipeline.public(self.key)["confirmation"], before)
        self.assertIsNone(self.pipeline.public(self.key)["run_id"])

    def test_visual_request_at_spec_is_one_operation_for_the_current_proposal(self):
        self.prepare(mode="auto")
        before = self.pipeline.public(self.key)["confirmation"]
        request = dict(request_id="direct")
        message = "先试一个方向"
        with self.assertRaises(InvalidState):
            self.pipeline.chat(
                self.key, message, "visual_from_spec", request, confirmation={"version": -1}
            )
        self.assertEqual(self.pipeline.public(self.key)["confirmation"], before)
        self.fake.answers.append(dict(action="draw", count=1))
        self.pipeline.chat(self.key, message, "visual_from_spec", request, confirmation=before)
        self.wait(self.key, "gate")
        self.pipeline.chat(self.key, message, "visual_from_spec", request, confirmation=before)
        self.assertEqual(len(self.fake.draws), 1)
        self.assertEqual(self.pipeline.public(self.key)["gate"], "design")
        self.action("skip")
        self.assertEqual(self.pipeline.public(self.key)["confirmation"], before)

    def test_restart_after_cli_return_before_card_commit_does_not_pay_twice(self):
        from se_agent.outcome.dialog import stage_context
        from se_agent.studio import visual_chat

        cli = self.prepare()
        self.add(1)
        with patch.object(self.pipeline, "_spawn"):
            self.submit("沿用这张改一处", dict(action="draw", count=1), wait=False)

        def step():
            # Deliberately discard every in-memory object between steps.
            row = self.pipeline._read(self.key)
            with stage_context(self.pipeline, row):
                visual_chat.advance(self.pipeline, row, cli, row["design"], dict(goal="预约设备"))

        step()
        real = art_images.paint

        def stop_after_receipt(*args, **kwargs):
            real(*args, **kwargs)
            raise RuntimeError("模拟绘图工具返回后工作台意外退出")

        with patch.object(art_images, "paint", stop_after_receipt), self.assertRaises(RuntimeError):
            step()
        before = self.pipeline.public(self.key)
        self.assertEqual(len(self.fake.draws), 1)
        self.assertTrue(self.view()["design"]["task"]["issued"])
        self.assertEqual(before["visual_chat"]["total"], 1)
        step()
        after = self.pipeline.public(self.key)
        self.assertEqual(after["resource_usage"]["calls"], before["resource_usage"]["calls"])
        self.assertEqual(after["gate"], "design")
        self.assertEqual(after["visual_chat"]["total"], 2)
        self.assertEqual(len(self.fake.draws), 1)
        self.assertFalse(after["run_id"])

    def test_proposal_can_be_withdrawn_and_previous_use_instructions_edited(self):
        self.prepare()
        self.add(1)
        self.add(2)
        self.action("picks", refs=[ref(1), ref(2)], keep="保留日期和导航")
        with self.assertRaises(InvalidReference):
            self.action("propose_set", refs=[ref(1)])
        self.action("propose_set", refs=[ref(2), ref(1)])
        self.submit("撤回定稿，仍然保留参考", dict(action="withdraw"))
        art = self.view()["design"]
        self.assertFalse(art.get("proposed"))
        self.assertEqual(len(art["picks"]), 2)
        self.assertFalse(art.get("winner"))
        self.assertEqual(art["keep"], "保留日期和导航")
        self.action("picks", refs=[ref(2)], keep="")
        self.assertEqual(self.view()["design"]["keep"], "")

    def test_changed_uses_require_review_even_when_picture_ids_are_unchanged(self):
        self.prepare()
        self.add(1)
        self.add(2)
        self.submit("使用这两张图", dict(action="adopt", refs=[ref(1), ref(2)]))
        amended = [ref(1), dict(number=2, use="只取色板")]
        updated = self.submit("第二张只参考配色", dict(action="adopt", refs=amended))
        self.assertEqual(updated["gate"], "design")
        self.assertEqual(updated["visual_chat"]["proposed"][1]["use"], "只取色板")
        self.assertFalse(self.view()["design"].get("winner"))
        confirmed = self.submit("确认采用这次的用途", dict(action="adopt"))
        self.assertEqual(confirmed["gate"], "spec")
        self.assertIsNone(confirmed["run_id"])
        self.assertEqual(self.view()["design"]["adopted_set"][1]["use"], "只取色板")

    def test_native_cli_argument_scope(self):
        cli = Codex(self.home / "events.sqlite3", executable=self.home / "codex")
        with art_images.attached(cli, [fixture_png(1), fixture_png(2)]):
            args, _ = cli._arguments(mode="ask")
            self.assertEqual(args.count("--image"), 2)
            self.assertIn("read-only", args)
            self.assertNotIn("--image", cli._arguments(mode="craft")[0])
            paths = list(map(Path, _image_inputs.get()))
            self.assertEqual([p.read_bytes() for p in paths], [fixture_png(1), fixture_png(2)])
        self.assertNotIn("--image", cli._arguments(mode="ask")[0])
        self.assertFalse(any(p.exists() for p in paths))

    def test_no_silent_api_fallback_or_substituted_image(self):
        self.prepare()
        self.fake.wire.image_inputs = None
        self.submit("新的方向", dict(action="draw", count=1))
        self.assertIn("出图通道", self.view()["design"]["notice"])
        self.assertFalse(self.fake.draws)
        with self.assertRaises(InvalidReference):
            self.pipeline.chat(
                self.key, "继续", "visual", dict(token=self.view()["token"], engine="service")
            )
        with self.assertRaises(InvalidReference):
            art_images._artifact("../elsewhere")
        self.add(2)
        with (
            patch.object(design.skills, "image_model", return_value="test"),
            patch.object(
                design.skills,
                "fetch",
                return_value=dict(data=[dict(b64_json=base64.b64encode(fixture_png(51)).decode())]),
            ) as api,
        ):
            self.submit(
                "按参考画一份", dict(action="draw", count=1), engine="service", model="test", consent=True
            )
            self.assertTrue(api.call_args.args[0].endswith("/images/edits"))
            uri = api.call_args.kwargs["payload"]["images"][0]["image_url"]
            self.assertEqual(base64.b64decode(uri.split(",")[1]), fixture_png(2))
            self.assertEqual(len(self.view()["design"]["cards"]), 2)


@unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires local Playwright")
class VisualDesk(unittest.TestCase):
    setUp = desk.RunDesk.setUp
    window = desk.RunDesk.window
    button = desk.RunDesk.button

    def seed(self):
        self.cli, self.job = old.begin(self.fixture, mode="art")
        self.fake = Transport(self.fixture.home, self.cli)
        env = patch.dict(os.environ, CODEX_HOME=str(self.fixture.home))
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.fake.release.set)
        self.fixture.wait(self.job, "gate")
        self.goto("home")

    def goto(self, part):
        self.page.goto(self.url + "/desktop#w/" + self.job + "/" + part)
        self.page.locator("#content.view-" + part).wait_for()

    def send(self, text, reply, css="#compose"):
        self.fake.answers.append(reply)
        box = self.page.locator(css)
        box.fill(text)
        box.press("Enter")

    def test_home_import_compare_redraw_pick_draft_restore(self):
        self.seed()
        p = self.page
        self.assertTrue(p.locator("#compose").is_enabled())
        p.locator("#va-files").set_input_files(
            [
                dict(name="source-" + str(n) + ".png", mimeType="image/png", buffer=fixture_png(n))
                for n in (1, 2)
            ]
        )
        p.locator(".va-home .va-mini img").nth(1).wait_for()
        p.locator(".va-home .va-mini button").first.click()
        p.locator(".va-display img").wait_for()
        p.keyboard.press("ArrowRight")
        p.locator(".va-lightbox #va-save[download='SE-Agent-1.png']").wait_for()
        p.keyboard.press("Escape")
        self.send("按两张再画两份", dict(action="draw", refs=[1, 2], views=["竖版", "横版"]))
        p.locator(".va-home .va-mini img").nth(3).wait_for(timeout=24000)
        self.assertEqual(p.locator(".va-mini b").all_text_contents(), ["#03", "#04", "#02", "#01"])
        self.assertTrue(p.locator(".va-mini").evaluate("el=>el.scrollWidth <= el.clientWidth + 1"))
        self.assertEqual(self.fake.draws[0][1], [fixture_png(1), fixture_png(2)])
        self.goto("atelier")
        p.locator(".va-card .ds-image").first.wait_for()
        p.locator('[data-action="vaCompare"]').click()
        p.locator(".va-compare-img img").nth(1).wait_for()
        # Select the desired card by identity, independently of the order of the other batches.
        target = p.locator('.va-card [data-action=vaPick][data-num="4"]').get_attribute("data-card")
        p.locator(".va-duo select").first.select_option(value=target)
        p.locator('[data-action="vaPair"]').click()
        p.locator("#panel").wait_for(state="hidden")
        p.locator('[data-action="vaEdit"]').click()
        p.locator('#panel input[name="use-4"]').fill("小屏布局")
        p.locator('#panel textarea[name="keep"]').fill("左侧日期")
        p.locator("#panel button[type=submit]").click()
        p.locator("#panel").wait_for(state="hidden")
        p.locator('.va-chosen [title*="小屏布局"]').wait_for()
        p.locator('[data-action="vaReceipt"]').first.click()
        p.locator(".va-log").get_by_text("实际绘图提示词").wait_for()
        self.assertIn("所附原图", p.locator(".va-log pre").first.inner_text())
        p.keyboard.press("Escape")
        p.locator('[data-action="vaFilter"][data-val="picked"]').click()
        self.assertEqual(p.locator(".va-card:visible").count(), 2)
        p.locator("#va-prompt").fill("稍后再说")
        p.reload()
        p.locator("#va-prompt").wait_for()
        self.assertEqual(p.locator("#va-prompt").input_value(), "稍后再说")
        self.send("再改一版", dict(action="draw", count=1, title="新的草案"), "#va-prompt")
        p.locator(".va-card").filter(has_text="新的草案").wait_for(timeout=24000)
        self.assertEqual(len(self.fake.draws), 3)
        self.assertIn("小屏布局", self.fake.draws[-1][0])
        self.assertIn("左侧日期", self.fake.draws[-1][0])
        p.locator('[data-action="vaHistory"]').click()
        p.locator(".va-history input").fill("按两张再画")
        self.assertEqual(p.locator(".va-history article").count(), 1)
        p.keyboard.press("Escape")
        p.locator("#panel").wait_for(state="hidden")
        p.locator("#va-batch").select_option("2")
        self.assertEqual(p.locator(".va-card:visible").count(), 1)
        self.send("考虑第5份定稿", dict(action="adopt", refs=[5, 2]), "#va-prompt")
        p.locator('[data-action="vaConfirm"]').wait_for(timeout=18000)
        self.assertEqual(self.pipeline.public(self.job)["gate"], "design")
        p.locator('[data-action="vaConfirm"]').click()
        p.locator('[data-action="dsReselect"]').wait_for(timeout=22000)
        self.assertIsNone(self.pipeline.public(self.job)["run_id"])
        self.assertFalse(self.errors)

    def test_adoption_shows_live_document_progress_until_explicit_confirmation(self):
        self.seed()
        p = self.page
        self.goto("atelier")
        self.send("给两张独立的候选", dict(action="draw", count=2), "#va-prompt")
        p.locator(".va-card [data-action=dsAdopt]").nth(1).wait_for(timeout=22000)
        original = self.fake.original
        entered = {k: threading.Event() for k in ("product", "technology")}
        releases = {k: threading.Event() for k in entered}
        for release in releases.values():
            self.addCleanup(release.set)

        def hold_documents(workdir, prompt, on_event, **kwargs):
            if prompt.startswith(documents.OVERVIEW):
                kind = "product" if "正式立项企划书" in prompt else "technology"
                entered[kind].set()
                releases[kind].wait(45)
            return original(workdir, prompt, on_event, **kwargs)

        self.fake.original = hold_documents
        try:
            p.locator(".va-card [data-action=dsAdopt]").first.click()
            self.assertTrue(entered["product"].wait(15))
            p.locator("#ds-progress .ds-file.writing").filter(has_text="产品企划书").wait_for()
            self.assertIn("已采用 #01", p.locator("#studio-design h1").inner_text())
            self.assertEqual(p.locator(".ds-card:visible").count(), 1)
            p.locator(".ds-rest summary").click()
            p.locator(".ds-rest .ds-stage img").wait_for()
            p.locator(".ds-win img").evaluate("el=>el.dataset.keep='kept'")
            releases["product"].set()
            self.assertTrue(entered["technology"].wait(15))
            p.locator("#ds-progress .ds-file.writing").filter(has_text="技术规划").wait_for(timeout=15000)
            self.assertEqual(p.locator(".ds-win img").get_attribute("data-keep"), "kept")
            self.assertTrue(p.locator(".ds-rest").evaluate("el=>el.open"))
            p.locator("[data-action=dsLogs]").click()
            self.assertEqual(p.locator("#streamfilter [name=node]").input_value(), "confirm:technology")
            p.keyboard.press("Escape")
            p.locator("#panel").wait_for(state="hidden")
            p.set_viewport_size({"width":390,"height":830})
            self.assertTrue(p.locator("#content").evaluate("el=>el.scrollWidth<=el.clientWidth+1"))
            self.assertTrue(p.evaluate("()=>document.body.scrollWidth<=window.innerWidth+1"))
            releases["technology"].set()
            next_step = p.locator("#ds-progress a[href$='/proposal']")
            next_step.wait_for(timeout=20000)
            self.assertIn("等你确认", p.locator("#ds-progress").inner_text())
            next_step.click()
            p.locator(".signoff").wait_for()
            state = self.pipeline.public(self.job)
            self.assertEqual(state["gate"], "spec")
            self.assertIsNone(state["run_id"])
            self.assertFalse(self.errors)
        finally:
            for release in releases.values():
                release.set()

    def test_proposal_chat_choose_primary_edit_retract_and_restore(self):
        self.cli, self.job = old.begin(self.fixture, mode="auto")
        self.fake = Transport(self.fixture.home, self.cli)
        env = patch.dict(os.environ, CODEX_HOME=str(self.fixture.home))
        env.start()
        self.addCleanup(env.stop)
        before = self.fixture.wait(self.job, "gate")["confirmation"]
        self.goto("home")
        p = self.page
        self.fake.answers.append(dict(action="draw", count=3, title="产品首页"))
        p.locator("#compose").fill("先画三张供我选择")
        p.get_by_role("button", name="聊设计", exact=True).click()
        p.locator(".va-mini img").nth(2).wait_for(timeout=22000)
        self.assertEqual(p.locator(".va-mini b").all_text_contents(), ["#01", "#02", "#03"])
        p.set_viewport_size({"width": 1700, "height": 960})
        self.goto("atelier")
        p.locator(".va-card").nth(2).wait_for()
        positions = p.locator(".va-card").evaluate_all("xs=>xs.map(el=>el.getBoundingClientRect().top)")
        self.assertEqual(len(set(positions)), 1)
        self.assertEqual(p.locator(".va-meta>span").all_text_contents(), ["#01", "#02", "#03"])
        p.set_viewport_size({"width": 390, "height": 844})
        self.assertLess(p.locator(".va-card").first.bounding_box()["y"], 460)
        p.locator("[data-action=vaPane][data-view=chat]").click()
        p.locator("#va-prompt").fill("保留这一段草稿")
        p.locator("[data-action=vaPane][data-view=cards]").click()
        self.assertTrue(p.locator(".va-card").first.is_visible())
        p.locator("[data-action=vaPane][data-view=chat]").click()
        self.assertEqual(p.locator("#va-prompt").input_value(), "保留这一段草稿")
        p.set_viewport_size({"width": 1370, "height": 920})
        for n in (1, 3):
            p.locator(f'.va-meta [data-action=vaPick][data-num="{n}"]').click()
            p.locator(f'.va-meta [data-num="{n}"][aria-pressed=true]').wait_for()
        p.locator("[data-action=vaGroup]").click()
        p.locator(".va-group-item img").nth(1).wait_for()
        p.locator('input[name="main"][value="3"]').check()
        p.locator('input[name="use-1"]').fill("只取配色")
        p.locator("#panel [type=submit]").click()
        p.locator(".va-approval").get_by_text("主稿", exact=False).wait_for()
        proposal = p.locator(".va-approval").inner_text()
        self.assertIn("主稿　#03", proposal)
        self.assertIn("辅图　#01　只取配色", proposal)
        p.locator("[data-action=vaCancel]").click()
        p.locator(".va-approval").wait_for(state="hidden")
        self.assertEqual(p.locator(".va-selected").count(), 2)
        p.locator("[data-action=dsSkip]").click()
        p.locator("[data-action=dsReselect]").wait_for()
        self.assertEqual(self.pipeline.public(self.job)["confirmation"], before)
        self.assertIsNone(self.pipeline.public(self.job)["run_id"])
        self.assertFalse(self.errors)

    def test_chat_saves_partial_during_live_updates_and_discussion_is_read_only(self):
        self.seed()
        self.fake.hold = 2
        p = self.page
        self.goto("atelier")
        self.send("画三份", dict(action="draw", count=3), "#va-prompt")
        self.assertTrue(self.fake.entered.wait(10))
        p.locator(".va-card img").first.wait_for(timeout=15000)
        p.locator("#va-prompt").fill("接下来改留白")
        p.locator('[data-action="vaStop"]').click()
        p.get_by_text("收到暂停要求", exact=False).wait_for()
        self.fake.release.set()
        p.locator('[data-action="vaResume"]').wait_for(timeout=20000)
        self.assertEqual(len(self.fake.draws), 2)
        self.assertEqual(p.locator("#va-prompt").input_value(), "接下来改留白")
        self.fake.answers.append(dict(action="draw", count=9, reply="建议先看留白"))
        p.locator("#va-ask").click()
        p.locator(".va-thread").get_by_text("建议先看留白").wait_for(timeout=16000)
        self.assertEqual(len(self.fake.draws), 2)
        p.locator('[data-action="vaResume"]').click()
        p.locator(".va-card").nth(2).wait_for(timeout=19000)
        self.assertEqual(len(self.fake.draws), 3)
        for width in (1360, 960, 720, 390):
            p.set_viewport_size({"width": width, "height": 820})
            dimensions = p.locator("#content").evaluate(
                "n=>[n.clientWidth,n.scrollWidth,n.querySelector('.va-write').getBoundingClientRect().right]"
            )
            self.assertGreater(dimensions[0], 300)
            self.assertLessEqual(dimensions[1], dimensions[0] + 2)
            self.assertLessEqual(dimensions[2], width)
        self.assertFalse(self.errors)
