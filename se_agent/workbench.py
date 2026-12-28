"""Integrated QLM workbench. Run python -m se_agent.workbench --port 8008."""
from .limits import MAX_JSON_BODY_BYTES, public_limits

import argparse
from contextlib import ExitStack, contextmanager
import errno
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from shutil import copyfileobj
from threading import RLock
from urllib.parse import parse_qs, quote, urlsplit
from zipfile import BadZipFile, ZipFile

from .api_v2 import Router
from .cli_workbench import CliWorkbench
from .contracts import DomainError, InvalidReference, InvalidState, NotFound
from .gitcheck import CommitVerifier
from .store import Store
from .synthesis_preview import PreviewError
from .workbench_preview import WorkbenchHandler, PROTOTYPES, PAGES, WORKBENCH_SKIN
from .workspace import DispatchStartupError, ProjectReviews, Workspace
from .workspace_experience import Progress, help_answer
from .steward_pipeline import DEFAULT_RACE_PARALLEL, StewardPipeline
from .agent_client import MODEL_TIMEOUT_SECONDS, AgentError, ChatAgent, configured_agent
from . import local_model_settings
from .env_file import load_env
from .model_router import ModelRouter
from .providers import OpenAICompatibleProvider
from .worker import Worker
from http.server import ThreadingHTTPServer
import socket

class LocalWorkbenchServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


PROJECT = re.compile(r"^/workspace/projects/([^/]+)(?:/(.*))?$")
RELEASE_FILE = re.compile(r"^/workspace/projects/([a-f0-9]{32})/releases/([a-f0-9]{16})/files/([A-Za-z0-9._-]{1,200})$")
RELEASE_CONTENTS = re.compile(r"^/workspace/projects/([a-f0-9]{32})/releases/([a-f0-9]{16})/contents$")
RELEASE_EXAMPLE = re.compile(r"^/workspace/projects/([a-f0-9]{32})/releases/([a-f0-9]{16})/example$")


def pdf_example(readme, files):
    """Only offer documented Python module examples writing a local PDF."""
    for line in readme.splitlines():
        tokens = line.strip().split()
        if len(tokens) < 5 or tokens[:2] != ["python", "-m"]:
            continue
        if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", tokens[2]):
            continue
        if tokens[2].replace(".", "/") + ".py" not in files:
            continue
        if not all(re.fullmatch(r"[\w,.-]+", token) and token not in (".", "..") for token in tokens[3:]):
            continue
        outputs = [token for token in tokens[3:] if re.fullmatch(r"[\w-]+\.pdf", token, re.I)]
        if len(outputs) == 1:
            return tokens, outputs[0]
    return None


