"""Revisit a single technical decision without reopening the product requirement."""

from __future__ import annotations

import json
import threading

from ..codebuddy_runtime import cli_node
from ..contracts import InvalidReference, InvalidState, NotFound
from ..outcome.changes import amend, impact
from ..outcome.executors import for_run
from ..outcome.operations import _active, dispatch, identify
from ..outcome.protocol import Blocked, digest, dump, object_reply, redact
from .briefing import Reading
from .documents import binding, insert, pin, read_pinned

ADVISE = """你是技术复议的独立评审人。针对这一个具体问题，结合真实失败与目前的技术规划，
比较保留现方案和可行替代方案。列出证据、代价、可复用的已完成成果以及应补做的验证。
不要重新设计整个产品、扩大授权或改动文件。只给出供主理人参考的判断。"""

DECIDE = """你是项目主理人。核对独立评审的建议和原始需求，决定怎样解决本次技术问题。
保留可复用成果，只调整必要的依赖、实现和检查。技术路线可修改，不能削弱原始用户要求或更改敏感授权。
给出一个简短对象 {"agreement":"替代或沿用的技术决定及理由","strategy":"具体落地与复验方式"}。
需要改前置依赖才提供 depends_on（完整的新依赖编号列表），需要插入新开发任务才提供 repair（具体标题）。
也可以增加 role 指定负责角色。只有互斥产品承诺、实质范围变化或敏感授权才返回 {"decision_request":{"question":"分歧","impact":"影响","options":["可行选择"],"recommendation":"建议与理由"}}。
"""


def history(store, run):
    with store._lock:
        return [
            json.loads(r[0])
            for r in store.db.execute(
                "SELECT data FROM studio_run_reviews WHERE run=? ORDER BY rowid DESC", (run,)
            )
        ]


def _get(store, run, uid):
    with store._lock:
        row = store.db.execute(
            "SELECT data FROM studio_run_reviews WHERE run=? AND uid=?", (run, uid)
        ).fetchone()
        if not row:
            raise NotFound("没有找到这次技术复议。")
        return json.loads(row[0])


def _save(store, item, **changes):
    item.update(redact(changes), updated=store.now().isoformat())
    with store.tx() as db:
        db.execute(
            "INSERT INTO studio_run_reviews VALUES(?,?,?,?,?) ON CONFLICT(run,uid) DO UPDATE SET data=excluded.data",
            (item["run"], item["uid"], item["task"], dump(item), item["updated"]),
        )
    return item


def update_design(pipeline, run, job, policy, task, reason, agreement, strategy):
    """Pin a new technical revision on this run and plan only. Preserve the approved product text."""
    if not policy.get("documents"):
        return
    store = pipeline.db
    docs = read_pinned(store, policy)
    spec = pipeline.workspace.reviews.get(job["project_id"])["versions"][-1]
    if policy["documents"]["binding"] != binding(job, spec):
        raise InvalidState("当前运行绑定的产品版本已改变，请先核对。")
    old = docs["technology"]
    entry = f"\n\n## 技术变更 · {task}\n\n**问题** {reason}\n\n**当前决定** {agreement}\n\n**执行与复验** {strategy}"
    insert(store, job, spec, "technology", old + entry, "主理人", reason)
    ref = pin(store, job, spec)
    current, _ = store._task_map(store.db, run)
    store.db.execute(
        "UPDATE outcome_runs SET settings=json_set(settings,'$.documents',json(?)) WHERE run=?",
        (dump(ref), run),
    )
    store.db.execute(
        "UPDATE outcome_plans SET settings=json_set(settings,'$.documents',json(?)) "
        "WHERE project=? AND plan=? AND version=?",
        (dump(ref), job["project_id"], current["plan_id"], current["plan_version"]),
    )
    store._emit(store.db, run, "technology.revised", task, payload=dict(reason=reason, documents=ref))
    return ref["revisions"]["technology"]


def apply(pipeline, project, run, uid):
    store = pipeline.db
    with pipeline.review_lock, store.tx():
        item = _get(store, run, uid)
        if item["project"] != project:
            raise NotFound("技术复议不属于当前项目。")
        if item["state"] == "applied":
            return item
        if item["state"] != "proposed":
            raise InvalidState("本次复议还没有可应用的方案。")
        task = item["task"]
        state, policy, job = identify(pipeline, project, run, task)
        _active(state, policy, job)
        if state["plan_ref"] != item["plan"] or policy.get("documents") != item["documents"]:
            raise InvalidState("编排或技术规划已有新版本。已保留本次讨论，请按最新情况重新评估。")
        choice = item["decision"]
        if impact(store, run, task)["busy"]:
            return _save(store, item, note="相关任务正在工作，结论已保留。停稳后可应用。")
        if store.board.hold(run, task):
            return _save(store, item, note="任务已接管，交还后可应用复议结论。")
        data = dict(reason=item["question"], agreement=choice["agreement"], strategy=choice["strategy"])
        if choice.get("repair") or choice.get("depends_on") is not None:
            change = amend(
                store,
                run,
                task,
                reason=data["strategy"],
                repair=choice.get("repair"),
                depends_on=choice.get("depends_on"),
            )
        else:
            change = impact(store, run, task)
        version = update_design(pipeline, run, job, policy, task, **data)
        receipt = dispatch(
            pipeline,
            project,
            run,
            task,
            dict(
                intent="amend",
                request_id="review-" + digest(uid),
                owner="steward",
                text=data["agreement"] + "\n" + data["strategy"],
                role=str(choice.get("role") or "") or None,
            ),
            operator=not item.get("automatic"),
        )
        result = _save(
            store, item, state="applied", note="", scope=receipt.get("impact") or change, technology=version
        )
        pipeline._event(job["id"], task + " 技术复议已应用", data["strategy"])
        return result


