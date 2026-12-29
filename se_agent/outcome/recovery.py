"""Classify failures once. Plan changes, local repair and takeover share the same store."""

import json
from time import sleep

from ..agent_client import AgentError
from ..contracts import InvalidReference, InvalidState
from ..studio.briefing import Reading
from ..studio import decisions
from . import assertions, resume as resumption
from .changes import amend, impact, next_task_number
from .diagnostics import failure_key, recent_failures, remedy_key
from .protocol import (
    Blocked,
    category,
    digest,
    dump,
    object_reply,
    redact,
    stable_problem,
)

DIAGNOSE = """当前节点受阻。对照输入、失败输出和已尝试策略定位根因，提出不同且可执行的处理方式。
每个执行者可使用自己的完整项目分支。文件变更清单由工作台自动核对，不能通过改写声明改变已提交的文件。
可以自己接手、交给其他角色、派回责任节点、插入临时修复任务、修改依赖或内部约定。
target 指的是实际工作的分支。派回已通过节点时，它和相关下游会重新排队，原分支可能没有后续实现。
若只是继承的验收声明过期，当前节点可通过 test_change 说明等效替换并实测，通常保留当前 target 即可。
请先考虑候选版本、受影响范围和验证成本。只有实测记录中已通过的项目可以算作通过。
需要时可在原节点的修复建议中附 recovery。fresh 为 true 表示保留实测反例重新分析，observe 为 true 表示先在副本补测。确有回归时可用 point 指定 recovery_points 中的旧版本编号，说明依据。默认保留现有代码。
请返回 {"strategy":"诊断依据与具体操作","target":"节点编号"}，可选 role、repair（新增任务标题）、
depends_on（目标节点的前置任务数组，或同时调整多处连接的节点到依赖数组映射）、agreement（内部约定）。
临时任务（temporary）已无用时，withdraw 写要撤回的一个临时任务编号，target 写继续承接工作的原节点。
撤回会保留记录、恢复上游连线。集成始终自动汇合所有有效开发分支。仅修改下游依赖不能撤销多余的任务。
修复任务默认接收失败分支的候选快照并插入目标之前，可直接省略 depends_on。生成物只指命令新生成的文件。
不要重新生成已有源代码来满足交付声明，源码由版本库自动归档。无安全可行途径时请写 {"blocked":"原因和恢复条件"}。
核对 history 中之前的方法和后果。proposal 是局部建议，请结合项目全局独立判断。若代码与证据未变，请换一个有依据的方法，不能只改措辞或重复同一次派发。
不得降低用户确认的要求。技术问题无需用户重做方案。
技术路线与实际条件出现重大冲突时可单独回复 {"review":"待复议的具体技术问题及证据"}，
主理人将征询独立意见并在本轮修订技术规划。
实现缺陷、接口不一致、测试方法和环境问题在团队内解决，优先直接接手局部修复。以用户明确选择为准。
用户已确认企划。先寻找保留原承诺的可逆解法，记录假设、影响范围和复验结果。缺少实测条件时保留未验证状态，不能把预览当作完整验收。
必须请用户取舍时，指出冲突的原话或新证据、可行替代为何仍改变承诺。保留已有成果，让无关节点继续工作。
只有仍然互斥的产品承诺、影响用户的重大取舍或必须由用户决定的授权边界，才单独返回
{"decision_request":{"question":"具体分歧","impact":"对使用者及已有成果的影响","options":["可行方案及代价"],"recommendation":"推荐方案和理由"}}。
可以用一句话表达分歧。不得将一般技术选择或不可用的凭据伪装成产品决定。"""