class Handler(WorkbenchHandler):
    def do_PATCH(self):
        self.route()

    def route(self):
        path = urlsplit(self.path).path
        if self.command == "GET" and path == "/cli-workbench":
            query = parse_qs(urlsplit(self.path).query)
            from_run = query.get("run", [""])[0]
            target = "/?cli=1" + ("&run=" + from_run if re.fullmatch(r"[a-f0-9]{32}", from_run) else "")
            self.send_response(302)
            self.send_header("Location", target)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/workspace/cli-config":
            try:
                self.require_local_json()
                port = self.server.server_port
                if self.headers.get("Host") not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
                    raise PermissionError("仅限本地工作台")
                body = self.body()
                if not isinstance(body, dict):
                    raise ValueError("需要配置对象")
                self.respond(200, self.server.registry.handle(body, self.server.codebuddy))
            except (ValueError, OSError, AgentError, TypeError, PermissionError) as exc:
                self.respond(400, {"message":str(exc)})
            return
        if path == "/workspace/studio":
            from .studio.portal import handle
            return handle(self)
        if self.command == "GET" and (path == "/desktop" or re.fullmatch(r"/desktop/[a-z0-9-]+\.(?:js|css|svg)",path)):
            name = "index.html" if path == "/desktop" else path.split("/")[-1]
            asset = PROTOTYPES / "studio" / name
            if asset.is_file():
                mime = {".html":"text/html",".js":"text/javascript",".css":"text/css",".svg":"image/svg+xml"}[asset.suffix]
                self.respond(200, asset.read_bytes(), mime + "; charset=utf-8")
                return
            self.respond(404, {"message":"未找到桌面组件"})
            return
        if path == "/workspace/outcome":
            from .outcome.portal import handle
            return handle(self)
        if path == "/workspace/node-cli":
            self.node_cli_route()
            return
        if path == "/workspace/cli-runs" or path.startswith("/workspace/cli-runs/"):
            self.cli_run_route(path)
            return
        if self.command == "GET" and (released := RELEASE_FILE.fullmatch(path)):
            self.download_release(*released.groups())
            return
        if self.command == "GET" and (released := RELEASE_CONTENTS.fullmatch(path)):
            self.release_contents(*released.groups())
            return
        if self.server.codebuddy and self.command == "POST" and (released := RELEASE_EXAMPLE.fullmatch(path)):
            try:
                self.render_release_example(*released.groups())
            except (DomainError, BadZipFile, OSError) as error:
                self.problem(error)
            return
        if self.command == "GET" and path in ("/", "/classic"):
            self.respond(200, (PROTOTYPES / PAGES["/"]).read_bytes(), "text/html; charset=utf-8")
            return
        if self.command == "GET" and path == "/studio":
            self.respond(200, (PROTOTYPES / "studio.html").read_bytes(), "text/html; charset=utf-8")
            return
        assets = {"/cli-config.js":"text/javascript", "/cli-workbench.js": "text/javascript", "/cli-workbench.css": "text/css",
                  "/studio.js": "text/javascript", "/studio.css": "text/css",
                  "/workflow-cli-node.js": "text/javascript",
                  "/workspace-link.js": "text/javascript", "/steward-link.js": "text/javascript",
                  "/discussion-link.js": "text/javascript", "/project-conversations.js": "text/javascript",
                  "/discussion.css": "text/css", **WORKBENCH_SKIN}
        if path in assets and self.command == "GET" and (PROTOTYPES / path[1:]).is_file():
            self.respond(200, (PROTOTYPES / path[1:]).read_bytes(), assets[path] + "; charset=utf-8")
            return
        if path == "/workspace/steward" or path.startswith("/workspace/steward/"):
            self.steward_route(path)
            return
        if path.startswith("/workspace/progress/") and self.command == "GET":
            self.respond(200, {"steps": self.server.progress.read(path.rsplit("/", 1)[1])})
            return
        if path == "/workspace/help" and self.command == "POST":
            try:
                self.require_local_json()
                body = self.body()
                context = {}
                project_id = body.get("project_id")
                if isinstance(project_id, str) and project_id:
                    with self.server.review_lock, self.server.workspace.database._lock:
                        project = self.server.workspace.project(project_id)
                    run = project["run"]
                    if run:
                        tasks = list(run["tasks"].values())
                        context = dict(run_id=run["id"], state=run["state"], dispatch=run["dispatch"],
                                       executing=sum(task["state"] == "running" for task in tasks),
                                       waiting=sum(task["state"] == "input_required" for task in tasks),
                                       done=sum(task["state"] == "done" for task in tasks))
                    else:
                        context["state"] = "not_started"
                self.respond(200, help_answer(body.get("question"), self.server.agent, context))
            except (DomainError, AgentError, ValueError, TypeError, PermissionError) as exc:
                self.problem(exc)
            return
        if path.startswith("/workspace/") or path.startswith("/api/v2/"):
            with self.server.review_lock:
                self.workspace_route(path)
            return
        if path.startswith("/preview/plans"):
            with self.server.review_lock:
                try:
                    body = self.body()
                    self._guard_text_only_project(body.get("review_id"))
                    review = self.server.store.snapshot(self.server.store.get(body.get("review_id")))
                    if path == "/preview/plans/edit":
                        result = self.server.workspace.plans.save(
                            review, body.get("expected_version"), body.get("tasks"), body.get("max_parallel"))
                    elif path == "/preview/plans":
                        result = self.server.workspace.plans.generate(review, body.get("version"))
                    else:
                        raise NotFound("接口不存在")
                    self.respond(200, result)
                except (PreviewError, DomainError, ValueError, TypeError, KeyError) as exc:
                    self.problem(exc)
            return
        super().route()

    def change_review(self, project_id, action, payload, progress=None):
        if action != "save" or "draft_guard" not in payload:
            return super().change_review(project_id, action, payload, progress)
        try:
            self.require_local_json()
            if not self._local_release_access():
                raise PermissionError("请从本地工作台页面执行此操作。")
        except PermissionError as exc:
            raise PreviewError("FORBIDDEN", str(exc), 403) from exc
        return self.server.steward.save_settled_clarification_draft(project_id, payload)

    def _local_release_access(self):
        port = self.server.server_port
        return (self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}
                and self.headers.get("Sec-Fetch-Site") in (None, "same-origin", "none"))

    def release_contents(self, project_id, release_id):
        if not self._local_release_access():
            self.problem(PermissionError("请从本地工作台打开交付文件。"))
            return
        workspace = self.server.workspace
        try:
            with workspace.database._lock:
                archive = workspace.delivery.release_file(project_id, release_id, "source.zip")
            with ZipFile(archive) as source:
                files = [item.filename for item in source.infolist() if not item.is_dir()]
                readme = ""
                if "README.md" in files:
                    with source.open("README.md") as guide:
                        readme = guide.read(16000).decode("utf-8-sig", errors="replace")
            sample = pdf_example(readme, files) if self.server.codebuddy else None
            self.respond(200, {"files":files[:100], "count":len(files), "readme":readme,
                               "pdf_example": " ".join(sample[0]) if sample else None})
        except (BadZipFile, RuntimeError):
            self.problem(InvalidState("这个版本的源码 ZIP 无法读取。请检查原始交付文件。"))
        except (DomainError, OSError) as error:
            self.problem(error)

    def download_release(self, project_id, release_id, name):
        if not self._local_release_access():
            self.problem(PermissionError("请从本地工作台打开交付文件。"))
            return
        workspace = self.server.workspace
        try:
            with workspace.database._lock:
                path, filename = workspace.delivery.release_download(project_id, release_id, name)
                file = path.open("rb")
        except (DomainError, OSError) as error:
            self.problem(error)
            return
        with file:
            self.send_response(200)
            self.send_header("Content-Type", "application/zip" if name.endswith(".zip") else "application/octet-stream")
            disposition = (f'attachment; filename="{name}"' if name == filename
                           else "attachment; filename*=UTF-8''" + quote(filename, safe=""))
            self.send_header("Content-Disposition", disposition)
            self.send_header("Content-Length", str(os.fstat(file.fileno()).st_size))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            try:
                self.end_headers()
                copyfileobj(file, self.wfile, length=256 * 1024)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True

    def render_release_example(self, project_id, release_id):
        from .windows_build_env import build_process_env

        self.require_local_json()
        workspace = self.server.workspace
        with workspace.database._lock:
            archive = workspace.delivery.release_file(project_id, release_id, "source.zip")
        with TemporaryDirectory(prefix="se-agent-example-") as folder, ZipFile(archive) as source:
            if "README.md" not in source.namelist():
                raise InvalidState("交付版本缺少 README.md。")
            with source.open("README.md") as guide:
                readme = guide.read(16000).decode("utf-8-sig", errors="replace")
            sample = pdf_example(readme, source.namelist())
            if not sample:
                raise InvalidState("交付说明中缺少可执行的 PDF 示例。")
            command, filename = sample
            source.extractall(folder)
            try:
                result = subprocess.run([sys.executable, "-B", *command[1:]], cwd=folder,
                                        capture_output=True, timeout=60, env=build_process_env())
            except subprocess.TimeoutExpired as error:
                raise InvalidState("运行交付示例超过 60 秒。") from error
            output = Path(folder) / filename
            if (result.returncode or not output.is_file() or output.is_symlink()
                    or output.resolve().parent != Path(folder).resolve() or output.stat().st_size > 32000000):
                raise InvalidState("示例生成失败。" + result.stderr.decode("utf8", errors="replace")[-400:])
            data = output.read_bytes()
            if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-1024:]:
                raise InvalidState("示例没有生成完整 PDF。")
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def node_cli_route(self):
        from .outcome.control import channel
        try:
            runtime = self.server.codebuddy
            port = self.server.server_port
            if self.headers.get("Host") not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
                self.respond(403, {"message": "请从本机工作台访问。"})
                return
            if self.command == "POST":
                data = self.body()
                self.require_local_json()
            elif self.command == "GET":
                data = {key: values[0] for key, values in parse_qs(urlsplit(self.path).query).items()}
            else:
                self.respond(405, {"message": "不支持此操作。"})
                return
            target = tuple(data.get(key) for key in ("scope", "owner", "node"))
            runtime, native = channel(self.server.steward, runtime, target, data.get("project_id"))
            if runtime is None:
                self.respond(404, {"message": "当前工作台未启用 CLI。"})
                return
            if self.command == "GET":
                after = int(data.get("after", 0))
                if data.get("view") == "conversation":
                    self.respond(200, runtime.conversation(target, after))
                else:
                    page = runtime.events(target, after, data.get("parent"), project_id=data.get("project_id"))
                    if native:
                        # Keep a single durable stop/continue authority. The old
                        # CLI pause waits inside a call, which blocks handback.
                        page.update(outcome=native,stop_token=None)
                    self.respond(200, page)
            elif native:
                raise InvalidState("请在节点对话中跟进和接管，实时日志保留原始调用记录。")
            else:
                self.respond(200, runtime.control(target, data.get("action"), data.get("message"), project_id=data.get("project_id"), call_token=data.get("call_token")))
        except (ValueError, OSError, AgentError) as error:
            self.respond(400, {"message": str(error)})

    def cli_run_route(self, path):
        query = parse_qs(urlsplit(self.path).query)
        parts = path.split("/")[3:]
        service = self.server.cli_workbench
        port = self.server.server_port
        if self.headers.get("Host") not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            self.respond(403, {"message": "请从本机工作台访问。"})
            return
        try:
            if self.command == "POST":
                self.require_local_json()
                data = self.body()
                if not parts:
                    self.respond(201, service.create(
                        data.get("goal"), data.get("hold") is True, data.get("parent_id")))
                    return
                if len(parts) == 1:
                    self.respond(200, service.action(parts[0], data.get("action"),
                                                     data.get("text", ""), data.get("node")))
                    return
            if self.command == "GET":
                if not parts:
                    self.respond(200, service.list_runs())
                    return
                if len(parts) == 1:
                    self.respond(200, service.detail(parts[0], int(query.get("after", ["0"])[0])))
                    return
                if len(parts) == 2 and parts[1] == "pdf":
                    self.respond(200, service.pdf(parts[0], query.get("path", [""])[0],
                                                  query.get("commit", [None])[0]), "application/pdf")
                    return
            self.respond(404, {"message": "不存在的 CLI 工作台入口"})
        except (ValueError, RuntimeError, OSError) as error:
            self.respond(400, {"message": str(error)})

    def body(self):
        if self.command == "GET":
            return {}
        size = int(self.headers.get("Content-Length", 0))
        if not 0 < size <= MAX_JSON_BODY_BYTES:
            raise ValueError("请求体须为 1 MB 以内的 JSON")
        data = json.loads(self.rfile.read(size), parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
        if not isinstance(data, dict):
            raise ValueError("请求体必须为 JSON 对象")
        return data

    def problem(self, exc):
        if isinstance(exc, DomainError):
            self.respond(exc.status, exc.as_body())
        elif isinstance(exc, PreviewError):
            self.respond(exc.status, {"error": dict(code=exc.code, message=str(exc), details=exc.details)})
        elif isinstance(exc, AgentError):
            self.respond(502, {"error": dict(code="MODEL_ERROR", message=str(exc), details={})})
        elif isinstance(exc, PermissionError):
            self.respond(403, {"error": dict(code="FORBIDDEN", message=str(exc), details={})})
        elif isinstance(exc, OSError):
            self.respond(400, {"error": dict(code="OUTPUT_ERROR",
                                            message="无法写入指定文件夹，请检查位置或访问权限。", details={})})
        else:
            self.respond(400, {"error": dict(code="INVALID_REQUEST", message=str(exc), details={})})

    def _guard_text_only_project(self, project_id):
        if self.command in ("GET", "HEAD", "OPTIONS"):
            return
        workspace = self.server.workspace
        with workspace.database._lock:
            review = workspace.reviews.projects.get(project_id, {})
            key = review.get("clarification_job")
            if key and self.server.steward._read(key).get("clarification_scope") == "text_only":
                raise InvalidState("此项目仅有文字草案；如需开发，请另行创建获明确授权的软件任务。")

    def qa_plan_review_available(self):
        port = self.server.server_port
        local = {f"127.0.0.1:{port}", f"localhost:{port}"}
        return (self.command == "GET" and getattr(self.server, "qa_plan_review_db", None) is not None
                and self.client_address[0] == "127.0.0.1" and self.headers.get("Host") in local
                and self.headers.get("Origin") in ({None} | {f"http://{v}" for v in local}))

    def steward_route(self, path):
        pipeline = self.server.steward
        if path.endswith("/qa-plan-review-status"):
            match = re.fullmatch(r"/workspace/steward/([a-f0-9]{32})/qa-plan-review-status", path)
            if not match or not self.qa_plan_review_available():
                self.respond(404, {"state": "not_available"})
                return
            from .qa_cli_plan_frontcheck import review_status
            import sqlite3
            try:
                raw_query = urlsplit(self.path).query
                if not 0 < len(raw_query) <= 512:
                    self.respond(400, {"state": "invalid_scope"})
                    return
                status, data = review_status(self.server.qa_plan_review_db, match[1],
                    parse_qs(raw_query, keep_blank_values=True, max_num_fields=4, strict_parsing=True))
            except ValueError:
                self.respond(400, {"state": "invalid_scope"})
                return
            except (OSError, KeyError, TypeError, sqlite3.Error):
                self.respond(503, {"state": "not_available"})
                return
            self.respond(status, data)
            return
        preference = re.fullmatch(r"/workspace/steward/([a-f0-9]{32})/input-preference", path)
        if preference and self.command in ("GET", "POST"):
            try:
                from .cli_input_preferences import handle
                payload = None
                if self.command == "POST":
                    self.require_local_json()
                    payload = self.body()
                    if not isinstance(payload, dict):
                        raise ValueError("输入偏好必须是 JSON 对象。")
                self.respond(200, handle(pipeline.db, preference[1], payload))
            except (DomainError, ValueError, KeyError, TypeError, OSError) as exc:
                self.problem(exc)
            return
        try:
            if self.command == "POST":
                self.require_local_json()
                payload = self.body()
                if path == "/workspace/steward":
                    self.respond(202, pipeline.start(payload.get("markdown"), payload.get("settings"),
                                                     payload.get("project_id"),
                                                     source_project_id=payload.get("source_project_id")))
                    return
                match = re.fullmatch(r"/workspace/steward/([a-f0-9]{32})/(chat|gates|budget|locations|discussion|task-repair|plan-amendment)", path)
                if match:
                    key, action = match.groups()
                    if action != "chat":
                        with pipeline.db._lock:
                            if pipeline._read(key).get("clarification_scope") == "text_only":
                                raise InvalidState("此对话仅处理文字草案。")
                    if action == "chat":
                        self.respond(200, pipeline.chat(key, payload.get("message"), payload.get("command"),
                                                        payload.get("settings"), payload.get("confirmation")))
                    elif action == "plan-amendment":
                        self.respond(200, pipeline.request_plan_amendment(key, payload))
                    elif action == "budget":
                        self.respond(200, pipeline.set_budget(key, payload))
                    elif action == "gates":
                        self.respond(200, pipeline.set_gates(key, payload.get("gates")))
                    elif action == "locations":
                        self.respond(200, pipeline.set_locations(key, payload))
                    elif action == "task-repair":
                        job, run = pipeline.repair_task(key, payload)
                        self.respond(200, {"job":job, "run":run})
                    else:
                        self.respond(200, pipeline.discussions.command(key, payload))
                    return
            if self.command == "GET":
                if path == "/workspace/steward":
                    self.respond(200, {"items":pipeline.list(), "race_parallel":DEFAULT_RACE_PARALLEL, "team_plan":True})
                    return
                match = re.fullmatch(r"/workspace/steward/([a-f0-9]{32})", path)
                if match:
                    self.respond(200, pipeline.public(match[1]))
                    return
            raise NotFound("主理入口不存在。")
        except (DomainError, PreviewError, AgentError, TypeError, ValueError, OSError) as exc:
            self.problem(exc)

    def workspace_route(self, path):
        workspace = self.server.workspace
        try:
            body = self.body()
            query = parse_qs(urlsplit(self.path).query)
            if path == "/workspace/model-settings":
                self.respond(200, self.model_settings(body))
                return
            if path.startswith("/api/v2/"):
                if project_route := re.match(r"^/api/v2/projects/([^/]+)(?:/|$)", path):
                    self._guard_text_only_project(project_route[1])
                with workspace.database.tx():
                    status, result = self.server.router.handle(
                        self.command, path, body, dict(self.headers),
                        {key: values[0] for key, values in query.items()})
                self.respond(status, result)
                return
            if path in ("/workspace/docs/runtime", "/workspace/docs/contract") and self.command == "GET":
                filename = "整合运行说明.md" if path.endswith("runtime") else "接口契约-v2.md"
                self.respond(200, {"markdown": (PROTOTYPES.parent / "docs" / filename).read_text(encoding="utf-8")})
                return
            if path == "/workspace/config" and self.command == "GET":
                config = dict(self.model_details(), projects=workspace.projects(), limits=public_limits())
                if self.qa_plan_review_available():
                    config["qa_plan_review_status_enabled"] = True
                self.respond(200, config)
                return
            match = PROJECT.fullmatch(path)
            if not match:
                raise NotFound("接口不存在")
            project_id, suffix = match.groups()
            self._guard_text_only_project(project_id)
            workspace.reviews.get(project_id)
            coordination = re.fullmatch(r"runs/([^/]+)/coordination",suffix or "")
            if coordination and self.command == "GET":
                self.respond(200,workspace.coordinate(project_id,coordination[1]))
                return
            if coordination and self.command == "POST":
                self.require_local_json()
                # Let the model deliberate outside the write lock. The decision rechecks its version.
                result = workspace.coordinate(project_id, coordination[1], body, self.server.agent)
                if body.get("action") in ("decide", "arbitrate"):
                    issue = next(item for item in result["issues"] if item["id"] == body["issue_id"])
                    result["resume_message"] = self.server.steward.continue_after_arbitration(
                        project_id, coordination[1], issue)
                self.respond(200, result)
                return
            if self.command == "GET":
                conversation = re.fullmatch(r"runs/([^/]+)/tasks/([^/]+)/conversation", suffix or "")
                if conversation:
                    self.respond(200, workspace.task_conversation(project_id, *conversation.groups(), None, None))
                    return
                patch = re.fullmatch(r"runs/([^/]+)/tasks/([^/]+)/patch", suffix or "")
                if patch:
                    self.respond(200, workspace.review_patch(
                        project_id, *patch.groups(), output_id=query.get("output", [None])[0],
                        against=query.get("against", ["checkout"])[0]))
                    return
                inputs = re.fullmatch(r"runs/([^/]+)/tasks/([^/]+)/worktree-inputs", suffix or "")
                if inputs:
                    self.respond(200, workspace.worktree_inputs(project_id, *inputs.groups()))
                    return
                with workspace.database._lock:
                    if suffix is None:
                        result = workspace.project(project_id)
                    elif suffix == "profiles":
                        result = dict(items=workspace.profiles(project_id))
                    elif suffix == "memory" and "recall" in query:
                        phrase = query["recall"][0]
                        if len(phrase) > 4000:
                            raise InvalidReference("召回文本最多 4000 字")
                        result = dict(items=workspace.execution_context(
                            project_id, None, phrase, "execution")["experiences"])
                    elif suffix == "memory":
                        terms = query.get("terms", [""])[0].replace("，", ",").split(",")
                        observations = workspace.memory_observations(project_id)
                        result = dict(items=workspace.experiences(
                            project_id, [term.strip() for term in terms if term.strip()],
                            query.get("domain", [""])[0]), baseline=workspace.experience_baseline(project_id),
                                      observations=observations)
                    elif suffix == "memory/records":
                        result = dict(items=workspace.database.memory.list_records(
                            project_id, workspace.actor, "retrospective"))
                    elif suffix and re.fullmatch(r"runs/[^/]+/questions", suffix):
                        result = dict(items=workspace.steward_questions(project_id, suffix.split("/")[1]))
                    elif suffix and suffix.startswith("runs/") and "/" not in suffix[5:]:
                        result = workspace.run(project_id, suffix[5:])
                    else:
                        raise NotFound("接口不存在")
                self.respond(200, result)
                return
            if self.command != "POST":
                raise InvalidReference("方法不被支持")
            conversation = re.fullmatch(r"runs/([^/]+)/tasks/([^/]+)/conversation", suffix or "")
            if conversation:
                self.require_local_json()
                if body.get("message") is None:
                    raise InvalidReference("请输入任务问题或建议。")
                self.respond(200, workspace.task_conversation(
                    project_id, *conversation.groups(), body.get("message"), self.server.agent))
                return
            headers = {key.lower(): value for key, value in self.headers.items()}

            def write():
                if suffix in ("target", "export"):
                    self.require_local_json()
                    if suffix == "target":
                        return 200, workspace.configure_target(project_id, body.get("path"), body.get("real") is True,
                                                               body.get("intent"), delivery_path=body.get("delivery_path"))
                    return 200, workspace.delivery.export(workspace.delivery_project(project_id))
                if suffix == "runs":
                    review = workspace.reviews.snapshot(workspace.reviews.get(project_id))
                    spec = review["specification"]
                    plan = workspace.plans.latest(project_id)
                    if not spec or spec["status"] != "confirmed" or not plan or plan["plan"]["spec_ref"] != {
                        "id": spec["id"], "version": spec["version"],
                    }:
                        raise InvalidState("请先交接当前确认版规格并保存任务计划")
                    if body.get("plan_ref") != dict(id=plan["plan"]["id"], version=plan["plan"]["version"]):
                        raise InvalidState("请刷新最新计划后启动")
                    workspace.plans.require_compatible_tasks(review, plan["plan"]["tasks"])
                    if body.get("mode", "manual") not in ("manual", "auto"):
                        raise InvalidReference("运行模式应为 manual 或 auto")
                    if workspace.delivery.target(project_id)["repo"] and not plan["plan"]["base_commit"]:
                        raise InvalidState("请先为当前计划绑定 Git 仓库。")
                    result = workspace.database.create_run(
                        project_id, plan["plan"]["id"], plan["plan"]["version"], body.get("mode", "manual"))
                    if body.get("steward") is True:
                        workspace.action(project_id, result["id"], "steward-defaults",
                                         {"expected_revision": result["revision"]})
                    return 201, workspace.run(project_id, result["id"])
                if suffix and re.fullmatch(r"runs/[^/]+/actions/[a-z-]+", suffix):
                    _, run_id, _, action = suffix.split("/")
                    return 200, workspace.action(project_id, run_id, action, body)
                if suffix == "model-budget":
                    self.require_local_json()
                    return 200, workspace.save_model_budget(project_id, body.get("model_budget"))
                if suffix == "profiles":
                    self.require_local_json()
                    return 200, workspace.save_profile(project_id, body)
                if suffix == "memory":
                    return 201, workspace.record_experience(project_id, body)
                if suffix == "memory/baseline":
                    return 200, workspace.refresh_baseline(project_id)
                if suffix == "memory/publish-cards":
                    self.require_local_json()
                    return 200, dict(items=workspace.publish_cards(project_id, body.get("cards")))
                if suffix == "memory/publish":
                    ref = workspace.publish_experience(
                        project_id, body["ref"], body["expected_version"], body.get("note", ""))
                    return 200, ref
                raise NotFound("接口不存在")

            with workspace.database.tx():
                status, result = self.server.router._idempotent(project_id, "POST", path, body, headers, write)
            self.respond(status, result)
        except (DomainError, PreviewError, AgentError, ValueError, TypeError, KeyError, OSError) as exc:
            self.problem(exc)

    def model_details(self):
        worker = self.server.workspace.dispatch.worker
        agent = self.server.agent
        tiers = worker.router.config["tiers"]
        real_available = bool(worker.repo_root) and worker.mode != "mock"
        return dict(mode="real" if real_available else "mock", real_available=real_available,
                    router=worker.router.describe(), discussion_mode="model" if agent else "mock",
                    saved_settings_unavailable=self.server.saved_settings_unavailable,
                    execution_backend=self.server.codebuddy.execution_backend if self.server.codebuddy else "api",
                    cli_selection=self.server.codebuddy.selection if self.server.codebuddy else None,
                    base_url=agent.base_url if agent else os.environ.get("SE_AGENT_SETUP_BASE_URL", ""),
                    discussion_model=agent.model if agent else os.environ.get("SE_AGENT_SETUP_DISCUSSION_MODEL", ""),
                    key_set=bool(agent and agent.api_key),
                    low_cost_model=(tiers["low_cost"]["model"] if agent else
                                    os.environ.get("SE_AGENT_SETUP_LOW_MODEL", tiers["low_cost"]["model"])),
                    high_capability_model=(tiers["high_capability"]["model"] if agent else
                                          os.environ.get("SE_AGENT_SETUP_HIGH_MODEL", tiers["high_capability"]["model"])))

    def require_local_json(self):
        port = self.server.server_port
        trusted_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
        if (self.command != "POST" or self.headers.get("Origin") not in trusted_origins
                or self.headers.get_content_type() != "application/json"):
            raise PermissionError("请从本地工作台页面执行此操作。")

    def model_settings(self, body):
        if self.command == "GET":
            return self.model_details()
        self.require_local_json()
        if self.server.codebuddy:
            cli = self.server.codebuddy
            if body.get("action") == "catalog":
                return dict(cli.catalog(body.get("refresh") is True), selection=cli.selection)
            if body.get("action") == "test" and "model" not in body:
                return {"ok": cli("connection_probe", {}).get("ok") is True}
            if not all(isinstance(body.get(k), str) for k in ("model", "effort")):
                raise InvalidState("请选择 CodeBuddy 模型和思考深度。")
            return cli.configure(body.get("action"), body["model"], body["effort"])
        action = body.get("action")
        if action == "restore":
            if self.server.model_settings_path is not None:
                self.server.model_settings_path.unlink(missing_ok=True)
            self.server.agent, self.server.workspace.dispatch.worker = self.server.startup_models
            self.server.store.agent = {"agent": self.server.agent} if self.server.agent else {}
            self.server.saved_settings_unavailable = False
            return self.model_details()
        if action not in ("test", "save"):
            raise InvalidReference("未知模型设置操作。")

        def field(name, limit, required=True):
            value = body.get(name, "")
            label = {"base_url":"API 基础地址", "discussion_model":"赛马与评审模型",
                     "api_key":"API Key", "low_cost_model":"低成本执行模型",
                     "high_capability_model":"高能力执行模型"}[name]
            if not isinstance(value, str):
                raise InvalidReference(f"「{label}」应为文本。", field=name)
            value = value.strip()
            if (required and not value) or len(value) > limit or any(ord(char) < 32 or ord(char) == 127 for char in value):
                raise InvalidReference(f"请检查「{label}」是否填写正确。", field=name)
            return value

        base_url = field("base_url", 500).rstrip("/")
        url = urlsplit(base_url)
        if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
                or url.query or url.fragment or any(char.isspace() or char == "\\" for char in base_url)
                or url.path.endswith("/chat/completions")):
            raise InvalidReference("请输入 API 基础地址，例如 https://api.openai.com/v1。", field="base_url")
        url.port  # Validate an explicitly supplied port.
        discussion = field("discussion_model", 160)
        key = field("api_key", 4096, required=False)
        previous = self.server.agent
        if not key and previous and previous.base_url == base_url:
            key = previous.api_key or ""
        if key and not key.isascii():
            raise InvalidReference("API 密钥格式有误。", field="api_key")

        agent = ChatAgent(base_url, discussion, key)
        if action == "test":
            agent("connection_probe", {"test": "ping"})
            return {"ok": True}

        low_cost = field("low_cost_model", 160)
        high_capability = field("high_capability_model", 160)
        settings = dict(base_url=base_url, discussion_model=discussion, api_key=key,
                        low_cost_model=low_cost, high_capability_model=high_capability)
        try:
            apply_model_settings(self.server, settings, persist=True)
        except OSError as error:
            raise InvalidState("模型设置未保存。本地配置目录不可写，或系统无法加密密钥。",
                               failure_code="MODEL_SETTINGS_STORAGE_UNAVAILABLE") from error
        self.server.saved_settings_unavailable = False
        return self.model_details()


