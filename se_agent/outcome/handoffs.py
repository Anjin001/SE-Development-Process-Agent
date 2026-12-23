"""Separate re-verification of a dependency from asking a writer to rebuild it."""

import json
from pathlib import PurePosixPath
from subprocess import SubprocessError

from ..studio import assignment, decisions
from . import landmarks
from .branches import _copy_commits, changed, git, validate_tree
from .protocol import Blocked, digest, redact
from .regression import independent, proof, uses_outputs


def examples(worker):
    """Give the producer and consumer the same observable distinction, when one exists."""
    board = worker.board
    policy = worker.policy
    if not policy.get("task_briefs"):
        return []
    with board.store._lock:
        current, _ = board.store._task_map(board.db, worker.run)
        if decisions.effective(board.store, worker.run, worker.tid):
            return []
        tasks = board.store.plan_tasks(worker.project, current["plan_id"], current["plan_version"])
        changed_tasks = decisions.revised_tasks(board.db, worker.run)
        hints = assignment.examples(policy, tasks, worker.tid, changed=changed_tasks)
    return [item for item in hints if item["task"] != worker.tid
            and item["task"] in worker.task.get("depends_on", ())]


def scope(worker, manifest):
    # Saved only for unredacted commands that actually went through review.
    if not manifest or redact(manifest) != manifest:
        return None
    return digest(worker.request["spec_ref"], worker.branch.base, worker.task, manifest,
                  worker.request.get("contract_amendments"),
                  {k: worker.policy.get(k) for k in ("documents", "agreements", "decisions", "entry", "browser")},
                  decisions.effective(worker.board.store, worker.run, worker.tid))


def input_stamp(spec, base, inputs, policy):
    stamp = digest(spec, base, inputs)
    material = policy.get("build_material")
    return digest(stamp, material) if material else stamp


def _draft(worker):
    """A new prerequisite can arrive after a writer already has a working draft.

    A previous failure is never an approval. Offer only that task's last
    preserved candidate when its existing inputs are unchanged.
    """
    if not worker.inputs or worker.task["phase"] != "development" or worker.resume:
        return
    board = worker.board
    with board.store._lock:
        row = board.db.execute(
            "SELECT b.attempt,b.stamp,b.data,a.state FROM outcome_attempts b JOIN attempts a "
            "ON a.id=b.attempt AND a.run_id=b.run AND a.task_id=b.task "
            "WHERE b.run=? AND b.task=? AND b.attempt<>? ORDER BY a.number DESC LIMIT 1",
            (worker.run, worker.tid, worker.aid),
        ).fetchone()
        if not row or row[3] != "failed" or row[0] in board.parked(worker.run):
            return
        old = json.loads(row[2])
        inputs = old.get("inputs")
        if (old.get("category") != "reassign" or old.get("verified") or old.get("merging")
                or not old.get("paths") or not isinstance(inputs, list)
                or len(inputs) >= len(worker.inputs) or not all(i in worker.inputs for i in inputs)
                or input_stamp(worker.request["spec_ref"], worker.branch.base, inputs, worker.policy) != row[1]):
            return
        return dict(old, attempt=row[0])


def _prior(worker):
    board = worker.board
    with board.store._lock:
        if board.pending(worker.run, worker.tid) or worker.request.get("repair_note_event"):
            return
        db = board.db
        row = db.execute(
            "SELECT payload FROM events WHERE run_id=? AND type='task.reopened' "
            "AND EXISTS (SELECT 1 FROM json_each(events.payload, '$.affected') WHERE value=?) "
            "ORDER BY seq DESC LIMIT 1", (worker.run, worker.tid),
        ).fetchone()
        if not row:
            return
        event = json.loads(row[0])
        if worker.tid not in event.get("revalidate", ()):
            return
        origin = event.get("approvals", {}).get(worker.tid)
        if not origin:
            return
        prior = db.execute(
            "SELECT a.attempt_id,a.commit_sha,a.changed_paths,t.input_refs FROM artifacts a JOIN attempts t "
            "ON a.attempt_id=t.id AND a.run_id=t.run_id AND a.task_id=t.task_id "
            "WHERE a.run_id=? AND a.task_id=? AND a.id=? AND a.version=? AND a.origin='agent' "
            "AND a.status='superseded' AND t.state='succeeded' AND NOT EXISTS "
            "(SELECT 1 FROM attempts n WHERE n.run_id=t.run_id AND n.task_id=t.task_id AND n.id<>? "
            "AND n.number>t.number)", (worker.run, worker.tid, *origin, worker.aid)
        ).fetchone()
        if not prior or prior[0] in board.parked(worker.run):
            return
        old = board.get(prior[0]) or {}
        manifest = old.get("regression_manifest")
        if (not old.get("recheck_scope") or not manifest or old["recheck_scope"] != scope(worker, manifest)
                or old.get("verified") != prior[1] or old.get("candidate") != prior[1]
                or old.get("proof") != proof(prior[1], old.get("verified_checks"), json.loads(prior[3]),
                                             json.loads(prior[2]), manifest)):
            return
        return dict(old, attempt=prior[0])


