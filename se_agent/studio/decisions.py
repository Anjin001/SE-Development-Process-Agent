"""Product decisions stay separate from debugging, technical review and ordinary chat."""

from __future__ import annotations

import json
import time

from ..codebuddy_runtime import cli_node
from ..contracts import InvalidReference, InvalidState
from ..outcome.changes import impact
from ..outcome.operations import _active, identify
from ..outcome.protocol import digest, dump, redact
from . import documents
from .briefing import Reading

GUIDE = """你是项目主理人，正在与用户讨论一个影响产品承诺的分歧。只读分析，不改文件、流程或授权。
围绕这个分歧回答最新问题，区分证据和假设，说明选项对已有成果、使用者、迁移与复验的影响。
有可逆且符合原需求的办法就推荐它。可以建议一段简明决定供用户修改。讨论中的假设和建议尚未生效。"""


def pending(db, run, task=None):
    return [json.loads(row[0]) for row in db.execute(
        "SELECT body FROM studio_decisions WHERE run=? AND state='open' AND (? IS NULL OR task=?) ORDER BY created",
        (run, task, task)
    )]


def summary(store, run):
    with store._lock:
        items = pending(store.db, run)
        if not items:
            return []
        _, tasks = store._task_map(store.db, run)
        return [
            dict({k: it[k] for k in ("uid", "task", "question", "recommendation")}, visual=it.get("visual"),
                 affected=impact(store, run, it["task"])["affected"])
            for it in items if it["task"] in tasks
        ]


def effective(store, run, task=None):
    """Only the signed-off action travels with a task. A question may contain a rejected proposal."""
    with store._lock:
        result = []
        for row in store.db.execute(
            "SELECT body FROM studio_decisions WHERE run=? AND state='decided' ORDER BY rowid", (run,)
        ):
            case = json.loads(row[0])
            if not task or task in case["affected"] or case.get("visual", {}).get("outcome") == "baseline":
                result.append({k: case[k] for k in ("uid", "task", "resolution", "decided")})
        return sorted(result, key=lambda r: r["decided"])


def revised_tasks(db, run):
    """Scope previously drafted examples to product decisions that are still current."""
    rows = db.execute("SELECT body FROM studio_decisions WHERE run=? AND state='decided'", (run,))
    return {key for row in rows for key in json.loads(row[0]).get("affected", ())}


def _save(db, item):
    db.execute(
        "INSERT INTO studio_decisions VALUES(?,?,?,?,?,?) ON CONFLICT(run,uid) DO UPDATE SET "
        "state=excluded.state, body=excluded.body",
        (item["run"], item["uid"], item["task"], item["state"], dump(redact(item)), item["created"])
    )


def _text(value):
    return (value if isinstance(value, str) else dump(value) if value else "").strip()


def propose(pipeline, run, task, raw, *, attempt=None, manual=False, from_steward=False):
    """A human decision may be requested by diagnosis or by the operator."""
    if not isinstance(raw, dict):
        raw = dict(question=raw)
    question = _text(raw.get("question") or raw.get("conflict") or raw.get("reason"))
    if not question:
        raise InvalidReference("请说明需要共同决定的分歧。")
    store = pipeline.db
    with store.tx() as db:
        state = store.snapshot(run)
        _, policy, job = identify(pipeline, state["project_id"], run, task)
        _active(state, policy, job)
        node = state["tasks"][task]
        current = (node["attempts"] or [{}])[-1]
        if attempt and (current.get("id") != attempt or node["state"] != "failed"):
            return None
        # A conversation can identify a product conflict during development.
        # Let in-flight work settle. The scope blocks new work and decide() rechecks busy branches.
        during_work = from_steward and node["state"] == "running"
        if not attempt and not during_work and node["state"] not in ("failed", "done", "ready", "waiting", "blocked"):
            raise InvalidState("这个节点还在执行，先在当前分支完成或停稳后再讨论。")
        if node["state"] == "done" or during_work:
            phase = {t["id"]: t["phase"] for t in store.plan_tasks(
                state["project_id"], state["plan_ref"]["id"], state["plan_ref"]["version"]
            )}
            if any(phase[t] == "verification" for t in impact(store, run, task)["busy"]):
                raise InvalidState("最终验收已在执行。请先暂停并等它停稳，已交付的版本可以发起迭代。")
        opened = pending(db, run, task)
        if opened:
            return opened[0]
        uid = digest(run, task, current.get("id"), question, state["revision"])
        options = raw.get("options") or []
        if not isinstance(options, list):
            options = [options]
        item = redact(dict(
            run=run, task=task, uid=uid, state="open", attempt=current.get("id"),
            manual=manual, question=question, impact=_text(raw.get("impact")),
            options=[_text(o) for o in options if _text(o)],
            recommendation=_text(raw.get("recommendation")), background=_text(raw.get("background")),
            created=time.time(), messages=[], plan=state["plan_ref"], documents=policy.get("documents")
        ))
        if raw.get("kind") == "visual":
            item["visual"] = redact(dict(scene=_text(raw.get("scene"))[:160] or task,
                                         signature=_text(raw.get("signature"))[:80],
                                         commit=_text(raw.get("commit"))[:64]))
        _save(db, item)
        store._emit(db, run, "decision.requested", task, payload=dict(uid=uid, question=item["question"]))
        store._bump(db, run)
        pipeline._event(job["id"], task + " 有一项产品取舍待讨论", item["question"][:350])
        return item