def apply_model_settings(server, settings, *, persist=False):
    base_url, key = settings["base_url"], settings["api_key"]
    agent = ChatAgent(base_url, settings["discussion_model"], key)
    old_worker = server.workspace.dispatch.worker
    config = deepcopy(old_worker.router.config)
    for tier, model in (("low_cost", settings["low_cost_model"]), ("high_capability", settings["high_capability_model"])):
        config["tiers"][tier].update(model=model, base_url=base_url, provider=OpenAICompatibleProvider.name)
    provider = OpenAICompatibleProvider(base_url, api_key=key)
    worker = Worker(
        mode=old_worker.mode, repo_root=old_worker.repo_root, worktree_root=old_worker.worktree_root,
        router=ModelRouter(config), provider=provider, executor=old_worker.executor)
    if persist:
        local_model_settings.save(server.model_settings_path, settings)
    server.workspace.dispatch.worker = worker
    server.agent = agent
    server.store.agent = {"agent": agent}


def check_codebuddy_startup(db):
    if db == ":memory:":
        raise ValueError("本机 CLI 主流程需要可持久化的工作台数据库。请用 --db 指定文件路径。")
    from importlib.util import find_spec
    if any(find_spec(package) is None for package in ("langgraph", "autogen_agentchat")):
        raise AgentError("本机 CLI 主流程需要 LangGraph 和 AutoGen。请安装 requirements-workbench.txt 中的依赖后再启动。")


