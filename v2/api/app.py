"""FastAPI v2 contract.

This is a contract/adaptor layer. The demo repository exists so the new UI can
be built and tested before it is wired to the existing WorkbenchStore.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .schemas import (
    DeliveryView,
    Health,
    PlanView,
    ProjectDetail,
    ProjectSummary,
    RequirementCreate,
    RunView,
    TaskView,
)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Repository(Protocol):
    def list_projects(self) -> list[ProjectSummary]: ...
    def project(self, project_id: str) -> ProjectDetail | None: ...
    def run(self, run_id: str) -> RunView | None: ...
    def create(self, body: RequirementCreate) -> ProjectDetail: ...


class DemoRepository:
    def __init__(self):
        self._projects: dict[str, ProjectDetail] = {}
        self._seed()

    def _seed(self):
        pid = "demo-g01"
        task = TaskView(
            id="T1", title="实现单文件静态待办页", phase="development", role="develop",
            state="done", outputs=["index.html"],
            checks=[{"check_id": "unit_tests", "status": "passed"}], attempts=1,
        )
        run = RunView(id="RUN-DEMO", project_id=pid, state="completed", stage="delivery",
                      tasks=[task], events=[
                          {"seq": 1, "type": "task.completed", "task_id": "T1",
                           "at": now(), "payload": {"message": "node --test passed"}},
                      ])
        detail = ProjectDetail(
            summary=ProjectSummary(id=pid, title="Hello Todo 静态页", status="completed",
                                   stage="delivery", activity="交付完成", updated_at=now()),
            requirement="做一个单文件静态待办页，只交付 index.html。",
            spec={"id": "SPEC-DEMO", "version": 1,
                  "decisions": [{"id": "DEC-01", "choice": "只交付 index.html"}]},
            plan=PlanView(id="PLAN-DEMO", version=1, tasks=[task]),
            run=run,
            delivery=DeliveryView(release_id="demo-release", files=["index.html", "source.zip"],
                                  manifest={"source": "demo"}),
        )
        self._projects[pid] = detail

    def list_projects(self):
        return [item.summary for item in self._projects.values()]

    def project(self, project_id: str):
        return self._projects.get(project_id)

    def run(self, run_id: str):
        for item in self._projects.values():
            if item.run and item.run.id == run_id:
                return item.run
        return None

    def create(self, body: RequirementCreate):
        pid = "p-" + uuid4().hex[:12]
        summary = ProjectSummary(id=pid, title=body.markdown.strip().splitlines()[0][:80],
                                 status="running", stage="groups", activity="已接收需求",
                                 updated_at=now())
        detail = ProjectDetail(summary=summary, requirement=body.markdown,
                               spec={}, plan=None, run=None, delivery=None)
        self._projects[pid] = detail
        return detail


def create_app(repository: Repository | None = None) -> FastAPI:
    if repository is None:
        from .workbench import default_repository
        repo = default_repository()
    else:
        repo = repository
    app = FastAPI(title="SE-Agent v2 API", version="2.0")
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

    @app.get("/api/v2/health", response_model=Health)
    def health():
        return Health()

    @app.get("/api/v2/projects", response_model=list[ProjectSummary])
    def projects():
        return repo.list_projects()

    @app.get("/api/v2/projects/{project_id}", response_model=ProjectDetail)
    def project(project_id: str):
        value = repo.project(project_id)
        if value is None:
            raise HTTPException(status_code=404, detail="project not found")
        return value

    @app.post("/api/v2/projects", response_model=ProjectDetail, status_code=202)
    def create(body: RequirementCreate):
        return repo.create(body)

    @app.get("/api/v2/runs/{run_id}", response_model=RunView)
    def run(run_id: str):
        value = repo.run(run_id)
        if value is None:
            raise HTTPException(status_code=404, detail="run not found")
        return value

    @app.get("/api/v2/runs/{run_id}/events")
    async def events(run_id: str):
        value = repo.run(run_id)
        if value is None:
            raise HTTPException(status_code=404, detail="run not found")

        async def stream():
            for event in value.events:
                yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
                await asyncio.sleep(0)

        return StreamingResponse(stream(), media_type="text/event-stream")

    # Serve the built new UI on the same origin as the API. Vite dev on 5174
    # remains available for HMR; production/preview users only need this port.
    web_dist = Path(__file__).resolve().parents[2] / "web" / "dist"
    if web_dist.is_dir():
        assets = web_dist / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa(full_path: str):
            if full_path.startswith("api/") or full_path.startswith("docs") or full_path.startswith("openapi"):
                raise HTTPException(status_code=404, detail="not found")
            candidate = (web_dist / full_path).resolve()
            if candidate.is_file() and candidate.is_relative_to(web_dist.resolve()):
                return FileResponse(candidate)
            index = web_dist / "index.html"
            if index.is_file():
                return FileResponse(index)
            raise HTTPException(status_code=404, detail="UI not built")

    return app


app = create_app()
