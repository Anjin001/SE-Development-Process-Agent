"""An opt-in pair of checks on one candidate. The observer never infers product behavior."""
from __future__ import annotations

import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path
from tempfile import TemporaryDirectory

from .protocol import file_sha256, redact


def companion(spec):
    """One ordinary companion command. Outputs belong to the combined check."""
    from .runner import is_git_command

    other = spec["alongside"]
    if isinstance(other, list):
        other = {"argv": other}
    if (spec.get("kind", "test") not in ("test", "entry") or not isinstance(other, dict)
            or other.get("kind", "test") not in ("test", "entry")
            or other.keys() - {"kind", "argv", "cwd", "expect", "desktop", "network", "timeout_seconds"}):
        raise ValueError("alongside 是同一副本里的第二条 test 或 entry。请在主检查声明工作区和产物。")
    for cmd in (spec.get("argv"), other.get("argv")):
        if (not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd)
                or not cmd[0].strip() or is_git_command(cmd)):
            raise ValueError("并发实测需要两组可执行的项目命令参数。")
    # A restricted check cannot open an unrestricted companion.
    inherited = {key: spec[key] for key in ("network", "desktop", "timeout_seconds") if key in spec}
    return {"kind": "test", **inherited, **other}


def _child_overlap(receipts):
    """Find a common instant after Windows resumed both actual project commands."""
    if len(receipts) != 2:
        return None
    try:
        (a, b), (c, d) = [map(int, path.read_text("ascii").split()) for path in receipts]
    except (OSError, ValueError):
        return None
    start, end = max(a, c), min(b, d)
    if start >= end:
        return None
    return (start - 116444736000000000) / 10_000_000


class Observation:
    def __init__(self, directory):
        self.directory = directory
        self.receipts = []
        self.ready = threading.Barrier(2)
        self.failed = threading.Event()
        self.lock = threading.Lock()
        self.first = None
        self.at = None

    def prepared(self, left):
        # In particular, wait for any requested AppContainer and runtime copy
        # *before* starting the other process. No guest has been launched yet.
        try:
            self.ready.wait(timeout=left if left != float("inf") else None)
        except threading.BrokenBarrierError:
            from .runner import CommandDeclarationError

            raise CommandDeclarationError("另一项未就绪，并发检查没有启动。") from None

    def started(self, proc, receipt):
        with self.lock:
            if receipt:
                self.receipts.append(receipt)
            elif self.first is None:
                self.first = proc
            else:
                stamp = time.time()
                if proc.poll() is None and self.first.poll() is None:
                    self.at = stamp

    def stop(self):
        self.failed.set()
        self.ready.abort()


def run(root, spec, folder, progress, timeout, measure, *, accounting=None):
    """Keep two full, independently checked command results under one manifest entry."""
    extra = companion(spec)
    main = {k: v for k, v in spec.items() if k != "alongside"}

    def observed(command, destination, charge=False):
        span = None
        try:
            if charge and accounting:
                board, run_id = accounting
                span = board.begin(run_id)
            result = measure(root, command, destination, progress, timeout, observation=group)
            if result.get("status") != "passed":
                group.stop()
            return result
        except BaseException:
            group.stop()
            raise
        finally:
            if span is not None:
                board.charge(run_id, span)

    folder = Path(folder).resolve()
    folder.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="se-pair-", dir=folder.parent) as temp:
        group = Observation(Path(temp))
        target = Path(temp) / "mate"
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="check-pair") as pool:
            pending = pool.submit(copy_context().run, observed, extra, target, True)
            first = observed(main, folder)
            second = pending.result()
        if group.receipts:
            group.at = _child_overlap(group.receipts)
        name = "alongside-" + second["check_id"] + ".log"
        dest = folder / name
        shutil.copyfile(target / "output.log", dest)
        first["files"].append(dict(name=name, size=dest.stat().st_size, sha256=file_sha256(dest)))
    first["spec"] = redact(dict(spec, alongside=extra))
    first["finished"] = max(first["finished"], second["finished"])
    first["started"] = min(first["started"], second["started"])
    first["concurrent"] = dict(
        observed_at=group.at, primary_status=first["status"], log=name,
        observation="windows-child" if group.receipts else "process-poll",
        peer={k: v for k, v in second.items() if k not in ("files", "cwd", "detail")},
    )
    failed = second["status"] != "passed"
    if failed or group.at is None:
        first.update(status="failed", failure_stage=second.get("failure_stage") or "concurrency")
    detail = "并发命令未通过" if failed else "并发命令通过"
    if group.at is None:
        detail += "，未观察到两进程同时存活"
    else:
        detail += "，两执行进程曾同时存活，业务交互以项目实测为准"
    first["detail"] = (first["detail"][-3600:] + "\n" + detail + "\n" + second["detail"][-1800:]).strip()
    return first
