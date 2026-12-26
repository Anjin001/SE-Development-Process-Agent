"""Resolve an executor mismatch before dispatch. Never interpret it as a quota failure.

The operator can choose the current, configured runtime for this project only.
An existing execution or a working fallback has its own recovery protocol.
"""

from __future__ import annotations

from ..contracts import InvalidReference, InvalidState
from ..outcome.protocol import digest
from . import documents


def discussion_client(pipeline, row, *, active=False):
    """Honor the per-project fallback. Reading a page must not spawn an executor."""
    if row.get("switched_executor") and not row.get("run_id"):
        if active:
            from ..outcome.executors import for_job

            return for_job(pipeline, row)
        return pipeline.workspace.dispatch.project_runtimes.get("discussion:" + row["id"])
    client = pipeline.agent()
    if active:
        require_binding(row, client)
    return client


def mismatch(row, client):
    if (
        not documents.enabled(row)
        or row.get("run_id")
        or row.get("switched_executor")
        or row["status"] in ("cancelled", "completed")
    ):
        return None
    previous = row.get("outcome_provider")
    actual = getattr(client, "execution_backend", None)
    if not previous or previous == actual:
        return None
    model = getattr(client, "model_id", "") or ""
    effort = getattr(client, "reasoning_effort", "") or ""
    observed = [
        row["id"],
        row["phase"],
        row["stage"],
        row["status"],
        row["gate"],
        row.get("confirmed_versions"),
        row.get("planning_calls"),
        previous,
        actual,
        model,
        effort,
    ]
    return dict(
        bound=previous,
        active=actual,
        model=model,
        effort=effort,
        token=digest(observed),
        can_bind=bool(
            actual
            and callable(getattr(client, "run", None))
            and row["status"] in ("gate", "failed", "paused")
        ),
    )


def require_binding(row, client):
    conflict = mismatch(row, client)
    if conflict:
        target = conflict["active"] or "未配置"
        raise InvalidState(
            f"本轮绑定 {conflict['bound']}，当前执行器为 {target}。"
            "进度已保存。请在项目概览核对执行器，或恢复原配置再继续。"
        )


def can_reopen(pipeline, row):
    """Only offer a return before a plan for this round has been published."""
    if (
        not documents.enabled(row)
        or row.get("run_id")
        or row.get("stage") != "plan"
        or row.get("status") not in ("paused", "failed")
        or row.get("plan_checkpoint")
        or not row.get("project_id")
        or row.get("clarification_hold")
    ):
        return None
    old = (row.get("confirmed_versions") or {}).get("spec")
    if not old or "spec" not in row.get("accepted", []) or not old.get("documents"):
        return None
    if pipeline.workspace.plans.latest(row["project_id"]):
        return None
    if old != pipeline._confirmation_ref(row, "spec"):
        return None
    return old


def bind(pipeline, key, body):
    if body.get("authorized") is not True:
        raise InvalidReference("请先核对本轮要使用的执行器和模型。")
    with pipeline.review_lock, pipeline.db.tx():
        row = pipeline._read(key)
        cli = pipeline.agent()
        option = mismatch(row, cli)
        if not option or not option["can_bind"] or body.get("token") != option["token"]:
            raise InvalidState("执行器或项目进度已变化，请刷新后重新核对。")
        if cli is not getattr(pipeline.workspace.dispatch.worker, "native_cli", None):
            raise InvalidState("项目主理人与开发执行器还未同步，请先检查执行器设置。")
        model = option["model"] or "本机默认模型"
        change = dict(
            previous=option["bound"],
            current=option["active"],
            model=option["model"],
            effort=option["effort"],
            stage=row["stage"],
            phase=row["phase"],
        )
        row.setdefault("executor_changes", []).append(change)
        row["outcome_provider"] = option["active"]
        # Clearing a failure must never start an operation or close a product gate.
        if row["status"] == "failed":
            row.update(status="paused", failure=None, timeout=0, error="")
        pipeline._save(row)
        note = f"本轮从 {option['bound']} 切换为 {option['active']} · {model}。已有文档和进度已保留，等待下一步。"
        pipeline._event(key, "已更新本轮执行器", note)
        pipeline._message(key, "steward", note)
    return dict(updated=True)


def reopen(pipeline, key, body):
    """Preserve confirmed documents and explicitly reopen visual choice without spending a call."""
    from . import design, visual_chat

    with pipeline.review_lock, pipeline.db.tx():
        row = pipeline._read(key)
        previous = can_reopen(pipeline, row)
        if not previous or body.get("confirmation") != previous:
            raise InvalidState("本轮已经推进或企划有变化，不能回到之前的选稿。")
        require_binding(row, pipeline.agent())
        before = dict(row, stage="confirm", gate="spec", status="gate")
        art = visual_chat._from_spec(pipeline, before, previous)
        accepted = [item for item in row["accepted"] if item not in ("spec", "plan")]
        versions = {k: v for k, v in row["confirmed_versions"].items() if k not in ("spec", "plan")}
        design._write(
            pipeline,
            row,
            art,
            stage="confirm",
            status="gate",
            gate="design",
            timeout=0,
            accepted=accepted,
            confirmed_versions=versions,
            prior_visual_confirmation=previous,
            failure=None,
            error="",
            visual_stop=None,
        )
        pipeline._event(key, "已从编排前的检查点回到选稿，保留企划与技术规划。")
        pipeline._message(
            key,
            "steward",
            "原企划和界面稿已保留。现在可以对比设计方向。正式采用后再修订企划，重新确认前不会开工。",
        )
    return dict(updated=True)
