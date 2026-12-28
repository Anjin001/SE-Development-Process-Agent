"""Explicit per-run fallback. A change never silently reconfigures another project."""

import json
import re

from ..contracts import InvalidReference, InvalidState
from .capabilities import probe
from .operations import _active, identify
from .protocol import Blocked, category, dump, redact


def factory(registry, dbpath, key):
    from ..cli_registry import SUPPORTED, client, discover, event_paths

    if key not in SUPPORTED or dbpath == ":memory:":
        raise InvalidReference("仅支持已接入本机工作台的项目执行器。")
    executable = discover(key, registry.state.get(key))
    if not executable:
        raise InvalidState("未找到所选执行器，请先核对本机配置。")
    return client(key, event_paths(dbpath)[key], executable, registry.model(key), registry.effort(key),
                  steward_models=registry.state.get("steward_models"))


def fallback_policy(value):
    """Keep an explicit model pin. Opting in never creates a client or spends a call."""
    model = value.get("model") if isinstance(value, dict) else None
    if (
        not isinstance(model, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}", model)
        or value.get("authorized") is not True
        or value.get("provider") != "codex"
    ):
        raise InvalidReference("请选择备用执行器并指定本轮授权使用的模型。")
    return dict(provider="codex", model=model, authorized=True)


def bound_client(pool, policy):
    policy = fallback_policy(policy)
    cli = pool.runtime_factory(policy["provider"])
    if getattr(cli, "execution_backend", None) != policy["provider"]:
        raise InvalidState("备用执行器与授权的类型不匹配。")
    cli.model_id = policy["model"]
    cli.model = "Codex · " + policy["model"]
    return cli


def for_job(pipeline, row):
    pool = pipeline.workspace.dispatch
    key = "discussion:" + row["id"]
    if key not in pool.project_runtimes:
        pool.project_runtimes[key] = bound_client(pool, row["switched_executor"])
    return pool.project_runtimes[key]


def switch_discussion(pipeline, row):
    """Continue the saved step on explicit credit exhaustion, never on an idle timeout."""
    policy = row["settings"].get("quota_fallback")
    if not policy or row.get("outcome_provider") != "codebuddy" or row.get("switched_executor"):
        return False
    from .dialog import stage_context

    key = row["id"]
    with pipeline.db.tx():
        current = pipeline._read(key)
        if current["status"] != "running" or current.get("run_id") or current.get("fallback_probe_attempted"):
            return False
        pipeline._update(key, fallback_probe_attempted=True)
        pipeline._event(key, "CodeBuddy 额度已用完，正在自检本轮备用执行器", policy["model"])
    pool = pipeline.workspace.dispatch
    cli = bound_client(pool, policy)
    with stage_context(pipeline, row):
        report = probe(cli, refresh=True)
    if not report["ready"]:
        raise InvalidState(report.get("error") or "备用执行器未通过实测")
    with pipeline.db.tx():
        current = pipeline._read(key)
        if current["status"] != "running" or current.get("run_id") or current["stage"] != row["stage"]:
            return False
        pool.project_runtimes["discussion:" + key] = cli
        pipeline._update(key, outcome_provider="codex", switched_executor=policy)
        pipeline._event(key, "切换到本轮授权的 Codex，继续当前步骤", policy["model"])
    return True


def restore_bound(pipeline, row, info=None):
    """Restore only a recorded, already completed quota switch, never an unused backup."""
    policy = row.get("switched_executor")
    if not policy:
        return None
    expected = fallback_policy(policy)
    if (
        row.get("outcome_provider") != expected["provider"]
        or row["settings"].get("quota_fallback") != expected
    ):
        raise InvalidState("本轮执行器记录和原授权不一致。")
    rid = row.get("run_id")
    if not rid:
        return for_job(pipeline, row)
    if (
        not info
        or info.get("job") != row["id"]
        or info.get("switched_executor") != expected
        or info.get("provider") != expected["provider"]
    ):
        raise InvalidState("没有可恢复的执行器切换记录。")
    pool = pipeline.workspace.dispatch
    if rid not in pool.project_runtimes:
        pool.project_runtimes[rid] = bound_client(pool, expected)
    return pool.project_runtimes[rid]


def for_run(pipeline, rid):
    return pipeline.workspace.dispatch.project_runtimes.get(rid) or pipeline.agent()


def active_calls(pipeline, run):
    agent = for_run(pipeline, run["id"])
    check = getattr(agent, "in_progress", None)
    if not callable(check):
        return set()
    return {tid for tid in run["tasks"] if check(("task", run["id"], tid), run["project_id"])}


def _write(db, run, **fields):
    settings = json.loads(db.execute("SELECT settings FROM outcome_runs WHERE run=?", (run,)).fetchone()[0])
    db.execute("UPDATE outcome_runs SET settings=? WHERE run=?", (dump(redact({**settings, **fields})), run))


