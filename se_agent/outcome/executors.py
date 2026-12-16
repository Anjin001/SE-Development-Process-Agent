"""Explicit per-run fallback. A change never silently reconfigures another project."""

import json
import time
from pathlib import Path

from ..contracts import InvalidReference, InvalidState
from .capabilities import probe
from .operations import _active, identify
from .protocol import Blocked, category, dump, redact


def factory(registry, dbpath, key):
    from ..cli_registry import SUPPORTED, discover
    from ..codebuddy_runtime import CodeBuddy
    from ..codex_runtime import Codex

    if key not in SUPPORTED or dbpath == ":memory:":
        raise InvalidReference("仅支持已接入本机工作台的项目执行器。")
    executable = discover(key, registry.state.get(key))
    if not executable:
        raise InvalidState("未找到所选执行器，请先核对本机配置。")
    path = Path(dbpath).resolve()
    state = path.with_name(path.stem + ("-codex-cli.sqlite3" if key == "codex" else "-node-cli.sqlite3"))
    return (Codex if key == "codex" else CodeBuddy)(state, executable=executable)


def for_run(pipeline, rid):
    return pipeline.workspace.dispatch.project_runtimes.get(rid) or pipeline.agent()


def _write(db, run, **fields):
    settings = json.loads(db.execute("SELECT settings FROM outcome_runs WHERE run=?", (run,)).fetchone()[0])
    db.execute("UPDATE outcome_runs SET settings=? WHERE run=?", (dump(redact({**settings, **fields})), run))


def authorize(pipeline, pid, rid, body):
    store = pipeline.db
    state, info, job = identify(pipeline, pid, rid)
    _active(state, info, job)
    key = body.get("provider")
    pool = pipeline.workspace.dispatch
    if not key:
        with store.tx() as db:
            pool.spares.pop(rid, None)
            _write(db, rid, fallback=None)
            store._emit(db, rid, "executor.revoked")
        return dict(fallback=None)
    if body.get("authorized") is not True:
        raise InvalidReference("请明确授权该执行器在本轮读取项目并使用其额度。")
    if key == info["provider"] and key == getattr(for_run(pipeline, rid), "execution_backend", None):
        raise InvalidState("本轮已使用这个执行器。")
    cli = pool.runtime_factory(key)
    if getattr(cli, "execution_backend", None) != key:
        raise InvalidState("所选执行器与实际绑定不一致。")
    store.board.reserve(rid, probe=True)
    started = time.monotonic()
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
            _write(db, rid, fallback=key)
        store._emit(db, rid, "executor.authorized", payload=dict(provider=key))
    return dict(fallback=key, environment=report)


def switch(pipeline, run, info):
    """Drain in-flight calls, then migrate only this run at a checkpoint."""
    rid = run["id"]
    pool = pipeline.workspace.dispatch
    provider = info.get("fallback")
    if not provider or category(info.get("stop_reason", "")) != "quota":
        return False
    if any(t["state"] == "running" for t in run["tasks"].values()):
        return True
    store = pipeline.db
    with store.tx() as db:
        cli = pool.spares.get(rid)
        if getattr(cli, "execution_backend", None) != provider:
            raise Blocked("quota", "主执行器额度已用完。本机服务重启后请重新授权备用执行器。")
        if pipeline._current_status(info["job"]) != "running":
            return False
        before = info["provider"]
        if (
            store.board.info(rid).get("fallback") != provider
            or info["calls"] >= info["max_calls"]
            or info["seconds"] >= info["max_seconds"]
        ):
            return False
        _write(db, rid, provider=provider, fallback=None, environment=cli.project_capabilities)
        db.execute("UPDATE outcome_runs SET stop_reason='' WHERE run=?", (rid,))
        store._emit(db, rid, "executor.switched", payload=dict(previous=before, provider=provider))
        pipeline._event(info["job"], f"{before} 额度已用完，切换到本轮已授权的 {provider}")
        for task in run["tasks"].values():
            if task["state"] == "failed" and not store.board.hold(rid, task["task_id"]):
                store.retry(rid, task["task_id"], note="已切换执行器，从中断现场继续。")
        if run["dispatch"] == "paused":
            store.set_dispatch(rid, False)
        pool.project_runtimes[rid] = pool.spares.pop(rid)
    return True
