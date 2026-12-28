"""Application operations shared by chat, the graph and its node editor."""

import json
import os
import re
import shutil
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from ..agent_client import inspection_snapshot
from ..codebuddy_runtime import cli_node
from ..contracts import InvalidReference, InvalidState, NotFound
from ..studio.briefing import Reading
from . import interventions, landmarks, subtasks
from .branches import changed, git
from .protocol import POLICY, digest, dump, file_sha256, project_path, redact
from .reassignment import active_attempt
from .runner import run_check


def identify(pipeline, project, run, task=None):
    with pipeline.db._lock:
        state = pipeline.workspace.run(project, run)
        if task is not None and task not in state["tasks"]:
            raise NotFound("本次运行没有这个任务。")
        policy = pipeline.db.board.info(run)
        job = pipeline._read(policy["job"]) if policy else None
        return state, policy, job


def _active(state, policy, job):
    if (
        not policy
        or not job
        or policy["policy"] != POLICY
        or state["state"] != "active"
        or job["run_id"] != state["id"]
        or job["project_id"] != state["project_id"]
        or job["stage"] != "develop"
        or job["status"] not in ("paused", "pausing", "failed", "running")
    ):
        raise InvalidState("仅能修改本轮活动节点。历史交付可作为新版本的起点。")


def target_step(store, state, policy, task, body):
    latest = active_attempt(state["tasks"][task])
    data = (store.board.get(latest["id"]) or {}) if latest else {}
    steps = subtasks.outline(policy, task, data)
    if body.get("subtasks"):
        if steps:
            raise InvalidState("该节点已经拆分，请选中具体子任务跟进。")
        if body.get("intent") not in ("note", "repair") or not subtasks.definitions(task, body["subtasks"]):
            raise InvalidReference("请填写要拆分的具体任务。")
    if body.get("subtask"):
        step = subtasks.find(steps, body["subtask"])
        if not step:
            raise InvalidReference("当前节点没有这个子任务，请核对最新安排。")
        return step
    return None


@contextmanager
def _handback(pipeline, project, run, task, body):
    """Use the same local lease as manual editing, with no write transaction during Git I/O."""
    store = pipeline.db
    lease = object()
    with store._lock:
        hold = store.board.hold(run, task) if body.get("intent") == "return" else None
        if hold and hold["owner"] == body.get("owner") and hold["state"] == "held":
            latest, data, root = locate(pipeline, project, run, task)
            if root and data.get("checkout") and not data.get("merging"):
                if (run, task) in store.board.tool_locks:
                    raise InvalidState("正在执行人工操作，完成后再交还。")
                store.board.tool_locks[run, task] = lease
    if store.board.tool_locks.get((run, task)) is not lease:
        yield None
        return
    try:
        saved = landmarks.protect(landmarks.folder(pipeline.workspace.delivery.target(project)["repo"], data), data)
        yield latest["id"], saved, lease
    finally:
        with store._lock:
            if store.board.tool_locks.get((run, task)) is lease:
                del store.board.tool_locks[run, task]


def dispatch(pipeline, project, run, task, body, *, operator=True):
    store = pipeline.db
    restart = False
    choice = body.get("recovery")
    if isinstance(choice, dict) and choice.get("point"):
        with store._lock:
            prior = store.db.execute("SELECT 1 FROM outcome_actions WHERE run=? AND request_id=?",
                                     (run, body.get("request_id"))).fetchone()
        if not prior:
            view = landmarks.preview(pipeline, project, run, task, point=choice["point"])
            if not view.get("state_id") or view["state_id"] != choice.get("state_id"):
                raise InvalidState("代码已变化或保存的版本不可用，请刷新差异后再选择。")
    with _handback(pipeline, project, run, task, body) as saved, store.tx() as db:
        state, policy, job = identify(pipeline, project, run, task)
        _active(state, policy, job)
        target_step(store, state, policy, task, body)
        if saved:
            aid, source, lease = saved
            if (store.board.tool_locks.get((run, task)) is not lease
                    or active_attempt(state["tasks"][task]).get("id") != aid):
                raise InvalidState("交还前工作区已切换，请重新确认当前节点。")
            del store.board.tool_locks[run, task]
        result = store.board.operate(project, run, task, body)
        if not result["duplicate"]:
            if saved:
                stamp = db.execute("SELECT stamp FROM outcome_attempts WHERE attempt=?", (aid,)).fetchone()[0]
                landmarks.remember(db, run, task, aid, stamp, "handback", source, result["request_id"])
            if operator:
                interventions.record(db, run, "dispatch", result["request_id"], task, body["intent"])
            receipt = {
                "note": "补充要求",
                "repair": "定向修复",
                "amend": "调整协作",
                "takeover": "申请接管",
                "return": "交还复验",
            }[body["intent"]]
            pipeline._event(job["id"], f"{task} · {receipt}", str(body.get("text") or "")[:400])
            if (
                body["intent"] != "takeover"
                and not store.board.hold(run, task)
                and job["status"] == "failed"
                and not policy["stop_reason"]
                and state["mode"] == "auto"
            ):
                if state["dispatch"] == "paused":
                    store.set_dispatch(run, False, origin="repair")
                pipeline._update(
                    job["id"],
                    status="running",
                    gate=None,
                    error=None,
                    failure=None,
                    activity=task + " 已收到新的处理要求",
                    timeout=0,
                )
                restart = True
        result["paused"] = not restart and state["dispatch"] == "paused"
    if restart:
        pipeline._spawn(job["id"])
    return result