def make_server(port=8008, db="data/workbench.sqlite3", worker=None, *, codebuddy=False, codex=False,
                clarification_model_review=False, text_draft_model=False,
                clarification_review_timeout=12):
    if type(clarification_review_timeout) is not int or not 12 <= clarification_review_timeout <= 60:
        raise ValueError("澄清核对等待时间须为 12–60 秒（整数）。")
    if clarification_review_timeout != 12 and not clarification_model_review:
        raise ValueError("先启用澄清模型核对，才能调整该核对的等待时间。")
    from .cli_registry import SUPPORTED, Registry, client, discover, event_paths
    registry = Registry(db)
    if codebuddy and codex:
        raise ValueError("请选择一个 CLI")
    key = "codex" if codex else "codebuddy" if codebuddy else None
    missing_cli = False
    if not key and worker is None and registry.state.get("default") in SUPPORTED:
        selected = registry.state["default"]
        # The app must remain usable for history and settings if a CLI was removed.
        if discover(selected, registry.state.get(selected,"")):
            key = selected
        else:
            missing_cli = True
    if key:
        check_codebuddy_startup(db)
    # Reserve the listener before opening or initializing a database. Keep this
    # same listener for the server so a second bind cannot race the first.
    with ExitStack() as startup:
        server = LocalWorkbenchServer(("127.0.0.1", port), Handler)
        startup.callback(server.server_close)
        if db != ":memory:":
            Path(db).resolve().parent.mkdir(parents=True, exist_ok=True)
        repo = os.environ.get("SE_AGENT_REPO")
        database = Store(db, verifier=CommitVerifier(repo) if repo else None)
        startup.callback(database.close)
        from .linux_bwrap_contract import active as qa_backend_active
        server.qa_plan_review_db = (Path(db).resolve() if db != ":memory:" and
            os.environ.get("SE_AGENT_QA_PLAN_REVIEW_STATUS") == "1" and qa_backend_active() else None)
        server.registry = registry
        from .studio.usage import UsageIndex
        from .studio.reconsider import recover as recover_designs
        recover_designs(database)
        events = event_paths(db) if str(db) != ":memory:" else {}
        server.usage_index = UsageIndex(events)
        server.codebuddy = None
        if key:
            manual = registry.state.get(key)
            binary = discover(key, manual)
            if manual and not binary:
                raise AgentError("已保存的 CLI 路径不可用，请检查 " + str(registry.path))
            server.codebuddy = client(key, events[key], binary, registry.model(key), registry.effort(key),
                                      steward_models=registry.state.get("steward_models"))
        server.agent = None if missing_cli else server.codebuddy or getattr(worker,'native_cli',None) or configured_agent()
        if server.codebuddy and worker is None:
            worker = Worker(native_cli=server.codebuddy)
        server.store = ProjectReviews(database, server.agent)
        # Recover interrupted projects before any automatic claim can run.
        server.workspace = Workspace(database, server.store, worker, start_dispatch=False)
        startup.callback(server.workspace.dispatch.close)
        server.startup_models = (server.agent, server.workspace.dispatch.worker)
        server.model_settings_path = local_model_settings.settings_path(db)
        server.saved_settings_unavailable = False
        try:
            saved = None if server.codebuddy or missing_cli else local_model_settings.load(server.model_settings_path)
            if saved is not None:
                apply_model_settings(server, saved)
        except (OSError, ValueError, KeyError, TypeError):
            server.saved_settings_unavailable = True
        server.router = Router(database, actor_id=server.workspace.actor)
        server.review_lock = RLock()
        server.progress = Progress()
        server.cli_workbench = CliWorkbench(Path(db).resolve().parent / (Path(db).stem + "-cli-runs"))
        def clarification_judge(question, reply):
            current = server.agent
            if type(current) is not ChatAgent:
                raise AgentError("当前工作台没有已配置的项目 API 供澄清核对。")
            return current.judge_clarification(question, reply, timeout=clarification_review_timeout)
        server.steward = StewardPipeline(server.workspace, lambda: server.agent, server.review_lock,
                                         clarification_judge=clarification_judge if clarification_model_review else None)
        if text_draft_model:
            def order_draft(answers):
                current = server.agent
                if type(current) is not ChatAgent:
                    raise AgentError("当前未配置可整理文字草案的项目模型。")
                return current.order_text_draft(answers)
            server.steward.text_draft_orderer = order_draft
        server.pages = {path: (PROTOTYPES / filename).read_bytes() for path, filename in PAGES.items()
                        if path != "/"}
        from .outcome.executors import factory
        server.workspace.dispatch.runtime_factory = lambda key: factory(server.registry,db,key)
        from .outcome.recovery import resume_interrupted
        resume_interrupted(server.steward)
        server.workspace.dispatch.start()
        startup.pop_all()
    return server


