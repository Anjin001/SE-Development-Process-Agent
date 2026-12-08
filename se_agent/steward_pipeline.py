"""Durable, chat-led orchestration for the integrated workbench."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import nullcontext
from copy import deepcopy
from contextvars import copy_context
from itertools import combinations
import json
import logging
from pathlib import Path
import re
from threading import Lock, Thread
from time import sleep, time
from uuid import uuid4

from .agent_client import AgentConfigurationError, AgentError, TransientAgentError
from .request_metrics import observe_requests
from .artifact_review import review_candidate
from .execution_context import context_refs
from .plan_rules import task_validation
from .project_profile import desktop_toolkit_conflict
from .limits import (MAX_INPUT_BYTES, MAX_REPAIR_RETRIES, MAX_REPLAN_RETRIES, MAX_ROUND_RETRIES,
                     MAX_TASK_RETRIES, MODEL_TIMEOUT_SECONDS)
from .contracts import DomainError, InvalidReference, InvalidState, NotFound
from .discussion_workflow import DiscussionWorkflow, MAX_ROUNDS
from .intake import DraftValidationError, build_snapshot, default_group_prompts, run_group
from .synthesis import render_spec_markdown
from .synthesis_preview import PreviewError
from .team_plan import (fallback_modules, is_windows_desktop, profile_support_issue, project_profile, requires_windows_exe,
                        bundled_font_decisions, repair_tasks, system_font_decisions, team_tasks, validate_modules)
from .windows_build import BuildStepError, DesktopWiringError, ExportVerificationError, build_commit
from subprocess import TimeoutExpired

STAGES = {
    "groups": "设计讨论路线", "race": "多组独立出案", "evaluate": "独立评审",
    "merge": "整合草稿", "discussion": "小组讨论与收敛", "decisions": "主理人补齐决策", "confirm": "发布需求规格",
    "plan": "拆任务与排期", "start": "启动开发", "develop": "开发与复核", "delivery": "整理交付",
}
GATES = {"spec": "方案确认", "plan": "开工确认", "verification": "集成验收确认", "delivery": "交付确认"}
RUNNING = {"running", "pausing"}
STEP_RETRY_DELAY_SECONDS = 1
MAX_STAGE_RETRIES = 5
DEFAULT_RACE_PARALLEL = 3
RESTART_NOTE = "服务重启，等待从上次检查点继续。"
# 开发阶段完全没有进展（运行修订号不变）超过这个秒数就判定卡死并停下。
DEVELOP_STALL_SECONDS = MODEL_TIMEOUT_SECONDS * 3
# 停在确认点时，这些说法都应当被理解为「放行」，避免用户换个说法就推不动。
CONTINUE_RE = re.compile(r"^(?:继续|开始|同意|确认|通过|可以|好的?|行|没问题|往下|下一步|放行|"
                         r"接着|接着来|来吧|OK|ok|好|开始吧|继续吧)")
BASE = Path(__file__).resolve().parents[1]
CHAT_QUESTION = re.compile(r"为什么|为何|为啥|什么意思|有(?:什么|啥)(?:意义|用|作用)|怎么回事|如何|怎么办|怎么做|怎么改|怎么解决|是不是|是否|[吗呢][。！!？?\s]*$|[？?]")
CHAT_INTENTS = ("ask", "status", "pause", "continue", "retry", "revise", "redo", "replan", "replan_manual", "font_system")


def options(body, previous=None):
    result = dict(gates=[], group_count=0, prompts=[], parallel=0, race_parallel=DEFAULT_RACE_PARALLEL,
                  guidance="", directory="", mode="auto", discussion_mode="classic",
                  discussion_rounds=3, discussion_pause=False)
    if previous:
        result.update(previous)
    if not isinstance(body, dict):
        raise InvalidReference("流程设置格式无效。")
    for field in result:
        if field in body:
            result[field] = body[field]
    gates = result["gates"]
    if not isinstance(gates, list) or any(not isinstance(x, str) or x not in GATES for x in gates):
        raise InvalidReference("确认点无效。")
    result["gates"] = list(dict.fromkeys(gates))
    count = result["group_count"]
    if type(count) is not int or (count != 0 and not 2 <= count <= 5):
        raise InvalidReference("分组数应为自动，或 2 到 5 组。")
    parallel = result["parallel"]
    if type(parallel) is not int or not 0 <= parallel <= 6:
        raise InvalidReference("开发并发数应为自动，或 1 到 6。")
    race_parallel = result["race_parallel"]
    if type(race_parallel) is not int or not 1 <= race_parallel <= 5:
        raise InvalidReference("出案并发数应为 1 到 5。")
    prompts = result["prompts"]
    if not isinstance(prompts, list) or len(prompts) > 5 or any(not isinstance(p, str) or len(p) > 3000 for p in prompts):
        raise InvalidReference("手动提示词最多五组，每组不超过 3000 字。")
    if any(not isinstance(result[k], str) or len(result[k]) > limit
           for k, limit in {"guidance": 3000, "directory": 500, "mode": 20}.items()):
        raise InvalidReference("流程偏好或产物目录格式无效。")
    if result["mode"] not in ("auto", "mock", "real"):
        raise InvalidReference("代码执行模式无效。")
    if result["discussion_mode"] not in ("classic", "poker"):
        raise InvalidReference("讨论模式无效。")
    if type(result["discussion_rounds"]) is not int or not 1 <= result["discussion_rounds"] <= MAX_ROUNDS:
        raise InvalidReference(f"讨论轮数须介于 1 和 {MAX_ROUNDS}。")
    if type(result["discussion_pause"]) is not bool:
        raise InvalidReference("讨论暂停设置须为布尔值。")
    return result


def markdown_for(text):
    text = text.strip()
    if not text:
        raise InvalidReference("请先告诉主理人要做什么。")
    # A lone Markdown heading is also a valid request in the conversation.
    if not any(line.strip() and not re.match(r"^\s*#+(?:\s|$)", line) for line in text.splitlines()):
        title = re.sub(r"^\s*#+\s*", "", text.splitlines()[0]).strip()
        return f"# 项目需求\n\n- {title}" if title else text
    return text


def group_profiles(requirement, settings, agent):
    forced = settings["group_count"]
    if agent:
        value = agent("steward_groups", dict(requirement=requirement, count=forced or None,
                                             guidance=settings["guidance"]))
        profiles = value.get("groups") if isinstance(value, dict) else None
        if (not isinstance(profiles, list) or not 2 <= len(profiles) <= 5
                or forced and len(profiles) != forced
                or any(not isinstance(r, dict) or not isinstance(r.get("focus"), str)
                       or not r["focus"].strip() or not isinstance(r.get("prompt"), str)
                       or not r["prompt"].strip() for r in profiles)):
            raise AgentError("分组设计没有返回有效路线，主理人会保留需求，可在对话中重试。")
    else:
        pool = [("最小交付", default_group_prompts()["A"]),
                ("用户体验与异常", default_group_prompts()["B"]),
                ("工程成本与扩展", "优先降低依赖和交付成本，说明性能、数据和可维护性取舍。"),
                ("可测试性", "围绕边界条件和可复现的验收步骤给出独立方案。"),
                ("运营与可访问性", "围绕运行维护、错误提示和可访问性给出独立方案。")]
        profiles = [dict(focus=focus, prompt=prompt) for focus, prompt in pool[:forced or (3 if len(requirement["items"]) > 4 else 2)]]
    for idx, group in enumerate(profiles):
        group["id"] = chr(ord("A") + idx)
        group["focus"] = group["focus"].strip()[:120]
        override = settings["prompts"][idx].strip() if idx < len(settings["prompts"]) else ""
        group["prompt"] = (override or group["prompt"].strip())[:3000]
    if len({g["prompt"] for g in profiles}) < len(profiles):
        raise InvalidReference("讨论路线的提示词需要有差异。可清除自定义提示词后重试。")
    return profiles


def decisions_for(requirement, spec, agent, guidance=""):
    pending = [item for item in spec["open_items"] if item["resolution"] is None]
    if not pending:
        return {}
    if agent:
        context = dict(requirements=requirement["items"], current_decisions=spec["decisions"],
                       issues=pending, guidance=guidance)
        if project_profile(requirement) == "desktop" and not profile_support_issue(requirement):
            context["desktop_runtime"] = "未指定框架时使用内置 Tkinter 桌面运行、验证及打包流程。"
        for _ in range(2):
            result = agent("steward_decisions", context)
            rows = result.get("decisions") if isinstance(result, dict) else None
            ids = {item["id"] for item in pending}
            if (isinstance(rows, list) and len(rows) == len(ids)
                    and all(isinstance(r, dict) and isinstance(r.get("id"), str)
                            and isinstance(r.get("choice"), str) and r["choice"].strip()
                            and isinstance(r.get("reason"), str) and r["reason"].strip() for r in rows)
                    and {r["id"] for r in rows} == ids):
                return {r["id"]: dict(choice=r["choice"].strip()[:1000], reason=r["reason"].strip()[:500]) for r in rows}
            context["validation"] = "请严格返回每一个问题的原编号，而且每个问题只能有一条具体决定。"
        raise AgentError("主理人未能为每个待决问题生成有效决定，未发布不完整规格。")
    from .workspace_experience import steward_question
    result = {}
    for item in pending:
        suggestion = steward_question(item["id"], item, [], requirement)
        original = item["question"]
        candidate = next((choice["value"] for choice in suggestion["options"]
                          if not re.search(r"自动取消|自动删除|公开隐私", choice["value"])), "")
        default = (suggestion["default"] or
                   ("保留已存在的预约，不允许对停用设备新增预约。"
                    if "自动取消" in original and "预约" in original else "") or candidate or
                   "按原需求的明确行为实现首版；尚未明确的扩展功能默认关闭，参数保留为本地可配置。")
        if suggestion["note"]:
            default += " " + suggestion["note"]
        result[item["id"]] = dict(choice=default, reason="离线模拟按最小范围和可撤销默认值处理。")
    return result


def resolve_spec(review, agent, guidance=""):
    spec = review["specification"]
    resolutions = decisions_for(review["requirement"], spec, agent, guidance)
    decisions, items = deepcopy(spec["decisions"]), deepcopy(spec["open_items"])
    occupied = {decision["id"] for decision in decisions}
    groups = [draft["id"] for draft in review["drafts"]]
    for item in items:
        if item["id"] not in resolutions:
            continue
        resolution = resolutions[item["id"]]
        n = next(i for i in range(1, len(occupied)+2) if f"DEC-{i:02d}" not in occupied)
        id_ = f"DEC-{n:02d}"
        occupied.add(id_)
        refs = item["affected_requirement_ids"]
        sources = list(dict.fromkeys(o["draft_id"] for o in item.get("options", [])))
        if not sources:
            sources = [draft["id"] for draft in review["drafts"]
                       if any(set(refs).intersection(c["requirement_ids"]) for c in draft["claims"])]
        decisions.append(dict(id=id_, scope="主理决定 · " + item["question"][:100], **resolution,
                              requirement_ids=refs, draft_ids=sources or groups))
        item.update(resolution=resolution["choice"], decision_id=id_)
    return dict(markdown=spec["markdown"], decisions=decisions, open_items=items,
                expected_version=spec["version"],
                notes_markdown=(spec.get("notes_markdown", "") + "\n\n主理人代为处理本轮未决选择；每项决定保留来源和理由。").strip())


class StewardPipeline:
    def __init__(self, workspace, agent, review_lock, output_root=None):
        self.workspace = workspace
        self.db = workspace.database
        self.agent = agent
        self.review_lock = review_lock
        self.discussions = DiscussionWorkflow(self)
        self.output_root = Path(output_root or BASE.parent / "SE-Agent-Projects").resolve()
        self.worker_lock = Lock()
        self.threads = set()
        self.db.db.execute("CREATE TABLE IF NOT EXISTS steward_jobs (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        resume = []
        with self.db.tx():
            for record in self._all():
                restarted = record.get("activity") == RESTART_NOTE
                if record["status"] in RUNNING or (record["status"] == "paused" and restarted):
                    # 服务重启后自动从检查点续跑：原来只改成 paused 就不再动，
                    # 没人点「继续」的话流程会永远停在这里。
                    record.update(status="running", activity="服务重启，正在从上次检查点自动继续。")
                    for route in record.get("race_progress", {}).values():
                        if route["status"] == "running":
                            route.update(status="queued", step="服务重启，等待继续出案。")
                    self._save(record)
                    resume.append((record["id"], record.get("run_id")))
        for key, run_id in resume:
            # 重启前如果运行被暂停派发，这里恢复派发，否则任务不会再被领取。
            if run_id:
                try:
                    run = self.db.snapshot(run_id)
                    if run["state"] == "active" and run["dispatch"] != "active":
                        self.db.set_dispatch(run_id, False)
                except (NotFound, InvalidState):
                    pass
            self._spawn(key)

    def _all(self):
        return [json.loads(row["payload"]) for row in self.db.db.execute("SELECT payload FROM steward_jobs ORDER BY rowid DESC")]

    def _read(self, key):
        row = self.db.db.execute("SELECT payload FROM steward_jobs WHERE id=?", (key,)).fetchone()
        if row is None:
            raise NotFound("找不到这次主理流程。")
        return json.loads(row["payload"])

    def _save(self, record):
        self.db.db.execute("INSERT INTO steward_jobs VALUES (?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                           (record["id"], json.dumps(record, ensure_ascii=False)))

    def _update(self, key, **fields):
        with self.db.tx():
            data = self._read(key)
            data.update(fields)
            self._save(data)
            return data

    def _event(self, key, title, info=None, timeout=0):
        with self.db.tx():
            data = self._read(key)
            now = time()
            changes = dict(time=now, title=title, stage=data["stage"])
            if info:
                changes["detail"] = info
            trail = (data["events"] + [changes])[-80:]
            data.update(events=trail, activity=title, activity_at=now, timeout=timeout)
            self._save(data)

    def _message(self, key, role, text):
        with self.db.tx():
            data = self._read(key)
            data["messages"] = (data["messages"] + [dict(role=role, text=text, time=time())])[-70:]
            self._save(data)

    def public(self, key):
        with self.db._lock:
            record = self._read(key)
            output = {k: record[k] for k in ("id", "markdown", "phase", "stage", "status", "error", "activity",
                      "activity_at", "timeout", "events", "messages", "settings", "gate",
                      "project_id", "run_id", "summary", "target", "delivery")}
            output["settings"].setdefault("race_parallel", DEFAULT_RACE_PARALLEL)
            output["settings"].setdefault("discussion_mode", "classic")
            output["settings"].setdefault("discussion_rounds", 3)
            output["settings"].setdefault("discussion_pause", False)
            discussion = self.discussions.view(record)
            if discussion is not None:
                output["discussion"] = discussion
            output["failure"] = record.get("failure")
            progress = record.get("race_progress", {})
            output["groups"] = []
            for group in record["groups"]:
                id_ = group["id"]
                finished = id_ in record["drafts"]
                baseline = {"status":"done" if finished else "queued", "step":"已提交" if finished else "待派发"}
                live = progress.get(id_, {}) if not finished else {}
                output["groups"].append(dict(id=id_, focus=group["focus"], prompt=group["prompt"],
                                             finished=finished, **(baseline | live)))
            if record["run_id"]:
                if record["status"]=="failed" and record["stage"] == "develop":
                    evidence = self._evidence(record)
                    if evidence and evidence[0]["reason"]:
                        item = evidence[0]
                        output["error"] = f"{item['task']}：{item['reason']}"
                run = self.workspace.run(record["project_id"], record["run_id"])
                tasks = list(run["tasks"].values())
                plan = self.db.get_plan(record["project_id"], run["plan_ref"]["id"], run["plan_ref"]["version"])
                if record["stage"] == "develop" and record["status"] in ("running", "gate"):
                    verification = {task["id"] for task in plan["plan"]["tasks"] if task["phase"] == "verification"}
                    waiting = next((task["task_id"] for task in tasks if task["state"] == "review"
                                    and task["task_id"] in verification and plan["plan"]["base_commit"]), None)
                    if waiting and (run["mode"] == "manual" or record["status"] == "gate"
                                    or record.get("manual_verification") == waiting):
                        output["waiting_for_verification"] = waiting
                    elif run["mode"] == "manual" and any(task["state"] == "ready" for task in tasks):
                        output["waiting_for_dispatch"] = True
                pending = [s for s in plan["schedule"] if run["tasks"][s["task_id"]]["state"] != "done"]
                planned = (max(p["early_finish_seconds"] for p in pending)-min(p["early_start_seconds"] for p in pending)) if pending else None
                output["execution"] = dict(done=sum(t["state"] == "done" for t in tasks), total=len(tasks),
                    running=[dict(id=t["task_id"], step=(t.get("activity") or [{"label":"执行任务"}])[-1]["label"])
                             for t in tasks if t["state"] == "running"],
                    estimated_seconds=planned if run["dispatch"] == "active" and any(t["state"] == "running" for t in tasks) else None)
                calls = {r["stage"]: r["count"] for r in self.db.db.execute(
                    "SELECT stage, COUNT(*) AS count FROM model_requests WHERE scope IN (?,?) GROUP BY stage",
                    (key, run["id"]))}
                rejected = self.db.db.execute(
                    "SELECT COUNT(*) FROM review_records WHERE run_id=? AND decision='reject'", (run["id"],)).fetchone()[0]
                output["execution"]["metrics"] = dict(model_http_requests=sum(calls.values()), by_stage=calls,
                    task_attempts=sum(len(t["attempts"]) for t in tasks), review_returns=rejected,
                    first_attempt_approved=sum(t["state"] == "done" and len(t["attempts"]) == 1 for t in tasks),
                    partial=not record.get("metrics_enabled", False))
            return output

    def list(self):
        with self.db._lock:
            return [dict(id=row["id"], title=row["title"], status=row["status"], created=row["created"],
                         discussion_mode=row["settings"].get("discussion_mode", "classic"))
                    for row in self._all()][:25]

    def start(self, markdown, settings, project_id=None, *, phase=1, prior_messages=None, source_project_id=None):
        config = options(settings or {})
        source = None
        if source_project_id is not None:
            if not isinstance(source_project_id, str) or not source_project_id or project_id is not None or markdown is not None:
                raise InvalidReference("请只选择一个已有草案的项目作为讨论来源。")
            with self.review_lock:
                source = self.workspace.reviews.snapshot(self.workspace.reviews.get(source_project_id))
            if len(source["drafts"]) < 2:
                raise InvalidState("至少需要两组已提交的草案才能开始讨论。")
            config["discussion_mode"] = "poker"
            markdown = source["requirement"]["markdown"]
            stage = "evaluate"
        elif project_id:
            with self.review_lock, self.db._lock:
                project = self.workspace.project(project_id)
                if project["run"] and project["run"]["state"] == "active":
                    raise InvalidState("请先暂停并结束旧的手动运行，或把需求作为新一轮交给主理人。")
                review = project["review"]
                markdown = review["requirement"]["markdown"]
                spec = review["specification"]
                if spec and spec["status"] == "confirmed" and any(i["resolution"] is None for i in spec["open_items"]):
                    raise InvalidState("这份旧规格已确认且有待决项，请作为新一轮交给主理人。")
                stage = "plan" if spec and spec["status"] == "confirmed" else "decisions" if spec else "merge" if review["evaluations"] else "evaluate"
        else:
            if not isinstance(markdown, str) or not markdown.strip() or len(markdown.encode("utf-8")) > MAX_INPUT_BYTES:
                raise InvalidReference("请提供需求正文（最多 1 MB（UTF-8））。")
            markdown = markdown_for(markdown)
            stage = "groups"
        id_ = uuid4().hex
        requirement = source["requirement"] if source else build_snapshot(markdown, "REQ-" + id_[:8], 1)
        now = time()
        review_guard = self.review_lock if source else nullcontext()
        with review_guard, self.db.tx():
            if source:
                project_id = self.workspace.reviews.create(dict(requirement=requirement, drafts=source["drafts"]))["id"]
            if project_id and any(job["project_id"] == project_id and job["status"] not in ("completed","cancelled")
                                  for job in self._all()):
                raise InvalidState("这份方案已有主理流程，可在主理人对话中继续。")
            drafts = {draft["id"]:draft for draft in source["drafts"]} if source else {}
            groups = [dict(id=draft["id"], focus=draft["title"], prompt="") for draft in drafts.values()]
            self._save(dict(id=id_, title=requirement["items"][0]["title"], markdown=markdown, phase=phase, created=now,
                            stage=stage, status="running", error=None,
                            activity="已载入小组草案" if source else "收到需求", activity_at=now, timeout=0,
                            metrics_enabled=True,
                            events=[], messages=prior_messages or [dict(role="user", text=markdown, time=now)],
                            settings=config, gate=None, accepted=[], project_id=project_id, run_id=None,
                            summary=None, target=None, delivery=None, groups=groups, drafts=drafts, resolutions={}, retries={}))
        self._message(id_, "steward", "已载入原项目的小组草案。我会从评审开始，讨论结果会保存在新项目中。"
                      if source else "收到。我会按所选流程推进，并在这里更新进度。")
        if config["discussion_mode"] == "poker" and project_id and stage == "decisions":
            with self.review_lock:
                self.discussions.initialize(id_, review, self.agent())
        self._spawn(id_)
        return self.public(id_)

    def _spawn(self, id_):
        with self.worker_lock:
            if id_ in self.threads:
                return
            self.threads.add(id_)
            Thread(target=self._background, args=(id_,), daemon=True).start()

    def _background(self, key):
        try:
            with observe_requests(self.db, key, "steward"):
                self._advance(key)
        except (DomainError, PreviewError, AgentError, ValueError, OSError) as err:
            with self.db._lock:
                record = self._read(key)
            if record["status"] != "running":
                return
            message = getattr(err, "message", str(err))
            if isinstance(err, AgentError) and not isinstance(err, AgentConfigurationError) and record["stage"] not in ("start", "delivery"):
                with self.db.tx():
                    current = self._read(key)
                    if current["status"] != "running":
                        return
                    attempts = current.setdefault("stage_retries", {})
                    stage = current["stage"]
                    count = attempts.get(stage, 0) + 1
                    attempts[stage] = count
                    self._save(current)
                    if count <= MAX_STAGE_RETRIES:
                        self._event(key, f"自动重试当前步骤 · 第 {count} 次", message[:400])
                    else:
                        self._event(key, f"自动重试已达上限 · 第 {count} 次失败", message[:400])
                if count > MAX_STAGE_RETRIES:
                    # 自动重试必须有上限：否则模型持续失败时流程会永远重跑同一阶段，
                    # 既不产出结果也不结束，只能靠人工终止。
                    reason = (f"{STAGES.get(stage, stage)}连续自动重试 {count - 1} 次仍未成功，已停止自动重试。"
                              f"最后一次错误：{message[:400]}")
                    self._pause_run(record)
                    self._update(key, status="failed", error=reason[:700], timeout=0,
                                 failure=getattr(err, "details", None))
                    self._event(key, "自动重试达到上限，已停在当前检查点", reason[:700])
                    self._message(key, "steward", reason[:700] + " 可以告诉我要改哪里，我会按新要求重新生成。")
                    return
                delay = min(60, 2 ** min(count, 6)) if isinstance(err, TransientAgentError) else STEP_RETRY_DELAY_SECONDS
                for _ in range(delay):
                    if self._current_status(key) != "running":
                        break
                    sleep(1)
                return
            self._pause_run(record)
            self._update(key, status="failed", error=message[:700], timeout=0,
                         failure=getattr(err, "details", None))
            self._event(key, "主理流程未能推进", message[:700])
        except Exception:
            logging.exception("Unexpected steward pipeline error (%s)", key)
            with self.db._lock:
                record = self._read(key)
            if record["status"] != "cancelled":
                self._pause_run(record)
                self._update(key, status="failed", error="主理流程遇到内部错误，使用「重试」从当前检查点继续。", timeout=0)
        finally:
            with self.worker_lock:
                self.threads.discard(key)
            with self.db._lock:
                state = self._read(key)["status"]
            if state in RUNNING:
                self._spawn(key)

    def _gate(self, row, name, *, required=False):
        with self.db.tx():
            current = self._read(row["id"])
            if current["status"] != "running":
                return True
            if (required or name in current["settings"]["gates"]) and name not in current["accepted"]:
                current.update(status="gate", gate=name, timeout=0)
                self._save(current)
                self._message(row["id"], "steward", f"已到你选的「{GATES[name]}」点。可以直接告诉我继续，或说要改哪里。")
                return True
        return False

    def _advance(self, key):
        while True:
            with self.db._lock:
                row = self._read(key)
            if row["status"] == "pausing":
                with self.db.tx():
                    current = self._read(key)
                    if current["status"] == "pausing":
                        self._pause_run(current)
                        current.update(status="paused", timeout=0)
                        self._save(current)
                return
            if row["status"] != "running":
                return
            stage = row["stage"]
            pid = row["project_id"]
            cfg = row["settings"]
            agent = self.agent()
            budget = MODEL_TIMEOUT_SECONDS if agent else 0
            event = lambda title, sec=0: self._event(key, title, timeout=sec)
            forward = lambda following, **fields: self._update(key, stage=following, **fields)
            req = None
            if stage in ("groups", "race"):
                req = build_snapshot(row["markdown"], "REQ-" + key[:8], row["phase"])
            if stage == "groups":
                event("主理人设计有差异的讨论路线", budget)
                groups = group_profiles(req, cfg, agent)
                event(f"已确定 {len(groups)} 条讨论路线")
                forward("race", groups=groups)
            elif stage == "race":
                drafts = self._race(row, req, agent)
                if drafts is None:
                    continue
                with self.review_lock, self.db.tx():
                    if self._read(key)["status"] != "running":
                        continue
                    project = self.workspace.reviews.create(dict(requirement=req, drafts=drafts))
                    forward("evaluate", project_id=project["id"])
            elif stage == "evaluate":
                event("开始独立评审各组的可行性、价值和成本", budget)
                with self.review_lock:
                    self.workspace.reviews.change(pid, "evaluate", {}, progress=event, actor="steward")
                    forward("merge")
            elif stage == "merge":
                event("主理人比较方案并整合取舍", budget)
                with self.review_lock:
                    review = self.workspace.reviews.snapshot(self.workspace.reviews.get(pid))
                    payload = {"selection":"merge", "expected_version":review["latest_version"]}
                    if cfg.get("discussion_mode") == "poker":
                        with self.db._lock:
                            notes = self._read(key).get("discussion", {}).get("notes", [])
                        payload["poker_suggestions"] = [note["text"] for note in notes[-16:]]
                    merged = self.workspace.reviews.change(pid, "propose", payload, progress=event, actor="steward")
                    if cfg.get("discussion_mode") == "poker":
                        self.discussions.initialize(key, merged, agent)
                    else:
                        forward("decisions")
            elif stage == "discussion":
                self.discussions.run(row, agent)
            elif stage == "decisions":
                event("主理人处理开放项，形成可执行的原型规则", budget)
                with self.review_lock:
                    review = self.workspace.reviews.snapshot(self.workspace.reviews.get(pid))
                guidance = cfg["guidance"]
                rounds = (row.get("discussion") or {}).get("rounds", [])
                if rounds:
                    pending_ids = {i["id"] for i in review["specification"]["open_items"] if i["resolution"] is None}
                    for result in rounds[-1]["results"]:
                        if result["id"] in pending_ids:
                            guidance += "\n" + result["id"] + " 各组公开依据：" + "；".join(
                                v["group_id"] + "组支持" + str(v["option_id"]) + "，" + v["reason"] for v in result["votes"])
                payload = resolve_spec(review, agent, guidance)
                with self.review_lock:
                    if any(o["resolution"] is None for o in review["specification"]["open_items"]):
                        review = self.workspace.reviews.change(pid, "save", payload, actor="steward")
                spec = review["specification"]
                forward("confirm", summary=self._summary(spec))
            elif stage == "confirm":
                if self._gate(row, "spec"):
                    return
                event("规格已整理，主理人发布确认版")
                with self.review_lock:
                    review = self.workspace.reviews.snapshot(self.workspace.reviews.get(pid))
                    if review["specification"]["status"] != "confirmed":
                        self.workspace.reviews.change(pid, "confirm", {
                            "expected_version":review["latest_version"]}, actor="steward")
                    forward("plan")
            elif stage == "plan":
                event("生成任务、连接依赖并计算排期")
                self._prepare_plan(key, pid, cfg, agent)
                if self._current_status(key) == "running":
                    forward("start")
            elif stage == "start":
                if self._gate(row, "plan"):
                    return
                event("按依赖和并发上限自动派发任务")
                with self.review_lock, self.db.tx():
                    plan = self.workspace.plans.latest(pid)["plan"]
                    if plan["base_commit"] and not agent:
                        raise InvalidState("任务清单已保存。请先配置模型 API，再继续开工，避免启动空的真实执行。")
                    run = self.db.create_run(pid, plan["id"], plan["version"],
                                             "manual" if row.get("manual_debug") else "auto")
                    forward("develop", run_id=run["id"])
            elif stage == "develop":
                if self._development(row, agent):
                    forward("delivery")
                elif self._stalled(row):
                    raise InvalidState(
                        "开发运行长时间没有任何进展（没有任务在执行，也没有任务可派发）。"
                        "已停止等待，避免一直空转。可以告诉我要改哪里，或直接重试。",
                        failure_code="DEVELOP_STALLED")
                else:
                    sleep(.6)
            elif stage == "delivery":
                if self._gate(row, "delivery"):
                    return
                event("整理最终交付清单")
                with self.review_lock, self.db._lock:
                    data = self.workspace.project(pid)
                    target = data["target"]
                    if target["path"]:
                        if requires_windows_exe(data["review"]["requirement"]) and row.get("windows_build_signature"):
                            run = data["run"]
                            readme = next((artifact for task in run["tasks"].values()
                                           for artifact in task["artifacts"] if artifact["status"] == "approved"
                                           and "README.md" in artifact["changed_paths"]), None)
                            verifier = self.db.verifier_for(pid)
                            if readme and verifier:
                                directory = Path(target["path"]) / self.workspace.delivery.delivery_name(pid)
                                if directory.is_symlink() or directory.resolve().parent != Path(target["path"]).resolve():
                                    raise InvalidState("交付目录不能指向其他位置。")
                                file = directory / "README.md"
                                if file.is_symlink():
                                    raise InvalidState("交付 README 不能是符号链接。")
                                file.write_text(verifier._git("show", readme["commit_sha"] + ":README.md"), encoding="utf-8")
                        try:
                            artifact = self.workspace.delivery.export(data, require_delivery_evidence=True,
                                                                      expected_commit=row.get("windows_build_commit"))
                        except InvalidState as error:
                            details = error.details
                            if details.get("failure_code") == "DELIVERY_EVIDENCE_INVALID" and data["run"]:
                                run = data["run"]
                                tasks = self.db.plan_tasks(pid, run["plan_ref"]["id"], run["plan_ref"]["version"])
                                paths = set(details["paths"])
                                owners = [task["id"] for task in tasks
                                          if any(Path(output["path"] or "").name in paths for output in task["outputs"])]
                                if not owners and details["responsible_stage"] == "verification":
                                    owners = [task["id"] for task in tasks if task["phase"] == "verification"]
                                details["responsible_task_ids"] = owners
                                if owners:
                                    error.message += " 对应任务：" + "、".join(owners) + "。"
                            raise
                    else:
                        if self.workspace.delivery.windows_delivery_names(data["review"]["requirement"]["markdown"]):
                            raise InvalidState("交付未完成，请先选择 EXE 的交付位置。",
                                               failure_code="DELIVERY_TARGET_MISSING")
                        artifact = None
                    if artifact and target["repo"] and data["run"]:
                        run = data["run"]
                        planned = self.db.get_plan(pid,run["plan_ref"]["id"],run["plan_ref"]["version"])["plan"]
                        integrators = [t["id"] for t in planned["tasks"]
                                       if t["phase"] in ("integration", "verification", "documentation")]
                        for id_ in reversed(integrators):
                            commit = next((a for a in run["tasks"][id_]["artifacts"] if a["kind"]=="git_commit"
                                           and a["status"]=="approved"),None)
                            if commit:
                                artifact.update(git_commit=commit["commit_sha"],
                                    git_branch=f"attempt/{run['id']}/{commit['attempt_id']}")
                                break
                self._update(key, delivery=artifact, target=target, status="completed", timeout=0)
                mode = "真实代码保存在目标 Git 仓库的任务分支。" if target["repo"] else "本轮为模拟执行，没有生成真实源代码。"
                self._message(key, "steward", "本轮已经交付。"+mode+" 可以告诉我要改哪里，我会创建下一轮。")
                return

    def _race_progress(self, key, group_id, status, step, timeout=0, draft=None):
        with self.db.tx():
            row = self._read(key)
            trail = row.setdefault("race_progress", {})
            trail[group_id] = dict(status=status, step=step, since=time(), timeout=timeout)
            if draft is not None:
                row["drafts"][group_id] = draft
            self._save(row)
            self._event(key, step, timeout=timeout)

    def _race(self, row, requirement, agent):
        key = row["id"]
        pending = iter(group for group in row["groups"] if group["id"] not in row["drafts"])
        limit = row["settings"].get("race_parallel", DEFAULT_RACE_PARALLEL)
        active, failures, invalid_drafts = {}, {}, {}
        exhausted = False

        def from_group(group):
            kwargs = {"agent": agent} if agent else {}
            id_ = group["id"]
            if row["settings"].get("discussion_mode") == "poker":
                self.discussions.material(key, id_, None, None, reset=True)
                kwargs["publish"] = lambda kind, artifact: self.discussions.material(key, id_, kind, artifact)
            return run_group(deepcopy(requirement), id_, prompt=group["prompt"], repair_draft=bool(agent), **kwargs,
                progress=lambda label, seconds=0: self._race_progress(key, id_, "running", label, seconds))["draft"]

        with ThreadPoolExecutor(max_workers=limit, thread_name_prefix="steward-race") as pool:
            while True:
                while len(active) < limit and not exhausted:
                    with self.db.tx():
                        if self._read(key)["status"] != "running":
                            break
                        group = next(pending, None)
                        if not group:
                            exhausted = True
                            break
                        id_ = group["id"]
                        self._race_progress(key, id_, "running", id_+" 组开始出案")
                        active[pool.submit(copy_context().run, from_group, group)] = id_
                if not active:
                    break
                done, _ = wait(active, timeout=.2, return_when=FIRST_COMPLETED)
                for future in done:
                    id_ = active.pop(future)
                    try:
                        draft = future.result()
                    except AgentConfigurationError:
                        raise
                    except DraftValidationError as err:
                        invalid_drafts[id_] = str(err)[:650]
                        self._race_progress(key, id_, "failed", id_+" 组："+invalid_drafts[id_])
                    except (AgentError, DomainError, TypeError, ValueError) as err:
                        message = getattr(err, "message", str(err))[:400]
                        failures[id_] = message
                        self._race_progress(key, id_, "failed", id_+" 组："+message)
                    except Exception:
                        logging.exception("Unable to generate draft for group %s", id_)
                        failures[id_] = "执行遇到内部错误"
                        self._race_progress(key, id_, "failed", id_+" 组执行遇到内部错误")
                    else:
                        self._race_progress(key, id_, "done", id_+" 组已交案", draft=draft)
        if self._current_status(key) != "running":
            return None
        if invalid_drafts:
            detail = "；".join(f"{group} 组：{error}" for group, error in sorted(invalid_drafts.items()))
            raise InvalidState("草案定向修复后仍未通过：" + detail,
                               failure_code="DRAFT_VALIDATION_FAILED", groups=invalid_drafts)
        if failures:
            detail = "；".join(id_+" 组："+failures[id_] for id_ in sorted(failures))
            raise AgentError(detail+"。重试只会处理未交案的小组。")
        with self.db._lock:
            record = self._read(key)
            return [record["drafts"][group["id"]] for group in record["groups"]]

    def _summary(self, spec):
        return dict(version=spec["version"], markdown=spec["markdown"],
                    decisions=[dict(scope=d["scope"], choice=d["choice"], reason=d["reason"]) for d in spec["decisions"]])

    def _current_status(self, key):
        with self.db._lock:
            return self._read(key)["status"]

    def _project_guidance(self, key, project_id, role, text, stage):
        guidance = self.workspace.execution_context(project_id, role, text, stage)
        refs = context_refs(guidance)
        labels = [f"{item['id']}@v{item['version']}" for item in refs["experiences"]]
        if refs["profile"]:
            item = refs["profile"]
            labels.insert(0, f"{item['id']}@v{item['version']} {item['name']}")
        if labels:
            self._event(key, f"{'评审' if stage == 'review' else '规划'}使用项目档案或经验", "、".join(labels))
        return guidance

    @staticmethod
    def _font_bundle_problem(assets):
        if not assets:
            return "缺少 assets/fonts 下的字体与许可证"
        if not any(asset.get("kind") == "license" for asset in assets):
            return "缺少有效的字体许可证（LICENSE/LICENSE.txt/COPYING）"
        fonts = [asset for asset in assets if asset.get("kind") == "font"]
        if not fonts:
            return "缺少 TTF/OTF/TTC 字体文件"
        if not any(asset.get("cjk") for asset in fonts):
            return "字体缺少常用中文字形覆盖"
        return ""

    def _plan_baseline(self, key, pid, cfg, target, review):
        """Validate baseline font assets and bind the plan to the commit that contains them."""
        spec = review["specification"]
        font_ids = bundled_font_decisions(spec["decisions"])
        verifier = self.db.verifier_for(pid) if target["repo"] else None
        head = verifier.head() if verifier else ""
        font_assets = []
        if font_ids:
            if not verifier:
                if cfg["mode"] == "mock":
                    self._event(key, "模拟模式跳过真实字体基线检查", "绑定真实 Git 仓库后再校验字体资源。")
                else:
                    raise InvalidState("确认规格要求随项目交付中文字体，但当前没有绑定 Git 仓库。"
                                       "请先绑定仓库并提交字体与许可证，或回到方案确认环节调整字体交付方式。",
                                       failure_code="REQUIRED_FONT_BASELINE_NO_REPO", decision_ids=font_ids)
            elif not head:
                raise InvalidState("确认规格要求随项目交付中文字体，但仓库还没有任何提交。"
                                   "请先提交字体与许可证，再重试。",
                                   failure_code="REQUIRED_FONT_ASSETS_MISSING", decision_ids=font_ids)
            else:
                font_assets = verifier.bundled_fonts(head)
                problem = self._font_bundle_problem(font_assets)
                if problem:
                    raise InvalidState(
                        f"确认规格要求随项目交付中文字体。当前 Git 基线 {head[:8]} {problem}。"
                        "请把有权分发的中文 TTF/OTF/TTC 与许可证（LICENSE、LICENSE.txt 等）提交到 "
                        "assets/fonts，或点「改为系统字体（保留当前方案）」调整字体交付方式，再继续编排。",
                        failure_code="REQUIRED_FONT_ASSETS_MISSING", decision_ids=font_ids,
                        baseline=head, assets=[asset["path"] for asset in font_assets])
        with self.db.tx():
            plan = self.workspace.plans.generate(review, spec["version"])["plan"]
            if font_ids and verifier and head and plan["base_commit"] != head:
                others = []
                if plan["base_commit"]:
                    try:
                        others = [path for path in verifier.changed_paths(head, plan["base_commit"])
                                  if not path.startswith("assets/fonts/")]
                    except Exception:
                        others = []
                plan = self.db.create_plan(pid, plan["spec_ref"], head, plan["max_parallel"],
                                           plan["tasks"], plan_id=plan["id"])
                self._event(key, f"字体已进入基线，计划基线更新到 {head[:8]}",
                            ("同时包含其他改动：" + "、".join(others[:6])) if others else "基线仅包含字体资源")
        return font_assets, plan

    def _open_spec_edit(self, key, project_id):
        with self.review_lock, self.db.tx():
            row = self._read(key)
            if not project_id or row["project_id"] != project_id:
                raise InvalidState("当前对话与所选项目不一致。请重新选择项目。")
            if row["stage"] not in ("confirm", "plan", "start", "delivery") or row["status"] not in ("gate", "paused", "failed", "completed"):
                raise InvalidState("请在方案确认、编排或交付检查点打开编辑。")
            project = self.workspace.project(project_id)
            if project["run"] and project["run"]["state"] == "active":
                raise InvalidState("当前项目仍有开发运行，请先结束该运行。")
            spec = project["review"]["specification"]
            if not spec:
                raise InvalidState("当前项目还没有综合方案。")
            if spec["status"] == "confirmed":
                self.workspace.reviews.change(project_id, "save", {**spec, "expected_version":spec["version"]})
            if "spec" not in row["settings"]["gates"]:
                row["settings"]["gates"].append("spec")
            row.update(stage="confirm", status="gate", gate="spec", accepted=[], error=None, failure=None,
                       run_id=None, delivery=None, plan_checkpoint=None, summary=None, timeout=0,
                       activity="等待你编辑并确认新版方案")
            self._save(row)
        return self.public(key)

    def _switch_to_system_fonts(self, key):
        """Rewrite bundled-font decisions to system fonts and replan without restarting the race."""
        with self.review_lock, self.db.tx():
            row = self._read(key)
            if row["status"] != "failed" or row["stage"] != "plan":
                raise InvalidState("只有任务分解失败时才能改为系统字体。")
            pid = row["project_id"]
            if not pid:
                raise InvalidState("这一轮还没有关联项目，不能修改字体交付方式。")
            review = self.workspace.reviews.snapshot(self.workspace.reviews.get(pid))
            spec = review["specification"]
            if not spec or spec["status"] != "confirmed":
                raise InvalidState("当前没有可修改的确认版方案。")
            decisions, changed = system_font_decisions(spec["decisions"])
            if not changed:
                raise InvalidState("当前方案没有随包字体决策，可直接重试。")
            content = dict(
                markdown=render_spec_markdown(review["requirement"], decisions, spec["open_items"],
                                               spec.get("notes_markdown", "")),
                decisions=decisions,
                open_items=deepcopy(spec["open_items"]),
                notes_markdown=spec.get("notes_markdown", ""),
                expected_version=spec["version"])
            saved = self.workspace.reviews.change(pid, "save", content, actor="steward")
            new_spec = saved["specification"]
            if new_spec["status"] != "confirmed":
                self.workspace.reviews.change(pid, "confirm",
                                              {"expected_version": new_spec["version"]}, actor="steward")
            row.update(stage="plan", status="running", gate=None, error=None, failure=None,
                       plan_checkpoint=None, summary=None, timeout=0,
                       activity="已改为系统字体，重新编排")
            self._save(row)
        self._message(key, "steward", "已把字体交付改为系统字体，并生成新的方案版本。正在重新编排。")
        self._spawn(key)
        return self.public(key)

    def _prepare_plan(self, key, pid, cfg, agent):
        with self.review_lock:
            with self.db.tx():
                data = self.workspace.project(pid)
                review = data["review"]
                issue = profile_support_issue(review["requirement"])
                if issue:
                    raise InvalidState(issue, failure_code="PROJECT_PROFILE_UNSUPPORTED")
                if project_profile(review["requirement"]) == "desktop":
                    issue = desktop_toolkit_conflict(review["specification"]["decisions"])
                    if issue:
                        raise InvalidState(issue, failure_code="DESKTOP_TOOLKIT_CONFLICT")
                target = data["target"]
                real = cfg["mode"] != "mock" and bool(agent or target["repo"])
                if cfg["mode"] == "real" and not real:
                    raise InvalidState("你选择了真实开发，请配置模型 API，然后对主理人说「重试」。")
                if (not target["path"] and (cfg["directory"] or real)) or (
                        target["path"] and real and not target["repo"]):
                    path = cfg["directory"].strip() or target["path"] or str(self.output_root / pid[:12])
                    data = self.workspace.configure_target(pid, path, real)
                    target = data["target"]
                if not real and target["repo"]:
                    raise InvalidState("这份方案绑定了真实 Git 仓库；要模拟时请从对话新建一轮。")
            font_assets, plan = self._plan_baseline(key, pid, cfg, target, review)
        if target.get("takeover"):
            self._event(key, "读取接手版本，在隔离环境检查原有测试")
            self.workspace.delivery.measure_baseline(pid, target)
        requirements = review["requirement"]["items"]
        modules = fallback_modules(requirements)
        spec_version = review["specification"]["version"]
        with self.db._lock:
            checkpoint = self._read(key).get("plan_checkpoint")
        if checkpoint and checkpoint["spec_version"] != spec_version:
            checkpoint = None
        profile = project_profile(review["requirement"])
        requirements_text = "\n".join(r["text"] for r in requirements)
        proposed_tasks = None
        if agent and not checkpoint and profile in ("web", "service", "generic"):
            self._event(key,"按功能划分工作包、对齐接口和文件所有权",timeout=MODEL_TIMEOUT_SECONDS)
            context = dict(profile=profile, requirements=requirements, decisions=review["specification"]["decisions"],
                guidance=cfg["guidance"], suggested=[dict(slug=m["slug"],scope=m["scope"]) for m in modules],
                minimum_modules=min(len(modules),4), baseline_assets=font_assets)
            if target.get("takeover"):
                baseline = target["takeover"]
                context["existing_project"] = dict(commit=baseline["commit"], tests=baseline["test_files"][:80],
                    files=baseline.get("source_paths", []), baseline_status=baseline["test_status"],
                    instruction="保留现有接口与数据行为，为变更模块指定应复跑的既有测试，明确测试尚未实跑的部分。")
            context["project_guidance"] = self._project_guidance(key, pid, "plan", requirements_text, "execution")
            try:
                proposed = agent("steward_plan", context)
                validated = validate_modules(proposed.get("modules"),requirements,min(len(modules),4))
                proposed_tasks = team_tasks(review, validated)
            except (AgentError, TypeError, ValueError, AttributeError) as exc:
                self._event(key, "模型拆分未通过结构检查，生成备用工作包", str(exc)[:600])
        tasks = checkpoint["tasks"] if checkpoint else proposed_tasks or team_tasks(review,modules)
        parallel = cfg["parallel"] or min(3, sum(t["phase"] == "development" for t in tasks))
        if checkpoint and checkpoint.get("require_change") and not (agent and target["repo"]):
            raise InvalidState("自动重编排需要可用的规划模型和项目仓库，已保留实跑诊断与计划草稿。",
                               failure_code="REPLAN_MODEL_UNAVAILABLE")
        if agent and target["repo"]:
            review_input = dict(task={"title": "开工前复核任务编排",
                                      "completion_condition": f"逐条核对 {profile} 项目的业务入口、真实依赖和交付目标。"
                                                              "检查每项用户需求是否有责任模块和可执行的验收路径。"},
                                requirements=requirements, decisions=review["specification"]["decisions"],
                                baseline_assets=font_assets)
            if target.get("takeover"):
                baseline = target["takeover"]
                review_input["existing_project"] = dict(commit=baseline["commit"], tests=baseline["test_files"][:80],
                    files=baseline.get("source_paths", []), baseline_status=baseline["test_status"],
                    instruction="检查本次任务是否覆盖受影响的既有行为。基线文件清单不能证明测试已通过。")
            review_input["project_guidance"] = self._project_guidance(key, pid, "review", requirements_text, "review")
            feedback = checkpoint.get("feedback", "") if checkpoint else ""
            repair_error = ""
            require_change = bool(checkpoint and checkpoint.get("require_change"))
            for round_ in range(4):
                if self._current_status(key) != "running":
                    return
                self._update(key, plan_checkpoint=dict(spec_version=spec_version, tasks=tasks, feedback=feedback,
                                                       require_change=require_change))
                if feedback:
                    self._event(key, f"按退回意见修复已有任务 · 第 {round_+1} 次", feedback, MODEL_TIMEOUT_SECONDS)
                    guidance = self._project_guidance(key, pid, "plan", requirements_text + "\n" + feedback, "execution")
                    correction = agent("steward_plan_repair", dict(review_input, tasks=tasks, review_feedback=feedback,
                                                                  previous_repair_error=repair_error,
                                                                  project_guidance=guidance))
                    try:
                        repaired = repair_tasks(tasks, correction)
                        if require_change and repaired == tasks:
                            raise ValueError("重复故障需要调整完成条件或实际依赖")
                    except ValueError as exc:
                        repair_error = str(exc)[:500]
                        continue
                    tasks = repaired
                    repair_error = ""
                    require_change = False
                    self._update(key, plan_checkpoint=dict(spec_version=spec_version, tasks=tasks, feedback=""))
                self._event(key, "复核任务覆盖、接口责任与验收依赖", timeout=MODEL_TIMEOUT_SECONDS)
                verdict = agent("steward_review", dict(review_input, tasks=tasks))
                if not isinstance(verdict, dict) or type(verdict.get("approved")) is not bool:
                    feedback = ""
                    reason = "模型连续未提供有效的复核结论"
                    continue
                reason = str(verdict.get("reason") or "没有说明理由")[:1200]
                if verdict["approved"]:
                    self._event(key, "计划复核通过", reason)
                    break
                if verdict.get("return_to") == "specification":
                    with self.review_lock, self.db.tx():
                        current = self._read(key)
                        if current["status"] != "running":
                            return
                        spec = self.workspace.project(pid)["review"]["specification"]
                        if spec["version"] != spec_version:
                            raise InvalidState("方案在复核期间已变更，请按新版本重新编排。")
                        if spec["status"] == "confirmed":
                            self.workspace.reviews.change(pid, "save", {**spec, "expected_version": spec_version},
                                                          actor="steward")
                        current.update(stage="confirm", status="gate", gate="spec", plan_checkpoint=None,
                                       accepted=[], timeout=0, activity="方案需要取舍，等待确认修改")
                        self._save(current)
                        self._event(key, "编排复核已退回方案", reason)
                        self._message(key, "steward", f"编排时发现方案需要取舍：{reason}。请在方案页调整后确认，我会接着编排。")
                    return
                feedback = reason
                self._event(key, "计划被退回，自动修复相关任务", feedback)
            else:
                # 复核四轮仍未通过时，原本直接抛错，整个项目停在 plan 阶段
                # 再也推不动。小模型的复核意见经常提出「换成 asyncio 服务」
                # 这类超出需求范围的重构要求，按它改反而越改越远。
                # 这里退回到内置的确定性工作包，让流程能继续走完，
                # 并把复核意见留在事件流里，人能看到为什么退回来。
                self._update(key, plan_checkpoint=dict(spec_version=spec_version, tasks=tasks, feedback=feedback,
                                                       require_change=require_change))
                if require_change:
                    # 因重复故障触发的重编排必须真的换一套任务，退回内置
                    # 工作包只会重复刚才失败的那套，所以这种情况仍然停下。
                    detail = (f"自动修复仍有问题：{repair_error}。最近的复核意见：{feedback}"
                              if repair_error else feedback or reason)
                    raise InvalidState(f"计划复核达到上限，已保留最新草稿：{detail}") 
                self._event(key, "计划复核未达成一致，改用内置工作包继续",
                            (feedback or reason)[:900])
                tasks = team_tasks(review, modules)
        if self._current_status(key) != "running":
            return
        with self.review_lock:
            saved = self.workspace.plans.save(review,plan["version"],tasks,parallel)
            plan = saved["plan"]
        self._event(key,"计划已发布：技术交接 → 功能开发 → 集成 → 验收 → 交付")
        self._update(key, target=target, plan_checkpoint=None, summary={**self._summary(review["specification"]),
            "tasks": [dict(id=t["id"], title=t["title"], depends_on=t["depends_on"],
                           estimate_seconds=t["estimate_seconds"],outputs=[a["path"] for a in t["outputs"]])
                      for t in plan["tasks"]],
            "mode":"real" if plan["base_commit"] else "mock", "plan_version":plan["version"]})

    def _stalled(self, row):
        """判断开发阶段是否已经原地打转。

        原来 develop 分支只是 `sleep(.6)` 然后重来一遍：如果运行里既没有可推进的任务，
        也没有失败任务可重试（例如任务全被置成 done 但运行没结束），这个分支就会
        永远空转，界面看起来「一直在跑」，实际什么都不会发生。
        这里按运行修订号记录最后一次有进展的时间，超过阈值就判定卡死。

        注意：worker 续租租约只更新 attempts.lease_until，不会提升 run.revision，
        所以只要有任务还处在 running（正在跑模型或构建 EXE），就不能算卡死。
        """
        try:
            run = self.workspace.run(row["project_id"], row["run_id"])
        except (NotFound, InvalidState):
            return False
        if any(task["state"] == "running" for task in run["tasks"].values()):
            # 有任务在执行就持续把计时器往后推：worker 续租不会提升 revision，
            # 长任务（例如构建 EXE）不该被误判成卡死；真挂住的由租约到期回收。
            with self.db.tx():
                current = self._read(row["id"])
                if current["status"] != "running" or current.get("run_id") != row["run_id"]:
                    return False
                current["develop_progress"] = {"revision": ["running"], "since": time()}
                self._save(current)
            return False
        revision = run["revision"]
        with self.db.tx():
            current = self._read(row["id"])
            if current["status"] != "running" or current.get("run_id") != row["run_id"]:
                return False
            mark = current.get("develop_progress") or {}
            if mark.get("revision") != revision or "since" not in mark:
                current["develop_progress"] = {"revision": revision, "since": time()}
                self._save(current)
                return False
            since = mark["since"]
        return time() - since >= DEVELOP_STALL_SECONDS

    def _development(self, row, agent):
        key, pid, rid = row["id"], row["project_id"], row["run_id"]
        with self.db._lock:
            run = self.workspace.run(pid, rid)
            plan = self.db.get_plan(pid, run["plan_ref"]["id"], run["plan_ref"]["version"])["plan"]
        if (is_windows_desktop({"markdown": row["markdown"]})
                and not any("desktop_main.py" in task["write_paths"] for task in plan["tasks"])):
            raise InvalidState("当前运行仍绑定旧版 Web 计划。请按桌面模板重新编排后再构建 EXE。",
                               failure_code="DESKTOP_REPLAN_REQUIRED")
        verification_ids = {task["id"] for task in plan["tasks"] if task["phase"] == "verification"}
        phase_of = {task["id"]: task["phase"] for task in plan["tasks"]}
        if run["state"] == "completed":
            return True
        if run["state"] != "active":
            raise InvalidState("开发运行已结束，可在对话中发起新一轮。")
        if plan.get("spec_ref") and project_profile({"markdown": row["markdown"]}) == "desktop":
            with self.db._lock:
                decisions = [dict(item) for item in self.db.db.execute(
                    "SELECT id,choice FROM spec_decisions WHERE project_id=? AND spec_version=?",
                    (pid, plan["spec_ref"]["version"]))]
            issue = desktop_toolkit_conflict(decisions)
            if issue:
                raise InvalidState(issue, failure_code="DESKTOP_TOOLKIT_CONFLICT")
        if (row.get("summary") or {}).get("mode") == "real" and not agent:
            raise InvalidState("真实开发已暂停。配置模型 API 后，可以从当前开发任务继续。")
        if run["dispatch"] == "paused" and run["mode"] != "manual":
            with self.db.tx():
                self.db.set_dispatch(rid, False)
        can_advance = any(task["state"] in ("ready", "running", "review") for task in run["tasks"].values())
        environment_failures = []
        stalled_repairs = []
        for task in run["tasks"].values():
            if self._current_status(key) != "running":
                return False
            id_ = task["task_id"]
            if task["state"] == "failed":
                if run["mode"] == "manual":
                    continue
                detail = self._failure_reason(rid,id_,task) or "没有记录详细失败原因"
                details = self._attempt_error_details(task)
                attempt = (task["attempts"] or [{}])[-1]
                if (plan.get("base_commit") and not details.get("environment_blocked") and not details.get("transport_interrupted")
                        and self.db.repeated_repair(rid, id_).get("consecutive_failures", 0) >= 3):
                    stalled_repairs.append({"task_id": id_, "attempt_id": attempt.get("id"), "diagnostic": detail})
                    continue
                upstream_path = details.get("upstream_repair_path")
                if upstream_path:
                    definitions = {item["id"]: item for item in plan["tasks"]}
                    owner = next((item["id"] for item in plan["tasks"] if item["id"] != id_
                                  and upstream_path in item["write_paths"]
                                  and run["tasks"][item["id"]]["state"] == "done"
                                  and id_ in self.db._descendants(definitions, item["id"])), None)
                    if owner is None:
                        raise InvalidState(f"{id_} 无法定位 {upstream_path} 的上游责任任务：{detail}")
                    with self.db.tx():
                        if self._current_status(key) != "running":
                            return False
                        if any(run["tasks"][child]["state"] == "running"
                               for child in self.db._descendants(definitions, owner)):
                            return False
                        if id_ in verification_ids:
                            self.db.return_from_verification(rid, id_, owner, detail, "steward")
                        elif phase_of.get(id_) == "integration":
                            self.db.return_from_integration(rid, id_, owner, detail)
                        else:
                            # 开发任务的预检同样可能把缺陷指向更早的任务；
                            # 交给集成返工会被阶段校验挡下并让整个作业停下。
                            self.db.return_from_development(rid, id_, owner, detail)
                        self._event(key, f"{owner} 自动返工 · {id_} 预检未通过", detail)
                    return False
                if details.get("environment_blocked") is True:
                    environment_failures.append(f"{id_}：{detail}")
                    continue
                retries = row["retries"]
                used = retries.get(id_, 0)
                # 只统计「现在还没做成」的任务。已经 done 的任务此前失败过几次
                # 与当前是不是在原地打转无关；把它们的历史一起累加，会让几个
                # 各自都还没到上限的任务合起来撞线，把还有希望的作业提前停掉。
                total = sum(count for task_id, count in retries.items()
                            if run["tasks"].get(task_id, {}).get("state") != "done")
                if used >= MAX_TASK_RETRIES or total >= MAX_ROUND_RETRIES:
                    # 同一个任务反复失败时，继续自动重试永远不会有新结果；
                    # 这里必须停下并给出可操作的说明，而不是继续空转。
                    reason = (f"{id_} 已自动重试 {used} 次仍未成功（本轮累计 {total} 次），"
                              f"已停止自动重试以免无限循环。最后一次失败：{detail}")
                    raise InvalidState(reason[:650], failure_code="RETRY_LIMIT_REACHED", task_id=id_)
                with self.db.tx():
                    if self._current_status(key) != "running":
                        return False
                    self.db.retry(rid, id_)
                    retries[id_] = used + 1
                    if id_ in verification_ids:
                        self._update(key, retries=retries,
                                     accepted=[gate for gate in row["accepted"] if gate != "verification"])
                    else:
                        self._update(key, retries=retries)
                can_advance = True
                self._event(key, f"{id_} 失败，自动重试 · 第 {retries[id_]} 次", detail)
            elif task["state"] == "review":
                acceptance = id_ in verification_ids
                real_acceptance = acceptance and bool(plan["base_commit"])
                if acceptance and not real_acceptance and self._gate(row, "verification"):
                    return False
                if run["mode"] != "manual":
                    drafts = [a for a in task["artifacts"] if a["status"] == "draft"]
                    signature = [[a["attempt_id"], a["output_id"], a["version"]] for a in drafts]
                    packaging = real_acceptance and requires_windows_exe({"markdown": row["markdown"]})
                    if packaging and row.get("windows_build_signature") != signature:
                        self._build_desktop_candidate(row, drafts, signature, verification_id=id_)
                    elif not real_acceptance or row.get("verification_reviews", {}).get(id_) != signature:
                        self._review_task(row, task, agent, require_evidence=real_acceptance)
                    else:
                        versions = {a["output_id"]: a["version"] for a in drafts}
                        with self.db.tx():
                            current = self._read(key)
                            if current["status"] != "running" or current.get("run_id") != rid:
                                return False
                            checks = self.db.validation_checks(rid, id_, versions)
                            executed = [c["check_id"] for c in checks if c["status"] == "passed"
                                        and c["kind"] == "unit_tests" and c.get("exit_code") == 0]
                            if packaging:
                                executed.append("EXE 构建与启动测试")
                            if not executed or "verification" in current["settings"]["gates"]:
                                # 没有开启人工确认时，"缺实跑证据"是确定性失败：等下去只会
                                # 一直停在 review 上，界面显示运行中但永远不会结束。
                                if not executed:
                                    raise InvalidState(
                                        f"{id_} 缺少可核对的实跑记录，无法自动验收。"
                                        f"请配置本文档第 3 节所述测试环境后重试。",
                                        failure_code="VALIDATION_EVIDENCE_MISSING", task_id=id_)
                                if current.get("manual_verification") != id_:
                                    self._update(key, manual_verification=id_)
                                    self._event(key, f"{id_} 等待人工验收", "已开启人工确认。")
                            else:
                                self.db.review(rid, id_, "approve", versions,
                                               note="已核对当前版本的实跑记录：" + "、".join(executed), actor_id="steward")
                                self._update(key, manual_verification=None)
                                self._event(key, f"{id_} 自动验收通过", "、".join(executed))
        if can_advance:
            return False
        if stalled_repairs:
            self._replan_after_repair(row, plan, stalled_repairs)
            return False
        if environment_failures:
            raise InvalidState("；".join(environment_failures)[:650])
        if any(task["missing_input_ids"] for task in run["tasks"].values()):
            raise InvalidState("当前计划仍绑定未解决的问题，请让主理人重新生成方案。")
        return False

    def _replan_after_repair(self, row, plan, failures):
        key, rid = row["id"], row["run_id"]
        if row.get("replan_count", 0) >= MAX_REPLAN_RETRIES:
            # 反复重新编排仍复现同一故障，说明靠换任务切分解决不了。
            raise InvalidState(
                f"已自动重新编排 {row.get('replan_count', 0)} 次，仍未通过实跑验证，"
                f"已停止自动重编以免无限循环。请调整需求或在对话中重新拆分任务。",
                failure_code="REPLAN_LIMIT_REACHED")
        evidence = "\n".join(f"{item['task_id']} ({item['attempt_id'] or rid})：{item['diagnostic']}"
                             for item in failures)
        feedback = ("定向修复后仍复现同一故障。按以下实跑证据调整责任任务的完成条件和依赖，"
                    "把复现检查放在依赖该产物的任务之前，并说明如何验证根因已解决。\n" + evidence)[:1400]
        with self.review_lock, self.db.tx():
            current = self._read(key)
            if current["status"] != "running" or current["run_id"] != rid:
                return
            latest = self.db.snapshot(rid)
            if latest["state"] != "active" or any(
                    task["state"] in ("ready", "running", "review") for task in latest["tasks"].values()):
                return
            self.db.stop_run(rid)
            self._update(key, stage="plan", run_id=None, retries={}, verification_reviews={},
                         review_returns={}, windows_repair_count=0, stage_retries={},
                         windows_build_signature=None, windows_build_commit=None,
                         manual_verification=None, delivery=None, error=None, failure=None,
                         replan_count=current.get("replan_count", 0) + 1,
                         accepted=[gate for gate in current["accepted"] if gate == "spec"],
                         plan_checkpoint=dict(spec_version=plan["spec_ref"]["version"],
                                              tasks=plan["tasks"], feedback=feedback,
                                              require_change=True))
            self._event(key, "定向修复仍复现同一故障，主理人自动重新编排", feedback)

    def _build_desktop_candidate(self, row, drafts, signature, *, verification_id=None):
        requirement = {"markdown": row["markdown"]}
        if not requires_windows_exe(requirement):
            return
        names = self.workspace.delivery.windows_delivery_names(row["markdown"])
        if len(names) != 1:
            raise InvalidState("自动构建需要一个明确的 Windows EXE 文件名。")
        commit = next((draft["commit_sha"] for draft in drafts
                       if draft["kind"] == "git_commit" and draft["commit_sha"]), None)
        target = self.workspace.delivery.target(row["project_id"])
        if not commit or not target["repo"] or not target["path"]:
            raise InvalidState("自动构建缺少已审查的源码提交或交付目录。")
        directory = Path(target["path"]) / self.workspace.delivery.delivery_name(row["project_id"])
        if directory.is_symlink() or directory.resolve().parent != Path(target["path"]).resolve():
            raise InvalidState("交付目录不能指向其他位置。")
        key = row["id"]
        cli = project_profile(requirement) == "cli"
        self._event(key, "正在构建 Windows EXE 并验证程序入口", timeout=1260)
        try:
            export_format = None
            if not cli and ("计算题" in row["markdown"] or "试卷" in row["markdown"]):
                export_format = "pdf" if "pdf" in row["markdown"].casefold() else "txt"
            build_result = build_commit(target["repo"], commit, directory, Path(names[0]).stem,
                                        export_format=export_format, **({"cli": True} if cli else {}))
        except (ValueError, OSError, TimeoutExpired) as error:
            if verification_id and isinstance(error, (BuildStepError, DesktopWiringError, ExportVerificationError)):
                if isinstance(error, BuildStepError):
                    paths = error.repair_paths
                else:
                    paths = [error.repair_path]
                detail = f"自动构建或实跑失败：{error}。日志目录：{directory}"
                limit_note = None
                with self.db.tx():
                    current = self._read(key)
                    if current["status"] != "running" or current["run_id"] != row["run_id"]:
                        return
                    self.workspace.runtime_memory.observe_build(row["run_id"], verification_id, commit)
                    if paths:
                        run = self.db.snapshot(row["run_id"])
                        ref = run["plan_ref"]
                        tasks = {task["id"]: task for task in
                                 self.db.plan_tasks(row["project_id"], ref["id"], ref["version"])}
                        owners = [id_ for id_, task in tasks.items()
                                  if any(path in task["write_paths"] for path in paths)
                                  and run["tasks"][id_]["state"] == "done"
                                  and verification_id in self.db._descendants(tasks, id_)]
                        owner = next((id_ for path in paths for id_ in owners
                                      if path in tasks[id_]["write_paths"]), None)
                        if owner:
                            count = current.get("windows_repair_count", 0)
                            if count >= MAX_REPAIR_RETRIES:
                                # 反复返工同一条链路说明不是偶发问题，继续循环只会空转。
                                limit_note = (f"{owner} 已被自动返工 {count} 次仍未通过构建，"
                                              f"已停止自动返工以免无限循环。最后一次失败：{detail}")
                            else:
                                count += 1
                                self.db.return_from_verification(row["run_id"], verification_id, owner,
                                                                 detail[:1950], "steward")
                                self._update(key, windows_repair_count=count)
                                self._event(key, f"{owner} 自动返工 · 第 {count} 次", detail[:1950])
                                return
                if limit_note:
                    raise InvalidState(limit_note[:650], failure_code="REPAIR_LIMIT_REACHED",
                                       directory=str(directory))
            raise InvalidState(f"Windows 构建或自测失败：{error}。日志目录：{directory}",
                               failure_code="WINDOWS_BUILD_FAILED", directory=str(directory)) from error
        with self.db.tx():
            current = self._read(key)
            if current["status"] != "running" or current["run_id"] != row["run_id"]:
                return
            if isinstance(build_result, dict):
                self.workspace.runtime_memory.observe_build(row["run_id"], verification_id, commit, build_result)
            self._update(key, windows_build_signature=signature, windows_build_commit=commit)
            self._event(key, "EXE 构建与实跑验证通过", str(directory / names[0]))

    @staticmethod
    def _attempt_error_details(task):
        raw = ((task["attempts"] or [{}])[-1]).get("error")
        try:
            error = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            return {}
        details = error.get("details") if isinstance(error, dict) else None
        return details if isinstance(details, dict) else {}

    def _failure_reason(self, run_id, task_id, task):
        attempt = (task["attempts"] or [{}])[-1]
        raw = attempt.get("error")
        if raw:
            try:
                raw = json.loads(raw) if isinstance(raw,str) else raw
                if isinstance(raw,dict) and raw.get("message"):
                    return str(raw["message"])[:500]
                if isinstance(raw,dict) and raw.get("problems"):
                    return "；".join(str(p.get("message","校验失败")) for p in raw["problems"] if isinstance(p,dict))[:500]
            except ValueError:
                pass
        with self.db._lock:
            review = self.db.db.execute(
                "SELECT note FROM review_records WHERE run_id=? AND task_id=? AND decision='reject' ORDER BY rowid DESC LIMIT 1",
                (run_id,task_id)).fetchone()
        return str(review["note"])[:500] if review else ""

    def _evidence(self, row):
        if not row["run_id"]:
            return []
        with self.db._lock:
            run = self.workspace.run(row["project_id"],row["run_id"])
            plan = self.db.get_plan(row["project_id"],run["plan_ref"]["id"],run["plan_ref"]["version"])["plan"]
            definitions = {t["id"]:t for t in plan["tasks"]}
        result = []
        for id_,task in run["tasks"].items():
            if task["state"] != "failed":
                continue
            result.append(dict(task=id_, title=definitions[id_]["title"], attempts=len(task["attempts"]),
                               reason=self._failure_reason(run["id"],id_,task)))
        return result

    def _review_task(self, row, task, agent, *, require_evidence=False):
        key, pid, rid = row["id"], row["project_id"], row["run_id"]
        id_ = task["task_id"]
        drafts = [a for a in task["artifacts"] if a["status"] == "draft"]
        if not drafts:
            return
        returns = row.setdefault("review_returns", {}).get(id_, 0)
        if returns >= MAX_REPAIR_RETRIES:
            # 同一份产物被反复退回时，再复核下去也不会有新结论。
            raise InvalidState(
                f"{id_} 已被复核退回 {returns} 次，已停止自动复核以免无限循环。"
                f"请查看最近的退回意见后调整需求，或在对话中重新拆分任务。",
                failure_code="REVIEW_RETURN_LIMIT", task_id=id_)
        self._event(key, f"主理人复核 {id_} 的产物", timeout=MODEL_TIMEOUT_SECONDS if agent else 0)
        note = "离线模拟：产物已通过编排器的结构检查。"
        verdict = "approve"
        if agent:
            with self.db._lock:
                plan_ref = self.db.snapshot(rid)["plan_ref"]
                definition = next(t for t in self.db.plan_tasks(pid, plan_ref["id"], plan_ref["version"]) if t["id"] == id_)
                verifier = self.db.verifier_for(pid)
                versions = {a["output_id"]: a["version"] for a in drafts}
                checks = self.db.validation_checks(rid, id_, versions)
            declared = task_validation(definition).get("checks", [])
            passed = {c["kind"] for c in checks if c["status"] == "passed"}
            if verifier and set(declared) - passed:
                raise InvalidState(f"{id_} 当前版本缺少必需实跑证据：" + "、".join(sorted(set(declared) - passed)),
                                   failure_code="VALIDATION_EVIDENCE_MISSING", task_id=id_)
            if require_evidence and row.get("windows_build_commit") in {a["commit_sha"] for a in drafts if a.get("commit_sha")}:
                checks.append(dict(kind="windows_package", path="acceptance.json", check_id="windows_package",
                                   status="passed", exit_code=0, commit_sha=row["windows_build_commit"],
                                   detail="工作台已在该提交构建 EXE，打包后的程序通过启动验证。"))
            summaries = []
            inspected = set()
            for item in drafts:
                commit = item.get("commit_sha")
                if commit and commit in inspected:
                    continue
                if commit:
                    inspected.add(commit)
                content = (item.get("content") or "")[:12000]
                if verifier and item.get("commit_sha"):
                    paths = [o["path"] for o in definition["outputs"] if o.get("kind") == "git_commit" and o.get("path")]
                    budget = max(400, 15500 // len(paths))
                    files = []
                    for path in paths:
                        source = verifier._git("show", commit + ":" + path)
                        excerpt = source
                        if len(source) > budget:
                            head = budget * 2 // 3
                            excerpt = (source[:head] + "\n[中间正文省略]\n" + source[-(budget-head):])
                        files.append(dict(path=path, characters=len(source), excerpt=excerpt,
                                          excerpt_is_partial=len(source)>budget))
                    summaries.append(dict(kind=item["kind"], paths=paths, files=files))
                    continue
                outputs = [o.get("path") or o["id"] for o in definition["outputs"] if o["id"] == item["output_id"]]
                summaries.append(dict(kind=item["kind"], paths=outputs, content=content))
            review_text = "\n".join([definition["title"], definition["completion_condition"], *definition["write_paths"]])
            guidance = self._project_guidance(key, pid, "review", review_text, "review")
            verdict, note = review_candidate(agent, definition, summaries, checks, guidance=guidance)
        with self.db.tx():
            current = self._read(key)
            if current["status"] != "running":
                return
            live_task = self.db.snapshot(rid)["tasks"][id_]
            if live_task["state"] != "review":
                return
            expected = {a["output_id"]: a["version"] for a in drafts}
            if {a["output_id"]: a["version"] for a in live_task["artifacts"] if a["status"] == "draft"} != expected:
                return
            if verdict == "approve" and require_evidence:
                reviews = current.setdefault("verification_reviews", {})
                reviews[id_] = [[a["attempt_id"], a["output_id"], a["version"]] for a in drafts]
                self._save(current)
                self._event(key, f"{id_} 代码复核通过，等待实际验收", note)
                return
            self.db.review(rid, id_, verdict, expected,
                           note=note, actor_id="steward")
            if verdict != "approve":
                returns_map = current.setdefault("review_returns", {})
                returns_map[id_] = returns_map.get(id_, 0) + 1
                self._save(current)
            else:
                returns_map = current.get("review_returns", {})
                if returns_map.pop(id_, None) is not None:
                    self._save(current)
        self._event(key, f"{id_} {'已通过主理复核' if verdict == 'approve' else '被主理退回'}", note)

    def _pause_run(self, row):
        if row["run_id"]:
            with self.db.tx():
                run = self.db.snapshot(row["run_id"])
                if run["state"] == "active" and run["dispatch"] == "active":
                    self.db.set_dispatch(run["id"], True)


    def chat(self, key, message, command=None, settings=None):
        if not isinstance(message, str) or not message.strip() or len(message.encode("utf-8")) > MAX_INPUT_BYTES:
            raise InvalidReference("请输入给主理人的消息（最多 1 MB（UTF-8））。")
        message = message.strip()
        with self.db._lock:
            row = self._read(key)
        intent = command
        answer = None
        if not intent:
            words = message.strip("。！!？? ")
            question = bool(CHAT_QUESTION.search(message))
            count = None if question else re.search(r"(?:分组数改成|分成|改成|设为)([2-5二三四五])\s*组", message)
            parallel = None if question else re.search(r"并发(?:数|上限)?(?:改成|设为|改为|用)?\s*([1-6一二三四五六])", message)
            if count or parallel:
                convert = lambda x: "一二三四五六".index(x)+1 if x in "一二三四五六" else int(x)
                settings = {}
                if count:
                    settings["group_count"] = convert(count[1])
                if parallel:
                    settings["parallel"] = convert(parallel[1])
                intent = "redo"
            gate_names = {"方案确认":"spec", "开工确认":"plan", "集成验收确认":"verification", "交付确认":"delivery"}
            matched = [value for label, value in gate_names.items() if label in message]
            if not question and not intent and (matched or "全部确认" in message) and re.search(r"打开|开启|关闭|取消",message):
                current = set(row["settings"]["gates"])
                matched = set(matched or GATES)
                enabled = not bool(re.search(r"关闭|取消",message))
                self._message(key, "user", message)
                self._message(key, "steward", "已更新这一轮的确认点。")
                return self.set_gates(key, sorted(current | matched if enabled else current - matched))
            if intent:
                pass
            elif row["status"] == "gate" and CONTINUE_RE.match(words):
                # 停在确认点时，用户说的任何像「继续/可以/同意」的话都应该放行；
                # 原来只认十几个完整字面量，一句话说偏就落到 ask，流程永远停在
                # 这个 gate 上，界面显示「等你确认」但怎么回都推不动。
                intent = "continue"
            elif words in {"进度", "查看进度", "项目状态", "卡在哪", "到哪一步了", "还在跑"}:
                intent = "status"
            elif question:
                intent, answer = self._interpret_chat(row, message, question=True)
            elif words in {"继续","开始","同意","确认","通过","确认继续","继续推进",
                           "继续未完成的任务","继续未完成任务","继续剩余任务","继续派发","恢复运行"}:
                intent = "continue"
            elif words in {"暂停","先暂停","停一下","别继续","停止派发"}:
                intent = "pause"
            elif words in {"重试","再试一次","重新尝试"}:
                intent = "retry"
            elif words in {"重跑","重新跑","重新开始"}:
                intent = "redo"
            elif (words in {"重拆任务","重新拆分任务","重新编排","按模块重新拆分"}
                  or re.search(r"(?:重做|重新|重跑|从).{0,18}(?:编排|任务分解)", words)):
                intent = "replan_manual" if "单步" in words else "replan"
            elif re.search(r"改用系统字体|改为系统字体|不随包.*字体", message) and row["stage"] == "plan":
                intent = "font_system"
            else:
                intent, answer = self._interpret_chat(row, message)
        if intent == "edit_spec":
            return self._open_spec_edit(key, settings.get("project_id") if isinstance(settings, dict) else None)
        if intent not in CHAT_INTENTS:
            raise InvalidReference("未知主理人指令。")
        if row["stage"] == "discussion" and intent in ("continue", "retry"):
            return self.discussions.command(key, {"action":"advance"})
        if row["stage"] == "discussion" and intent == "revise":
            return self.discussions.command(key, {"action":"suggest", "text":message})
        self._message(key, "user", message)
        if intent == "font_system":
            return self._switch_to_system_fonts(key)
        if intent in ("replan", "replan_manual"):
            if not row["project_id"] or row["status"] not in ("failed","paused","completed","gate"):
                raise InvalidState("请在本轮暂停或失败后再重新拆分。")
            with self.review_lock, self.db.tx():
                project = self.workspace.project(row["project_id"])
                spec = project["review"]["specification"]
                if not spec or spec["status"]!="confirmed":
                    raise InvalidState("当前没有可保留的确认版规格。")
                if row["run_id"]:
                    run = self.db.snapshot(row["run_id"])
                    if run["state"]=="active":
                        self.db.stop_run(run["id"])
                cfg = options({"gates":[*row["settings"]["gates"],"plan"]},row["settings"])
                self._update(key,settings=cfg,stage="plan",status="running",run_id=None,retries={},
                             verification_reviews={}, windows_build_signature=None, windows_build_commit=None,
                             manual_verification=None,
                             manual_debug=intent=="replan_manual", gate=None, plan_checkpoint=None,
                             accepted=[g for g in row["accepted"] if g=="spec"],error=None,delivery=None)
            note = "开工后到工作台点「单步派发」，有待审产物时可批准或退回。" if intent=="replan_manual" else ""
            self._message(key,"steward","从已确认的方案重新编排，保留历史运行。新计划会先停在开工前。"+note)
            self._spawn(key)
            return self.public(key)
        if intent in ("revise", "redo"):
            markdown = row["markdown"] + ("\n\n## 用户指定的本轮修改\n\n" + message if intent == "revise" else "")
            if len(markdown.encode("utf-8")) > MAX_INPUT_BYTES:
                raise InvalidReference("新需求超过 1 MB（UTF-8），请简化后重新提交。")
            cfg = options(settings or {}, row["settings"])
            if (cfg["directory"] and row["target"] and row["target"].get("repo")
                    and Path(cfg["directory"]).resolve() == Path(row["target"]["repo"])):
                cfg["directory"] = str(Path(cfg["directory"]) / ("revision-" + uuid4().hex[:8]))
            self._stop_for_revision(key)
            with self.db._lock:
                previous = self._read(key)["messages"]
            new = self.start(markdown, cfg, phase=row["phase"]+1, prior_messages=previous)
            self._message(new["id"], "steward", "已保留上一轮。我会按你的调整重新生成方案、任务和交付。")
            return self.public(new["id"])
        if intent == "pause":
            if row["status"] != "running":
                self._message(key, "steward", "这轮当前没有继续派发。")
                return self.public(key)
            with self.db.tx():
                self._update(key, status="pausing")
                self._pause_run(row)
            self._message(key, "steward", "已停止派发新任务；已发出的调用会收尾，之后停在当前检查点。")
        elif intent in ("continue","retry"):
            with self.db.tx():
                row = self._read(key)
                if row["status"] == "gate":
                    row["accepted"] = [*row["accepted"], row["gate"]]
                if row["status"] in ("gate", "paused", "pausing", "failed"):
                    was_pausing = row["status"] == "pausing"
                    if row["status"] != "gate" and row["stage"] == "develop" and row["run_id"]:
                        run = self.workspace.run(row["project_id"], row["run_id"])
                        if run["state"] == "active" and run["mode"] != "manual":
                            for task in run["tasks"].values():
                                if (task["state"] == "failed"
                                        and self._attempt_error_details(task).get("environment_blocked") is True):
                                    self.db.retry(row["run_id"], task["task_id"])
                    if row["status"] == "failed":
                        row["retries"] = {}
                        row["stage_retries"] = {}
                        # 失败后用户主动说「继续」，等于给这一轮重新记一次机会：
                        # 不清这些计数器的话，同名任务会立刻撞上同一个上限，
                        # 变成「失败 → 继续 → 原地失败」的死循环。
                        row["review_returns"] = {}
                        row["replan_count"] = 0
                        row["windows_repair_count"] = 0
                    row["manual_verification"] = None
                    row["develop_progress"] = None
                    row.update(status="running", gate=None, error=None, failure=None)
                    if not was_pausing:
                        row.update(activity="正在继续", activity_at=time(), timeout=0)
                    self._save(row)
                    resume = True
                else:
                    resume = False
            if resume:
                self._message(key, "steward", "已撤销暂停。当前调用结束后会继续派发。"
                              if was_pausing else "我会从当前检查点继续，不会让你逐项填写。")
                self._spawn(key)
            else:
                self._message(key, "steward", "当前没有可恢复的暂停点。需要调整时，可以直接告诉我改哪里。")
        elif intent == "status":
            statuses = dict(running="正在推进", failed="遇到错误", paused="已暂停", pausing="正在收尾",
                            gate="等你选择的确认点", completed="已完成", cancelled="已停止")
            failures = self._evidence(row)
            if failures:
                item = failures[0]
                answer = f"卡在 {item['task']}（{item['title']}）。"
                answer += item["reason"] or "尝试记录没有留下更具体的原因。"
                answer += f"当前已有 {item['attempts']} 次尝试；后续依赖不会带着不合格的产物继续。"
                if "空文件" in item["reason"] or "文件正文" in item["reason"]:
                    answer += "建议说「重拆任务」，先对齐交接文档，再把各功能分开实现。"
            else:
                reason = row["error"] or row["activity"]
                answer = f"目前{statuses.get(row['status'],row['status'])}，在{STAGES[row['stage']]}。{reason}"
            self._message(key, "steward", answer)
        else:
            self._message(key, "steward", answer or "你可以问我当前步骤的情况，或告诉我想调整的内容。")
        return self.public(key)

    def _interpret_chat(self, row, message, *, question=False):
        failures = self._evidence(row)
        reasons = [row["error"] or "", *(item["reason"] for item in failures)]
        docker_required = any(re.search(r"SE_AGENT_TEST_IMAGE|Docker|测试镜像", reason) for reason in reasons)
        explanation = ("镜像给测试提供固定的运行环境和项目依赖，让工作台能在隔离环境中验收。"
                       "当前记录显示测试环境检查没过，集成测试还没有运行。")
        agent = self.agent()
        if agent:
            try:
                parsed = agent("steward_chat", dict(
                    message=message, question_only=question, stage=STAGES[row["stage"]],
                    status=row["status"], activity=row["activity"], workflow_error=row["error"],
                    project_requirements=row["markdown"][:1800],
                    recent=row["events"][-5:], failure_evidence=failures,
                    environment_context=explanation if docker_required else "",
                    conversation=[dict(role=m["role"], text=m["text"][:480]) for m in row["messages"][-8:]]))
            except AgentError:
                unavailable = "主理人模型暂时无法回答，稍后可以再问一次。"
                return "ask", explanation + unavailable if docker_required else unavailable
            if isinstance(parsed, dict):
                intent = parsed.get("intent")
                if not question and intent in CHAT_INTENTS and intent != "ask":
                    return intent, None
                answer = parsed.get("reply")
                if isinstance(answer, str) and answer.strip():
                    return "ask", answer.strip()[:1100]
        if question:
            if docker_required:
                return "ask", explanation
            reason = (failures[0]["reason"] if failures else row["error"]) or ""
            return "ask", (f"当前记录是「{reason}」。" if reason else "") + "当前没有模型答复，暂时无法进一步判断原因。"
        if re.match(r"^(改成|把|请改|想改|修改|增加|删除|去掉|加上|调整|改一下|别做)", message):
            return "revise", None
        if re.search(r"到哪一?步|还要|进度|还在跑|没动|状态|卡在哪", message):
            return "status", None
        if docker_required:
            return "ask", explanation
        return "ask", None

    def _stop_for_revision(self, key):
        with self.db.tx():
            row = self._read(key)
            if row["status"] not in ("completed","cancelled"):
                row.update(status="cancelled", activity="已切换到下一轮", timeout=0, gate=None)
                self._save(row)
        self._pause_run(row)

    def set_gates(self, key, gates):
        with self.db.tx():
            row = self._read(key)
            settings = options({"gates":gates}, row["settings"])
            row["settings"] = settings
            resume = row["status"] == "gate" and row["gate"] != "discussion" and row["gate"] not in settings["gates"]
            if resume:
                row.update(status="running", gate=None)
            self._save(row)
        if resume:
            self._spawn(key)
        return self.public(key)