def _present(store, item):
    current = store.snapshot(item["run"])
    if item["state"] != "open":
        return item
    if item["task"] not in current["tasks"]:
        return dict(item, state="withdrawn")
    scope = impact(store, item["run"], item["task"])
    docs = (store.board.info(item["run"]) or {}).get("documents")
    key = digest(item["uid"], len(item["messages"]), current["plan_ref"], docs, scope["affected"])
    return dict(item, **scope, token=key, current_plan=current["plan_ref"],
                changed=current["plan_ref"] != item["plan"] or docs != item.get("documents"))


def listing(store, run):
    with store._lock:
        return [_present(store, json.loads(r[0])) for r in store.db.execute(
            "SELECT body FROM studio_decisions WHERE run=? ORDER BY created DESC", (run,)
        )]


def pause_if_waiting(pipeline, run):
    """Let independent branches finish. Stop polling when the remaining work needs a decision."""
    store = pipeline.db
    with store._lock:
        if not store.db.execute(
            "SELECT 1 FROM studio_decisions WHERE run=? AND state='open'", (run,)
        ).fetchone():
            return
    with store.tx() as db:
        items = pending(db, run)
        state = store.snapshot(run)
        for item in items:
            if item["task"] not in state["tasks"]:
                _save(db, dict(item, state="withdrawn"))
        blocked = store.board.decision_scope(run)
        if not blocked:
            return
        for tid, node in state["tasks"].items():
            if node["state"] == "running" or (tid not in blocked and node["state"] in ("ready", "failed")
                                               and not store.board.hold(run, tid)):
                return
        job = pipeline._read(store.board.info(run)["job"])
        if job["status"] != "running" or state["dispatch"] != "active":
            return
        store.set_dispatch(run, True, origin="decision")
        pipeline._update(job["id"], status="paused", decision_wait=True, timeout=0, error=None, failure=None,
                         activity="有产品取舍待确认，已保留其他分支的进度。")


def _existing(store, run, body):
    row = store.db.execute("SELECT body FROM studio_decisions WHERE run=? AND uid=?",
                           (run, body.get("uid"))).fetchone()
    if not row:
        raise InvalidReference("没有找到本次分歧。")
    item = json.loads(row[0])
    if body.get("task") and body["task"] != item["task"]:
        raise InvalidReference("讨论不属于这个节点。")
    return item


def submit(pipeline, project, run, body):
    """Collapse retries across the two windows, scoped to the exact discussion revision."""
    from ..outcome.followup import claim

    action = body["action"]
    apply = {"decision_discuss": discuss, "decision_confirm": decide, "decision_withdraw": withdraw}[action]
    request = body.get("request_id")
    if not request:
        return apply(pipeline, project, run, dict(body, _ref=None))
    store = pipeline.db
    identify(pipeline, project, run, body.get("task"))
    fingerprint = digest(project, run, action, body.get("uid"), body.get("token"), _text(body.get("text")))
    if body.get("visual_action"):
        fingerprint = digest(fingerprint, body.get("visual_action"), body.get("evidence"), body.get("card"))
    scope = ("discussion", run, fingerprint)
    with claim(store.board, run, request, action, fingerprint) as accepted:
        with store._lock:
            item = _existing(store, run, body)
            if (item.get("applied") == fingerprint
                    or any(m.get("reply_to") == fingerprint for m in item["messages"] + item.get("late", []))):
                return _present(store, item)
            if not accepted or scope in store.board.inflight:
                raise InvalidState("同一条答复已提交，请刷新讨论查看处理结果。")
            store.board.inflight.add(scope)
        try:
            return apply(pipeline, project, run, dict(body, _ref=fingerprint))
        finally:
            with store._lock:
                store.board.inflight.discard(scope)