class SourceDatabaseInUse(RuntimeError):
    pass


class SourceDatabaseOccupied(SourceDatabaseInUse):
    """A different writer holds the lock. Invalid paths and permission errors are distinct."""


@contextmanager
def source_database_lock(db):
    """Hold the same local database lock for the lifetime of a source CLI instance."""
    if db == ":memory:":
        yield
        return
    try:
        try:
            database = Path(db).resolve()
        except RuntimeError as error:
            raise SourceDatabaseInUse("无法解析 --db 的路径。请检查路径并选择可写位置。") from error
        try:
            target_mode = database.stat().st_mode
        except FileNotFoundError:
            target_mode = None
        if target_mode is not None and not stat.S_ISREG(target_mode):
            raise SourceDatabaseInUse("--db 必须指定数据库文件，不能指向文件夹或特殊文件。请选择另一个文件路径，原位置无需删除。")
        database.parent.mkdir(parents=True, exist_ok=True)
    except (FileExistsError, NotADirectoryError) as error:
        raise SourceDatabaseInUse("--db 的上级路径不是文件夹。请选择一个可写的文件夹来保存数据库，原文件无需删除。") from error
    except OSError as error:
        raise SourceDatabaseInUse("无法使用 --db 指定的数据位置。请检查路径并选择可写位置。") from error
    # Match the Windows portable launcher's lock for its default database.
    lock_name = ("workbench.lock" if os.name == "nt" and database.name.casefold() == "workbench.sqlite3"
                  else database.name + ".instance.lock")
    try:
        handle = (database.parent / lock_name).open("a+b")
    except OSError as error:
        raise SourceDatabaseInUse("无法打开数据目录的启动锁。请检查目录权限或用 --db 选择可写位置。") from error
    with handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise SourceDatabaseInUse("无法获取数据目录的启动锁。请检查目录并重试。") from error
            raise SourceDatabaseOccupied(
                "此数据库已由另一个工作台占用。请先关闭旧实例，或用 --db 指定另一个数据库。"
            ) from error
        # A source CLI is not a reusable verified portable instance. While it holds
        # the Windows lock, no prior portable instance port/fingerprint remains valid.
        if os.name == "nt" and lock_name == "workbench.lock":
            handle.seek(0)
            handle.truncate(0)
            handle.write(b" ")
            handle.flush()
        yield
        # The OS drops this lock on close, including after an unexpected exit.
        # Never unlink the lock file: another opener may already hold its inode.


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8008)
    parser.add_argument("--open-browser", action="store_true", help="服务启动成功后打开本机工作台")
    parser.add_argument("--db", default="data/workbench.sqlite3", help="工作台数据库；运行多个实例时为每个实例指定独立文件")
    parser.add_argument("--codex", action="store_true", help="使用本机 Codex CLI 执行主流程")
    parser.add_argument("--codebuddy", action="store_true", help="使用本机 CodeBuddy 执行主流程")
    parser.add_argument("--clarification-model-review", action="store_true",
                        help="主动允许向已配置项目 API 发送当前澄清问题和原答，仅核对拟答，不会自动保存")
    parser.add_argument("--clarification-review-timeout", type=int, default=12, metavar="SECONDS",
                        help="已启用澄清模型核对时，可调整该核对的等待时间（默认 12 秒，最多 60 秒）")
    parser.add_argument("--text-draft-model", action="store_true",
                        help="允许按按钮向已配置项目 API 发送本轮已保存问答，只排序，不生成事实或开工")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("端口须为 0–65535；0 表示自动选择可用端口。")
    if not 12 <= args.clarification_review_timeout <= 60:
        parser.error("澄清核对等待时间须为 12–60 秒。")
    if args.clarification_review_timeout != 12 and not args.clarification_model_review:
        parser.error("先启用澄清模型核对，才能调整该核对的等待时间。")
    try:
        load_env()
    except UnicodeDecodeError:
        parser.exit(1, "无法读取 .env 配置：文件不是 UTF-8。请保留原文件，用 UTF-8 保存一份副本后再启动。\n")
    if args.codebuddy and args.codex:
        parser.error("只能选择一个 CLI")
    if args.codebuddy or args.codex:
        try:
            check_codebuddy_startup(args.db)
        except (AgentError, ValueError) as error:
            parser.exit(1, f"{error}\n")
    try:
        with source_database_lock(args.db):
            run_source_cli(args, parser)
    except SourceDatabaseInUse as error:
        parser.exit(1, f"{error}\n")


