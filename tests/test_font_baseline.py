import os
import unittest
from contextlib import nullcontext
from pathlib import Path

from se_agent.contracts import InvalidState
from se_agent.gitcheck import font_covers_cjk, license_name, license_text_ok
from se_agent.steward_pipeline import StewardPipeline
from se_agent.team_plan import bundled_font_decisions, system_font_decisions

FONTS = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"


def review(choice):
    return {"specification": {"id": "SPEC-01", "version": 1,
                              "decisions": [dict(id="DEC-08", choice=choice)]}}


class _Verifier:
    def __init__(self, head, assets, changed=()):
        self._head = head
        self.assets = assets
        self.changed = list(changed)
        self.rebased = []

    def head(self):
        return self._head

    def bundled_fonts(self, commit):
        return list(self.assets)

    def changed_paths(self, head, base):
        return list(self.changed)


class _DB:
    def __init__(self, verifier, plan):
        self.verifier = verifier
        self.plan = plan
        self.created = []

    def verifier_for(self, project_id):
        return self.verifier

    def tx(self):
        return nullcontext()

    def create_plan(self, project_id, spec_ref, base_commit, max_parallel, tasks, plan_id=None):
        plan = dict(self.plan, base_commit=base_commit, plan_id=plan_id)
        self.created.append((base_commit, tasks))
        return plan


class _Plans:
    def __init__(self, plan):
        self.plan = plan

    def generate(self, review, version, *, profile_requirement=None):
        return {"plan": dict(self.plan)}


class _Workspace:
    def __init__(self, plan):
        self.plans = _Plans(plan)


class _Pipeline:
    _font_bundle_problem = staticmethod(StewardPipeline._font_bundle_problem)
    _plan_baseline = StewardPipeline._plan_baseline

    def __init__(self, verifier, plan):
        self.db = _DB(verifier, plan)
        self.workspace = _Workspace(plan)
        self.events = []

    def _event(self, key, title, detail=""):
        self.events.append((title, detail))


PLAN = {"id": "PLAN-01", "version": 1, "base_commit": "a" * 40, "max_parallel": 2,
        "tasks": [], "spec_ref": {"id": "SPEC-01", "version": 1}}


