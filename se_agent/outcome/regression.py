"""Pick the next useful checks and preserve every pending end-to-end obligation."""

import json
import re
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


def linked(spec):
    label = spec.get("workspace")
    return (spec.get("kind") == "browser" and not spec.get("produces") and isinstance(label, str)
            and bool(re.fullmatch(r"linked:[a-f0-9]{16}", label)))


def independent(spec):
    if linked(spec) or spec.get("workspace") == "shared" or spec.get("produces") or spec["kind"] in ("setup", "inspect"):
        return False
    # Static browser scenes run in a fresh context, with downloads outside the project.
    return spec["kind"] == "browser" or spec.get("workspace") in ("isolated", "clean")


def priority(specs, failed):
    for i, spec in enumerate(specs):
        if spec in failed:
            return i
    return None


def uses_outputs(spec, files):
    """Either side of a paired check may require an earlier build."""
    other = spec.get("alongside")
    if isinstance(other, dict) and uses_outputs(other, files):
        return True
    if spec.get("package"):
        return PurePosixPath(spec["package"].replace("\\", "/")) in files
    cwd = PurePosixPath(str(spec.get("cwd") or ".").replace("\\", "/"))
    return any(cwd / s.replace("\\", "/") in files for s in [spec.get("file"), *spec.get("argv", ())]
               if isinstance(s, str) and s)