def run_source_cli(args, parser):
    try:
        server = make_server(args.port, args.db, codebuddy=args.codebuddy, codex=args.codex,
                             clarification_model_review=args.clarification_model_review, text_draft_model=args.text_draft_model,
                             clarification_review_timeout=args.clarification_review_timeout)
    except DispatchStartupError as error:
        parser.exit(1, f"{error}\n")
    except sqlite3.DatabaseError as exc:
        code = getattr(exc, "sqlite_errorcode", 0)
        if isinstance(code, int) and (code & 0xff) in (sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT):
            parser.exit(1, "选定的文件不是有效的 SQLite 数据库或已经损坏。请保留备份，再用 --db 选择另一份有效数据库或新路径；不要覆盖原文件。\n")
        raise
    except OSError as exc:
        if exc.errno in (98, 10013, 10048):
            parser.exit(1, f"无法独占端口 {args.port}。请关闭占用该端口的旧工作台后再启动。\n")
        raise
    print(f"SE-Agent 工作台 http://127.0.0.1:{server.server_port}", flush=True)
    print(f"项目目录：{Path(__file__).resolve().parent.parent}", flush=True)
    print(f"赛马与评审单次模型请求超时：{MODEL_TIMEOUT_SECONDS} 秒", flush=True)
    try:
        if getattr(args, "open_browser", False):
            import webbrowser
            try:
                webbrowser.open(f"http://127.0.0.1:{server.server_port}/")
            except (OSError, webbrowser.Error):
                print("请在浏览器中打开上方工作台地址。", flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.workspace.dispatch.close()
        server.server_close()
        server.workspace.database.close()


if __name__ == "__main__":
    main()
