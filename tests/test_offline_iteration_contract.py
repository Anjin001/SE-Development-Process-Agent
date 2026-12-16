"""R285: accepted incremental constraints preserve the local-file product."""
from copy import deepcopy
from unittest import TestCase

from se_agent.browser_probe import FILE_SCENARIO, admit_file_browser
from se_agent.project_profile import planning_profile_requirement, static_plan_conflict, static_site
from se_agent.team_plan import static_page_assets, team_tasks
from test_confirmed_static_profile import R06_TEXT, requirement, spec


R07_TEXT = R06_TEXT + (
    "\n\n## 本轮新增或覆盖的要求\n\n帮我在原预约小网页里加改期和按房间、日期筛选。"
    "改到冲突时间不要弄丢旧预约，老数据打开还能看。先问我你拿不准的，再动手。"
)
R07_DEC22 = (
    "本次在原预约小网页上增量加入改期与按房间、单日日期筛选，不改动新建、同会议室冲突拒绝、"
    "取消确认、刷新与重开保留、仅在当前浏览器本地保存等既有规则，界面继续使用简体中文与"
    "「会议室 A」「会议室 B」名称。实现只改动改期、筛选和老数据读取相关部分，不重做页面基础布局，"
    "也不引入安装、联网、手动导出导入或跨设备共享；原有新建、取消等能力按既有验收继续通过。"
)


def review(choice=R07_DEC22, text=R07_TEXT, extra=()):
    req = requirement(text)
    decision = {"id": "DEC-22", "scope": "既有能力保留与增量范围", "choice": choice,
                "requirement_ids": ["REQ-01"]}
    s = spec(extra=[decision, *extra])
    s.update(id="SPEC-f234c8a7", version=18)
    return req, s


class IterationContractRegression(TestCase):
    def test_exact_v18_decision_and_old_brief_keep_one_offline_entry(self):
        req, s = review()
        original = deepcopy(s)
        effective = planning_profile_requirement(req, s)
        assets = static_page_assets(effective)
        self.assertEqual(assets, ("index.html",))
        self.assertTrue(static_site(effective))
        self.assertEqual(s, original)
        tasks = team_tasks({"requirement": req, "specification": s}, [], profile_requirement=effective)
        self.assertEqual(admit_file_browser(tasks), "T2")
        self.assertFalse(static_plan_conflict(effective, tasks, assets=assets, require_file_browser=True))
        self.assertEqual([t["write_paths"] for t in tasks],
                         [["index.html"], ["tests/site.test.mjs", FILE_SCENARIO], ["README.md"]])

    def test_neutral_items_in_multiple_positions_and_other_list_verbs(self):
        for row in (
            "不引入手动填模板、额外操作或跨设备共享。",
            "无需额外确认、手动导出以及外部 REST API。",
            "不用安装、补写帮助文字和额外共享账号、跨设备共享。",
            "本版不引入云同步或手动导出。",
        ):
            with self.subTest(row=row):
                self.assertTrue(static_site(planning_profile_requirement(*review(row))))

    def test_negation_does_not_cross_contrast_clause_or_affirmative_restart(self):
        for row in (
            "不引入安装、联网，但需要跨设备共享。",
            "不引入安装和手动导出但是必须支持跨设备共享。",
            "无需安装、手动导出；后端提供 REST API。",
            "不引入安装或联网，同时支持跨设备共享。",
            "不引入安装、手动导出且支持跨设备共享。",
            "不引入安装、手动导出，仍需连到远程数据库。",
            "不引入安装、手动导出但保证所有电脑使用同一个服务器。",
            "不引入安装、跨设备共享是本轮必需项。",
        ):
            with self.subTest(row=row):
                req, s = review(row)
                self.assertIs(planning_profile_requirement(req, s), req)

    def test_independent_positive_scope_preserved_before_or_after_list_and_in_raw_brief(self):
        for row in ("启用跨设备共享；不引入安装或手动导出。",
                    "需要跨设备共享，不引入安装或手动导出。"):
            with self.subTest(row=row):
                req, s = review(row)
                self.assertIs(planning_profile_requirement(req, s), req)
        other = {"id": "DEC-23", "scope": "明确的数据协议", "choice": "须启动本地 HTTP 服务器。",
                 "requirement_ids": ["REQ-01"]}
        req, s = review(extra=[other])
        self.assertIs(planning_profile_requirement(req, s), req)
        req, s = review(text=R07_TEXT + "\n真实要求：提供 REST API 并使用远程数据库。")
        self.assertIs(planning_profile_requirement(req, s), req)

    def test_legacy_http_machine_plan_preserved_for_genuine_backend(self):
        req, s = review("实现需要启动服务器；各办公室可以共享同一份预约。",
                        "做一个需要本地服务器的预约网站，提供 REST API。")
        profile = planning_profile_requirement(req, s)
        tasks = team_tasks({"requirement": req, "specification": s}, [], profile_requirement=profile)
        paths = {path for t in tasks for path in t["write_paths"]}
        self.assertTrue({"app/main.py", "db/schema.sql", "web/index.html"} <= paths)
        self.assertTrue(any("web_health" in (o.get("validation") or {}).get("checks", ())
                            for t in tasks for o in t["outputs"]))

    def test_negated_coordination_can_confirm_no_server_but_neutral_only_cannot(self):
        req, s = review("数据留在当前浏览器。")
        s["decisions"][0]["choice"] = (
            "用户在本机双击交付的单个本地网页文件进入预约页，"
            "无需安装额外工具、手动选取数据文件或后端服务。"
        )
        self.assertTrue(static_site(planning_profile_requirement(req, s)))
        s["decisions"][0]["choice"] = s["decisions"][0]["choice"].replace("或后端服务", "或复制模板")
        self.assertIs(planning_profile_requirement(req, s), req)