class FontBaselineTest(unittest.TestCase):
    def test_bundled_decision_ignores_negatives_and_user_supplied_fonts(self):
        self.assertEqual(bundled_font_decisions(review("中文字体随项目 assets/fonts 分发并以 TTF 子集嵌入。")
                                                ["specification"]["decisions"]), ["DEC-08"])
        for choice in ("不使用 assets/fonts 分发字体，改用系统字体。",
                       "不要把字体放在 assets/fonts，使用系统字体。",
                       "字体由用户自行放入 assets/fonts 目录。",
                       "使用 Windows 系统字体，不随项目分发 assets/fonts 下的字体。"):
            with self.subTest(choice=choice):
                self.assertEqual(bundled_font_decisions([dict(id="D", choice=choice)]), [])

    def test_structured_font_delivery_wins_over_text(self):
        decisions = [dict(id="D1", choice="字体随 assets/fonts 分发", font_delivery="system"),
                     dict(id="D2", choice="使用系统字体", font_delivery="bundled")]
        self.assertEqual(bundled_font_decisions(decisions), ["D2"])

    def test_system_font_switch_rewrites_only_bundled_decisions(self):
        original = [dict(id="D1", choice="中文字体随项目 assets/fonts 分发并以 TTF 嵌入。"),
                    dict(id="D2", choice="标题居中，正文宋体 12pt。")]
        rewritten, changed = system_font_decisions(original)
        self.assertTrue(changed)
        self.assertEqual(bundled_font_decisions(rewritten), [])
        self.assertEqual(rewritten[0]["font_delivery"], "system")
        self.assertIn("系统", rewritten[0]["choice"])
        self.assertEqual(rewritten[1], original[1])
        self.assertEqual(original[0]["choice"], "中文字体随项目 assets/fonts 分发并以 TTF 嵌入。")

    def test_license_detection_accepts_common_names(self):
        for path in ("assets/fonts/LICENSE", "assets/fonts/LICENSE.txt", "assets/fonts/OFL.txt"):
            self.assertTrue(license_name(path), path)
        self.assertFalse(license_name("assets/fonts/NotoSans.ttf"))
        self.assertTrue(license_text_ok(b"SIL Open Font License, Version 1.1. Copyright 2024."))
        self.assertFalse(license_text_ok(b"short"))

    @unittest.skipUnless(FONTS.is_dir(), "Windows fonts directory is required")
    def test_chinese_fonts_cover_cjk_and_latin_fonts_do_not(self):
        chinese = [FONTS / name for name in ("msyh.ttc", "simsun.ttc", "simhei.ttf", "msyh.ttf")]
        checked = 0
        for path in chinese:
            if path.is_file():
                with self.subTest(font=path.name):
                    self.assertTrue(font_covers_cjk(path.read_bytes()))
                checked += 1
        self.assertGreater(checked, 0, "no Chinese font available for the coverage check")
        latin = FONTS / "arial.ttf"
        if latin.is_file():
            self.assertFalse(font_covers_cjk(latin.read_bytes()))

    def test_font_bundle_problem_messages(self):
        self.assertIn("许可证", StewardPipeline._font_bundle_problem([]))
        self.assertIn("许可证", StewardPipeline._font_bundle_problem(
            [dict(path="assets/fonts/a.ttf", kind="font", cjk=True)]))
        self.assertIn("TTF", StewardPipeline._font_bundle_problem(
            [dict(path="assets/fonts/LICENSE", kind="license")]))
        self.assertIn("中文字形", StewardPipeline._font_bundle_problem(
            [dict(path="assets/fonts/LICENSE", kind="license"),
             dict(path="assets/fonts/a.ttf", kind="font", cjk=False)]))
        self.assertEqual(StewardPipeline._font_bundle_problem(
            [dict(path="assets/fonts/LICENSE", kind="license"),
             dict(path="assets/fonts/a.ttf", kind="font", cjk=True)]), "")

    def test_mock_without_repository_skips_the_real_baseline(self):
        pipeline = _Pipeline(_Verifier("", []), PLAN)
        assets, plan = pipeline._plan_baseline("job", "pid", {"mode": "mock"},
                                               {"repo": ""}, review("中文字体随项目 assets/fonts 分发"))
        self.assertEqual(assets, [])
        self.assertEqual(plan["base_commit"], "a" * 40)
        self.assertTrue(any("模拟模式" in title for title, _ in pipeline.events))

    def test_real_without_repository_reports_a_bindable_error(self):
        pipeline = _Pipeline(_Verifier("", []), PLAN)
        with self.assertRaises(InvalidState) as caught:
            pipeline._plan_baseline("job", "pid", {"mode": "auto"}, {"repo": ""},
                                    review("中文字体随项目 assets/fonts 分发"))
        self.assertEqual(caught.exception.details.get("failure_code"), "REQUIRED_FONT_BASELINE_NO_REPO")

    def test_empty_repository_is_reported_separately(self):
        pipeline = _Pipeline(_Verifier("", []), PLAN)
        with self.assertRaises(InvalidState) as caught:
            pipeline._plan_baseline("job", "pid", {"mode": "auto"}, {"repo": "repo"},
                                    review("中文字体随项目 assets/fonts 分发"))
        self.assertEqual(caught.exception.details.get("failure_code"), "REQUIRED_FONT_ASSETS_MISSING")
        self.assertIn("没有任何提交", str(caught.exception))

    def test_missing_font_bundle_names_the_problem(self):
        pipeline = _Pipeline(_Verifier("b" * 40, [dict(path="assets/fonts/LICENSE", kind="license")]), PLAN)
        with self.assertRaises(InvalidState) as caught:
            pipeline._plan_baseline("job", "pid", {"mode": "auto"}, {"repo": "repo"},
                                    review("中文字体随项目 assets/fonts 分发"))
        self.assertIn("TTF", str(caught.exception))

    def test_fonts_at_head_rebase_the_existing_plan_even_with_other_changes(self):
        assets = [dict(path="assets/fonts/LICENSE.txt", kind="license"),
                  dict(path="assets/fonts/NotoSans.ttf", kind="font", cjk=True)]
        pipeline = _Pipeline(_Verifier("b" * 40, assets, changed=["assets/fonts/NotoSans.ttf", "README.md"]), PLAN)
        font_assets, plan = pipeline._plan_baseline("job", "pid", {"mode": "auto"}, {"repo": "repo"},
                                                    review("中文字体随项目 assets/fonts 分发"))
        self.assertEqual(font_assets, assets)
        self.assertEqual(plan["base_commit"], "b" * 40)
        self.assertEqual(pipeline.db.created[0][0], "b" * 40)
        self.assertTrue(any("基线更新" in title for title, _ in pipeline.events))
        self.assertTrue(any("README.md" in detail for _, detail in pipeline.events))

    def test_plan_already_on_head_is_not_recreated(self):
        assets = [dict(path="assets/fonts/LICENSE", kind="license"),
                  dict(path="assets/fonts/a.ttf", kind="font", cjk=True)]
        plan = dict(PLAN, base_commit="b" * 40)
        pipeline = _Pipeline(_Verifier("b" * 40, assets), plan)
        pipeline._plan_baseline("job", "pid", {"mode": "auto"}, {"repo": "repo"},
                                review("中文字体随项目 assets/fonts 分发"))
        self.assertEqual(pipeline.db.created, [])


if __name__ == "__main__":
    unittest.main()