def parallel_status(store, state, *, active):
    from ..steward_pipeline import MAX_DEVELOPMENT_PARALLEL

    ref = state["plan_ref"]
    value = store.db.execute(
        "SELECT max_parallel FROM plans WHERE project_id=? AND id=? AND version=?",
        (state["project_id"], ref["id"], ref["version"]),
    ).fetchone()[0]
    return dict(max_parallel=value,
                parallel_limit=MAX_DEVELOPMENT_PARALLEL if active and state["mode"] == "auto" else None)


def adjust_parallel(pipeline, project, run, body):
    """An explicit run-scoped change. No budget changes, restarts, or inherited defaults."""
    from ..steward_pipeline import MAX_DEVELOPMENT_PARALLEL

    count = body.get("max_parallel")
    if type(count) is not int or not 1 <= count <= MAX_DEVELOPMENT_PARALLEL:
        raise InvalidReference(f"请选择 1 到 {MAX_DEVELOPMENT_PARALLEL} 项。")
    with pipeline.db.tx() as db:
        state, info, job = identify(pipeline, project, run)
        _active(state, info, job)
        if state["mode"] != "auto":
            raise InvalidState("仅自动派发的运行支持调整并行上限。")
        version = body.get("version")
        if type(version) is not int or version != state["plan_ref"]["version"]:
            raise InvalidState("编排已更新，请刷新后再调整并行数。")
        plan = pipeline.db.set_run_parallel(project, run, version, count)
        if plan["version"] != version:
            interventions.operator(db, job, "parallel", body.get("request_id"), origin="authorization")
            pipeline._event(job["id"], f"本轮开发并行上限已调整为 {count} 项")
        return dict(max_parallel=count, version=plan["version"])


def adjust_budget(pipeline, project, run, body):
    with pipeline.db.tx() as db:
        state, info, job = identify(pipeline, project, run)
        _active(state, info, job)
        previous = body.get("previous")
        if previous is not None and (
            not isinstance(previous, dict)
            or any(previous.get(k) != info[k] for k in ("max_calls", "max_seconds"))
        ):
            raise InvalidState("预算已更新，请先核对当前额度。")
        limits = {}
        for k in ("max_calls", "max_seconds"):
            n = body.get(k, info[k])
            if type(n) is not int or not (0 < n <= 2147483647):
                raise InvalidReference("请输入有效的总预算。")
            limits[k] = n
        settings = json.loads(
            db.execute("SELECT settings FROM outcome_runs WHERE run=?", (run,)).fetchone()[0]
        )
        db.execute("UPDATE outcome_runs SET settings=? WHERE run=?", (dump({**settings, **limits}), run))
        pipeline._update(job["id"], settings={**job["settings"], **limits})
        pipeline.db.board.clock.adjust(run, limits["max_seconds"] - info["max_seconds"])
        pipeline.db._emit(db, run, "budget.adjusted", payload=limits)
        if any(limits[k] != info[k] for k in limits):
            interventions.operator(db, job, "budget", body.get("request_id"), origin="authorization")
        pipeline.db._bump(db, run)
        return limits


def locate(pipeline, project, run, task, attempt=None):
    with pipeline.db._lock:
        state, _, _ = identify(pipeline, project, run, task)
        attempts = state["tasks"][task]["attempts"]
        item = (next((t for t in attempts if t["id"] == attempt), None)
                if attempt else active_attempt(state["tasks"][task]))
        if not item:
            if attempt:
                raise NotFound("所选尝试不属于这个节点。")
            return None, {}, None
        data = pipeline.db.board.get(item["id"]) or {}
        repo = pipeline.workspace.delivery.target(project)["repo"]
    if not repo or not data.get("workspace"):
        return item, data, None
    folder = Path(data["workspace"])
    if (
        folder.name != "source"
        or folder.parent.parent != Path(repo).resolve() / ".se_agent_worktrees"
        or not re.fullmatch("[0-9a-f]{12}", folder.parent.name)
        or folder.resolve() != folder
    ):
        raise InvalidState("该工作目录与项目不符。")
    return item, data, folder if folder.is_dir() else None


