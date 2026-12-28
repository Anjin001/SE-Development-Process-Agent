"""Task-local Codex arguments. The planner recommends a tier, never a binary or account."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from contextvars import ContextVar

from ..contracts import InvalidReference, InvalidState
from .protocol import digest, redact

_current = ContextVar("task_model_arguments", default=None)
_steward = ContextVar("steward_job", default=None)
TIERS = ("light", "normal", "deep")
LABELS = {"light": "轻量", "normal": "常规", "deep": "深度", "custom": "单独指定"}
GUIDE = """
用户已开启按工作难度派发。按工作量、依赖、失败代价和验证难度判断，每个任务可用 model_tier 给出建议，
model_reason 用一句话写依据。light 适合边界清楚且容易验证的改动，normal 沿用项目常规配置，deep 用于需要深入推演的难题。
用户写在 deep_focus 中的工作优先交给 deep，尽量单独拆出，其他任务依实际需要分配。只建议档位，勿指定账号、模型或参数。"""


def _profile(part):
    from ..cli_registry import model_name
    from ..codex_runtime import Codex

    if not isinstance(part, dict) or part.get("effort") not in Codex.effort_levels:
        raise InvalidReference("请为任务选择 Codex 思考与执行模式。")
    try:
        model = model_name(part.get("model"))
    except ValueError as exc:
        raise InvalidReference(str(exc)) from exc
    if not model:
        raise InvalidReference("请填写 Codex 模型标识。")
    return dict(model=model, effort=part["effort"])


@contextmanager
def steward(job):
    """Bind only the project owner's call, without changing the shared executor."""
    token = _steward.set(job)
    try:
        yield
    finally:
        _steward.reset(token)


def steward_arguments(profiles):
    job = _steward.get()
    return _profile(profiles[job]) if job and job in profiles else {}


def validate(value):
    if value is None or value is False or value == {}:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("focus", ""), str):
        raise InvalidReference("请核对任务模型偏好。")
    if len(value.get("focus", "")) > 750:
        raise InvalidReference("请简要说明需要深度推理的工作。")
    result = dict(focus=redact(value.get("focus", "").strip()))
    for tier in ("light", "deep"):
        result[tier] = _profile(value.get(tier))
    return result


def _identity(task):
    return digest(task["id"], task["title"], task.get("completion_condition"))


def capture(proposal, tasks, config):
    result = {}
    if not config:
        return result
    # normalize() generates T1…Tn from proposal order. A plan may later be
    # topologically sorted or edited. Never give a neighbouring task its allocation.
    by_id = {task["id"]: task for task in tasks}
    for position, unit in enumerate(proposal.get("tasks") or proposal.get("modules") or [], 1):
        task = by_id.get(f"T{position}")
        if not task or not isinstance(unit, dict) or unit.get("model_tier") not in TIERS:
            continue
        note = unit.get("model_reason")
        result[task["id"]] = dict(
            tier=unit["model_tier"],
            task=_identity(task),
            reason=redact(note.strip()[:240]) if isinstance(note, str) else "",
        )
    return result


def supported(policy, row):
    return bool(
        policy
        and row
        and policy.get("provider") == "codex"
        and not (policy.get("switched_executor") or row.get("switched_executor"))
    )


def select(policy, row, task):
    if not supported(policy, row):
        return None
    config = row["settings"].get("task_models")
    identity = _identity(task)
    custom = (row.get("task_choices") or {}).get(task["id"]) or {}
    manual = custom.get("run") == row.get("run_id") and custom.get("task") == identity
    # Explicit per-node choices are independent of enabling planner recommendations.
    if manual and custom.get("tier") == "custom":
        return dict(tier="custom", source="operator", reason="仅为此节点指定", **_profile(custom))
    if not config:
        return None
    suggested = (policy.get("model_assignments") or {}).get(task["id"]) or {}
    if manual:
        tier, source, reason = custom["tier"], "operator", "手动指定此节点"
    elif suggested.get("task") == identity:
        tier, source = suggested["tier"], "planner"
        reason = suggested["reason"] or "主理人按任务难度分配"
    else:
        tier, source, reason = "normal", "default", "没有适用的分配建议，沿用执行器设置"
    return dict(tier=tier, source=source, reason=reason, **config.get(tier, {}))