def guidance(kind, in_run=True):
    """Short, actionable copy. Keep the separate, redacted diagnostic intact."""
    docs = {
        "quota": (
            "当前执行器的额度已用完",
            "额度恢复后可继续，也可以在「环境与预算」授权备用执行器。"
            if in_run
            else "请等额度恢复后从当前步骤继续。",
        ),
        "budget": (
            "本轮已达到预算上限",
            "如需继续，请在「环境与预算」增加本轮预算。"
            if in_run
            else "如需继续，请在输入区下方调整本轮预算。",
        ),
        "login": ("执行器需要登录", "执行器登录状态已变化或过期。请在本机确认当前账号，再从检查点继续。"),
        "permission": ("操作没有获得授权", "请检查原始错误和项目权限，确认授权范围后继续。"),
        "context": ("当前会话的上下文过长", "请先核对已保存的工作和交接摘要。可在新会话接续。"),
        "network": ("执行器连接中断", "请先检查连接和限流提示，恢复后从当前步骤继续。"),
        "service": ("本地执行器服务未启动", "请核对执行器安装和本机服务，恢复后可继续原任务。"),
        "operator": ("本次调用已被人工中止", "请核对工作区中的改动，补充说明后再交还复验。"),
        "closeout": ("交付复测仍有阻塞，已停止自动返工", "请核对本次失败原因与实测记录，处理后从检查点继续。"),
        "capability": ("执行环境需要检查", "请核对 CLI 配置与能力自检记录，解决问题后继续。"),
        "isolation": ("工作区边界需要检查", "请确认文件位置和分支归属，保留当前改动再继续。"),
        "desktop_runtime": (
            "独立桌面组件自检和应用实测同时失败",
            "已停止该项自动返工。请查看实测记录中的组件和错误码，核对环境后从检查点继续。",
        ),
        "environment": ("项目运行环境需要检查", "查看命令和输出，核对依赖、路径和本地服务。"),
    }
    if kind in docs:
        title, action = docs[kind]
        return dict(title=title, guidance=action)
    return {}


def stage_failure(pipeline, row, error):
    kind = category(error)
    if kind == "quota" and row.get("run_id"):
        info = pipeline.db.board.info(row["run_id"])
        if (
            info
            and info.get("fallback")
            and not info["stop_reason"]
            and pipeline._current_status(row["id"]) == "running"
        ):
            pipeline.db.board.suspend(row["run_id"], redact(str(error)))
            return
    if kind == "quota" and not row.get("run_id"):
        from .executors import switch_discussion

        try:
            if switch_discussion(pipeline, row):
                return
        except Exception as exc:
            error = Blocked("capability", "原执行器额度已用完，备用自检未成功。" + str(exc))
            kind = category(error)
    key = row["id"]
    if kind == "service":
        from .availability import wait_for_launcher
        from .executors import for_run

        signature = digest(row["stage"], row.get("phase"), kind, row.get("run_id"))
        if row.get("stage_problem") != signature:
            try:
                cli = for_run(pipeline, row["run_id"]) if row.get("run_id") else pipeline.agent()
                if wait_for_launcher(pipeline, row, cli):
                    pipeline._update(key, stage_problem=signature)
                return
            except (AgentError, ValueError, OSError, InvalidState) as exc:
                error, kind = exc, category(exc)
    text = redact(str(error))
    problem = digest(row["stage"], kind, stable_problem(text))
    # Readers must never observe a terminal state with the previous turn's
    # answer, or resume the run while we are still writing its diagnostic.
    with pipeline.db.tx():
        current = pipeline._read(key)
        if current["status"] != "running" or any(
            current.get(k) != row.get(k) for k in ("phase", "stage", "run_id", "project_id")
        ):
            return
        retry = kind == "network" and current.get("stage_problem") != problem
        if retry:
            pipeline._update(key, stage_problem=problem)
            pipeline._event(key, "临时断线，保存进度并延迟重连", text[:450])
        else:
            pipeline._pause_run(current)
            help_text = guidance(kind, bool(current.get("run_id")))
            pipeline._update(
                key,
                status="failed",
                error=text[:1200],
                timeout=0,
                failure={"failure_code": "OUTCOME_" + kind.upper(), "category": kind, **help_text},
            )
            pipeline._event(key, "已保留进度，请从当前步骤恢复", text[:500])
            reply = (
                (help_text["title"] + "，进度已保留。" + help_text["guidance"]) if help_text else text[:900]
            )
            if kind == "desktop_runtime":
                reply = text[:900]
            pipeline._message(key, "steward", reply)
    if retry:
        sleep(2)


