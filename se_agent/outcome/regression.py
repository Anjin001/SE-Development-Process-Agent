"""Pick the next useful checks and preserve every pending end-to-end obligation."""

import json
from contextlib import ExitStack, contextmanager
from pathlib import Path, PurePosixPath
from shutil import copytree, disk_usage
from tempfile import TemporaryDirectory, gettempdir

from .protocol import Blocked, digest


def legacy_placeholder(spec):
    """Older builds turned prose-only receipts into this empty, permanently failing process."""
    return spec == {"kind": "test", "argv": []}


def downstream_acceptance(tasks, task):
    """Allow deferral only on a real path to a later acceptance task."""
    if task["phase"] == "verification":
        return False
    by_id = {row["id"]: row for row in tasks}
    queue = [row["id"] for row in tasks if row["phase"] == "verification"]
    seen = set()
    while queue:
        name = queue.pop()
        if name == task["id"]:
            return True
        if name not in seen and name in by_id:
            seen.add(name)
            queue.extend(by_id[name]["depends_on"])
    return False


def independent(spec):
    if spec.get("workspace") == "shared" or spec.get("produces") or spec["kind"] in ("setup", "inspect"):
        return False
    # Static browser scenes run in a fresh context, with downloads outside the project.
    return spec["kind"] == "browser" or spec.get("workspace") == "isolated"


def priority(specs, failed):
    for i, spec in enumerate(specs):
        if spec in failed:
            return i
    return None


def selection(manifest, requested, failed, *, allow_defer, changed=()):
    """Run the agent's impact selection, failed checks, builds and their shared prerequisites."""
    if not allow_defer:
        return manifest
    outputs = {
        PurePosixPath(name.replace("\\", "/"))
        for c in manifest
        for name in c.get("produces", [])
        if isinstance(name, str)
    }

    def consumes(spec):
        cwd = PurePosixPath(str(spec.get("cwd") or ".").replace("\\", "/"))
        return any(
            cwd / name.replace("\\", "/") in outputs
            for name in [spec.get("file"), *spec.get("argv", [])]
            if isinstance(name, str) and name
        )

    force = {
        digest(c)
        for c in manifest
        if c in requested
        or c in failed
        or c.get("produces")
        or (outputs and consumes(c))
        or c.get("workspace") == "shared"
        or c["kind"] in ("setup", "inspect")
        or (changed and c["kind"] == "test")
    }
    # Commands sharing a tree can create undeclared fixtures. Preserve the original
    # prefix of such commands up to the last required consumer, skipping only isolated scenes.
    keep, needed = [], False
    for spec in reversed(manifest):
        if digest(spec) in force:
            needed = True
            keep.append(spec)
        elif needed and not independent(spec):
            keep.append(spec)
    return list(reversed(keep))


def plan_summary(checks, manifest, failed, final):
    target = priority(checks, failed)
    deferred = len(manifest) - len(checks)
    category = "交付前完整验收" if final else "按改动复测" if deferred else "本节点自测"
    note = f"{category} · 计划实测 {len(checks)} 项"
    if target is not None:
        note += "，优先验证上次失败项并保留前置步骤"
    if deferred:
        note += f"，另有 {deferred} 项留到最终验收"
    return dict(summary=note, planned=len(checks), deferred=deferred, failed_first=target is not None)


def _snapshot(tree, stack, available):
    """Preserve a delayed scene's exact inputs before running a later shared command."""
    try:
        size = sum(f.stat().st_size for f in tree.rglob("*") if not f.is_symlink() and f.is_file())
        if size > available[0]:
            return None
        folder = stack.enter_context(TemporaryDirectory(prefix="se-queued-", ignore_cleanup_errors=True))
        saved = copytree(tree, Path(folder) / "source", symlinks=True)
        available[0] -= size
        return saved
    except OSError:
        # Queuing is optional. Use the original order on a full disk or locked workspace.
        return None


@contextmanager
def schedule(tree, specs, failed=()):
    """Prioritize the last failure without running any check twice or reordering shared writes."""
    target = priority(specs, failed)

    def ordered(stack):
        if target is None or not any(independent(c) for c in specs[:target]):
            for i in range(len(specs)):
                yield i, tree
            return
        available = [disk_usage(gettempdir()).free // 10]
        delayed, group = [], []
        for i, spec in enumerate(specs[:target]):
            if independent(spec):
                group.append(i)
                continue
            if group:
                saved = _snapshot(tree, stack, available)
                if saved is not None:
                    delayed.extend((idx, saved) for idx in group)
                else:
                    for idx in group:
                        yield idx, tree
                group.clear()
            yield i, tree
        if group and not independent(specs[target]):
            saved = _snapshot(tree, stack, available)
            if saved is None:
                for idx in group:
                    yield idx, tree
            else:
                delayed.extend((idx, saved) for idx in group)
        else:
            delayed.extend((idx, tree) for idx in group)
        yield target, tree
        yield from delayed
        for i in range(target + 1, len(specs)):
            yield i, tree

    with ExitStack() as stack:
        yield ordered(stack)


def proof(sha, checks, inputs, paths, manifest=None):
    # Old checkpoints have no separate manifest. Their proof binds the complete check list.
    return digest(sha, checks, inputs, paths, *([manifest] if manifest is not None else []))


def matches(manifest, checks):
    return sorted(map(digest, manifest)) == sorted(digest(c.get("spec")) for c in checks)


def approved_manifest(store, run, item, checks):
    """Read only the exact approved artifact, never a newer attempt on the same branch."""
    row = store.db.execute(
        "SELECT a.attempt_id,a.changed_paths,t.input_refs FROM artifacts a JOIN attempts t ON a.attempt_id=t.id "
        "WHERE a.run_id=? AND a.id=? AND a.task_id=? AND a.output_id=? AND a.version=? AND a.commit_sha=? "
        "AND a.status='approved' AND a.origin='agent' AND t.state='succeeded'",
        (run, item["id"], item["task_id"], item["output_id"], item["version"], item["commit_sha"]),
    ).fetchone()
    if not row:
        return None, {}
    candidate = store.board.get(row["attempt_id"]) or {}
    manifest = candidate.get("regression_manifest")
    if manifest is None:
        return None, {}
    sha = item["commit_sha"]
    if candidate.get("verified") != sha or candidate.get("proof") != proof(
        sha, checks, json.loads(row["input_refs"]), json.loads(row["changed_paths"]), manifest
    ):
        raise Blocked("evidence", "上游验收清单与对应提交或实测记录不符，请核实该版本。")
    return manifest, candidate.get("test_inputs") or {}