def _read(store, run, body):
    item = _existing(store, run, body)
    if item["state"] != "open":
        raise InvalidState("这项分歧已处理，请查看最新决定。")
    view = _present(store, item)
    if not view.get("token") or body.get("token") != view["token"]:
        raise InvalidState("讨论、企划或影响范围有更新，请刷新后核对。")
    return item, view


def discuss(pipeline, project, run, body):
    """Private branch of conversation. The only write is a discussion turn."""
    from ..outcome.executors import for_run

    message = _text(body.get("text"))
    if not message:
        raise InvalidReference("请填写想和主理人讨论的内容。")
    store, board = pipeline.db, pipeline.db.board
    with store.tx():
        item, view = _read(store, run, body)
        task = item["task"]
        state, policy, job = identify(pipeline, project, run, task)
        _active(state, policy, job)
        cli = for_run(pipeline, run)
        if getattr(cli, "execution_backend", None) != policy["provider"]:
            raise InvalidState("当前执行器没有连接。可以直接填写决定。")
        reading = Reading(cli, topic=item["question"] + " " + message).bind(board, run, task)
        context = {k: view[k] for k in ("question", "options", "impact", "affected", "retained", "recommendation")}
        material = {k: reading.catalog[k] for k in ("product", "technology") if k in reading.catalog}
        notes = item["messages"]
        if len(notes) > 6 and reading.enabled:
            reading.sources["discussion"] = dump(notes)
            notes = notes[-6:]
        prompt, meta = reading.task_prompt(
            GUIDE, dict(action="discussion", task=task, goal=policy["goal"], question=redact(message)),
            dict(conflict=context, discussion=notes, confirmed=policy.get("clarification"),
                 prior_decisions=effective(store, run, task)), material, include_product=True
        )
        board.reserve(run)
    started = board.begin(run)
    try:
        # Do not publish draft suggestions into the execution journal or blackboard.
        with reading.attached(None), cli_node("task", run, task + ":discussion:" + item["uid"][:10],
                                             project_id=project, remaining=policy["max_seconds"] - policy["seconds"]):
            answer = _text(cli.run(prompt, mode="ask"))
    finally:
        board.charge(run, started)
    if not answer:
        raise InvalidState("本次讨论没有收到回复，请保留问题后重试。")
    with store.tx() as db:
        item = _existing(store, run, body)
        reply = redact(dict(question=message, answer=answer, at=time.time(), reply_to=body.get("_ref")))
        if item["state"] != "open" or _present(store, item).get("token") != body.get("token"):
            # A late draft is useful to the operator, but never becomes evidence or model context.
            item.setdefault("late", []).append(reply)
        else:
            item["messages"].append(reply)
        _save(db, item)
        return _present(store, item)


def _revise(pipeline, job, policy, item):
    if not policy.get("documents"):
        return None
    store = pipeline.db
    spec = pipeline.workspace.reviews.get(job["project_id"])["versions"][-1]
    if documents.binding(job, spec) != policy["documents"]["binding"]:
        raise InvalidState("基础方案已有变化，请先核对本轮绑定的方案。")
    docs = documents.read_pinned(store, policy)
    heading = f"用户确认的补充决定 · {item['task']}"
    change = (f"\n\n## {heading}\n\n**执行决定** {item['resolution']}\n\n**影响范围** "
              + "、".join(item["affected"])
              + "\n\n同一事项按最新确认的决定执行，其他要求和验收条件保持不变。")
    for kind in ("product", "technology"):
        suffix = change
        if kind == "technology":
            suffix += "\n\n沿用未受影响的提交，按这个决定调整衔接，复测受影响场景和最终用户入口。"
        documents.insert(store, job, spec, kind, docs[kind] + suffix, "用户确认", heading)
    ref = documents.pin(store, job, spec)
    current, _ = store._task_map(store.db, item["run"])
    store.db.execute("UPDATE outcome_runs SET settings=json_set(settings,'$.documents',json(?)) WHERE run=?",
                     (dump(ref), item["run"]))
    store.db.execute("UPDATE outcome_plans SET settings=json_set(settings,'$.documents',json(?)) "
                     "WHERE project=? AND plan=? AND version=?",
                     (dump(ref), job["project_id"], current["plan_id"], current["plan_version"]))
    return ref["revisions"]


