"""Schedule a repair and its remaining acceptance checks on one immutable candidate.

A successful repair is part of this batch, never evidence about a different commit.
The original obligations stay in the node checkpoint. The sealed manifest uses
the most restrictive executable form of equivalent inherited deadlines.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath

from .assertions import normalized
from .protocol import digest
from .regression import linked
from .runner import DEFAULT_CHECK_TIMEOUT


def _id(spec):
    return digest(normalized(spec))


def _limit(spec):
    return spec.get("timeout_seconds", DEFAULT_CHECK_TIMEOUT)


def _operation(spec):
    """Ignore only the command deadline. Assertions and artifact paths are inputs."""
    return digest({k: v for k, v in normalized(spec).items() if k != "timeout_seconds"})


def _deadlines(manifest, requested):
    groups = defaultdict(list)
    for item in manifest:
        seconds = _limit(item)
        if (item["kind"] in ("test", "entry") and item.get("argv")
                and type(seconds) in (int, float) and 0 < seconds <= 3600):
            groups[_operation(item)].append(item)
    explicit = Counter(_operation(item) for item in requested)
    representatives, merged = {}, []
    for key, variants in groups.items():
        # Repeated calls in the current sequence may deliberately run twice.
        limits = sorted(_limit(item) for item in variants)
        if len(variants) < 2 or explicit[key] > 1 or len(set(limits)) != len(limits):
            continue
        chosen = min(variants, key=_limit)
        for entry in variants:
            representatives[_id(entry)] = chosen
        merged.append((chosen, limits))
    return representatives, merged


def _files(spec):
    return {PurePosixPath(s.replace("\\", "/")) for s in spec.get("produces", ()) if isinstance(s, str) and s}


def _uses(spec, files):
    if spec.get("package"):
        return PurePosixPath(spec["package"].replace("\\", "/")) in files
    cwd = PurePosixPath(str(spec.get("cwd", ".")).replace("\\", "/"))
    return any(cwd / s.replace("\\", "/") in files for s in [spec.get("file"), *spec.get("argv", ())]
               if isinstance(s, str) and s)


@dataclass
class Batch:
    checks: list
    requested: list
    failed: list
    pending: list
    focused: int
    merged: list

    def describe(self, plan):
        if self.focused:
            tail = len(self.checks) - self.focused
            plan.update(focused=self.focused, remaining=tail, stage="repair")
            plan["summary"] = (
                f"先复测修复及必要准备 {self.focused} 项，通过后再验收其余 {tail} 项。"
                "任一项失败即停下修复"
            )
        if self.merged:
            savings = sum(len(limits) - 1 for _, limits in self.merged)
            plan["merged_deadlines"] = [
                dict(position=self.checks.index(spec) + 1, seconds=_limit(spec), original=limits)
                for spec, limits in self.merged
            ]
            plan["summary"] = plan.get("summary", "交付前完整验收") + f"。相同命令按较短时限执行，少跑 {savings} 次"
        return plan


def plan_batch(manifest, requested, failed, pending, *, repairing, preserve=False):
    """Keep setup, the author's sequence and known inputs ahead of the repair.

    An explicit shared sequence is an ordering contract. For ordinary checks the
    author supplies the repair's preparation. If omitted, retain preceding
    producers. A named input always keeps its producer. Never inspect filenames
    for business meaning, and never infer a pass from the order.
    """
    if preserve or any(linked(c) or c.get("workspace") == "shared" for c in manifest):
        return Batch(manifest, requested, failed, pending, 0, [])
    replacements, merged = _deadlines(manifest, requested)

    def project(items):
        result = {}
        for item in items:
            mapped = replacements.get(_id(item), item)
            result.setdefault(digest(mapped), mapped)
        return list(result.values())

    # The merge can insert a requested build before an inherited environment
    # setup. Keep setup at the front even for callers outside Attempt.
    full = sorted(project(manifest), key=lambda s: s["kind"] != "setup")
    current = project(requested)
    failed = project(failed)
    pending = [s for s in project(pending) if s not in current]
    initial = Batch(full, current, failed, pending, 0, merged)
    if not repairing:
        return initial

    targets = {_id(c) for c in [*current, *failed, *pending]}
    focus = {i for i, spec in enumerate(full) if _id(spec) in targets}
    if not focus or len(focus) == len(full):
        return initial
    # A clean probe is exported directly from the candidate. It reads none of
    # the state produced by setup, browser fixtures or an earlier build. It can
    # fail fast without cloning or running any of them first. Keep the whole
    # remainder in its exact order for the same candidate on success.
    if all(full[i].get("workspace") == "clean" and not full[i].get("produces") for i in focus):
        probes = [s for i, s in enumerate(full) if i in focus]
        tail = [s for i, s in enumerate(full) if i not in focus]
        return Batch(probes + tail, current, failed, pending, len(probes), merged)

    # Keep dependencies before their consumers in their original order.
    earlier = {i for i, spec in enumerate(full) if spec["kind"] == "setup"}
    explicit = {_id(c) for c in current}
    prepared = False
    producers = {}
    for i, spec in enumerate(full):
        if i in focus and spec.get("workspace") != "clean":
            if not prepared:
                earlier.update(producers)
            if _id(spec) in explicit and spec.get("produces"):
                prepared = True
        if spec.get("produces"):
            producers[i] = _files(spec)
    earlier.update(focus)
    for i in reversed(range(len(full))):
        if i in earlier and full[i].get("workspace") != "clean":
            earlier.update(j for j, files in producers.items() if j < i and _uses(full[i], files))
    if len(earlier) == len(full):
        return initial
    # Isolated scenarios see a snapshot of all preceding shared writes. A
    # shared command moving across them can change their initial state. Keep
    # the existing snapshot-aware scheduler for such a batch.
    for i, spec in enumerate(full):
        if spec.get("workspace") == "isolated" or (
            spec["kind"] == "browser" and spec.get("workspace") != "clean"
        ):
            if i in earlier and any(j not in earlier for j in range(i)):
                return initial
            if i not in earlier and any(j > i for j in earlier):
                return initial
    ordered = [s for i, s in enumerate(full) if i in earlier]
    ordered.extend(s for i, s in enumerate(full) if i not in earlier)
    return Batch(ordered, current, failed, pending, len(earlier), merged)
