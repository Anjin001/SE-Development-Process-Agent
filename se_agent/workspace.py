"""Integrated project workspace using the CLY, HSX, QLM, ZXQ and Hza modules."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from difflib import unified_diff
from math import isfinite
from .model_router import ModelRouter
from .request_metrics import initialize as initialize_metrics, observe_requests
from .execution_context import PROFILE_ROLES, WorkerSession, initialize as initialize_checkpoints
from .runtime_memory import RuntimeMemory
from .limits import WORKER_LEASE_SECONDS
from .agent_client import AgentError, with_project_tools
from .arbitration import failure_key

import json
import logging
import re
import threading
from uuid import uuid4

from .contracts import DomainError, InvalidReference, InvalidState, NotFound, StaleAttempt, VersionConflict
from .planner import decompose_tasks
from .team_plan import fallback_modules, profile_support_issue, project_profile, required_desktop_outputs, static_page_assets
from .cli_delivery_contract import cli_plan_conflict
from .cli_invocation import paired_cli_invocation_issue
from .project_profile import planning_profile_requirement, static_plan_conflict
from .linux_bwrap_contract import active as linux_qa_active, render_plan_markdown, team_tasks
from .synthesis_preview import PreviewError, PreviewStore
from .worker import Worker, build_worker
from .workspace_experience import Progress, ProjectDelivery


class ProjectReviews(PreviewStore):
    """Persist HSX's complete version history without changing its data model."""

    def __init__(self, database, agent=None):
        super().__init__(agent)
        self.database = database
        database.db.execute("CREATE TABLE IF NOT EXISTS workspace_reviews "
                            "(id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        for row in database.db.execute("SELECT id, payload FROM workspace_reviews"):
            project = json.loads(row["payload"])
            project["version_sources"] = {int(key): value for key, value in project["version_sources"].items()}
            self.projects[row["id"]] = project

    def _synthesis_review_guidance(self, requirement, actor):
        if (actor != "steward" or not linux_qa_active()
                or project_profile(requirement) != "cli" or profile_support_issue(requirement)):
            return None
        return (
            "仅为隔离 Linux CLI 的草案审查提示，不是用户、参赛组或审批意见。"
            "原文明确唯一生产输入通道时，将该通道单列为一条决定，尽量逐字保留原文中的参数个数、读取时机、行数和退出条件；"
            "不要将测试输入、帮助入口或另一个通道混写为生产输入规则。输入仍不明确时保留待决并提问，不替用户默认选择或确认。"
            "原始规格来源与事实必须不变。只有原文明确无参、标准输入一行、回车后计算退出且无须关闭输入流时，"
            "才可将该条 choice 写为：无参数启动，从标准输入读取一行业务数据。按回车即计算并退出，不等输入流关闭。"
            "这里的「业务数据」只是说明原来那一行承载的内容；缺少任一要素或另有约束时，请保留原义、不猜测、不新增义务。"
            "另列验收示例：每个例子都独立新启动一次正式入口，分别写明实际输入、预期退出及标准输出；"
            "非法值只报错、没有正常结果时明确写明。多条示例不是同一次运行的补录。"
            "这些是未来验收预期，不代表已经执行、批准或开工。"
        )

    def _persist(self, project_id):
        with self.database.tx() as db:
            db.execute("INSERT INTO workspace_reviews VALUES (?,?) "
                       "ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                       (project_id, json.dumps(self.projects[project_id], ensure_ascii=False)))

    def create(self, payload, *, goal_only=False, clarification_job=None):
        result = super().create(payload, goal_only=goal_only)
        project_id = result["id"]
        if clarification_job is not None:
            self.projects[project_id]["clarification_job"] = clarification_job
        try:
            with self.database.tx():
                self.database.create_project(project_id)
                self.database.memory.bootstrap(project_id, "lead-local")
                self.database.memory.grant(project_id, "lead-local", "experience-author", "member")
                self.database.memory.freeze_baseline(project_id, "lead-local", [
                    {"id": record["id"], "version": record["version"]}
                    for record in self.database.memory.list_records(project_id, "lead-local", "retrospective", kind="experience", limit=1000)
                    if record["visibility"] == "published"])
                if self.database.runtime_memory:
                    self.database.runtime_memory.seed_profiles(project_id)
                self._persist(project_id)
        except Exception:
            self.projects.pop(project_id, None)
            raise
        return result

    def _save_evaluations(self, project, evaluations):
        previous = project["evaluations"]
        checkpoint = project.get("evaluation_checkpoint")
        super()._save_evaluations(project, evaluations)
        try:
            self._persist(project["id"])
        except Exception:
            project["evaluations"] = previous
            if checkpoint is None:
                project.pop("evaluation_checkpoint", None)
            else:
                project["evaluation_checkpoint"] = checkpoint
            raise

    def begin_revision_intake(self, project_id, job_id, requirement, context, decisions):
        """Create an intake draft beside the immutable project/release history."""
        project = self.get(project_id)
        if project.get("clarification_job"):
            raise InvalidState("本项目已有前置澄清，请在原对话继续。")
        original = deepcopy(project)
        expected = project["versions"][-1]["version"]
        old = project["requirement"]
        if requirement["id"] != old["id"] or requirement["version"] != old["version"] + 1:
            raise InvalidState("迭代需求版本已变化，请从交付版本重新打开。")
        try:
            with self.database.tx():
                project.setdefault("requirement_history", {})[str(old["version"])] = deepcopy(old)
                project.update(requirement=deepcopy(requirement), drafts=[], evaluations=[], goal_only=True,
                               round=project["round"] + 1, clarification_job=job_id,
                               iteration_context=deepcopy(context))
                project.pop("evaluation_checkpoint", None)
                project.pop("intake_answers", None)
                return self.clarification_change(project_id, job_id, "publish-intake", dict(
                    expected_version=expected, decisions=decisions, open_items=[],
                    notes_markdown=(f"基于已交付方案 v{context['base_version']}。"
                                    "保留未修改的行为；本轮新增或覆盖的规则以新的用户答复和规格确认为准。"),
                    markdown=requirement["markdown"]))
        except BaseException:
            self.projects[project_id] = original
            raise

    def begin_issue_clarification(self, project_id, job_id, version, *, reopened=None):
        """Claim a post-discussion draft for the existing versioned reply gate."""
        project = self.get(project_id)
        spec = project["versions"][-1] if project["versions"] else None
        if (not spec or spec["status"] != "draft" or spec["version"] != version
                or project.get("clarification_job") not in (None,job_id)):
            raise InvalidState("当前议题草稿或主理对话已经变化，请刷新。")
        previous = deepcopy(project)
        try:
            with self.database.tx():
                if reopened:
                    spec = self._change(project_id,"save",reopened,None,"steward")["specification"]
                if not any(x["blocking"] and x["resolution"] is None for x in spec["open_items"]):
                    raise InvalidState("没有需要先回答的议题。")
                project.update(clarification_job=job_id,clarification_blocking_only=True)
                self._persist(project_id)
            return deepcopy(spec)
        except BaseException:
            self.projects[project_id]=previous
            raise

    def clarification_change(self, project_id, job_id, action, payload):
        """The owning steward is the only writer while human answers are pending."""
        project = self.get(project_id)
        if project.get("clarification_job") != job_id or action not in ("save", "confirm", "publish-intake", "finish-intake"):
            raise InvalidState("当前项目不接受这次澄清写入。")
        items = project["versions"][-1]["open_items"] if project["versions"] else []
        required = [i for i in items if i["blocking"]] if project.get("clarification_blocking_only") else items
        if action == "confirm" and (not required or any(item["resolution"] is None for item in required)):
            raise InvalidState("仍有待确认问题，不能发布方案。")
        original = deepcopy(project)
        try:
            with self.database.tx():
                if action == "finish-intake":
                    spec = project["versions"][-1]
                    if (not project.get("goal_only") or project["drafts"] or spec["status"] != "draft"
                            or payload.get("expected_version") != spec["version"]
                            or any(item["resolution"] is None for item in spec["open_items"])):
                        raise InvalidState("前置答复仍未核对；不能开始方案讨论。")
                    project["intake_answers"] = [dict(question=item["question"], answer=item["resolution"],
                                                     requirement_ids=item["affected_requirement_ids"])
                                                 for item in spec["open_items"]]
                    project["goal_only"] = False
                    result = self.snapshot(project)
                else:
                    result = self._change(project_id, "publish-goal" if action == "publish-intake" else action,
                                          payload, None, "steward" if action == "publish-intake" else "human")
                if action in ("confirm", "finish-intake"):
                    project.pop("clarification_job", None)
                    project.pop("clarification_blocking_only", None)
                    self._persist(project_id)
            return result
        except Exception:
            self.projects[project_id] = original
            raise

    def change(self, project_id, action, payload, progress=None, actor="human"):
        project = self.get(project_id)
        if project.get("clarification_job") and action in (
                "update-drafts", "propose", "save", "confirm", "publish-goal", "inherit-version", "product-goals"
        ) and not (action == "propose" and actor == "steward" and not project["versions"]):
            raise PreviewError("INVALID_STATE", "先在原主理人对话中逐项答复，再确认方案。")
        return self._change(project_id, action, payload, progress, actor)

    def _change(self, project_id, action, payload, progress, actor):
        if action == "evaluate" and actor == "steward":
            return super().change(project_id, action, payload, progress=progress, actor=actor)
        previous = deepcopy(self.get(project_id))
        try:
            result = super().change(project_id, action, payload, progress=progress, actor=actor)
            if action != "inspect":
                self._persist(project_id)
            return result
        except Exception:
            self.projects[project_id] = previous
            raise

    def fork_version(self, project_id, spec_id, version):
        source = self.version_handoff(project_id, spec_id, version)
        result = self.create(source)
        child = self.get(result["id"])
        spec = source["specification"]
        spec.update(id="SPEC-" + child["id"][:8], version=1, round=child["round"],
                    status="draft", confirmed_by=None, confirmed_at=None)
        child.update(versions=[spec], evaluations=source["evaluations"])
        child["version_sources"][1] = {k:source[k] for k in ("drafts","evaluations")}
        self._persist(child["id"])
        return self.snapshot(child)


class ProjectPlans:
    """Use QLM decomposition and ZXQ validation, versioning and scheduling together."""

    def __init__(self, database):
        self.database = database

    def latest(self, project_id):
        row = self.database.db.execute(
            "SELECT id,version FROM plans WHERE project_id=? ORDER BY rowid DESC LIMIT 1",
            (project_id,)).fetchone()
        return self.response(project_id, row["id"], row["version"]) if row else None

    def response(self, project_id, plan_id, version):
        result = self.database.get_plan(project_id, plan_id, version)
        requirement_items = self.database.db.execute(
            "SELECT r.id,r.title FROM requirement_items r JOIN specifications s"
            " ON s.project_id=r.project_id AND s.requirement_version=r.requirement_version"
            " WHERE s.project_id=? AND s.version=?",
            (project_id,result["plan"]["spec_ref"]["version"])).fetchall()
        if self.database.db.execute("SELECT 1 FROM outcome_plans WHERE project=? AND plan=? AND version=?",
                                    (project_id,plan_id,version)).fetchone():
            from .outcome.planning import render
            return dict(result,review_id=project_id,task_markdown=render(result["plan"]))
        return dict(result,review_id=project_id,
                    task_markdown=render_plan_markdown(result["plan"],requirement_items))

    def generate(self, review, version, *, profile_requirement=None):
        spec = review["specification"]
        if type(version) is not int or not spec or spec["status"] != "confirmed" or spec["version"] != version:
            raise PreviewError("INVALID_STATE", "请先确认当前综合方案。")
        project_id = review["id"]
        with self.database.tx() as db:
            latest = self.latest(project_id)
            ref = {"id": spec["id"], "version": version}
            requirement = review["requirement"]
            stack_issue = profile_support_issue(requirement)
            if profile_requirement is None:
                profile_requirement = (planning_profile_requirement(requirement, spec)
                                       if not stack_issue else requirement)
            if latest and latest["plan"]["spec_ref"] == ref:
                stale_static = static_plan_conflict(profile_requirement, latest["plan"]["tasks"],
                                                   assets=static_page_assets(profile_requirement))
                stale_cli = (cli_plan_conflict(spec, latest["plan"]["tasks"])
                             if project_profile(profile_requirement) == "cli" else "")
                if not (stale_static or stale_cli):
                    return latest
            db.execute("INSERT OR IGNORE INTO requirements VALUES (?,?,?,?)",
                       (project_id, requirement["version"], requirement["markdown"], self.database.now().isoformat()))
            for item in requirement["items"]:
                source = item["source"]
                db.execute("INSERT OR IGNORE INTO requirement_items VALUES (?,?,?,?,?,?,?,?)",
                           (project_id, requirement["version"], item["id"], item["title"], item["text"],
                            source["section"], source["start_line"], source["end_line"]))
            adapted = dict(spec, requirement_version=requirement["version"], requirements=requirement["items"],
                           open_items=[dict(item, requirement_ids=item["affected_requirement_ids"])
                                       for item in spec["open_items"]])
            if not db.execute("SELECT 1 FROM specifications WHERE project_id=? AND version=?",
                              (project_id, version)).fetchone():
                self.database.save_spec(project_id, adapted)
            modules = fallback_modules(requirement["items"])
            # A single input paragraph can describe several independent product behaviours.
            if not stack_issue and (
                    project_profile(profile_requirement) != "generic" or len(requirement["items"]) == 1 and len(modules) > 1):
                tasks = team_tasks(review,modules,profile_requirement=profile_requirement)
            else:
                tasks = decompose_tasks(dict(spec, requirement_items=requirement["items"]))
            verifier = self.database.verifier_for(project_id)
            baseline = (verifier.head() or None) if verifier else None
            plan = self.database.create_plan(project_id, adapted, baseline, 2, tasks)
            return self.response(project_id, plan["id"], plan["version"])

    def require_compatible_tasks(self, review, tasks, *, profile_requirement=None, require_invocation=True):
        if profile_requirement is None:
            profile_requirement = planning_profile_requirement(review["requirement"], review["specification"])
        problem = static_plan_conflict(profile_requirement, tasks, assets=static_page_assets(profile_requirement))
        if problem:
            raise InvalidState(problem + " 请按当前确认的离线规格重新编排。",
                               failure_code="STATIC_REPLAN_REQUIRED")
        if project_profile(profile_requirement) == "cli":
            problem = cli_plan_conflict(review["specification"], tasks)
            if problem:
                raise InvalidState(problem + " 请按当前确认的命令行规格重新编排。", failure_code="CLI_REPLAN_REQUIRED")
            invocation = paired_cli_invocation_issue(review["specification"], tasks) if require_invocation else ""
            if invocation:
                raise InvalidState(invocation, failure_code="CLI_INVOCATION_INCOMPLETE")

    def save(self, review, expected_version, tasks, max_parallel=None, *, preserve_scope=True):
        latest = self.latest(review["id"])
        if not latest:
            raise NotFound("请先生成任务分解")
        plan = latest["plan"]
        spec = review["specification"]
        if not spec or spec["status"] != "confirmed" or plan["spec_ref"] != {"id": spec["id"], "version": spec["version"]}:
            raise PreviewError("STALE_SPEC", "规格已变化，请重新交接。")
        if type(expected_version) is not int:
            raise InvalidReference("expected_version 必须为整数")
        originals = {task["id"]: task for task in plan["tasks"]}
        rows = []
        if not isinstance(tasks, list) or not tasks:
            raise InvalidReference("任务不能为空")
        for task in tasks:
            if not isinstance(task, dict):
                raise InvalidReference("任务必须是对象")
            row = dict(task)
            if row.get("id") not in originals:
                refs = row.get("requirement_ids", [])
                row = dict(row, phase=row.get("phase", "development"),
                           decision_ids=[d["id"] for d in spec["decisions"] if set(refs) & set(d["requirement_ids"])],
                           open_item_ids=[o["id"] for o in spec["open_items"] if o["blocking"] and o["resolution"] is None
                                          and set(refs) & set(o["affected_requirement_ids"])])
                path = "docs/custom/" + str(row.get("id", "")).lower() + ".md"
                row.setdefault("write_paths", [path])
                row.setdefault("outputs", [dict(id="OUT-01", kind="text", path=path)])
                row.setdefault("completion_condition", "按关联需求检查任务产物。")
            rows.append(row)
        if preserve_scope:
            removed_phases = {task["phase"] for task in originals.values()} - {row.get("phase") for row in rows}
            protected = removed_phases & {"planning", "integration", "verification", "documentation"}
            if protected:
                raise InvalidReference("新版计划缺少必要阶段：" + "、".join(sorted(protected)))
            covered = {ref for row in rows if row.get("phase") == "development"
                       for ref in row.get("requirement_ids", [])}
            lost = {ref for task in originals.values() if task["phase"] == "development"
                    for ref in task["requirement_ids"]} - covered
            if lost:
                raise InvalidReference("请先给这些需求指定开发任务，再移除原任务：" + "、".join(sorted(lost)))
        if project_profile(review["requirement"]) == "desktop" and not profile_support_issue(review["requirement"]):
            paths = {output.get("path") for row in rows for output in row.get("outputs", [])
                     if isinstance(output, dict)}
            missing = required_desktop_outputs(review["requirement"], spec["decisions"]) - paths
            if missing:
                raise InvalidReference("桌面计划缺少必需产物：" + "、".join(sorted(missing)))
        with self.database.tx():
            saved = self.database.patch_plan(review["id"], plan["id"], expected_version,
                                             max_parallel=max_parallel, tasks=rows)
        return self.response(review["id"], saved["plan"]["id"], saved["plan"]["version"])


class DispatchStartupError(OSError):
    """The background dispatcher could not be started."""


class Dispatch:
    """Claim under the database lock, run workers concurrently, submit atomically."""

    def __init__(self, database, worker=None, *, autostart=True):
        self.database = database
        self.worker = worker or build_worker()
        self.delivery = None
        self.execution_context = None
        self.progress = Progress()
        self.busy = set()
        self.active_batches = {}
        self.project_runtimes = {}
        self.spares = {}
        self.lock = threading.Lock()
        self.stop = threading.Event()
        # A previous workbench process may have died while holding a long lease.
        # Its worker threads are gone, so release those attempts instead of
        # waiting up to the full lease duration before the run can continue.
        try:
            database.expire_leases(force=True)
        except (DomainError, RuntimeError):
            pass
        self.loop = None
        if autostart:
            self.start()

    def start(self):
        if self.loop is None and not self.stop.is_set():
            loop = threading.Thread(target=self._automatic, daemon=True)
            try:
                loop.start()
            except RuntimeError as exc:
                raise DispatchStartupError("无法启动后台派发线程。请关闭不用的进程后再试；如果问题持续，请保留原数据并检查运行环境。") from exc
            self.loop = loop

    def _automatic(self):
        while not self.stop.wait(0.3):
            try:
                with self.database._lock:
                    rows = list(self.database.db.execute(
                        "SELECT id FROM runs WHERE state='active' AND mode='auto' AND dispatch='active'"))
                for row in rows:
                    self.advance(row["id"], manual=False)
            except (DomainError, RuntimeError):
                if self.stop.is_set():
                    return

    def advance(self, run_id, manual=True, *, single=False, task_id=None):
        with self.lock:
            if manual and run_id in self.busy:
                return False
            self.active_batches[run_id] = self.active_batches.get(run_id, 0) + 1
            self.busy.add(run_id)
        try:
            with self.database.tx():
                self.database.expire_leases(run_id)
                if manual:
                    self.database.step(run_id, single=single, task_id=task_id)
                handed = self.database.claim(run_id, "workspace-worker", lease_seconds=WORKER_LEASE_SECONDS)
                worker = self.worker
                if handed and self.delivery and isinstance(worker, Worker):
                    project_id = self.database.db.execute("SELECT project_id FROM runs WHERE id=?", (run_id,)).fetchone()["project_id"]
                    repo = self.delivery.target(project_id)["repo"]
                    cap = self.delivery.budget(project_id)
                    router = worker.router
                    if cap is not None:
                        config = deepcopy(router.config)
                        config["routing"]["max_cost_usd_per_attempt"] = cap
                        router = ModelRouter(config)
                    if repo or cap is not None:
                        worker = Worker(mode="auto" if repo else worker.mode, repo_root=repo or worker.repo_root,
                                        worktree_root=worker.worktree_root, router=router,
                                        provider=worker.provider, executor=worker.executor,
                                        native_cli=self.project_runtimes.get(run_id,worker.native_cli))
            if not handed:
                self._finish_batch(run_id)
                return False
            threading.Thread(target=self._batch, args=(run_id, handed, worker), daemon=True).start()
            return True
        except Exception:
            self._finish_batch(run_id)
            raise

    def _finish_batch(self, run_id):
        with self.lock:
            self.active_batches[run_id] -= 1
            if not self.active_batches[run_id]:
                del self.active_batches[run_id]
                self.busy.discard(run_id)

    def _execute(self, run_id, request, worker):
        try:
            stage = "worker_repair" if request.get("retry_feedback") or request.get("upstream_rework") else "worker_generate"
            with observe_requests(self.database, run_id, stage, request["attempt_id"]):
                if type(worker) is Worker:
                    def milestone(label, seconds=0):
                        self.database.renew(run_id, request["attempt_id"], "workspace-worker", lease_seconds=WORKER_LEASE_SECONDS)
                        self.progress.record(request["attempt_id"], label, seconds)
                        with self.database.tx() as db:
                            self.database._emit(db,run_id,"worker.progress",request["task"]["id"],
                                                request["attempt_id"],{"message":label})
                    context = self.execution_context(request["project_id"], request["task"]["role"], request) if self.execution_context else {}
                    session = WorkerSession(self.database, run_id, request["attempt_id"],
                                            getattr(worker.executor, "name", type(worker.executor).__name__))
                    result = worker.execute(dict(request, **context), progress=milestone, session=session)
                else:
                    result = worker.execute(request)
        except StaleAttempt:
            # The lease expired or the scheduler already assigned a successor.
            # A late exception cannot become a second result for the old attempt.
            return
        except Exception as exc:
            logging.exception("Worker failed before completing attempt %s", request["attempt_id"])
            result = dict(attempt_id=request["attempt_id"], status="failed", artifacts=[],
                          error=dict(code="EXECUTION_FAILED", message=str(exc), retryable=False,
                                     details={"workbench_fault": True, "exception_type": type(exc).__name__}),
                          provider="unknown", model=None, usage=None, checkout_commit=None)
        try:
            self.database.submit(run_id, result, "workspace-worker")
        except Exception as exc:
            if isinstance(exc, DomainError) and exc.code == "STALE_ATTEMPT":
                return
            result.update(status="failed", artifacts=[], error=dict(
                code="OUTPUT_INVALID", message=str(exc), retryable=False, details=getattr(exc, "details", {})))
            try:
                self.database.submit(run_id, result, "workspace-worker")
            except Exception:
                logging.exception("Unable to record worker failure for %s", request["attempt_id"])

    def _batch(self, run_id, requests, worker):
        try:
            with ThreadPoolExecutor(max_workers=len(requests)) as pool:
                list(pool.map(lambda request: self._execute(run_id, request, worker), requests))
        finally:
            self._finish_batch(run_id)

    def close(self):
        self.stop.set()
        if self.loop is not None:
            self.loop.join(timeout=2)


class Workspace:
    def __init__(self, database, reviews, worker=None, *, start_dispatch=True):
        self.database = database
        initialize_metrics(database.db)
        initialize_checkpoints(database.db)
        self.reviews = reviews
        self.plans = ProjectPlans(database)
        self.delivery = ProjectDelivery(database)
        database.verifier_for = self.delivery.verifier
        self.actor = "lead-local"
        database.db.execute("""CREATE TABLE IF NOT EXISTS workspace_profiles (
            project_id TEXT NOT NULL, id TEXT NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY(project_id, id))""")
        self.runtime_memory = database.runtime_memory = RuntimeMemory(database)
        self.dispatch = Dispatch(database, worker, autostart=False)
        self.dispatch.delivery = self.delivery
        self.dispatch.execution_context = self.worker_context
        if start_dispatch:
            self.dispatch.start()

    def projects(self):
        return [{"id": p["id"], "title": p["requirement"]["items"][0]["title"],
                 "requirement": p["requirement"]["id"], "round": p["round"]}
                for p in reversed(list(self.reviews.projects.values()))]

    def project(self, project_id):
        review = self.reviews.snapshot(self.reviews.get(project_id))
        plan = self.plans.latest(project_id)
        runs = list(self.database.db.execute(
            "SELECT id FROM runs WHERE project_id=? ORDER BY rowid DESC", (project_id,)))
        run = self.run(project_id, runs[0]["id"]) if runs else None
        versions = [dict(row) for row in self.database.db.execute(
            "SELECT id, version, spec_id FROM plans WHERE project_id=? ORDER BY rowid DESC", (project_id,))]
        return dict(review=review, planning=plan, plan_versions=versions, run=run, target=self.delivery.target(project_id),
                    model_budget=self.delivery.budget(project_id))

    def delivery_project(self, project_id, run_id=None):
        data = self.project(project_id)
        run = self.run(project_id, run_id) if run_id and (data["run"] or {}).get("id") != run_id else data["run"]
        if not run or run["state"] != "completed":
            return data
        ref = run["plan_ref"]
        plan = self.plans.response(project_id, ref["id"], ref["version"])
        spec = plan["plan"]["spec_ref"]
        handoff = self.reviews.version_handoff(project_id, spec["id"], spec["version"])
        return {**data, "run":run, "planning":plan,
                "review":{**data["review"], **handoff, "latest_version":spec["version"]}}

    def save_model_budget(self, project_id, value):
        self.reviews.get(project_id)
        if type(value) not in (int, float) or value < 0:
            raise InvalidReference("费用上限必须为非负数")
        try:
            value = float(value)
        except OverflowError:
            raise InvalidReference("费用上限必须为有限数") from None
        if not isfinite(value):
            raise InvalidReference("费用上限必须为有限数")
        self.delivery.set_budget(project_id, value)
        return {"model_budget": value}

    def worktree_inputs(self, project_id, run_id, task_id):
        with self.database._lock:
            run = self.database.snapshot(run_id)
            if run["project_id"] != project_id or task_id not in run["tasks"]:
                raise NotFound("任务不属于该项目或运行")
            attempt = self.database.db.execute(
                "SELECT checkout_commit, input_refs FROM attempts WHERE run_id=? AND task_id=? "
                "ORDER BY number DESC LIMIT 1", (run_id, task_id)).fetchone()
            verifier = self.database.verifier_for(project_id)
        if not attempt:
            return {"checkout": None, "items": []}
        checkout = attempt["checkout_commit"]
        commits = dict.fromkeys(ref["commit_sha"] for ref in json.loads(attempt["input_refs"])
                                if ref.get("commit_sha"))
        readable = bool(verifier and checkout and verifier.exists(checkout))
        return {"checkout": checkout, "items": [
            {"commit": commit, "included": verifier.is_ancestor(commit, checkout)
             if readable and verifier.exists(commit) else None} for commit in commits
        ]}

    def review_patch(self, project_id, run_id, task_id, output_id=None, against="checkout"):
        if against not in ("checkout", "previous"):
            raise InvalidReference("补丁对比基准无效")
        with self.database._lock:
            task = self.run(project_id, run_id)["tasks"].get(task_id)
            if task is None:
                raise NotFound("任务不存在")
            artifacts = [item for item in task["artifacts"] if item["commit_sha"]]
            if output_id is not None:
                artifacts = [item for item in artifacts if item["output_id"] == output_id]
            artifact = artifacts[-1] if artifacts else None
            attempt = artifact and next((item for item in task["attempts"] if item["id"] == artifact["attempt_id"]), None)
            verifier = self.database.verifier_for(project_id)
        if not verifier or not artifact or not attempt or not attempt["checkout_commit"]:
            return {"patch": "", "truncated": False}
        base, paths = attempt["checkout_commit"], artifact["changed_paths"]
        if against == "previous":
            previous = next((item for item in reversed(artifacts[:-1])
                             if item["output_id"] == artifact["output_id"]), None)
            if not previous:
                return {"patch": "", "truncated": False}
            base = previous["commit_sha"]
            paths = list(dict.fromkeys(previous["changed_paths"] + paths))
        return verifier.review_patch(base, artifact["commit_sha"], paths)

    def run(self, project_id, run_id):
        snapshot = self.database.snapshot(run_id)
        if snapshot["project_id"] != project_id:
            raise NotFound("运行不属于该项目")
        info = self.database.board.info(run_id)
        if info:
            snapshot["outcome"] = {k:info[k] for k in ("policy","provider","max_calls","max_seconds","calls","seconds","stop_reason")}
        latest = {task["attempts"][-1]["id"]: task["attempts"][-1]
                  for task in snapshot["tasks"].values() if task["attempts"]}
        for row in self.database.db.execute(
                "SELECT attempt_id,type,payload FROM events WHERE run_id=?"
                " AND type IN ('worker.model_requested','worker.checkpoint_saved','worker.checkpoint_restored')"
                " ORDER BY seq", (run_id,)):
            attempt = latest.get(row["attempt_id"])
            if attempt is not None:
                entries = attempt.setdefault("execution_trace", [])
                entries.append(dict(type=row["type"], **json.loads(row["payload"])))
        for task in snapshot["tasks"].values():
            attempts = task["attempts"]
            if attempts and task["state"] == "running":
                task["activity"] = self.dispatch.progress.read(attempts[-1]["id"])
            for artifact in task["artifacts"]:
                row = self.database.db.execute(
                    "SELECT content,changed_paths,attempt_id FROM artifacts WHERE run_id=? AND id=? AND version=?",
                    (run_id, artifact["id"], artifact["version"])).fetchone()
                artifact.update(content=row["content"],changed_paths=json.loads(row["changed_paths"]),
                                attempt_id=row["attempt_id"])
        snapshot["rework_edges"] = [
            {"from": source, "to": row["task_id"], "note": payload.get("note", ""),
             "versions": payload.get("versions", {}), "affected_task_ids":payload.get("affected_task_ids", []),
             "pending": any(item["status"] == "rejected" and
                            payload.get("versions", {}).get(item["output_id"]) == item["version"]
                            for item in snapshot["tasks"][row["task_id"]]["artifacts"])
                        and snapshot["tasks"][row["task_id"]]["state"] != "done"}
            for row in self.database.db.execute(
                "SELECT task_id,payload FROM events WHERE run_id=? AND type='artifact.rejected' ORDER BY seq DESC LIMIT 30",
                (run_id,))
            for payload in [json.loads(row["payload"])]
            for source in [payload.get("verification_task_id") or payload.get("integration_task_id")
                           or payload.get("development_task_id")] if source
        ]
        return snapshot

    def coordinate(self, project_id, run_id, body=None, agent=None):
        with self.database._lock:
            run = self.run(project_id,run_id)
            current = self.database.arbitration.read(run_id)
        if body is None:
            return current
        action = body.get("action")
        if action == "message":
            recipient = body.get("recipient")
            addressed = isinstance(recipient,str) and recipient in run["tasks"]
            if addressed and len(str(body.get("message"))) > 1500:
                raise InvalidReference("给节点的消息最多 1500 字。")
            sent = self.database.arbitration.message(run_id,body)
            if addressed and body.get("request_reply") is True:
                result = self.task_conversation(project_id, run_id, recipient, body["message"], agent)
                answer = result["items"][-1]
                return self.database.arbitration.message(run_id,
                    {"message":answer["answer"],"recipient":"team"},
                    author=recipient,reply_to=sent["messages"][-1]["id"])
            return sent
        if action == "report":
            return self.database.arbitration.report(run_id,body)
        if action == "decide":
            return self.database.arbitration.decide(run_id,body)
        if action in ("arbitrate", "ask_arbiter"):
            issue_id = body.get("issue_id")
            issue = next((item for item in current["issues"] if item["id"] == issue_id), None)
            if not issue or type(issue_id) is not int:
                raise InvalidReference("请选择当前运行中的仲裁问题。")
            if action == "arbitrate" and issue.get("decision"):
                raise InvalidReference("这条问题已有裁决，可以在原问题下追问。")
            if not agent:
                raise InvalidState("请先配置讨论与仲裁模型。")
            context = self._arbitration_evidence(project_id, run, issue, current)
            task = run["tasks"][issue["source"]]
            attempts = task.get("attempts", [])
            attempted = next((item for item in attempts if item["id"] == issue.get("attempt_id")), {})
            repository = self.delivery.target(project_id).get("repo")
            arbiter = with_project_tools(agent, repository, attempted.get("checkout_commit"))
            if action == "ask_arbiter":
                with self.database.tx():
                    current = self.database.arbitration.read(run_id)
                    thread = [item for item in current["messages"] if item.get("issue_id") == issue_id]
                    message = body.get("message")
                    question = thread[-1] if thread else {}
                    if not (isinstance(message,str) and question.get("author") == "你"
                            and question.get("message") == message.strip()):
                        sent = self.database.arbitration.message(run_id,
                            {"message":message,"recipient":"arbiter","issue_id":issue_id})
                        question = sent["messages"][-1]
                failure = "仲裁模型没有返回有效回复。"
                try:
                    result = arbiter("boundary_arbiter_chat", {**context,"question":question["message"],
                        "messages":[item for item in context["messages"] if item["id"] != question["id"]]})
                except AgentError as error:
                    result = None
                    failure = str(error)
                answer = result.get("answer") if isinstance(result,dict) else None
                if not isinstance(answer,str) or not answer.strip():
                    return {**self.database.arbitration.read(run_id),
                            "reply_error":"消息已保存。"+failure+" 可重试这条消息。"}
                with self.database.tx():
                    current = self.database.arbitration.read(run_id)
                    if any(item.get("reply_to") == question["id"] for item in current["messages"]):
                        return current
                    return self.database.arbitration.message(run_id,
                        {"message":answer.strip()[:3000],"recipient":"arbiter","issue_id":issue_id},
                        author="仲裁 Agent",reply_to=question["id"])
            related = [entry["decision"] for entry in current["issues"]
                       if entry["source"] == issue["source"] and entry.get("decision")
                       and failure_key(entry["evidence"]) == failure_key(issue["evidence"])]
            payload = {**context,"prior_decisions_for_this_failure":related[-3:]}
            if body.get("diagnose_before_retry") is True:
                payload["repair_choices"] = {
                    t["id"]: [o["path"] for o in t["outputs"] if o["kind"] == "git_commit"]
                    for t in self.database.plan_tasks(project_id,run["plan_ref"]["id"],run["plan_ref"]["version"])}
            result = arbiter("boundary_arbiter", payload)
            if "repair_choices" in payload and isinstance(result,dict) and result.get("outcome") == "keep":
                target = result.get("repair_task_id") or issue["source"]
                paths = result.get("repair_paths")
                if (result.get("diagnosis") not in ("test","implementation")
                        or not isinstance(paths,list) or not paths or not isinstance(target,str)
                        or any(path not in payload["repair_choices"].get(target,[]) for path in paths)):
                    result = arbiter("boundary_arbiter", {**payload, "previous_reply":result,
                        "feedback":"上次未定位到有效文件。核对异常末行和源码，keep 需 test 或 implementation 和负责节点 repair_choices 中的具体文件。证据不足不得猜测。"})
            if not isinstance(result,dict):
                raise InvalidState("仲裁模型没有给出有效结论，问题仍在待处理列表。")
            if body.get("diagnose_before_retry") is True:
                diagnosis, outcome = result.get("diagnosis"), result.get("outcome")
                if (context["merge_conflicts"] and outcome == "keep"
                        and result.get("repair_task_id") in (None,issue["source"])):
                    raise InvalidState("合并尚未完成，请选择拥有冲突改动的上游节点修复。")
                paths = result.get("repair_paths")
                scoped = isinstance(paths,list) and paths and all(isinstance(path,str) for path in paths)
                if ((outcome == "keep" and (diagnosis not in ("test","implementation") or not scoped))
                        or (outcome == "amend" and diagnosis != "contract")):
                    raise InvalidState("证据还未定位到可执行的修复。仲裁需要指出问题类型和受影响的文件或条款。")
                previous = [decision for decision in related if decision.get("diagnosis")]
                def action_key(decision):
                    return (decision.get("outcome"),decision.get("diagnosis"),
                            decision.get("repair_task_id") or issue.get("owner") or issue["source"],
                            tuple(sorted(decision.get("repair_paths") or [])),decision.get("clause"))
                if outcome in ("keep","amend") and any(action_key(result)==action_key(d) for d in previous):
                    raise InvalidState("同一项检查在这次修复后仍然失败，已保留当前候选。需要新证据或不同的修复范围。")
            return self.database.arbitration.decide(run_id,
                {**result,"issue_id":issue_id,"version":current["version"]},actor="仲裁 Agent")
        raise InvalidReference("未知的协作操作。")

    def _arbitration_evidence(self, project_id, run, issue, current):
        ref = run["plan_ref"]
        with self.database._lock:
            tasks = self.database.plan_tasks(project_id,ref["id"],ref["version"])
            candidates = self.database.db.execute(
                "SELECT slot,content FROM worker_checkpoints WHERE attempt_id=?",
                (issue.get("attempt_id"),)).fetchall()
            previous = dict(self.database.db.execute(
                "SELECT slot,content FROM worker_checkpoints WHERE attempt_id=("
                " SELECT older.id FROM attempts current JOIN attempts older ON older.run_id=current.run_id"
                " AND older.task_id=current.task_id AND older.number=current.number-1"
                " AND older.checkout_commit=current.checkout_commit WHERE current.id=?)",
                (issue.get("attempt_id"),)).fetchall())
        source = next(item for item in tasks if item["id"] == issue["source"])
        attempts = run["tasks"][issue["source"]]["attempts"]
        attempt = next((item for item in attempts if item["id"] == issue.get("attempt_id")), {})
        raw_error = attempt.get("error") or {}
        try:
            error_record = json.loads(raw_error) if isinstance(raw_error,str) else raw_error
        except ValueError:
            error_record = {}
        error_details = error_record.get("details") or {}
        conflict_paths = set(error_details.get("paths", [])) if error_details.get("merge_conflict") else set()
        conflicts = [{"path":path,"candidates":[{
                         "task_id":id_,"commits":list(dict.fromkeys(a["commit_sha"] for a in task["artifacts"]
                             if a["status"] == "approved" and a.get("commit_sha") and path in a["changed_paths"]))}
                         for id_,task in run["tasks"].items() if id_ != issue["source"] and any(
                             a["status"] == "approved" and path in a["changed_paths"] for a in task["artifacts"])]}
                     for path in sorted(conflict_paths)]
        verifier = self.database.verifier_for(project_id) if conflicts else None
        if verifier:
            for conflict in conflicts[:3]:
                for candidate in conflict["candidates"][:3]:
                    if not candidate["commits"]:
                        continue
                    try:
                        src = verifier._git("show",candidate["commits"][-1]+":"+conflict["path"])
                    except DomainError:
                        continue
                    candidate["excerpt"] = src[:1800]
        error = raw_error
        if not isinstance(error, str):
            error = json.dumps(error,ensure_ascii=False)
        else:
            try:
                error = json.loads(error).get("message") or error
            except (ValueError, AttributeError):
                pass
        outputs = {out["id"]:out.get("path") for out in source["outputs"]}
        locations = {}
        frames = re.findall(r'File "([^"\n]+)", line (\d+)', error)
        frames += re.findall(r"(?m)^([^\n]+?\.py):(\d+):", error)
        for filename, line in frames:
            normalized = filename.replace("\\", "/").strip()
            for path in outputs.values():
                if path and (normalized == path or normalized.endswith("/" + path)):
                    locations.setdefault(path, set()).add(int(line))
        if not locations:
            try:
                details = json.loads(attempt.get("error") or "{}").get("details") or {}
            except (TypeError,ValueError,AttributeError):
                details = {}
            if details.get("path") in outputs.values():
                locations[details["path"]] = {1}
        excerpts, changes = [], []
        for candidate in candidates:
            path = outputs.get(candidate["slot"].partition(":")[2])
            if path not in locations:
                continue
            lines = candidate["content"].splitlines()
            if candidate["slot"] in previous and len(changes) < 3:
                diff = unified_diff(previous[candidate["slot"]].splitlines(),lines,
                                    fromfile="上次候选/"+path,tofile="本次候选/"+path,lineterm="")
                changes.append({"path":path,"diff":"\n".join(diff)[:2400]})
            for line in sorted(locations[path])[:2]:
                start = max(0,line-13)
                excerpts.append({"path":path,"start_line":start+1,"text":"\n".join(lines[start:line+14])[:3000]})
        return {"issue":issue,"amendments":current["amendments"],"contract_version":current["version"],
                "failure":error[-4500:],"candidate_excerpts":excerpts[:6],"candidate_changes":changes,
                "merge_conflicts":conflicts,
                "boundaries":[dict(id=item["id"],title=item["title"],depends_on=item["depends_on"],
                    acceptance=item["completion_condition"],write_paths=item["write_paths"],
                    state=run["tasks"][item["id"]]["state"]) for item in tasks],
                "messages":[item for item in current.get("messages", [])
                            if item.get("recipient") == "team" or (
                                issue.get("id") is not None and item.get("issue_id") == issue["id"])][-10:]}

    def task_conversation(self, project_id, run_id, task_id, message, agent):
        if message is not None and (not isinstance(message, str) or not message.strip() or len(message) > 1500):
            raise InvalidReference("请输入 1 至 1500 字的任务问题或建议。")
        with self.database._lock:
            run = self.run(project_id, run_id)
            task = run["tasks"].get(task_id)
            if not task:
                raise NotFound("找不到该任务。")
            definitions = {item["id"]:item for item in self.database.plan_tasks(
                project_id, run["plan_ref"]["id"], run["plan_ref"]["version"])}
            definition = definitions[task_id]
            coordination = self.database.arbitration.context(run_id, task_id)
            upstream = [item for id_,item in definitions.items() if run["tasks"][id_]["state"] == "done"
                        and task_id in self.database._descendants(definitions, id_)]
            rows = self.database.db.execute(
                "SELECT payload FROM events WHERE run_id=? AND task_id=? AND type='task.conversation'"
                " ORDER BY seq DESC LIMIT 8", (run_id, task_id)).fetchall()
        history = [json.loads(row["payload"]) for row in reversed(rows)]
        if message is None:
            return {"items": history}
        attempt = (task["attempts"] or [{}])[-1]
        failure = attempt.get("error")
        try:
            failure = json.loads(failure) if isinstance(failure, str) else failure
        except ValueError:
            failure = {"message": failure}
        failure = failure if isinstance(failure, dict) else {}
        if failure.get("code") == "EXECUTION_FAILED" and failure.get("message") == "'format'":
            failure = {**failure, "message":"旧执行器读取交接文档时错误地要求 HTTP 清单的 format 字段。"
                       "任务尚未派发给模型，修复执行器后可以使用原交接文档重试。"}
        details = failure.get("details") or {}
        outputs = {out["id"]:out.get("path") or out["id"] for out in definition["outputs"]}
        approved = {item["output_id"]: item for item in task["artifacts"] if item["status"] == "approved"}
        files = "、".join(outputs[id_] for id_ in approved)
        checks = [check for check in attempt.get("validation_checks", []) if check["status"] == "passed"]
        fail_reason = str(failure.get("message") or "")[:900]
        if fail_reason and task["state"] == "failed":
            answer = f"「{definition['title']}」当前失败。{fail_reason}"
            if details.get("environment_blocked"):
                answer += " 测试环境恢复后可从这个任务继续。"
        elif files:
            action = "沿用了已批准的产物" if task.get("reused_from") else "已批准的交付文件"
            answer = f"「{definition['title']}」{action}包括 {files}。"
            if checks:
                answer += f" 最近一次执行记录了 {len(checks)} 项通过的检查。"
        else:
            answer = f"「{definition['title']}」目前没有已批准的产物。计划交付 {'、'.join(outputs.values())}。"
            if task["blockers"]:
                answer += " 当前阻塞原因：" + "、".join(item["message"] for item in task["blockers"]) + "。"
        model_answer = False
        suggestion = ""
        upstream_handoff = None
        if agent:
            try:
                evidence = self._arbitration_evidence(project_id, run, {
                    "source": task_id, "attempt_id": attempt["id"],
                }, {"amendments": coordination["contract_amendments"], "version": None}
                ) if attempt.get("id") and fail_reason else {}
                repository = self.delivery.target(project_id).get("repo")
                commit = next((a.get("commit_sha") for a in approved.values() if a.get("commit_sha")),
                              attempt.get("checkout_commit"))
                task_agent = with_project_tools(agent, repository, commit)
                result = task_agent("task_diagnosis", dict(task=definition, state=task["state"], failure=failure,
                    blockers=task["blockers"], outputs=[dict(path=outputs[id_], version=item["version"])
                                                       for id_, item in approved.items()],
                    passed_checks=checks,
                    upstream_candidates=[dict(id=item["id"],title=item["title"],paths=item["write_paths"]) for item in upstream],
                    message=message.strip(), history=history,
                    candidate_excerpts=evidence.get("candidate_excerpts", []),
                    candidate_changes=evidence.get("candidate_changes", []),
                    coordination=coordination))
            except AgentError:
                result = None
            if isinstance(result, dict) and isinstance(result.get("answer"), str) and result["answer"].strip():
                model_answer = True
                answer = result["answer"].strip()[:1800]
                if isinstance(result.get("repair_note"), str) and not details.get("environment_blocked"):
                    suggestion = result["repair_note"].strip()[:1000]
                handoff = result.get("upstream_handoff")
                if (isinstance(handoff, dict) and
                        any(item["id"] == handoff.get("target_task_id") for item in upstream)
                        and isinstance(handoff.get("note"), str) and handoff["note"].strip()
                        and not details.get("environment_blocked")):
                    upstream_handoff = dict(target_task_id=handoff["target_task_id"],note=handoff["note"].strip()[:2000])
            else:
                answer = "模型暂时没有给出答复。当前记录显示：" + answer
        turn = dict(message=message.strip(), answer=answer, repair_note=suggestion,
                    attempt_id=attempt.get("id"), model=model_answer)
        if upstream_handoff:
            turn["upstream_handoff"] = upstream_handoff
        with self.database.tx() as db:
            self.database._emit(db, run_id, "task.conversation", task_id=task_id, payload=turn)
        return {"items": [*history, turn]}

    def action(self, project_id, run_id, action, body):
        snapshot = self.run(project_id, run_id)
        if type(body.get("expected_revision")) is not int or body["expected_revision"] != snapshot["revision"]:
            raise VersionConflict(current_revision=snapshot["revision"])
        task_id = body.get("task_id")
        if snapshot["state"] != "active":
            raise InvalidState("这次运行已结束。")
        if action == "stop":
            self.database.stop_run(run_id)
        elif action == "advance":
            dispatched = self.dispatch.advance(run_id, single=body.get("single") is True, task_id=task_id)
            if task_id is not None and not dispatched:
                raise InvalidState("当前任务无法派发，请刷新状态后再试。")
        elif action in ("pause", "resume"):
            self.database.set_dispatch(run_id, action == "pause", origin="api")
        elif action == "retry":
            note = body.get("note", "")
            if not isinstance(note, str) or len(note) > 1000:
                raise InvalidReference("修复要求最多 1000 字。")
            if "attempt_id" in body:
                attempts = (snapshot["tasks"].get(task_id) or {}).get("attempts", [])
                if not attempts or attempts[-1]["id"] != body["attempt_id"]:
                    raise InvalidState("任务已有新的尝试，请按最新失败记录重新诊断。")
            paths = body.get("repair_paths", [])
            if not isinstance(paths, list) or any(not isinstance(path, str) for path in paths):
                raise InvalidReference("请选择要修复的文件。")
            if paths:
                ref = snapshot["plan_ref"]
                definition = next((task for task in self.database.plan_tasks(project_id, ref["id"], ref["version"])
                                   if task["id"] == task_id), {})
                allowed = {item["path"] for item in definition.get("outputs", [])
                           if item["kind"] == "git_commit"}
                if not set(paths) <= allowed or not note.strip():
                    raise InvalidReference("请选择当前任务已登记的文件，并填写修复要求。")
            self.database.retry(run_id, task_id, note=note.strip(), repair_paths=paths)
        elif action == "verification-return":
            self.database.return_from_verification(run_id, task_id, body.get("target_task_id"),
                                                   body.get("note", ""), self.actor)
        elif action == "upstream-return":
            task_state = snapshot["tasks"].get(task_id) if isinstance(task_id, str) else None
            attempts = task_state["attempts"] if task_state else []
            if not attempts or attempts[-1]["id"] != body.get("attempt_id"):
                raise VersionConflict("任务尝试已更新，请核对最新记录后重新交接。")
            definition = next(task for task in self.database.plan_tasks(project_id, snapshot["plan_ref"]["id"],
                              snapshot["plan_ref"]["version"]) if task["id"] == task_id)
            target, note = body.get("target_task_id"), body.get("note", "")
            if definition["phase"] == "integration":
                self.database.return_from_integration(run_id, task_id, target, note)
            elif definition["phase"] == "verification":
                self.database.return_from_verification(run_id, task_id, target, note, self.actor)
            else:
                self.database.return_from_development(run_id, task_id, target, note, self.actor)
        elif action == "supply-input":
            self.database.supply_input(run_id, task_id, body.get("values") or {}, self.actor)
        elif action in ("steward-answer", "steward-apply"):
            item_id = body.get("item_id")
            answer = body.get("answer")
            if action == "steward-answer" and (not isinstance(answer, str) or not answer.strip() or len(answer) > 1000):
                raise InvalidReference("请用一句话填写答案。")
            tasks = [task["task_id"] for task in snapshot["tasks"].values()
                     if item_id in task["missing_input_ids"]]
            if not tasks:
                raise InvalidReference("这个问题已处理，或不影响当前运行。")
            question = next((n for n in self.steward_questions(project_id, run_id) if n["id"] == item_id), None)
            if action == "steward-apply":
                answer = question["default"] if question else None
                if not answer:
                    raise InvalidState("这项涉及产品行为，需要人工决定。")
            if question and question["note"]:
                answer = answer.strip() + "\n主理人技术默认：" + question["note"]
            for id_ in tasks:
                self.database.supply_input(run_id, id_, {item_id: answer.strip()},
                                           "steward" if action == "steward-apply" else self.actor)
        elif action == "steward-defaults":
            for note in self.steward_questions(project_id, run_id):
                if note["default"]:
                    for id_ in note["tasks"]:
                        self.database.supply_input(run_id, id_, {note["id"]: note["default"]}, "steward")
        elif action == "review":
            revisions = body.get("revisions") or {}
            task = snapshot["tasks"].get(task_id)
            if not task or not isinstance(revisions, dict):
                raise InvalidReference("审核任务或修订格式无效")
            candidates = {artifact["output_id"]: artifact for artifact in task["artifacts"]
                          if artifact["status"] == "draft"}
            plan_tasks = self.database.plan_tasks(project_id, snapshot["plan_ref"]["id"],
                                                  snapshot["plan_ref"]["version"])
            definition = next(row for row in plan_tasks if row["id"] == task_id)
            review_note = body.get("note", "")
            if (definition["phase"] == "verification" and body.get("decision") in ("approve", "revise")
                    and (not isinstance(review_note, str) or not review_note.strip())):
                raise InvalidReference("请记录实际验证的步骤和结果，再批准验收", field="note")
            for output_id, revision in revisions.items():
                candidate = candidates.get(output_id)
                if not candidate or not isinstance(revision, dict):
                    raise InvalidReference("修订必须对应当前待审核产物")
                if candidate["kind"] == "text":
                    if not isinstance(revision.get("content"), str):
                        raise InvalidReference("文本修订需要正文")
                else:
                    verifier = self.database.verifier_for(project_id)
                    attempt = self.database._current_attempt(self.database.db, run_id, task_id)
                    if verifier is None or not attempt["checkout_commit"]:
                        raise InvalidReference("这次任务没有真实代码提交。")
                    required = [ref["commit_sha"] for ref in json.loads(attempt["input_refs"])
                                if ref.get("commit_sha")]
                    verifier.verify(revision.get("commit_sha"), attempt["checkout_commit"], required,
                                    definition["write_paths"])
                    revision["changed_paths"] = verifier.changed_paths(
                        revision["commit_sha"], attempt["checkout_commit"])
            self.database.review(run_id, task_id, body.get("decision"),
                                 body.get("expected_versions") or {}, body.get("revisions") or {},
                                 review_note, self.actor)
        else:
            raise InvalidReference("未知运行动作")
        return self.run(project_id, run_id)

    def configure_target(self, project_id, path, real=False, intent=None, *, delivery_path=None):
        self.delivery.configure(project_id, path, real, intent, delivery_path=delivery_path)
        if real:
            latest = self.plans.latest(project_id)
            if latest and not latest["plan"]["base_commit"]:
                plan = latest["plan"]
                baseline = self.delivery.verifier(project_id)._git("rev-parse", "HEAD").strip()
                self.database.create_plan(project_id, plan["spec_ref"], baseline,
                                          plan["max_parallel"], plan["tasks"], plan_id=plan["id"])
        return self.project(project_id)

    def steward_questions(self, project_id, run_id):
        run = self.run(project_id, run_id)
        plan = self.database.get_plan(project_id, run["plan_ref"]["id"], run["plan_ref"]["version"])["plan"]
        rows = self.database.db.execute(
            "SELECT id, question FROM spec_open_items WHERE project_id=? AND spec_version=?",
            (project_id, plan["spec_ref"]["version"]))
        questions = {row["id"]: row["question"] for row in rows}
        spec = self.reviews.version(project_id, plan["spec_ref"]["id"], plan["spec_ref"]["version"])
        items = {item["id"]: item for item in spec.get("open_items", [])}
        requirement = self.reviews.get(project_id)["requirement"]
        from .workspace_experience import steward_question
        missing = {}
        for task in run["tasks"].values():
            for id_ in task["missing_input_ids"]:
                missing.setdefault(id_, []).append(task["task_id"])
        return [steward_question(id_, items.get(id_, {"question": questions.get(id_, "请补充此项。")}),
                                 task_ids, requirement) for id_, task_ids in sorted(missing.items())]

    def profiles(self, project_id):
        self.reviews.get(project_id)
        with self.database._lock:
            self.runtime_memory.seed_profiles(project_id)
            stats = self.runtime_memory.profile_stats(project_id)
            calls = self.runtime_memory.profile_calls(project_id)
            lessons = self.runtime_memory.profile_lessons(project_id)
            rows = self.database.db.execute(
                "SELECT id,payload FROM workspace_profiles WHERE project_id=? ORDER BY rowid", (project_id,))
            return [dict(json.loads(row["payload"]), observations=stats.get(row["id"], {}),
                         worker_calls=calls.get(row["id"], 0), lessons=lessons.get(row["id"], []))
                    for row in rows]

    def execution_context(self, project_id, role, text, stage):
        with self.database._lock:
            self.reviews.get(project_id)
            self.runtime_memory.seed_profiles(project_id)
            row = self.database.db.execute(
                "SELECT payload FROM workspace_profiles WHERE project_id=?"
                " AND json_extract(payload,'$.task_role')=? ORDER BY rowid LIMIT 1",
                (project_id, role)).fetchone() if role else None
            selected = json.loads(row["payload"]) if row else None
            profile = ({key: str(selected.get(key, ""))[:750] for key in ("id", "name", "domain", "focus")}
                       | {"role": role, "version": selected.get("version", 1)}) if selected else None
            self.runtime_memory.update_baseline(project_id, self.actor)
            cards = self.database.memory.execution_experiences(project_id, self.actor, text, stage)
            if profile and cards:
                by_id = {card["id"]: card for card in cards}
                lessons = self.runtime_memory.profile_lessons(project_id).get(profile["id"], [])
                profile["applied_lessons"] = [
                    {"id": lesson["card_id"], "version": by_id[lesson["card_id"]]["version"],
                     "local_recoveries": lesson["recoveries"], "correction": lesson["correction"]}
                    for lesson in lessons if lesson["card_id"] in by_id
                ]
            return dict(profile=profile, experiences=cards)

    def worker_context(self, project_id, role, request):
        task = request["task"]
        spec = request.get("spec_context") or {}
        feedback = [request.get("retry_feedback", ""), request.get("upstream_rework", {}).get("feedback", "")]
        text = "\n".join([task["title"], task.get("completion_condition", ""), *task.get("write_paths", []),
                          *(r.get("text", "") for r in spec.get("requirements", [])), *feedback])
        return self.execution_context(project_id, role, text, "execution")

    def save_profile(self, project_id, body):
        project = self.reviews.get(project_id)
        with self.database.tx() as db:
            profiles = self.profiles(project_id)
            if "id" not in body:
                title = project["requirement"]["items"][0]["title"]
                profile = dict(id=f"AG-{len(profiles) + 1:02}", name="安全与权限审计专家", role="交叉评审员",
                               task_role="", version=1,
                               domain="RBAC 权限隔离、接口鉴权", focus="检查管理员接口越权与跨组数据泄露",
                               history=f"新增数字人角色，已绑定「{title}」基线")
                db.execute("INSERT INTO workspace_profiles VALUES(?,?,?)",
                           (project_id, profile["id"], json.dumps(profile, ensure_ascii=False)))
                return profile
            profile = next((item for item in profiles if item["id"] == body["id"]), None)
            if profile is None:
                raise NotFound("数字人档案不存在")
            field, value = body.get("field"), body.get("value")
            if field not in ("name", "domain", "focus", "task_role") or not isinstance(value, str) or len(value) > 10000:
                raise InvalidReference("数字人档案字段或内容不合法")
            if field == "task_role":
                if value and value not in PROFILE_ROLES:
                    raise InvalidReference("未知执行角色")
                binding = next((p for p in profiles if value and p["id"] != profile["id"]
                                and p.get("task_role") == value), None)
                if binding:
                    if binding["id"] != f"DEFAULT-{value}":
                        raise InvalidReference("该角色已有自定义档案，请先解除原绑定")
                    binding.update(task_role="", version=binding["version"] + 1)
                    for key in ("observations", "worker_calls", "lessons"):
                        binding.pop(key, None)
                    db.execute("UPDATE workspace_profiles SET payload=? WHERE project_id=? AND id=?",
                               (json.dumps(binding, ensure_ascii=False), project_id, binding["id"]))
            if profile.get(field, "") == value:
                return profile
            profile[field] = value
            profile["version"] = profile.get("version", 1) + 1
            for key in ("observations", "worker_calls", "lessons"):
                profile.pop(key, None)
            db.execute("UPDATE workspace_profiles SET payload=? WHERE project_id=? AND id=?",
                       (json.dumps(profile, ensure_ascii=False), project_id, profile["id"]))
            return profile

    def experiences(self, project_id, terms=None, domain=""):
        self.reviews.get(project_id)
        memory = self.database.memory
        return memory.search(project_id, self.actor, "retrospective", domain, terms) if terms else (
            memory.list_records(project_id, self.actor, "retrospective", kind="experience"))

    def experience_baseline(self, project_id):
        self.reviews.get(project_id)
        self.runtime_memory.update_baseline(project_id, self.actor)
        row = self.database.db.execute("SELECT refs FROM dm_baselines WHERE project=?", (project_id,)).fetchone()
        return json.loads(row["refs"]) if row else None

    def memory_observations(self, project_id):
        self.reviews.get(project_id)
        with self.database._lock:
            self.runtime_memory.backfill(project_id)
            return self.runtime_memory.observations(project_id)

    def refresh_baseline(self, project_id):
        self.reviews.get(project_id)
        memory = self.database.memory
        with self.database.tx() as db:
            refs = [{"id": row["id"], "version": row["version"]}
                    for row in memory.list_records(project_id, self.actor, "retrospective", kind="experience", limit=1000)
                    if row["visibility"] == "published"]
            db.execute("DELETE FROM dm_baselines WHERE project=?", (project_id,))
            memory.freeze_baseline(project_id, self.actor, refs)
        return {"refs": refs}

    def record_experience(self, project_id, body):
        with self.database.tx():
            return self._record_experience(project_id, body)

    def _record_experience(self, project_id, body):
        self.reviews.get(project_id)
        for field in ("problem", "cause", "correction", "domain", "trigger", "pass_condition", "evidence"):
            if not isinstance(body.get(field), str) or not body[field].strip():
                raise InvalidReference("经验需要具体的问题、原因、改正方法和领域", field=field)
        tags = body.get("tags", [])
        if not isinstance(tags, list) or not all(isinstance(tag, str) and tag.strip() for tag in tags):
            raise InvalidReference("关键词应为文本列表")
        memory = self.database.memory
        source = memory.save("EVIDENCE-" + uuid4().hex[:12], "artifact", project_id,
                             "experience-author", dict(evidence=body["evidence"]), visibility="project")
        return memory.save(
            "EXP-" + uuid4().hex[:12], "experience", project_id, "experience-author",
            dict(body, tags=tags, evidence_state="pending", sources=[source], source_project=project_id),
            visibility="project")

    def publish_experience(self, project_id, ref, expected_version, note):
        with self.database.tx():
            return self._publish_experience(project_id, ref, expected_version, note)

    def publish_cards(self, project_id, cards):
        if not isinstance(cards, list) or not 1 <= len(cards) <= 100:
            raise InvalidReference("请选择 1 至 100 张经验卡")
        with self.database.tx():
            references = []
            for card in cards:
                if not isinstance(card, dict):
                    raise InvalidReference("经验卡应为对象")
                content = card.get("content")
                if not isinstance(content, dict):
                    raise InvalidReference("经验卡内容应为对象")
                fields = ("problem", "cause", "correction", "domain", "trigger", "pass_condition", "evidence")
                details = {field: content.get(field) for field in fields}
                if any(not isinstance(value, str) or not value.strip() for value in details.values()):
                    raise InvalidReference("请填写完整经验并提供验证记录")
                tags = content.get("tags", [])
                counter = content.get("counter_example", "")
                level = content.get("evidence_state")
                if (not isinstance(tags, list) or not all(isinstance(tag, str) and tag.strip() for tag in tags)
                        or not isinstance(counter, str) or level not in ("walkthrough", "pilot", "production")):
                    raise InvalidReference("经验卡关键词、反例或证据等级不合法")
                details.update(tags=tags, counter_example=counter, evidence_state=level)
                ref = card.get("ref")
                if ref is None:
                    ref = self._record_experience(project_id, details)
                references.append(self._publish_experience(
                    project_id, ref, ref["version"], "经项目负责人核对后发布", details))
            return references

    def _publish_experience(self, project_id, ref, expected_version, note, changes=None):
        memory = self.database.memory
        record = memory.read(ref["id"], ref["version"], project_id, self.actor, "retrospective")
        if record["kind"] != "experience" or record["project"] != project_id or record["version"] != expected_version:
            raise InvalidReference("经验编号或版本无效")
        body = dict(record["body"], **(changes or {}))
        source_refs = list(record["body"]["sources"])
        if changes and body["evidence"] != record["body"].get("evidence"):
            source_refs.append(memory.save("EVIDENCE-" + uuid4().hex[:12], "artifact", project_id,
                                           record["owner"], dict(evidence=body["evidence"]), visibility="project"))
        sources = []
        for source in source_refs:
            item = memory.read(source["id"], source["version"], project_id, self.actor, "retrospective")
            sources.append(source if item["visibility"] == "published" else memory.publish(
                project_id, self.actor, source, source["version"], note))
        updated = memory.save(record["id"], "experience", project_id, record["owner"],
                              dict(body, sources=sources), "project", expected_version)
        return memory.publish(project_id, self.actor, updated, updated["version"], note)