def for_call(worker):
    policy = worker.policy
    if not policy.get("job") or getattr(worker.cli, "execution_backend", "") != "codex":
        return None
    with worker.board.store._lock:
        found = worker.board.db.execute(
            "SELECT payload FROM steward_jobs WHERE id=?", (policy["job"],)
        ).fetchone()
    if not found:
        return None
    row = json.loads(found[0])
    if row.get("run_id") != worker.run:
        return None
    picked = select(policy, row, worker.task)
    if picked and picked["tier"] == "normal":
        picked.update(
            model=getattr(worker.cli, "model_id", "") or "",
            effort=getattr(worker.cli, "reasoning_effort", "")
            or os.getenv("SE_AGENT_CODEX_REASONING_EFFORT", "low"),
        )
    return picked


@contextmanager
def dispatch(picked):
    token = _current.set(picked if picked and picked["tier"] != "normal" else None)
    try:
        yield
    finally:
        _current.reset(token)


def arguments():
    return _current.get() or {}


def last_calls(store, run):
    # Each receipt describes the arguments requested, not a provider's bill or response.
    rows = store.db.execute(
        "SELECT task,body FROM outcome_journal WHERE seq IN "
        "(SELECT MAX(seq) FROM outcome_journal WHERE run=? AND kind='task_model' GROUP BY task)",
        (run,),
    )
    return {r[0]: json.loads(r[1]) for r in rows}


def configure(pipeline, key, body):
    from .operations import _active, identify

    with pipeline.db.tx():
        row = pipeline._read(key)
        if (
            row.get("outcome_provider") != "codex"
            or row.get("switched_executor")
            or row["status"] in ("completed", "cancelled")
        ):
            raise InvalidState("本轮未使用可调整的 Codex 执行器，或已经结束。")
        config = row["settings"].get("task_models")
        if body.get("task"):
            run, tid, tier = row.get("run_id"), body["task"], body.get("tier")
            if not run or body.get("run") != run:
                raise InvalidReference("本轮执行已改变，请刷新任务。")
            if tier not in ("auto", "custom") and (not config or tier not in TIERS):
                raise InvalidReference("请启用本轮按难度分配后再指定档位。")
            state, policy, job = identify(pipeline, row["project_id"], run, tid)
            _active(state, policy, job)
            ref = state["plan_ref"]
            if (
                not supported(policy, job)
                or state["tasks"][tid]["state"] == "done"
                or ref != body.get("plan")
            ):
                raise InvalidState("任务已完成或编排发生变化，请刷新后再选择。")
            tasks = pipeline.db.plan_tasks(row["project_id"], ref["id"], ref["version"])
            task = next(t for t in tasks if t["id"] == tid)
            choices = dict(row.get("task_choices") or {})
            if tier == "auto":
                choices.pop(tid, None)
            else:
                profile = _profile(body.get("profile")) if tier == "custom" else {}
                choices[tid] = dict(run=run, task=_identity(task), tier=tier, **profile)
            pipeline._update(key, task_choices=choices)
            title = tid + " · " + LABELS.get(tier, "恢复默认分配")
            if tier == "custom":
                title += " · " + profile["model"] + " · " + profile["effort"]
        else:
            if config != body.get("previous"):
                raise InvalidState("任务模型设置已改变，请重新打开确认。")
            updated = validate(body.get("config"))
            choices = row.get("task_choices") or {}
            if not updated:
                choices = {tid: c for tid, c in choices.items() if c.get("tier") == "custom"}
            pipeline._update(
                key,
                settings=dict(row["settings"], task_models=updated),
                task_choices=choices,
            )
            title = "已更新按难度分配" if updated else "已关闭按难度分配，保留单独指定的节点"
        pipeline._event(key, title, "仅影响后续开发调用，保留当前进度和项目总预算。")
        return {"ok": True}
