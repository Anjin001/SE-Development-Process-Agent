"""Wait for evidence of local CLI startup, without sending another model request."""

from contextlib import contextmanager
from time import monotonic, sleep

from ..codebuddy_runtime import CLI_TIMEOUT_SECONDS
from .protocol import Blocked
from .resources import active_window


@contextmanager
def _budget(pipeline, row):
    """Include local diagnostics and backoff in the shared time allowance."""
    store, key, run = pipeline.db, row["id"], row.get("run_id")
    board = store.board
    if run:
        span = board.begin(run)
        try:
            yield
        finally:
            board.charge(run, span)
        return
    with store.tx():
        latest = pipeline._read(key)
        span = board.clock.begin(
            ("plan", key), latest["settings"]["max_seconds"] - latest.get("planning_seconds", 0)
        )
    try:
        yield
    finally:
        with store.tx():
            elapsed = board.clock.finish(span)
            current = pipeline._read(key)
            pipeline._update(key, planning_seconds=current.get("planning_seconds", 0) + elapsed)


def wait_for_launcher(pipeline, row, cli, task=None):
    """True after a positive probe. False if pause, takeover or a new phase supersedes this wait."""
    key, run = row["id"], row.get("run_id")
    store = pipeline.db
    probe = getattr(cli, "launcher_ready", None)
    if not callable(probe):
        raise Blocked("capability", "当前执行器不支持本地启动检查，工作进度已保留。")

    def active():
        with store._lock:
            current = pipeline._read(key)
            if current["status"] != "running" or any(
                current.get(k) != row.get(k) for k in ("run_id", "phase", "stage", "outcome_provider")
            ):
                return False
            if task and store.board.hold(run, task):
                return False
            policy = store.board.info(run) if run else current["settings"]
            if not policy or policy.get("stop_reason"):
                return False
            if (policy["calls"] if run else current.get("planning_calls", 0)) >= policy["max_calls"]:
                raise Blocked("budget", "调用预算已用完，已保留原任务。")
            if active_window()() <= 0:
                raise Blocked("budget", "本轮执行时间预算已用完，已保留当前进度。")
            return True

    with _budget(pipeline, row):
        if not active():
            return False
        prefix = task + " · " if task else ""
        pipeline._event(
            key,
            prefix + "执行器服务暂时无法启动，先检查本机状态",
            "保留已有分支和进度。等待期间只检查启动器，不重复发送提示词，也不切换账户。",
        )
        # Bound waiting even on unusually large projects. The live project
        # allowance, pause and takeover remain authoritative throughout.
        deadline = monotonic() + 2 * CLI_TIMEOUT_SECONDS
        delay = 2.0
        while active():
            if monotonic() >= deadline:
                raise Blocked(
                    "capability", "执行器本地服务仍未就绪，已保留任务。请检查本机安装或重启执行器后继续。"
                )
            left = min(active_window()(), deadline - monotonic())
            if left <= 0:
                continue
            if probe(timeout=min(left, 12.0)):
                if not active():
                    return False
                pipeline._event(
                    key,
                    prefix + "本地启动检查已通过，继续之前的工作",
                    "已收到所选执行器帮助信息。后续仍以实际运行结果为准。",
                )
                return True
            until = min(deadline, monotonic() + delay)
            while monotonic() < until:
                if not active():
                    return False
                sleep(max(0, min(1.0, until - monotonic(), active_window()())))
            delay = min(delay * 2, 60.0)
        return False