def overlay(before, approved, current):
    """Three-way path comparison, including deletions, file modes and non-source resources."""
    own = {p for p in approved.keys() | before.keys() if approved.get(p) != before.get(p)}
    upstream = {p for p in current.keys() | before.keys() if before.get(p) != current.get(p)}
    conflicts = {p for p in own & upstream if current.get(p) != approved.get(p)}
    restore = {p for p in own if current.get(p) != approved.get(p)}
    # Replacing a directory with a file (or conversely) needs integration, too.
    for paths, others in ((restore, upstream), (upstream, restore)):
        for path in paths:
            for parent in PurePosixPath(path).parents:
                if parent.as_posix() in others:
                    conflicts.add(path)
    return sorted(restore), sorted(upstream), sorted(conflicts)


def prepare(worker):
    """When provenance is weak, keep normal integration. Never infer success from a path index."""
    branch = worker.branch
    try:
        old = _prior(worker)
        draft = not old
        if draft:
            old = _draft(worker)
        if not old:
            return
        source = landmarks.folder(branch.repo, old)
        landmarks.verify(source, old)
        if changed(source, old["candidate"]):
            raise ValueError("上次分支有额外改动")
        before = landmarks._entries(source, old["checkout"])
        prior = landmarks._entries(source, old["candidate"])
        base = landmarks._entries(branch.path, branch.checkout)
        restore, upstream, conflicts = overlay(before, prior, base)
        if draft and (not restore or changed(branch.path, branch.checkout)):
            return
        if conflicts:
            worker.log("handoff_scope", dict(source=old["attempt"], conflicts=conflicts, changed=upstream,
                                             summary="两边修改了相同位置，交给当前节点联调。"))
            return
        if restore:
            _copy_commits(source, branch.path, [old["candidate"]])
            validate_tree(branch.path, old["candidate"])
    except (ValueError, OSError, SubprocessError, KeyError, TypeError):
        worker.log("handoff_scope", dict(summary="无法核实原工作区或签收记录，按原范围联调。"))
        return
    # The destination is this brand-new git checkout. Source and main repository are never changed.
    for start in range(0, len(restore), 80):
        git(branch.path, "restore", "--source=" + old["candidate"], "--staged", "--worktree",
            "--", *restore[start:start + 80])
    if sorted(changed(branch.path, branch.checkout)) != restore:
        raise Blocked("isolation", "交接副本与预计保留的改动不一致，请核对原分支。")
    info = dict(source=old["attempt"], prior=old["candidate"], restored=restore, changed=upstream,
                summary="保留下游原实现，按最新上游输入完整复验。此前批准已失效。")
    if draft:
        # Keep the normal writer and independent review. Never replay commands,
        # subtask statuses or receipts from a draft as an approved manifest.
        info.update(draft=True, summary="已把新增依赖前的未验收改动带到当前分支。请核对差异并重新实测。")
        worker.restored = restore
        worker.history.append(dict(reason=info["summary"], previous=old.get("summary"),
                                   restored=restore, changed_inputs=upstream))
        worker.record(draft_origin=info)
        worker.log("handoff_scope", info)
        return
    worker.record(revalidation=info)
    worker.log("handoff_scope", info)
    return old, info


def replay(worker, previous, inherited):
    old, impact = previous
    # Keep the full latest upstream manifest PLUS the checked downstream behavior.
    # This is deliberately conservative when ownership of an older test is unclear.
    specs = list({digest(s): s for s in [*inherited, *old["regression_manifest"]]}.values())
    if not specs:
        return
    worker.history.append(dict(previous=old.get("summary"), changed_inputs=impact["changed"],
                               restored=impact["restored"], reason=impact["summary"]))
    return dict(summary=old.get("summary") or worker.task["title"], checks=specs, check_order="replay_all",
                completed_subtasks=[s["id"] for s in worker.steps])


def assess(worker, prior, specs, records):
    """Shadow estimate. Even a perfect forecast is not evidence for a skipped behavior."""
    files = {PurePosixPath(p) for p in prior[1]["changed"]}
    direct = [s for s in specs if uses_outputs(s, files)]
    choice = [s for s in specs if s in direct or not independent(s)] if direct else list(specs)
    outside = [r.get("check_id") for r in records if r.get("spec") not in choice and r.get("status") != "passed"]
    worker.log("impact_comparison", dict(source=prior[1]["source"], complete=len(specs), suggested=len(choice),
                                         executed=len(records), missed=outside, direct=len(direct),
                                         summary="仅对照建议范围，实际保留整份复验清单。"))
