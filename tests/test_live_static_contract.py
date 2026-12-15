"""R283 regression of the real R06 v10 decision/PLAN-02 machine contract."""
from copy import deepcopy
from unittest import TestCase

from se_agent.browser_probe import FILE_SCENARIO, admit_file_browser
from se_agent.contracts import InvalidState
from se_agent.project_profile import planning_profile_requirement, static_plan_conflict, static_site
from se_agent.team_plan import static_page_assets, team_tasks
from test_confirmed_static_profile import requirement, spec

# DEC-06 is confirmed v10 text, not a paraphrase that hides the negation-list bug.
DATA_SCOPE = (
    "预约只保存在当前电脑的当前浏览器中，页面不联网、不提供账号登录、跨设备同步或多人共享，并需明确说明这一范围。"
    "断网状态下双击打开仍可完成预约，刷新后预约仍在；换电脑、换浏览器或清除浏览器数据后原预约不会出现。"
)
LIVE_SPEC = spec(extra=[{"id": "DEC-06", "scope": "数据范围与共享", "choice": DATA_SCOPE,
                         "requirement_ids": ["REQ-01"]}])
LIVE_SPEC.update(id="SPEC-f234c8a7", version=10)


def effective():
    return planning_profile_requirement(requirement(), LIVE_SPEC)


def shape(tasks, *, edge=False):
    req = effective()
    return static_plan_conflict(req, tasks, assets=static_page_assets(req), require_file_browser=edge)


def built():
    return team_tasks({"requirement": requirement(), "specification": LIVE_SPEC.copy()}, [],
                      profile_requirement=effective())


class LiveStaticContractTest(TestCase):
    def test_live_negative_list_does_not_become_a_server_requirement(self):
        self.assertTrue(static_site(effective()))
        self.assertEqual(static_page_assets(effective()), ("index.html",))

    def test_same_negative_clause_does_not_hide_a_real_later_shared_requirement(self):
        req = requirement()
        conflict = deepcopy(LIVE_SPEC)
        conflict["decisions"][-1]["choice"] += "但两台电脑必须能同步查看同一份预约，使用远程数据库。"
        self.assertIs(planning_profile_requirement(req, conflict), req)
        conflict["decisions"][-1]["choice"] = "不提供账号登录、跨设备同步或多人共享；但是需要后端管理数据。"
        self.assertIs(planning_profile_requirement(req, conflict), req)

    def test_live_plan_rejected_by_machine_health_even_when_prose_explicitly_offline(self):
        old = [{"id": "T4", "phase": "integration", "write_paths": ["web/index.html"],
                "outputs": [{"path": "web/index.html", "validation": {"profile": "web", "checks": ["web_health"]}}],
                "completion_condition": "样式与脚本都内嵌；双击打开，不启动服务、不监听端口。"}]
        self.assertIn("HTTP", shape(old, edge=True))
        old[0]["outputs"][0]["validation"]["checks"] = []
        self.assertIn("额外", shape(old, edge=True))

    def test_readable_plan_needs_file_scenario_on_unique_dependent_verifier(self):
        tasks = built()
        self.assertFalse(shape(tasks))
        self.assertIn("file://", shape(tasks, edge=True))
        self.assertEqual(admit_file_browser(tasks), "T2")
        self.assertFalse(shape(tasks, edge=True))
        for task in tasks:
            for output in task["outputs"]:
                self.assertNotIn("web_health", (output.get("validation") or {}).get("checks", []))
        self.assertIn(FILE_SCENARIO, tasks[1]["write_paths"])
        tasks[1]["depends_on"] = []
        self.assertIn("file://", shape(tasks, edge=True))

    def test_no_duplicate_or_partial_entry_writer(self):
        tasks = built()
        tasks[1]["outputs"].append({"path": "index.html"})
        self.assertIn("唯一", shape(tasks))
        tasks = built()
        tasks[0]["outputs"].clear()
        self.assertIn("唯一", shape(tasks))

    def test_no_relabel_from_server_browser_harness_or_extra_product_script(self):
        for path in ("tests/browser.json", "docs/api-contract.json", "bundle/reservations.mjs"):
            with self.subTest(path=path):
                tasks = built()
                tasks[0]["write_paths"].append(path)
                tasks[0]["outputs"].append({"path": path})
                self.assertTrue(shape(tasks))
