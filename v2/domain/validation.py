"""Validation rules that are product semantics, not model syntax."""
from __future__ import annotations

from collections import defaultdict

from .models import Plan, Specification


def _has_cycle(tasks) -> list[str]:
    graph = {task.id: list(task.depends_on) for task in tasks}
    state: dict[str, int] = {}
    stack: list[str] = []
    cycle: list[str] = []

    def visit(node: str) -> bool:
        if state.get(node) == 1:
            if node in stack:
                cycle.extend(stack[stack.index(node):] + [node])
            return True
        if state.get(node) == 2:
            return False
        state[node] = 1
        stack.append(node)
        for dep in graph.get(node, []):
            if dep in graph and visit(dep):
                return True
        stack.pop()
        state[node] = 2
        return False

    for node in graph:
        if visit(node):
            return cycle
    return []


def validate_spec(spec: Specification, requirement_ids: set[str]) -> None:
    if spec.status == "confirmed":
        blocking = [item.id for item in spec.open_items if item.blocking and not item.resolution]
        if blocking:
            raise ValueError(f"spec has unresolved blocking items: {blocking}")
    known = set(requirement_ids)
    for decision in spec.decisions:
        unknown = set(decision.requirement_ids) - known
        if unknown:
            raise ValueError(f"{decision.id} references unknown requirements: {sorted(unknown)}")


def validate_plan(plan: Plan, requirement_ids: set[str], decision_ids: set[str]) -> None:
    task_ids = {task.id for task in plan.tasks}
    if not task_ids:
        raise ValueError("plan has no tasks")

    graph = defaultdict(list)
    for task in plan.tasks:
        missing = set(task.depends_on) - task_ids
        if missing:
            raise ValueError(f"{task.id} depends on missing tasks: {sorted(missing)}")
        if task.id in task.depends_on:
            raise ValueError(f"{task.id} depends on itself")
        for dep in task.depends_on:
            graph[dep].append(task.id)
        unknown_req = set(task.requirement_ids) - requirement_ids
        if unknown_req:
            raise ValueError(f"{task.id} references unknown requirements: {sorted(unknown_req)}")
        unknown_dec = set(task.decision_ids) - decision_ids
        if unknown_dec:
            raise ValueError(f"{task.id} references unknown decisions: {sorted(unknown_dec)}")

    cycle = _has_cycle(plan.tasks)
    if cycle:
        raise ValueError(f"dependency cycle: {' -> '.join(cycle)}")

    covered = {item for task in plan.tasks for item in task.requirement_ids}
    missing = requirement_ids - covered
    if missing:
        raise ValueError(f"requirements not covered by any task: {sorted(missing)}")


def overlap(left: list[str], right: list[str]) -> bool:
    """Conservative path overlap for parallel scheduling."""
    def norm(value: str) -> str:
        value = value.replace("\\", "/").strip("/").casefold()
        return value

    for a in map(norm, left):
        for b in map(norm, right):
            if a == b or a.startswith(b + "/") or b.startswith(a + "/"):
                return True
    return False


def assert_disjoint_writes(plan: Plan) -> None:
    """Validate tasks that can run in parallel do not write the same paths."""
    for index, task in enumerate(plan.tasks):
        for other in plan.tasks[index + 1:]:
            if set(task.depends_on) & {other.id} or set(other.depends_on) & {task.id}:
                continue
            if overlap(task.write_paths, other.write_paths):
                raise ValueError(f"parallel write conflict: {task.id} and {other.id}")
