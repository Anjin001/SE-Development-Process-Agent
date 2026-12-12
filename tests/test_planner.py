import copy
import json
import tempfile
import unittest
from pathlib import Path
from se_agent.planner import decompose_tasks, export_plan
from se_agent.schedule import schedule_plan
from se_agent.team_plan import boundary_tasks, team_tasks

class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.spec = json.loads(Path('examples/v2/scenario.json').read_text(encoding='utf-8'))['project_snapshot']['specification']

    def test_confirmation(self):
        self.spec['status'] = 'draft'
        with self.assertRaises(ValueError):
            decompose_tasks(self.spec)

    def test_local_input_and_join(self):
        original = copy.deepcopy(self.spec)
        tasks = decompose_tasks(self.spec)
        self.assertEqual(original, self.spec)
        affected = [t for t in tasks if 'OPEN-01' in t['open_item_ids']]
        self.assertEqual(len(affected), 1)
        self.assertEqual(affected[0]['requirement_ids'], ['REQ-02'])
        docs = next(t for t in tasks if t['role'] == 'docs')
        self.assertEqual(docs['open_item_ids'], [])
        self.assertEqual(docs['depends_on'], ['T1'])
        self.assertIn(affected[0]['id'], tasks[-1]['depends_on'])
        self.assertIn(docs['id'], tasks[-1]['depends_on'])

    def test_export(self):
        plan = dict(id='P', version=7, spec_ref={'id': 'SPEC-01', 'version': 1}, base_commit=None, max_parallel=3, tasks=decompose_tasks(self.spec))
        plan['tasks'][1]['estimate_seconds'] = 901
        with tempfile.TemporaryDirectory() as directory:
            export_plan(plan, directory)
            self.assertEqual(json.loads((Path(directory)/'workflow.json').read_text(encoding='utf-8')), plan)
            cards = (Path(directory)/'task.md').read_text(encoding='utf-8')
            self.assertNotIn("estimate_seconds", cards)
            self.assertNotIn("write_paths", cards)
            self.assertIn("预计并行", cards)
            self.assertIn("## 集成", cards)
            for task in plan['tasks']:
                self.assertIn(task["title"], cards)
            self.assertIn("**验收条件**", cards)
            self.assertIn("**测试用例**", cards)
            self.assertIn("**验收命令**", cards)
            self.assertIn("**测试数据**", cards)
            self.assertIn("**操作步骤**", cards)
            self.assertIn("**工具权限**", cards)

    def test_shared_runtime_and_browser_work_can_start_together(self):
        def task(key, phase, paths, deps):
            return dict(id=key,title=key,phase=phase,depends_on=deps,write_paths=paths,
                        outputs=[dict(id=str(i),path=path) for i,path in enumerate(paths)],
                        estimate_seconds=10)

        tasks = boundary_tasks([
            task("T1","planning",["docs/api-contract.json","app/shared.py"],[]),
            task("T2","development",["app/service.py"],["T1"]),
            task("T3","development",["web/page.js","tests/page.test.mjs"],["T1"]),
            task("T4","integration",["app/main.py"],["T1","T2","T3"]),
        ])
        shared = next(t["id"] for t in tasks if t["write_paths"] == ["app/shared.py"])
        by_id = {t["id"]:t for t in tasks}
        self.assertEqual(by_id["T3"]["depends_on"],["T1"])
        self.assertIn(shared,by_id["T2"]["depends_on"])
        self.assertIn(shared,by_id["T4"]["depends_on"])
        timing = {item["task_id"]:item for item in schedule_plan({"tasks":tasks,"max_parallel":2})}
        self.assertEqual(timing[shared]["early_start_seconds"],timing["T3"]["early_start_seconds"])

    def test_windows_exam_units_run_in_parallel_before_merge_and_acceptance(self):
        spec = {**self.spec, "decisions": [
            {"id": "DEC-01", "choice": "试卷导出为 PDF。", "requirement_ids": ["REQ-01"]},
        ]}
        review = {"specification": spec, "requirement": {
            "markdown": "生成小学生四则运算试卷，保存成pd格式，封装成exe。",
            "items": [{"id": "REQ-01", "text": "生成小学生四则运算试卷，保存成pd格式，封装成exe。"}],
        }}
        scoped = {**review, "requirement": {"items": [
            {"id": "REQ-01", "text": "生成小学生四则运算试卷，封装成exe。"},
        ]}}
        tasks = team_tasks(scoped, [], minimum=True, profile_requirement=review["requirement"])
        units = [task for task in tasks if task["phase"] == "development"]
        merge = next(task for task in tasks if task["phase"] == "integration")
        verification = next(task for task in tasks if task["phase"] == "verification")
        self.assertEqual(len(units), 3)
        self.assertTrue(all(not task["depends_on"] for task in units))
        self.assertTrue(all(any(path.startswith("tests/") for path in task["write_paths"]) for task in units))
        self.assertEqual(set(merge["depends_on"]), {task["id"] for task in units})
        self.assertEqual(verification["depends_on"], [merge["id"]])
        self.assertIn("app/export_pdf.py", units[1]["write_paths"])
        timing = {item["task_id"]: item for item in schedule_plan({"tasks": tasks, "max_parallel": 3})}
        self.assertEqual({timing[task["id"]]["early_start_seconds"] for task in units}, {0})