def _continue(pipeline, state, policy, job, *, repair=False):
    """Wake automatic work only for the pause we own, or a targeted repair of a failed job."""
    waiting = job.get("decision_wait") and job["status"] == "paused"
    if not (waiting or (repair and job["status"] == "failed")):
        return False
    if state["mode"] != "auto" or policy["stop_reason"]:
        if waiting and not pending(pipeline.db.db, state["id"]):
            pipeline._update(job["id"], decision_wait=False, activity="已保存讨论结果，等待恢复运行。")
        return False
    if state["dispatch"] == "paused":
        pipeline.db.set_dispatch(state["id"], False, origin="decision")
    pipeline._update(job["id"], status="running", decision_wait=False, gate=None,
                     activity="按确认的决定继续复验" if repair else "沿用原来的方案继续执行",
                     error=None, failure=None, timeout=0)
    return True


def withdraw(pipeline, project, run, body):
    """Cancel an operator's tentative question without changing a verified product or its history."""
    store = pipeline.db
    with pipeline.review_lock, store.tx() as db:
        item, view = _read(store, run, body)
        if not item.get("manual"):
            raise InvalidState("主理人上报的产品分歧还需要你的明确决定。")
        state, policy, job = identify(pipeline, project, run, item["task"])
        _active(state, policy, job)
        item.update(state="withdrawn", applied=body.get("_ref"), withdrawn=time.time(),
                    affected=view["affected"], retained=view["retained"])
        _save(db, item)
        store._emit(db, run, "decision.withdrawn", item["task"], payload=dict(uid=item["uid"]))
        store._bump(db, run)
        pipeline._event(job["id"], item["task"] + " 已撤回讨论，保留原方案和已有成果")
        start = _continue(pipeline, state, policy, job)
    if start:
        pipeline._spawn(job["id"])
    return item


def decide(pipeline, project, run, body):
    """Apply one explicit answer and resume the original run. No permission escalation."""
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise InvalidReference("请填写最终决定。")
    store, start = pipeline.db, False
    with pipeline.review_lock, store.tx() as db:
        item, view = _read(store, run, body)
        task = item["task"]
        state, policy, job = identify(pipeline, project, run, task)
        _active(state, policy, job)
        if view["busy"] or store.board.hold(run, task):
            raise InvalidState("受影响分支仍在执行或已接管，停稳并交还后可应用。")
        item.update(state="decided", applied=body.get("_ref"), resolution=redact(text.strip()), decided=time.time(),
                    affected=view["affected"], retained=view["retained"], applied_plan=state["plan_ref"])
        if item.get("visual"):
            from .art_review import resolve
            resolve(pipeline, job, item, body)
        item["revisions"] = _revise(pipeline, job, policy, item)
        _save(db, item)
        from ..outcome.interventions import record

        record(db, run, "product", item["uid"], task, "decision")
        retained = (item.get("visual", {}).get("outcome") in ("accept", "baseline", "defer")
                    and state["tasks"][task]["state"] == "done")
        if not retained:
            store.board.operate(project, run, task, dict(
                intent="repair", owner="user-decision", request_id="decision-"+item["uid"],
                text="用户已确认本次取舍，按 confirmed.resolutions 中的最终决定继续，复验受影响行为。"
            ))
        store._emit(db, run, "decision.confirmed", task,
                    payload=dict(uid=item["uid"], text=item["resolution"], affected=item["affected"]))
        pipeline._event(job["id"], task + " 已确认产品决定，沿用未受影响的成果", item["resolution"][:350])
        start = _continue(pipeline, state, policy, job, repair=not retained)
    if start:
        pipeline._spawn(job["id"])
    return item