def file_hash(file):
    if not file.is_file():
        return ""
    return file_sha256(file)


def _edit(folder, body):
    path = project_path(folder, body.get("path"))
    original = file_hash(path)
    if not isinstance(body.get("expected"), str) or original != body["expected"]:
        raise InvalidState("文件已发生变化，请重新读取再保存。")
    if original:
        backup = folder.parent / "history" / uuid4().hex
        backup.mkdir(parents=True)
        shutil.copy2(path, backup / path.name)
    if body["intent"] == "delete":
        if not original:
            raise NotFound("未找到要移除的文件。")
        path.unlink()
    else:
        text = body.get("content")
        if not isinstance(text, str):
            raise InvalidReference("请输入文本内容。")
        path.parent.mkdir(exist_ok=True, parents=True)
        temp = path.with_name(".edit-" + uuid4().hex)
        try:
            with temp.open("xb") as stream:
                stream.write(text.encode("utf-8"))
            if original:
                shutil.copymode(path, temp)
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    return dict(
        file=body["path"], before=original, sha256=file_hash(path), backup=backup.name if original else None
    )


@contextmanager
def inspect_candidate(folder):
    """Export committed files and overlay the working version away from the active checkout."""
    with inspection_snapshot(folder, git(folder, "rev-parse", "HEAD")) as source:
        if not source:
            raise InvalidState("当前还没有可供查阅的版本。")
        for name in changed(folder, "HEAD"):
            src = project_path(folder, name)
            dest = project_path(source, name)
            if src.is_file():
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dest)
            else:
                dest.unlink(missing_ok=True)
        yield source


def question_status(board, run, task, attempt, data):
    """Keep a running repair distinct from the batch and review that preceded it."""
    with board.store._lock:
        latest = board.db.execute(
            "SELECT seq,kind,json_extract(body,'$.action') FROM outcome_journal "
            "WHERE run=? AND task=? AND attempt=? AND kind IN "
            "('prompt','reply','change','check_plan','check','diagnosis','instructions_pending') "
            "AND coalesce(json_extract(body,'$.action'),'') NOT IN ('question','steward_chat') "
            "ORDER BY seq DESC LIMIT 1", (run, task, attempt),
        ).fetchone()
        plan = board.db.execute(
            "SELECT seq,json_extract(body,'$.commit'),json_extract(body,'$.batch')"
            " FROM outcome_journal WHERE run=? AND task=? AND attempt=? AND kind='check_plan'"
            " ORDER BY seq DESC LIMIT 1", (run, task, attempt),
        ).fetchone()
        if plan:
            counts = board.db.execute(
                "SELECT json_extract(body,'$.status'),count(*) FROM outcome_journal "
                "WHERE run=? AND task=? AND attempt=? AND kind='check' AND seq>? "
                "AND json_extract(body,'$.plan_seq')=? GROUP BY 1", (run, task, attempt, plan[0], plan[0]),
            ).fetchall()
    status = dict(attempt=attempt, candidate=data.get("candidate"), current_subtask=data.get("current_subtask"),
                  check_plan=data.get("check_plan"), last_review=data.get("review_feedback"),
                  previous_problem=data.get("failure"))
    if latest:
        status["last_event"] = dict(seq=latest[0], kind=latest[1], action=latest[2])
    if plan:
        status["latest_batch"] = dict(commit=plan[1], batch=plan[2], counts=dict(counts))
    return {k: v for k, v in status.items() if v}