def _ask(pipeline, item, role, guide, context):
    run, task = item["run"], item["task"]
    store = pipeline.db
    board = store.board
    with store._lock:
        state, policy, job = identify(pipeline, item["project"], run, task)
        _active(state, policy, job)
        cli = for_run(pipeline, run)
        if getattr(cli, "execution_backend", None) != policy["provider"]:
            raise Blocked("capability", "该运行的执行器不可用。")
        board.reserve(run)
    started = board.begin(run)
    try:
        reading = Reading(cli, topic=dump([context["question"], context["observed_error"]])).bind(board, run, task)
        material = dict(context, technology=reading.document("technology", context.get("technology")))
        prompt, meta = reading.task_prompt(guide, dict(action="design", role=role), material, {})
        current = (state["tasks"][task]["attempts"] or [{}])[-1]
        seq = board.put(run, task, current.get("id"), "design_prompt",
                        dict(action="design", role=role, text=prompt, **reading.trace(meta)))
        from ..outcome import sourcing

        with (
            reading.attached(seq),
            sourcing.session(store, policy.get("job"), "reconsider", task=task, run=run),
            cli_node(
                "task",
                run,
                task + ":design:" + role,
                project_id=item["project"],
                steward_job=policy.get("job") if role == "lead" else None,
                remaining=policy["max_seconds"] - policy["seconds"],
            ),
        ):
            return cli.run(prompt, mode="ask")
    finally:
        board.charge(run, started)


def _conduct(pipeline, item):
    store = pipeline.db
    run, task = item["run"], item["task"]
    with store._lock:
        state, policy, job = identify(pipeline, item["project"], run, task)
        current = (state["tasks"][task]["attempts"] or [{}])[-1]
        record = (store.board.get(current["id"]) or {}) if current else {}
        context = redact(
            dict(
                goal=policy.get("goal"),
                decisions=policy.get("decisions"),
                task=task,
                question=item["question"],
                evidence=record.get("last_results"),
                observed_error=current.get("error"),
                proposal=record.get("proposal"),
                plan=store.board.shared(run),
                technology=read_pinned(store, policy).get("technology"),
            )
        )
        key = job["id"]
    pipeline._event(key, task + " 正在复议技术方案", item["question"])
    perspective = _ask(pipeline, item, "advisor", ADVISE, context)
    _save(store, item, state="deciding", opinion=perspective)
    context["advice"] = item["opinion"]
    raw = _ask(pipeline, item, "lead", DECIDE, context)
    try:
        proposal = object_reply(raw)
    except ValueError:
        _save(store, item, reply=raw)
        raise
    if proposal.get("decision_request"):
        from .decisions import propose

        case = propose(pipeline, run, task, proposal["decision_request"])
        return _save(store, item, state="decision", uid_ref=case["uid"], note=case["question"])
    if proposal.get("blocked"):
        return _save(store, item, state="blocked", note=str(proposal["blocked"]))
    if not all(isinstance(proposal.get(k), str) and proposal[k].strip() for k in ("agreement", "strategy")):
        _save(store, item, reply=raw)
        raise InvalidReference("本次讨论没有得出可执行的决定，原方案保持不变。")
    _save(store, item, state="proposed", decision=proposal, note="")
    return apply(pipeline, item["project"], run, item["uid"])


def conduct(pipeline, item):
    try:
        return _conduct(pipeline, item)
    except Exception as exc:
        # Preserve any advice already paid for. A stale response must never override a newer plan.
        current = _get(pipeline.db, item["run"], item["uid"])
        if current["state"] == "applied":
            return current
        return _save(pipeline.db, current, state="failed", note=str(exc))


def start(pipeline, project, run, task, body, *, automatic=False):
    store = pipeline.db
    uid = body.get("request_id")
    question = body.get("question")
    if (
        not isinstance(uid, str)
        or not 1 <= len(uid) <= 160
        or not isinstance(question, str)
        or not question.strip()
    ):
        raise InvalidReference("请填写本次要复议的具体技术问题。")
    question = redact(question.strip())
    with store.tx():
        state, policy, job = identify(pipeline, project, run, task)
        all_items = history(store, run)
        for item in all_items:
            if item["uid"] == uid:
                if item["task"] != task or item["question"] != question:
                    raise InvalidReference("复议编号已用于另一项决定。")
                return item
        _active(state, policy, job)
        if body.get("version", state["plan_ref"]["version"]) != state["plan_ref"]["version"]:
            raise InvalidState("编排已改变，请核对后重新发起。")
        if any(i["task"] == task and i["state"] in ("reviewing", "deciding") for i in all_items):
            raise InvalidState("这个节点已有一次技术复议在进行中。")
        item = _save(
            store,
            dict(
                run=run,
                uid=uid,
                project=project,
                task=task,
                question=question,
                automatic=automatic,
                plan=state["plan_ref"],
                documents=policy.get("documents"),
                state="reviewing",
            ),
        )
    if automatic:
        return conduct(pipeline, item)
    threading.Thread(target=conduct, args=(pipeline, dict(item)), daemon=True, name="design-review").start()
    return item


def recover(store):
    """An application exit is not a completed review. Do not reissue a paid call on startup."""
    with store.tx() as db:
        db.execute(
            "UPDATE studio_run_reviews SET data=json_set(data,'$.state','failed','$.note',?) "
            "WHERE json_extract(data,'$.state') IN ('reviewing','deciding')",
            ("上次复议因工作台关闭而中断，已保留现有意见与原规划。",),
        )