def resume(pipeline, row, run):
    store = pipeline.db
    info = store.board.info(run["id"])
    if row.get("decision_wait") and store.board.decision_scope(run["id"]):
        raise InvalidState("还有影响当前工作的产品取舍，请先打开产品讨论。")
    row.pop("decision_wait", None)
    from .executors import active_calls, for_run, restore_bound

    restore_bound(pipeline, row, info)
    if info["provider"] != getattr(for_run(pipeline, run["id"]), "execution_backend", None):
        raise InvalidState("执行器已变化，请切回原执行器继续")
    if info["calls"] >= info["max_calls"] or info["seconds"] >= info["max_seconds"]:
        raise InvalidState("运行预算已用完。请先调整本轮预算。")
    pending = active_calls(pipeline, run)
    if any(run["tasks"][tid]["state"] == "failed" for tid in pending):
        raise InvalidState("上一调用仍在退出，已保留工作区，无需重复派发。")
    with store.tx() as db:
        if info.get("fallback") and category(info.get("stop_reason", "")) == "quota":
            # An explicit Continue after a failed probe allows one new check.
            # The exhausted provider stays suspended throughout the retry.
            if (row["status"] == "failed" and info.get("deferred_fallback")
                    and info.get("fallback_probe_attempted")):
                from .executors import _write

                _write(db, run["id"], fallback_probe_attempted=False)
            return
        db.execute("UPDATE outcome_runs SET stop_reason='' WHERE run=?", (run["id"],))
        for t in run["tasks"].values():
            if t["state"] == "failed" and store.board.ready(run["id"], t["task_id"]):
                store.retry(run["id"], t["task_id"], note="用户已请求恢复，先检查上次中断时的现场和环境。")
        if run["dispatch"] == "paused":
            store.set_dispatch(run["id"], False, origin="operator")