def authorize(pipeline, pid, rid, body):
    from . import interventions

    store = pipeline.db
    state, info, job = identify(pipeline, pid, rid)
    _active(state, info, job)
    key = body.get("provider")
    pool = pipeline.workspace.dispatch
    if not key:
        with store.tx() as db:
            pool.spares.pop(rid, None)
            _write(db, rid, fallback=None, deferred_fallback=None)
            store._emit(db, rid, "executor.revoked")
            if info.get("fallback") or info.get("deferred_fallback"):
                interventions.operator(db, job, "revoke", body.get("request_id"), origin="authorization")
        return dict(fallback=None)
    if body.get("authorized") is not True:
        raise InvalidReference("请明确授权该执行器在本轮读取项目并使用其额度。")
    if key == info["provider"] and key == getattr(for_run(pipeline, rid), "execution_backend", None):
        raise InvalidState("本轮已使用这个执行器。")
    cli = pool.runtime_factory(key)
    if getattr(cli, "execution_backend", None) != key:
        raise InvalidState("所选执行器与实际绑定不一致。")
    store.board.reserve(rid, probe=True)
    started = store.board.begin(rid)
    try:
        report = probe(cli, refresh=True, browser=info.get("browser", False))
    finally:
        store.board.charge(rid, started)
    if not report["ready"] or info.get("browser") and not report.get("browser"):
        raise InvalidState(
            "备用执行器实测未通过。" + str(report.get("error") or report.get("browser_error") or "")
        )
    with store.tx() as db:
        state, info, job = identify(pipeline, pid, rid)
        _active(state, info, job)
        if info["provider"] == key:
            pool.project_runtimes[rid] = cli
            _write(db, rid, environment=report)
        else:
            pool.spares[rid] = cli
            _write(db, rid, fallback=key, deferred_fallback=None)
        store._emit(db, rid, "executor.authorized", payload=dict(provider=key))
        interventions.operator(db, job, "provider", body.get("request_id"), origin="authorization")
    return dict(fallback=key, environment=report)


def switch(pipeline, run, info):
    """Drain in-flight calls, then migrate only this run at a checkpoint."""
    rid = run["id"]
    pool = pipeline.workspace.dispatch
    provider = info.get("fallback")
    if not provider or category(info.get("stop_reason", "")) != "quota":
        return False
    if any(t["state"] == "running" for t in run["tasks"].values()) or active_calls(pipeline, run):
        return True
    store = pipeline.db
    policy = info.get("deferred_fallback")
    if policy and rid not in pool.spares:
        with store.tx() as db:
            current = store.board.info(rid)
            if (
                current.get("deferred_fallback") != policy
                or current.get("fallback_probe_attempted")
                or pipeline._current_status(info["job"]) != "running"
            ):
                return False
            store.board.reserve(rid, probe=True)
            _write(db, rid, fallback_probe_attempted=True)
            pipeline._event(info["job"], "CodeBuddy 额度已用完，正在自检本轮备用执行器", policy["model"])
        started = store.board.begin(rid)
        try:
            cli = bound_client(pool, policy)
            report = probe(cli, refresh=True, browser=info.get("browser", False))
            if not report["ready"] or info.get("browser") and not report["browser"]:
                raise InvalidState(
                    report.get("error") or report.get("browser_error") or "备用执行器自检未通过"
                )
        except Exception as exc:
            raise Blocked("capability", "备用执行器未通过实测。" + str(exc)) from exc
        finally:
            store.board.charge(rid, started)
        with store.tx() as db:
            info = store.board.info(rid)
            if info.get("deferred_fallback") != policy or category(info["stop_reason"]) != "quota":
                return False
            pool.spares[rid] = cli
    with store.tx() as db:
        cli = pool.spares.get(rid)
        if getattr(cli, "execution_backend", None) != provider:
            raise Blocked("quota", "主执行器额度已用完。本机服务重启后请重新授权备用执行器。")
        if pipeline._current_status(info["job"]) != "running":
            return False
        live = store.snapshot(rid)
        if (any(t["state"] == "running" for t in live["tasks"].values()) or active_calls(pipeline, live)
                or live.get("revision") != run.get("revision")):
            return True
        run = live
        before = info["provider"]
        if (
            store.board.info(rid).get("fallback") != provider
            or info["calls"] >= info["max_calls"]
            or info["seconds"] >= info["max_seconds"]
        ):
            return False
        _write(
            db,
            rid,
            provider=provider,
            fallback=None,
            deferred_fallback=None,
            switched_executor=policy,
            environment=cli.project_capabilities,
        )
        if policy:
            pipeline._update(info["job"], switched_executor=policy, outcome_provider=provider)
        db.execute("UPDATE outcome_runs SET stop_reason='' WHERE run=?", (rid,))
        store._emit(db, rid, "executor.switched", payload=dict(previous=before, provider=provider))
        pipeline._event(info["job"], f"{before} 额度已用完，切换到本轮已授权的 {provider}")
        for task in run["tasks"].values():
            if task["state"] == "failed" and not store.board.hold(rid, task["task_id"]):
                store.retry(rid, task["task_id"], note="已切换执行器，从中断现场继续。")
        if run["dispatch"] == "paused":
            store.set_dispatch(rid, False, origin="system")
        pool.project_runtimes[rid] = pool.spares.pop(rid)
    return True
