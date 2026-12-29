"""Resume a finished implementation call, never a verdict or an interrupted process."""

from subprocess import SubprocessError

from .branches import changed, checked_file, git
from .diagnostics import coordination_key
from .protocol import digest, file_sha256, redact


def _scene(attempt, source=None):
    """Bind a command to the same input versions, task, instructions and actual source bytes."""
    branch = attempt.branch
    root = source or branch.path
    files = {}
    for path in changed(root, branch.checkout):
        f = checked_file(root, path)
        files[path] = [file_sha256(f), f.stat().st_mode] if f.exists() else None
    return digest(
        "check-continuation-v1",
        attempt.run,
        attempt.task,
        attempt.stamp,
        attempt.current and attempt.current["id"],
        attempt.request.get("plan_ref"),
        attempt.request.get("contract_amendments"),
        attempt.request.get("profile"),
        {
            key: attempt.policy.get(key)
            for key in ("documents", "goal", "decisions", "answers", "clarification", "entry", "browser")
        },
        coordination_key(attempt.board.entries(attempt.run, attempt.tid)),
        git(root, "rev-parse", branch.checkout + "^{tree}"),
        files,
    )


def prepare(attempt, response, specs, reserved=None):
    if not specs or response.get("repair") or response.get("consult"):
        return
    if any(spec.get("kind") not in ("test", "entry", "browser") for spec in specs):
        return
    # After a check has started, the revision and the test change have already been recorded.
    fields = ["summary", "reason", "strategy", "completed_subtasks"]
    if response.get("check_order") == "replay_all":
        fields.append("check_order")
    if reserved is None:
        fields += ["subtasks", "test_change"]
    plan = {k: response[k] for k in fields if k in response}
    plan["checks"] = specs
    attempt.unfinished = dict(plan=plan, reserved=reserved)


def save(attempt):
    # Never execute a masked or rewritten command.
    if (
        not attempt.unfinished
        or redact(attempt.unfinished) != attempt.unfinished
        or attempt.board.pending(attempt.run, attempt.tid)
    ):
        return None
    try:
        return dict(attempt.unfinished, binding=digest(_scene(attempt), attempt.unfinished))
    except (OSError, ValueError, SubprocessError):
        return None  # retain the original pause and recover the normal way


def matches(attempt, receipt, source=None):
    batch = dict(plan=receipt["plan"], reserved=receipt["reserved"])
    scene = _scene(attempt, source) if source is not None else _scene(attempt)
    return receipt["binding"] == digest(scene, batch)


def read(attempt):
    old = attempt.previous or {}
    receipt = old.get("unfinished_checks")
    if (
        old.get("category") != "suspended"
        or old.get("seed")
        or not receipt
        or attempt.board.pending(attempt.run, attempt.tid)
    ):
        return None, None
    try:
        plan = receipt["plan"]
        reserved = receipt["reserved"]
        if not matches(attempt, receipt):
            return None, None
    except (OSError, KeyError, TypeError, ValueError, SubprocessError):
        return None, None
    attempt.log(
        "continue_checks", dict(source=old["attempt"], summary="沿用暂停前的检查方案，在恢复后的分支重新实测")
    )
    # Older paused batches bound "preserve" to a full replay. Translate only
    # after checking that the saved reply and its project are unchanged.
    if plan.get("check_order") == "preserve":
        plan = dict(plan, check_order="replay_all")
    return plan, reserved
