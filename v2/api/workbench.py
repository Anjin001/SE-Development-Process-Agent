"""Read-only adapter from the existing workbench HTTP API to the v2 API models."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Any

from .schemas import (
    DeliveryView,
    PlanView,
    ProjectDetail,
    ProjectSummary,
    RequirementCreate,
    RunView,
    TaskView,
)

DEFAULT_URL = "http://127.0.0.1:8008"


class WorkbenchRepository:
    def __init__(self, base_url: str | None = None, timeout: float = 15.0):
        self.base_url = (base_url or os.environ.get("SE_AGENT_WORKBENCH_URL") or DEFAULT_URL).rstrip("/")
        self.timeout = timeout
        self._jobs_cache: tuple[float, list[dict[str, Any]]] | None = None

    def _request(self, path: str, *, method="GET", body: dict | None = None) -> Any:
        data = None
        headers = {"Origin": self.base_url}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise
        return json.loads(raw) if raw else {}

    def _jobs(self, refresh=False) -> list[dict[str, Any]]:
        now = time.time()
        if not refresh and self._jobs_cache and now - self._jobs_cache[0] < 3:
            return self._jobs_cache[1]
        payload = self._request("/workspace/steward") or {}
        jobs = list(payload.get("items") or [])
        self._jobs_cache = (now, jobs)
        return jobs

    def _job_detail(self, job_id: str) -> dict[str, Any] | None:
        return self._request(f"/workspace/steward/{job_id}")

    def _job_for_project(self, project_id: str) -> dict[str, Any] | None:
        for item in self._jobs(refresh=True):
            if item.get("project_id") == project_id:
                return self._job_detail(item["id"])
        return None

    def list_projects(self) -> list[ProjectSummary]:
        values = []
        for item in self._jobs():
            project_id = item.get("project_id") or item.get("id")
            if not project_id:
                continue
            detail = self._job_detail(item["id"]) or item
            values.append(self._summary(detail, project_id))
        return values

    def _summary(self, job: dict[str, Any], project_id: str) -> ProjectSummary:
        title = str(job.get("title") or "").strip()
        if not title or title in ("未命名项目", "Untitled"):
            first = str(job.get("markdown") or "").strip().splitlines()
            title = first[0].lstrip("# ").strip() if first else "未命名项目"
        return ProjectSummary(
            id=project_id,
            title=title[:160],
            status=str(job.get("status") or "unknown"),
            stage=job.get("stage") or "groups",
            activity=str(job.get("activity") or ""),
            updated_at=time.strftime("%Y-%m-%d %H:%M", time.localtime(job.get("activity_at") or time.time())),
        )

    def project(self, project_id: str) -> ProjectDetail | None:
        job = self._job_for_project(project_id)
        project = self._request(f"/workspace/projects/{project_id}")
        if project is None:
            if not job:
                return None
            return ProjectDetail(summary=self._summary(job, project_id),
                                 requirement=str(job.get("markdown") or ""))
        review = project.get("review") or {}
        spec = review.get("specification") or {}
        plan = (project.get("planning") or {}).get("plan") or {}
        tasks = plan.get("tasks") or []
        run = project.get("run") or {}
        run_tasks = run.get("tasks") or {}
        task_views = [self._task(task, run_tasks.get(task.get("id"), {})) for task in tasks]
        summary = self._summary(job or {}, project_id)
        return ProjectDetail(
            summary=summary,
            requirement=str((review.get("requirement") or {}).get("markdown") or (job or {}).get("markdown") or ""),
            spec=spec,
            plan=PlanView(id=plan.get("id", "PLAN"), version=int(plan.get("version", 1)), tasks=task_views) if plan else None,
            run=RunView(
                id=run.get("id", "RUN"), project_id=project_id, state=run.get("state", "idle"),
                stage=summary.stage, tasks=task_views,
                events=(job or {}).get("events") or [],
            ) if run else None,
            delivery=self._delivery((job or {}).get("delivery")),
        )

    def _task(self, task: dict[str, Any], runtime: dict[str, Any]) -> TaskView:
        outputs = [item.get("path") for item in task.get("outputs", []) if item.get("path")]
        attempts = runtime.get("attempts") or []
        checks = []
        for attempt in attempts:
            raw = attempt.get("validation_checks")
            if raw:
                try:
                    checks.extend(json.loads(raw) if isinstance(raw, str) else raw)
                except (TypeError, ValueError):
                    pass
        return TaskView(
            id=str(task.get("id") or "T"),
            title=str(task.get("title") or ""),
            phase=str(task.get("phase") or "development"),
            role=str(task.get("role") or "develop"),
            state=runtime.get("state") or "waiting",
            outputs=outputs,
            checks=checks,
            attempts=len(attempts),
            depends_on=list(task.get("depends_on") or []),
        )

    @staticmethod
    def _delivery(value: dict[str, Any] | None) -> DeliveryView | None:
        if not isinstance(value, dict):
            return None
        return DeliveryView(
            release_id=value.get("release_id"),
            files=list(value.get("release_files") or value.get("files") or []),
            manifest=value,
        )

    def run(self, run_id: str) -> RunView | None:
        for project in self._jobs():
            project_id = project.get("project_id")
            if not project_id:
                continue
            detail = self.project(project_id)
            if detail and detail.run and detail.run.id == run_id:
                return detail.run
        return None

    def create(self, body: RequirementCreate) -> ProjectDetail:
        payload = {
            "markdown": body.markdown,
            "settings": {
                "gates": body.gates,
                "directory": body.directory,
                "repository_intent": "new" if body.directory else None,
                "mode": "real",
            },
        }
        job = self._request("/workspace/steward", method="POST", body=payload)
        if not job:
            raise RuntimeError("workbench rejected the requirement")
        project_id = job.get("project_id") or job["id"]
        return ProjectDetail(summary=self._summary(job, project_id), requirement=body.markdown)


def default_repository():
    if os.environ.get("SE_AGENT_API_SOURCE", "").lower() == "workbench":
        return WorkbenchRepository()
    from .app import DemoRepository
    return DemoRepository()