def selection(manifest, requested, failed, *, allow_defer, changed=(), intermediate=False):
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
        return uses_outputs(spec, outputs)

    # A subtask receipt cannot finish a node while a sibling is still open.
    # Keep the complete manifest for the closing batch and final acceptance.
    # If a command has been rewritten or a previous check failed, use the
    # normal dependency-preserving retry path.
    focused = intermediate and requested and not failed and all(c in manifest for c in requested)
    targets = [*requested, *failed]
    clean_retry = (requested and failed and not changed and all(c in manifest for c in targets)
                   and not any(linked(c) or c.get("workspace") == "shared" for c in manifest))
    if (focused or clean_retry) and all(c.get("workspace") == "clean" and not c.get("produces") for c in targets):
        # These commands each receive a fresh export of the commit, never
        # the files created by setup or by an earlier build in this batch.
        return [c for c in manifest if c in targets]
    defer_builds = focused and all(
        c["kind"] == "test" and not c.get("produces") and not consumes(c) for c in requested
    )
    force = {
        digest(c)
        for c in manifest
        if c in requested
        or c in failed
        or (not defer_builds and (c.get("produces") or (outputs and consumes(c))))
        or linked(c)
        or c.get("workspace") == "shared"
        or c["kind"] in ("setup", "inspect")
        or (changed and c["kind"] == "test" and not (defer_builds and c.get("produces")))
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


def plan_summary(checks, manifest, failed, final, *, intermediate=False):
    target = priority(checks, failed)
    deferred = len(manifest) - len(checks)
    category = "交付前完整验收" if final else "按改动复测" if deferred else "本节点自测"
    note = f"{category} · 计划实测 {len(checks)} 项"
    if target is not None:
        note += "，优先验证上次失败项并保留前置步骤"
    if deferred:
        note += (f"，另有 {deferred} 项保留到节点收尾或最终验收" if intermediate
                 else f"，另有 {deferred} 项留到最终验收")
    return dict(summary=note, planned=len(checks), deferred=deferred, failed_first=target is not None)


def rationale(manifest, checks, requested, failed, pending, plan, *, intermediate=False):
    """Journal only. The executable spec and proof stay independent of display text."""
    from ..studio.activity import command_name
    from .protocol import redact

    chosen = {digest(c): i for i, c in enumerate(checks)}
    groups = [{digest(c) for c in group} for group in (failed, pending, requested)]
    rows = []
    for n, c in enumerate(manifest, 1):
        key = digest(c)
        position = chosen.get(key)
        if position is None:
            when = "deferred"
            reason = "本次局部复测不依赖它，保留到" + ("节点收尾或最终验收" if intermediate else "最终验收")
        elif plan.get("shared"):
            when, reason = "shared", "已在本次尝试的相同提交和输入上实测"
        else:
            when = "remaining" if plan.get("focused") and position >= plan["focused"] else "planned"
            if key in groups[0]:
                reason = "复现上次失败的检查"
            elif key in groups[1]:
                reason = "上次中止前尚未执行"
            elif key in groups[2]:
                reason = "执行者本次提出"
            elif c["kind"] in ("setup", "inspect") or c.get("produces"):
                reason = "保留准备步骤和本批产物"
            elif linked(c) or c.get("workspace") == "shared":
                reason = "保留数据依赖和共享状态"
            else:
                reason = "保留已有验收范围或前置操作"
            if c.get("workspace") == "clean":
                reason += "，从本次提交单独验证"
        label = (c.get("file") or (command_name(c.get("argv")) if c.get("argv") else c.get("path") or "网页场景"))
        if c.get("package"):
            label = str(c["package"]) + " · " + str(label)
        if isinstance(c.get("alongside"), dict):
            label += " · 同时执行 " + command_name(c["alongside"].get("argv"))
        rows.append(dict(position=n, key=key[:16], kind=c["kind"], label=str(redact(label))[:160],
                         when=when, reason=reason))
    return rows


def _snapshot(tree, stack, available):
    """Preserve a delayed scene's exact inputs before running a later shared command."""
    try:
        size = sum(f.stat().st_size for f in tree.rglob("*") if not f.is_symlink() and f.is_file())
        if size > available[0]:
            return None
        folder = stack.enter_context(TemporaryDirectory(prefix="se-queued-", ignore_cleanup_errors=True))
        saved = copytree(tree, Path(folder), symlinks=True, dirs_exist_ok=True)
        available[0] -= size
        return saved
    except OSError:
        # Queuing is optional. Use the original order on a full disk or locked workspace.
        return None


def recheck_tail(specs, sha, checks, requested):
    """Previous passes influence the order of a repair, never the verdict."""
    if not sha:
        return set()
    status = {digest(item["spec"]): item.get("status") for item in checks
              if item.get("workspace_mode") in ("isolated", "clean") and item.get("commit_sha") == sha
              and item.get("tool") == "workbench" and item.get("spec")}
    passed = {key for key, state in status.items() if state == "passed"} - requested
    return {i for i, spec in enumerate(specs) if independent(spec) and digest(spec) in passed}


@contextmanager
def schedule(tree, specs, failed=(), *, later=()):
    """Measure the fix first, then untested work, retaining every independent recheck."""
    target = priority(specs, failed)

    def ordered(stack):
        if target is None or (not later and not any(independent(c) for c in specs[:target])):
            for i in range(len(specs)):
                yield i, tree
            return
        available = [disk_usage(gettempdir()).free // 10]
        queued = {}
        for i, spec in enumerate(specs):
            if independent(spec) and i != target and (i < target or i in later):
                queued[i] = None
                continue
            if queued and not independent(spec):
                # All scenes waiting on the current tree can use one snapshot.
                # Without space, run them before the next shared write instead.
                waiting = [idx for idx, copy in queued.items() if copy is None]
                if waiting:
                    saved = _snapshot(tree, stack, available)
                    for idx in waiting:
                        if saved is None:
                            del queued[idx]
                            yield idx, tree
                        else:
                            queued[idx] = saved
            yield i, tree
            if i == target:
                for idx in list(queued):
                    if idx not in later:
                        yield idx, queued.pop(idx) or tree
        for idx, saved in queued.items():
            yield idx, saved or tree

    def workspaces(stack):
        # Each linked replay starts at its own first input. Only its members see
        # each other's writes. Temporary folders are disposed even on cancellation.
        groups = {}
        for idx, prepared in ordered(stack):
            if linked(specs[idx]):
                key = specs[idx]["workspace"]
                if key not in groups:
                    folder = stack.enter_context(TemporaryDirectory(prefix="se-linked-", ignore_cleanup_errors=True))
                    groups[key] = copytree(prepared, Path(folder), symlinks=True, dirs_exist_ok=True)
                prepared = groups[key]
            yield idx, prepared

    with ExitStack() as stack:
        yield workspaces(stack)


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
