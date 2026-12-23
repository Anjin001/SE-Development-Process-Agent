"""A real command supplies a per-check image that can be opened without navigating away."""
import json
import os
import unittest
from pathlib import Path

import test_studio_ui as desk
from test_review_files import PIXEL


@unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires a local Playwright browser")
class ScreenEvidence(unittest.TestCase):
    setUp = desk.StudioUI.setUp
    window = desk.StudioUI.window
    button = desk.StudioUI.button
    visit = desk.StudioUI.visit
    tap = desk.StudioUI.tap

    def test_open_application_capture_from_the_matching_receipt(self):
        f, p = self.fixture, self.page
        run = self.team.run

        def exercise(prompt, workdir=None, mode="ask", progress=None):
            answer = run(prompt, workdir, mode, progress)
            if workdir and mode == "craft" and (Path(workdir) / "accept").exists():
                with (Path(workdir) / "accept").open("a", encoding="utf8") as stream:
                    stream.write(f"\nPath('panel & view.png').write_bytes({PIXEL!r})\n")
                reply = json.loads(answer)
                reply["checks"][0]["screenshots"] = ["panel & view.png", "not-taken.png"]
                return json.dumps(reply)
            return answer

        self.team.run = exercise
        job = f.wait(f.begin(), "completed", seconds=160)
        self.visit("w/" + job["id"] + "/graph")
        p.locator(".tile[data-taskid=T4] .nodetitle").click()
        self.button("实测记录").click()
        shot = p.locator(".checkcard").filter(has_text="应用截图")
        shot.filter(has_text="未能留存 1 张图").wait_for()
        self.assertGreater(p.locator(".checkcard").count(), 1)
        self.button("有截图 · 1").click()
        self.assertEqual(p.locator(".checkcard").count(), 1)
        self.button("全部记录").click()
        self.assertGreater(p.locator(".checkcard").count(), 1)
        self.button("有截图 · 1").click()
        self.assertEqual(shot.count(), 1)
        if os.getenv("SE_STEPS_SHOTS"):
            p.screenshot(path=str(Path(os.environ["SE_STEPS_SHOTS"]) / "review-screen.png"),
                         animations="disabled")
        shot.get_by_role("button", name="查看 panel & view.png").click()
        photo = p.locator('.picture img[alt="panel & view.png"]')
        photo.wait_for()
        self.assertTrue(photo.evaluate("i=>i.complete&&i.naturalWidth===1&&i.naturalHeight===1"))
        self.assertFalse(self.errors)