def _diagnose(pipeline, cli, run, task, error):
    from . import closeout, supplements

    store = pipeline.db
    board = store.board
    rid, tid = run["id"], task["task_id"]
    aid = task["attempts"][-1]["id"]
    initial_policy = board.info(rid)
    binding = (initial_policy.get("provider"), initial_policy.get("documents"))
    action_ids = [r["request_id"] for r in board.entries(rid, tid)]

    def still_current():
        # Other branches may progress while the CLI is thinking. Only an
        # actual plan revision, pause or replacement of this case invalidates it.
        live = board.info(rid)
        if (pipeline._current_status(live["job"]) != "running" or not board.ready(rid, tid)
                or binding != (live.get("provider"), live.get("documents"))
                or action_ids != [r["request_id"] for r in board.entries(rid, tid)]):
            return False
        with store._lock:
            current, tasks = store._task_map(store.db, rid)
            if (current["state"] != "active" or current["dispatch"] != "active"
                    or current["plan_version"] != run["plan_ref"]["version"]
                    or tid not in tasks or tasks[tid]["state"] != "failed"):
                return False
            latest = store.db.execute(
                "SELECT id FROM attempts WHERE run_id=? AND task_id=? ORDER BY number DESC LIMIT 1", (rid, tid)
            ).fetchone()
            return latest and latest[0] == aid

    candidate = board.get(aid) or {}
    art = candidate.get("decision_request")
    if isinstance(art, dict) and art.get("kind") == "visual" and art.get("question"):
        if still_current():
            decisions.propose(pipeline, rid, tid, art, attempt=aid)
        return None
    reading = Reading(cli, topic=tid + " " + str(error), compact=True).bind(board, rid, tid)
    reading.repository(candidate.get("workspace"), candidate.get("candidate"))
    policy = board.info(rid)
    payload = dict(
        task=tid,
        error=error,
        plan=board.shared(rid),
        proposal=candidate.get("proposal"),
        conflict=candidate.get("decision_request"),
        resolutions=decisions.effective(store, rid, tid),
        strategy=candidate.get("strategy"),
        evidence=candidate.get("last_results"),
        last_summary=candidate.get("summary"),
        history=recent_failures(board, rid, tid),
        recovery_points=resumption.options(board, rid, tid),
        actions=[r["payload"] for r in board.entries(rid, tid)[-6:]],
    )
    from ..studio import triage

    payload["remaining_work"] = triage.workload(payload["plan"], tid)
    if policy.get("workshop"):
        from .toolchain import describe, stage
        ws = policy["workshop"]
        milestone = None
        if tid in ws.get("milestones", {}):
            ref = run["plan_ref"]
            with store._lock:
                tasks = store.plan_tasks(run["project_id"], ref["id"], ref["version"])
            current = next((t for t in tasks if t["id"] == tid), None)
            if current:
                milestone = stage(policy, current)
        payload["early_validation"] = dict(
            milestone=milestone,
            tools=[describe(info) for info in ws.get("programs", [])],
            advice="区分未安装、不可调用、实际能力不足和实现缺陷。优先用新证据调整内部工具或方案，保留无关成果。"
                   "仅在涉及明确承诺、额外授权或费用时请用户决定。")
    payload["related_observations"] = triage.related(board, rid, tid, payload["plan"])
    peers = triage.peer_work(board, rid, tid, payload["plan"], candidate.get("paths"))
    if peers:
        payload["peer_work"] = peers
    payload["run_budget"] = dict(calls_left=max(0, policy["max_calls"] - policy["calls"]),
                                 seconds_left=max(0, int(policy["max_seconds"] - policy["seconds"])))
    if candidate.get("failed_checks"):
        target = assertions.focus(candidate["failed_checks"], candidate.get("required", []), payload["evidence"])
        if target:
            payload["failed_assertion"] = target
    proposed = (candidate.get("proposal") or {}).get("target")
    if isinstance(proposed, str) and run["tasks"].get(proposed, {}).get("state") == "done":
        with store._lock:
            scope = impact(store, rid, proposed)
        payload["reassignment_impact"] = dict(
            target=proposed,
            reopened=[t for t in scope["affected"] if run["tasks"].get(t, {}).get("state") == "done"],
            current=tid,
            candidate=candidate.get("candidate"),
        )
    guide = DIAGNOSE + ("\n" + triage.PEER_NOTE if peers else "")
    guide += closeout.direction(closeout.active(policy, rid), tid)
    guide += supplements.describe(supplements.observations(policy, tid), reading, payload)
    prompt, metadata = reading.task_prompt(
        guide,
        dict(action="diagnosis", confirmed={k: policy.get(k) for k in ("goal", "decisions", "answers", "clarification", "entry")}),
        payload, {k: v for k, v in reading.catalog.items() if k in ("product", "technology")}, include_product=True
    )
    fingerprint = failure_key(candidate, error)
    current_prompt = prompt
    while True:
        if not still_current():
            return None
        board.reserve(rid)
        meta = reading.metadata(metadata["full_chars"] + len(current_prompt) - len(prompt), len(current_prompt))
        seq = board.put(
            rid, tid, aid, "prompt", dict(role="steward", action="diagnosis", text=current_prompt, **reading.trace(meta))
        )
        start = board.begin(rid)
        try:
            with reading.attached(seq):
                reply = cli.run(current_prompt, workdir=candidate.get("workspace"), mode="ask")
        finally:
            board.charge(rid, start)
        board.put(rid, tid, aid, "reply", dict(role="steward", action="diagnosis", text=reply))
        if not still_current():
            return None
        try:
            decision = object_reply(reply)
            if decision.get("decision_request"):
                decisions.propose(pipeline, rid, tid, decision["decision_request"], attempt=aid)
                return None
            target = decision.get("target") or tid
            recovery = None
            if (decision.get("recovery") and target == tid and candidate.get("checkout")
                    and not any(decision.get(k) for k in ("repair", "withdraw", "agreement", "depends_on", "review"))):
                recovery = resumption.suggested(pipeline, run["project_id"], rid, tid, decision["recovery"],
                                                automatic=True)
            if not (decision.get("blocked") or decision.get("review")):
                if not isinstance(target, str) or target not in run["tasks"]:
                    raise ValueError(
                        "目标不是当前运行中的节点，将新增任务的标题放在 repair，target 写已存在的节点。"
                    )
                scope = {}
                if decision.get("repair") or "depends_on" in decision or decision.get("withdraw"):
                    scope = amend(
                        store,
                        rid,
                        target,
                        reason=str(decision.get("strategy") or "修订编排"),
                        repair=decision.get("repair"),
                        withdraw=decision.get("withdraw"),
                        depends_on=decision.get("depends_on"),
                        preview=True,
                    )
                elif run["tasks"][target]["state"] == "done":
                    with store._lock:
                        scope = impact(store, rid, target)
                if scope.get("busy"):
                    raise ValueError("这项改动会打断正在写入的节点 " + "、".join(scope["busy"]) +
                                     "。可从当前候选直接修复，或改用不影响这些节点的分工。")
            if not decision.get("blocked") and (decision.get("strategy") or decision.get("review")):
                solution = remedy_key(decision, tid)
                if board.seen(rid, tid, fingerprint, solution):
                    raise ValueError("同一份代码与实测问题已用过该策略，请结合此前的处理结果换一种方法。")
            break
        except (Blocked, InvalidState):
            raise
        except ValueError as exc:
            issue = stable_problem(str(exc))
            if board.repeated(rid, tid, digest(aid, "diagnosis", issue), "explain-plan"):
                return "同一调整仍无法应用，已保留原编排。" + str(exc)
            current_prompt = (
                prompt
                + "\n上次建议尚未应用。请根据实际错误纠正目标或依赖，也可以只给出新的本地处理策略。\n"
                + dump(
                    redact(
                        dict(
                            correction=str(exc),
                            previous=str(reply)[-3200:],
                            existing=list(run["tasks"]),
                            next_id=f"T{next_task_number(store, rid)}",
                        )
                    )
                )
            )
            board.put(rid, tid, aid, "correction", dict(problem=str(exc)))
    if decision.get("review"):
        from ..studio.reconsider import start

        if not still_current():
            return None
        uid = digest(tid, fingerprint, solution)
        if board.repeated(rid, tid, fingerprint, solution):
            return "同一技术问题已经复议，需新的证据或策略。"
        result = start(
            pipeline,
            run["project_id"],
            rid,
            tid,
            {"request_id": uid, "question": decision["review"]},
            automatic=True,
        )
        return None if result["state"] in ("applied", "decision") else (result.get("note") or "复议未得出可执行的结论。")
    if decision.get("blocked") or not decision.get("strategy"):
        return str(decision.get("blocked") or "主理人没有发现新的可执行策略。")
    target = decision.get("target") or tid
    if target not in run["tasks"]:
        return "主理人指定的节点不在当前运行中，请核对任务。"
    strategy = str(decision["strategy"])
    with store.tx():
        if not still_current():
            return None
        if board.repeated(rid, tid, fingerprint, solution):
            return "同一问题没有新策略，已保留现场。可补充要求或接管后交还。"
        adjustment = {}
        if decision.get("repair") or "depends_on" in decision or decision.get("withdraw"):
            adjustment = amend(
                store,
                rid,
                target,
                reason=strategy,
                depends_on=decision.get("depends_on"),
                repair=decision.get("repair"),
                withdraw=decision.get("withdraw"),
            )
        agreement = decision.get("agreement")
        if agreement and board.info(rid).get("documents"):
            from ..studio.reconsider import update_design

            current = board.info(rid)
            update_design(
                pipeline,
                rid,
                pipeline._read(current["job"]),
                current,
                target,
                str(error.get("message") or "实测后修订技术约定"),
                str(agreement),
                strategy,
            )
        receipt = dict(
            intent="amend" if agreement else "repair",
            text=(str(agreement) + "\n" if agreement else "") + strategy,
            owner="steward",
            request_id=digest(aid, decision),
            role=decision.get("role") or "steward",
            **(dict(recovery=recovery, attempt_id=aid) if recovery else {}),
        )
        dispatched = board.operate(run["project_id"], rid, target, receipt)
        affected = adjustment or dispatched.get("impact") or {}
        referral = candidate.get("repair_brief") or {}
        board.put(rid, tid, aid, "coordination", dict(
            diagnosis=seq, brief_seq=referral.get("seq") if referral.get("coordinate") else None,
            request_id=receipt["request_id"], target=target, role=receipt["role"],
            candidate=candidate.get("candidate"), strategy=strategy, agreement=agreement,
            new_task=adjustment.get("new_task"), withdrawn=adjustment.get("withdrawn"),
            affected=affected.get("affected"), depends_on=decision.get("depends_on"),
        ))
        if target != tid and store.snapshot(rid)["tasks"].get(tid, {}).get("state") == "failed":
            store.retry(rid, tid, note=strategy)
    return None


