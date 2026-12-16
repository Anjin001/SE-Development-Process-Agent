import unittest

from se_agent.project_profile import planning_profile_requirement, project_profile, static_plan_conflict, static_site
from se_agent.team_plan import static_page_assets, team_tasks, validate_modules


R06_TEXT = ("帮我做个双击就能用的会议室预约小网页，有两间会议室。同一间不能撞时间，"
            "订错了能撤销，刷新再打开预约还在。先问我，再开始做。")
DELIVERY = ("用户在本机双击交付的单个本地网页文件即可在浏览器中直接进入预约页，"
            "无需安装、启动服务或联网；进入后选择两间会议室之一。")
STORAGE = "只要保存在当前电脑的这个浏览器里，不用多台电脑或多人共享，也不用联网。"


def requirement(text=R06_TEXT):
    return {"markdown": text, "items": [{"id": "REQ-01", "text": text}]}


def spec(choice=DELIVERY, *, status="confirmed", extra=()):
    return {"id": "SPEC-R06", "version": 8, "status": status, "open_items": [], "decisions": [
        {"id": "DEC-01", "scope": "交付形态", "choice": choice, "requirement_ids": ["REQ-01"]},
        {"id": "DEC-07", "scope": "用户答复 · 数据共享", "choice": STORAGE, "requirement_ids": ["REQ-01"]},
        *extra,
    ]}


class ConfirmedStaticProfileTests(unittest.TestCase):
    def test_r06_raw_web_is_not_the_confirmed_single_file_contract(self):
        brief = requirement()
        self.assertEqual(project_profile(brief), "web")
        self.assertFalse(static_site(brief))
        effective = planning_profile_requirement(brief, spec())
        self.assertTrue(static_site(effective))
        self.assertEqual(static_page_assets(effective), ("index.html",))
        self.assertEqual(brief, requirement())
        self.assertNotIn("会议室", effective["markdown"])

    def test_draft_quoted_example_and_reason_do_not_authorize_inference(self):
        brief = requirement()
        for proposal in (
            spec(status="draft"),
            spec("例如：" + DELIVERY),
            spec("“" + DELIVERY + "”"),
            spec("不交付单个本地网页文件，无需启动服务。"),
            {"status": "confirmed", "decisions": [{"scope": "交付形态", "choice": "以后决定。", "reason": DELIVERY}]},
            {"status": "confirmed", "decisions": [{"scope": "附录说明", "choice": DELIVERY}]},
        ):
            with self.subTest(proposal=proposal):
                self.assertIs(planning_profile_requirement(brief, proposal), brief)

    def test_positive_server_cloud_or_shared_contract_wins_over_inference(self):
        for real_constraint in (
            "需要同时启动本地服务器供员工预约。",
            "部署后端并提供 REST API。",
            "预约需要同步到云数据库。",
            "多台电脑都能看到同一份预约数据。",
        ):
            with self.subTest(real_constraint=real_constraint):
                original = requirement(R06_TEXT + real_constraint)
                self.assertIs(planning_profile_requirement(original, spec()), original)
                original = requirement()
                contradiction = {"scope": "数据范围", "choice": real_constraint}
                self.assertIs(planning_profile_requirement(original, spec(extra=[contradiction])), original)

    def test_excluded_dependencies_and_local_browser_api_not_positive(self):
        brief = requirement(R06_TEXT + "不用后端、外部 API 或联网。使用浏览器 LocalStorage API。")
        self.assertTrue(static_site(planning_profile_requirement(brief, spec())))
        self.assertEqual(planning_profile_requirement(brief, spec(), interface="web"), {"markdown": "web"})

    def test_modules_and_template_cannot_inject_previous_web_backend(self):
        req, snapshot = requirement(), spec()
        effective = planning_profile_requirement(req, snapshot)
        base = {"slug": "reservations", "title": "会议室预约核心", "scope": "本地保存和校验",
                "requirement_ids": ["REQ-01"], "kind": "service", "minutes": 20, "inputs_from": {}}
        web = dict(base, slug="client", kind="web")
        with self.assertRaises(ValueError):
            validate_modules([base, web], req["items"], 1, static_only=static_site(effective))
        modules = validate_modules([dict(base, kind="web"), web], req["items"], 1, static_only=True)
        tasks = team_tasks({"requirement": req, "specification": snapshot}, modules, profile_requirement=effective)
        self.assertEqual([t["write_paths"] for t in tasks],
                         [["index.html"], ["tests/site.test.mjs"], ["README.md"]])
        self.assertIn("本地保存和校验", tasks[0]["completion_condition"])
        self.assertFalse(static_plan_conflict(effective, tasks, assets=static_page_assets(effective)))

    def test_old_backend_or_multi_file_tasks_are_not_reusable(self):
        effective = planning_profile_requirement(requirement(), spec())
        for task in (
            {"write_paths": ["app/main.py", "db/schema.sql"]},
            {"outputs": [{"path": "app/reservations/routes.py"}]},
            {"outputs": [{"path": "index.html", "validation": {"checks": ["web_health"]}}]},
            {"write_paths": ["index.html"], "completion_condition": "启动入口 GET /health 返回 2xx。"},
            {"write_paths": ["web/index.html", "web/view.mjs"]},
            {"write_paths": ["README.md"]},
        ):
            with self.subTest(task=task):
                self.assertTrue(static_plan_conflict(effective, [task], assets=("index.html",)))


if __name__ == "__main__":
    unittest.main()