def _question(pipeline, project, run, task, attempt, folder, data, info, body):
    question = body.get("text")
    if not isinstance(question, str) or not question.strip():
        raise InvalidReference("请填写要问这个 Agent 的问题。")
    from .executors import for_run
    from .steward import node_question_guide, node_request

    agent = for_run(pipeline, run)
    if getattr(agent, "execution_backend", None) != info["provider"]:
        raise InvalidState("本轮执行器不可用。")
    board = pipeline.db.board
    step = subtasks.find(subtasks.outline(info, task, data), body.get("subtask"))
    scene = {"subtask_ids": [step["id"]]} if step else {}
    recent = data.get("last_results")
    if step:
        recent = []
        with board.store._lock:
            if step.get("check_ids"):
                for row in board.db.execute(
                    "SELECT body FROM outcome_journal WHERE run=? AND task=? AND attempt=? AND kind='check' "
                    "AND json_extract(body, '$.check_id') IN (SELECT value FROM json_each(?)) ORDER BY seq DESC LIMIT 6",
                    (run, task, step["attempt"], dump(step["check_ids"])),
                ):
                    record = json.loads(row[0])
                    recent.append(
                        {
                            k: record.get(k)
                            for k in ("check_id", "commit_sha", "kind", "status", "command", "detail")
                        }
                    )
    reading = Reading(agent, topic=question).bind(board, run, task)
    reading.repository(folder)
    update = getattr(agent, "writer_update", None)
    live_note = update(run, task, project, folder) if callable(update) else None
    prompt, metadata = reading.task_prompt(
        node_question_guide(reading.enabled),
        dict(
            action="question",
            question=question,
            task=task,
            subtask=step,
            goal=info["goal"],
            progress=data.get("summary"),
            live_note=live_note,
            checkpoint=question_status(board, run, task, attempt, data),
        ),
        dict(recent=recent, board=board.shared(run)),
        {},
    )

    def ask(source, reader, text, meta, role, **origin):
        routing = role == "steward"
        if not board.reserve(run, leave_calls=int(routing)):
            raise InvalidState("问节点需要主理人拟问、节点答复共两次调用。剩余额度不足，本次未发送。")
        seq = board.put(
            run,
            task,
            attempt,
            "prompt",
            dict(action="question", role=role, text=text, question=question, handoff_required=True,
                 **origin, **scene, **reader.trace(meta)),
        )
        # Inspecting a snapshot must neither replace nor compete for the active writer's CLI slot.
        usage = board.info(run)
        with (
            reader.attached(seq),
            cli_node(
                "task",
                run,
                task + (":question:steward" if routing else ":question"),
                project_id=project,
                steward_job=usage.get("job") if routing else None,
                remaining=usage["max_seconds"] - usage["seconds"],
            ),
        ):
            result = agent.run(text, workdir=source, mode="ask")
        board.put(run, task, attempt, "reply", dict(action="question", role=role, text=result, prompt_seq=seq,
                                                     handoff_required=True, **scene))
        return result, seq

    with inspect_candidate(folder) as source:
        result, seq = ask(source, reading, prompt, metadata, "steward")
        handoff = node_request(result, reading.sources, question=question)
        if not handoff:
            raise InvalidState("主理人没有写出可转交的问题，节点还没收到。请在调用记录中查看原文。")
        # Keep the same read-only snapshot. Never re-bind the project catalog here.
        text, selected = handoff
        reader = Reading(agent)
        reader.authored = True
        reader.board = board
        reader.sources = selected
        reader.versions = {k: v for k, v in reading.versions.items() if k in selected}
        meta = dict(inline_chars=len(text), references={k: len(v) for k, v in selected.items()})
        answer, _ = ask(source, reader, text, meta, "node", forwarded_by=seq)
        if not isinstance(answer, str) or not answer.strip():
            raise InvalidState("问题已转交，节点没有返回答复。")
        return dict(text=redact(answer), answered_by="node")