def advance(pipeline, row, cli, run, plan):
    if run["state"] == "completed":
        return True
    if run["state"] != "active":
        raise InvalidState("本次运行已结束。")
    store, key, rid = pipeline.db, row["id"], run["id"]
    board = store.board
    from .executors import for_run, switch

    policy = board.info(rid)
    cli = for_run(pipeline, rid)
    if not policy or getattr(cli, "execution_backend", None) != policy["provider"]:
        raise Blocked("capability", "执行器不一致，已保留原始运行")
    if policy["stop_reason"]:
        if switch(pipeline, run, policy):
            return False
        why = category(policy["stop_reason"])
        if policy["calls"] >= policy["max_calls"] or policy["seconds"] >= policy["max_seconds"]:
            why = "budget"
        raise Blocked(why, policy["stop_reason"])
    if run["mode"] == "manual" or run["dispatch"] == "paused":
        return False
    jobs = list(run["tasks"].values())

    def can_progress():
        return any(t["state"] == "running" or (
            t["state"] == "ready" and board.ready(rid, t["task_id"])
        ) for t in jobs)

    for task in jobs:
        tid = task["task_id"]
        if task["state"] != "failed" or not board.ready(rid, tid) or pipeline._current_status(key) != "running":
            continue
        attempt = task["attempts"][-1]
        error = attempt.get("error") or {}
        error = json.loads(error) if isinstance(error, str) else error
        kind = (error.get("details") or {}).get("category") or category(error.get("message", ""))
        code = error.get("code")
        attempt_id = attempt["id"]
        if kind == "desktop_runtime":
            if can_progress():
                continue
            raise Blocked(kind, tid + " · " + error.get("message", kind))
        if kind == "closeout":
            if can_progress() and not (policy.get("delivery_focus") or {}).get("stop_on_repeat"):
                continue
            raise Blocked(kind, error.get("message", kind))
        if kind in (
            "operator",
            "login",
            "quota",
            "permission",
            "isolation",
            "budget",
            "capability",
            "suspended",
        ):
            raise Blocked(kind, error.get("message", kind))
        # A queued instruction survives transport failure. Seeing that same
        # instruction again is not a new reason to spend another attempt.
        checkpoint = board.get(attempt_id) or {}
        if kind == "service":
            from .availability import wait_for_launcher

            marker = digest(
                kind,
                attempt.get("input_versions"),
                checkpoint.get("tree"),
                checkpoint.get("checkout"),
                checkpoint.get("observed_requests"),
            )
            if board.repeated(rid, tid, marker, "launcher"):
                raise Blocked("capability", "执行器通过本地检查后仍无法启动，已在原节点保留进度。")
            if wait_for_launcher(pipeline, row, cli, tid):
                with store.tx():
                    latest = store.snapshot(rid)
                    node = latest["tasks"].get(tid) or {}
                    if (
                        pipeline._current_status(key) == "running"
                        and not board.hold(rid, tid)
                        and latest["dispatch"] != "paused"
                        and latest["mode"] != "manual"
                        and node.get("state") == "failed"
                        and node.get("attempts")
                        and node["attempts"][-1]["id"] == attempt_id
                    ):
                        store.retry(rid, tid, note="本机服务已响应，重新检查保留的分支并从当前任务继续。")
            return False
        observed = set(checkpoint.get("observed_requests", []))
        fresh = any(r["request_id"] not in observed for r in board.pending(rid, tid))
        if fresh or code in ("NEW_INSTRUCTION", "CONTRACT_UPDATED"):
            store.retry(rid, tid, note="读取刚收到的要求并重新实测")
            continue
        if kind in ("network", "context") or code == "WORKER_TIMEOUT":
            if not board.repeated(rid, tid, digest(kind, code, attempt.get("input_versions")), "restore"):
                pipeline._event(key, tid + " 已中断，将核对候选后从新会话继续")
                if kind == "network":
                    sleep(2)
                if pipeline._current_status(key) == "running":
                    store.retry(rid, tid, note="检查中断前的改动，在新会话恢复")
                continue
        cached = checkpoint.get("blocked_reason")
        if cached:
            if can_progress():
                continue
            raise Blocked(kind, cached)
        pipeline._event(key, tid + " 遇到阻塞，主理人正在核对证据")
        blocked = _diagnose(pipeline, cli, run, task, error)
        if blocked:
            if can_progress():
                with store.tx() as db:
                    db.execute(
                        "UPDATE outcome_attempts SET data=json_set(data,'$.blocked_reason',?) WHERE attempt=?",
                        (blocked, attempt_id),
                    )
                continue
            raise Blocked(kind, blocked)
        if board.ready(rid, tid):
            pipeline._event(key, tid + " 已调整修复策略，在当前运行中继续")
        return False
    decisions.pause_if_waiting(pipeline, rid)
    return False


