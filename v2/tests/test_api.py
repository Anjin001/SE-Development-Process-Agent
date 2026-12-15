"""FastAPI contract tests."""
from __future__ import annotations

import unittest

from fastapi.testclient import TestClient

from v2.api.app import create_app


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(create_app())

    def test_health(self):
        response = self.client.get("/api/v2/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

    def test_list_and_detail(self):
        projects = self.client.get("/api/v2/projects")
        self.assertEqual(projects.status_code, 200)
        self.assertGreaterEqual(len(projects.json()), 1)
        project_id = projects.json()[0]["id"]
        detail = self.client.get(f"/api/v2/projects/{project_id}")
        self.assertEqual(detail.status_code, 200)
        self.assertIn("plan", detail.json())

    def test_create_project(self):
        response = self.client.post("/api/v2/projects",
                                    json={"markdown": "做一个单文件页面", "gates": []})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["summary"]["stage"], "groups")

    def test_missing_project(self):
        self.assertEqual(self.client.get("/api/v2/projects/nope").status_code, 404)

    def test_events_stream(self):
        response = self.client.get("/api/v2/runs/RUN-DEMO/events")
        self.assertEqual(response.status_code, 200)
        self.assertIn("data:", response.text)


if __name__ == "__main__":
    unittest.main()