def manual(pipeline, project, run, task, body):
    """Take a per-node lease, then release SQLite before running any external process."""
    store = pipeline.db
    board = store.board
    owner, action, key = (body.get(k) for k in ("owner", "intent", "request_id"))
    if not all(isinstance(v, str) and 0 < len(v) <= 160 for v in (key, owner)):
        raise InvalidReference("请提供本窗口标识与操作编号。")
    token = digest(body)
    with store.tx() as db:
        state, info, job = identify(pipeline, project, run, task)
        _active(state, info, job)
        step = target_step(store, state, info, task, body)
        scene = {"subtask_ids": [step["id"]]} if step else {}
        item, data, folder = locate(pipeline, project, run, task)
        if not folder or not item or not data.get("checkout"):
            raise InvalidState("这个节点还未准备好独立工作区。")
        aid = item["id"]
        if body.get("attempt_id") != aid:
            raise InvalidState("请先选择当前尝试。")
        previous = db.execute(
            "SELECT * FROM outcome_commands WHERE run=? AND request_id=?", (run, key)
        ).fetchone()
        if previous:
            if previous["digest"] != token:
                raise InvalidState("操作编号重复。")
            if previous["result"]:
                return {**json.loads(previous["result"]), "duplicate": True}
            raise InvalidState("此操作已登记，可能尚未完成。请核对当前文件，再决定是否执行新操作。")
        hold = board.hold(run, task)
        if action != "question" and (
            not hold
            or hold["state"] != "held"
            or hold["owner"] != owner
            or state["tasks"][task]["state"] == "running"
        ):
            raise InvalidState("请在本窗口接管并等待当前调用停稳。")
        if (run, task) in board.tool_locks:
            raise InvalidState("当前节点已有人工操作，请等待结束。")
        db.execute("INSERT INTO outcome_commands VALUES (?,?,?,NULL)", (run, key, token))
        if action != "question":
            interventions.record(db, run, "tools", key, task, action)
        board.tool_locks[run, task] = key
    started = board.begin(run) if action in ("question", "command") else None
    try:
        if action == "question":
            result = _question(pipeline, project, run, task, aid, folder, data, info, body)
        elif action in ("write", "delete"):
            result = _edit(folder, body)
        elif action == "command":
            dest = folder.parent / "evidence" / uuid4().hex
            from . import toolchain
            with toolchain.use(toolchain.bindings(store, info)):
                result = run_check(folder, dict(kind="inspect", argv=body.get("argv")), dest)
            result["folder"] = dest.name
        else:
            raise InvalidReference("操作无法识别。")
        result = redact(dict(result, action=action, request_id=key, **scene))
        with store.tx() as db:
            db.execute(
                "UPDATE outcome_commands SET result=? WHERE run=? AND request_id=?", (dump(result), run, key)
            )
            board.put(run, task, aid, "manual", result)
        return result
    except Exception as exc:
        board.put(run, task, aid, "manual", dict(action=action, request_id=key, error=str(exc), **scene))
        raise
    finally:
        with store._lock:
            board.tool_locks.pop((run, task), None)
        if started is not None:
            board.charge(run, started)


def chat_action(pipeline, row, message, settings):
    """Only a direct address is an order. Questions always go to the read-only path."""
    match = re.fullmatch(
        r"(?:请|麻烦你|帮我)?\s*(?:发给|交给|转给|派给|让|通知|请)\s*(T\d+(?:\.\d+)?)\s*"
        r"([:：,，\s]*(?:修复|修正|修改|解决|排查|补充|重测|复验|处理|跟进|追加))(.*)",
        message,
        re.I | re.S,
    )
    if not match:
        return None
    focus = match[1].upper()
    tid = focus.partition(".")[0]
    pid, rid = row["project_id"], row["run_id"]
    with pipeline.db._lock:
        state, _, _ = identify(pipeline, pid, rid, tid)
        latest = active_attempt(state["tasks"][tid])
    request_id = (settings or {}).get("request_id") if isinstance(settings, dict) else None
    result = dispatch(
        pipeline,
        pid,
        rid,
        tid,
        dict(
            intent="repair",
            text=message,
            subtask=focus if "." in focus else None,
            owner="lead-local",
            version=state["plan_ref"]["version"],
            attempt_id=latest.get("id"),
            request_id=request_id or digest(row["id"], rid, tid, latest.get("id"), message),
        ),
    )
    if not result["duplicate"]:
        pipeline._message(row["id"], "user", message)
        status = (
            "已保留在队列，当前暂停不会自动解除。"
            if result["paused"]
            else "等待节点在下个安全点读取，复验后更新结果。"
        )
        pipeline._message(
            row["id"], "steward", focus + " 已收到修复请求 " + result["request_id"][:10] + "。" + status
        )
    return pipeline.public(row["id"])


def repair(pipeline, row, body):
    rid, pid, source = body["run_id"], row["project_id"], body["task_id"]
    target = body.get("target_task_id") or source
    with pipeline.db._lock:
        state, _, _ = identify(pipeline, pid, rid, source)
        prior = active_attempt(state["tasks"][source])
        if prior.get("id") != body["attempt_id"]:
            raise InvalidState("上次尝试已更新。请先核对最新结果。")
    result = dispatch(
        pipeline,
        pid,
        rid,
        target,
        dict(
            intent="repair",
            text=body.get("note") or "请核对失败记录并修复后实测",
            request_id=body.get("request_id")
            or digest(rid, source, target, body["attempt_id"], body.get("note")),
            owner="lead-local",
            attempt_id=body["attempt_id"] if target == source else None,
        ),
    )
    if not result["duplicate"]:
        pipeline._message(
            row["id"],
            "steward",
            target + " 修复要求已登记。" + ("项目仍暂停。" if result["paused"] else "可在编排里跟踪处理。"),
        )
    return pipeline.public(row["id"]), pipeline.workspace.run(pid, rid)