def resume_interrupted(pipeline):
    """Restart only a formerly running, confirmed, automatic job on its original executor."""
    pending = []
    with pipeline.db.tx():
        for row in pipeline._all():
            if not row.pop("recover_after_restart", False):
                continue
            key = row["id"]
            if row["status"] != "paused" or row.get("execution_policy") != "outcome-v1":
                pipeline._save(row)
                continue
            from .executors import restore_bound

            info = pipeline.db.board.info(row["run_id"]) if row.get("run_id") else None
            try:
                bound = restore_bound(pipeline, row, info)
            except (AgentError, InvalidReference, InvalidState, OSError) as exc:
                row["activity"] = "已保留现场，暂时无法恢复切换后的执行器。" + redact(str(exc))[:180]
                pipeline._save(row)
                continue
            cli = bound or pipeline.agent()
            actual = getattr(cli, "execution_backend", None)
            worker = getattr(pipeline.workspace.dispatch.worker, "native_cli", None)
            eligible = actual and row.get("outcome_provider") == actual and (bound is cli or worker is cli)
            run = None
            if row.get("run_id"):
                run = pipeline.workspace.run(row["project_id"], row["run_id"])
                eligible = (
                    eligible
                    and info
                    and info["job"] == key
                    and info["provider"] == actual
                    and not info["stop_reason"]
                    and run["mode"] == "auto"
                    and (
                        run["state"] == "completed"
                        or (
                            run["state"] == "active"
                            and info["calls"] < info["max_calls"]
                            and info["seconds"] < info["max_seconds"]
                        )
                    )
                )
            if not eligible:
                row["activity"] = "服务已恢复，请核对预算和原执行器后继续。"
                pipeline._save(row)
                continue
            if run and run["state"] == "active" and run["dispatch"] == "paused":
                pipeline.db.set_dispatch(run["id"], False, origin="system")
            row.update(status="running", activity="服务重启，核对已保存的分支、操作和发布记录。", timeout=0)
            pipeline._save(row)
            pipeline._event(key, row["activity"])
            pending.append(key)
    for key in pending:
        pipeline._spawn(key)
    return pending
