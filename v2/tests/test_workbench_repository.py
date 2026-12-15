"""WorkbenchRepository mapping tests without a live workbench."""
from __future__ import annotations

import json
import unittest

from v2.api.schemas import RequirementCreate
from v2.api.workbench import WorkbenchRepository


class FakeWorkbench(WorkbenchRepository):
    def __init__(self):
        super().__init__("http://fake")
        self.job = {
            "id": "job-1", "project_id": "pid-1", "title": "Demo", "status": "completed",
            "stage": "delivery", "activity": "交付完成", "activity_at": 1,
            "delivery": {"release_id": "rel-1", "release_files": ["index.html", "source.zip"]},
        }

    def _request(self, path, *, method="GET", body=None):
        if path == "/workspace/steward":
            if method == "POST":
                return {"id": "job-2", "project_id": "pid-2", "title": "新需求",
                        "status": "running", "stage": "groups", "activity": "已接收", "activity_at": 1}
            return {"items": [self.job]}
        if path == "/workspace/steward/job-1":
            return self.job
        if path == "/workspace/projects/pid-1":
            return {
                "review": {"requirement": {"markdown": "需求"}, "specification": {"id": "S", "version": 1}},
                "planning": {"plan": {"id": "P", "version": 2, "tasks": [{
                    "id": "T1", "title": "实现", "phase": "development", "role": "develop",
                    "depends_on": [], "inputs_from": {}, "outputs": [{"id": "O", "path": "index.html"}],
                }]}},
                "run": {"id": "RUN-1", "state": "completed", "tasks": {"T1": {
                    "state": "done", "attempts": [{"validation_checks": json.dumps([
                        {"check_id": "unit_tests", "status": "passed"}])}],
                }}},
            }
        return None

    def create(self, body):
        self.job = {**self.job, "id": "job-2", "project_id": "pid-2", "status": "running", "stage": "groups"}
        return super().create(body)


class WorkbenchRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.repo = FakeWorkbench()

    def test_list(self):
        values = self.repo.list_projects()
        self.assertEqual(len(values), 1)
        self.assertEqual(values[0].stage, "delivery")

    def test_project_mapping(self):
        value = self.repo.project("pid-1")
        self.assertIsNotNone(value)
        self.assertEqual(value.plan.tasks[0].outputs, ["index.html"])
        self.assertEqual(value.plan.tasks[0].state, "done")
        self.assertEqual(value.run.id, "RUN-1")
        self.assertEqual(value.delivery.release_id, "rel-1")

    def test_unknown_project(self):
        self.assertIsNone(self.repo.project("missing"))

    def test_create(self):
        value = self.repo.create(RequirementCreate(markdown="新需求"))
        self.assertEqual(value.summary.stage, "groups")


if __name__ == "__main__":
    unittest.main()
