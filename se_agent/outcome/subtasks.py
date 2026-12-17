"""Small, independently observable checkpoints owned by a single branch and its agent."""

from .protocol import dump


def text(value):
    if isinstance(value, list):
        return "、".join(text(v) for v in value if v)
    return (dump(value) if isinstance(value, dict) else str(value or "")).strip()


def definitions(task, raw):
    """Accept a lightweight checklist, structured steps or a simple line-separated outline."""
    if isinstance(raw, str):
        raw = [s.strip().lstrip("-• ") for s in raw.splitlines()]
    if not isinstance(raw, list):
        return []
    result = []
    for step in raw:
        if isinstance(step, str):
            step = {"title": step}
        if not isinstance(step, dict):
            continue
        title = text(step.get("title") or step.get("name") or step.get("goal") or step.get("acceptance"))
        if not title:
            continue
        result.append(
            dict(
                id=f"{task}.{len(result) + 1}",
                title=title,
                acceptance=text(step.get("acceptance") or step.get("goal")) or title,
                tests=text(step.get("tests") or step.get("test") or step.get("test_cases")),
                depends_on=text(step.get("depends_on")),
            )
        )
    return result


def outline(policy, tid, data):
    return data.get("subtasks") or (policy or {}).get("subtasks", {}).get(tid, [])


def progress(policy, tid, data, state):
    steps = outline(policy, tid, data)
    checked = sum(s.get("state") == "checked" for s in steps)
    current = next((s for s in steps if s["id"] == data.get("current_subtask")), None)
    return dict(
        items=[
            dict(
                id=s["id"],
                title=s["title"],
                state="failed" if state == "failed" and s is current else s.get("state", "pending"),
            )
            for s in steps
        ],
        total=len(steps),
        checked=checked,
        current=current["id"] if current else None,
        title=current["title"] if current else "",
        blocked=bool(current and (state == "failed" or current.get("state") == "failed")),
    )


def find(steps, key):
    return next((s for s in steps if s["id"] == key), None)


def brief(steps):
    return [
        {
            k: v[:380] if k == "summary" else v
            for k, v in s.items()
            if k
            in (
                "id",
                "title",
                "tests",
                "acceptance",
                "depends_on",
                "state",
                "commit",
                "problem",
                "passed",
                "checks",
                "evidence_from",
                "summary",
            )
            and v and (k != "summary" or s.get("evidence_from"))
        }
        for s in steps
    ]


def focus(steps, pending, current=None):
    """A targeted repair reopens only that item. A note is never a claim of success."""
    waiting = []
    for row in pending:
        step = find(steps, row["payload"].get("subtask"))
        if step:
            if step.get("state") == "checked":
                step["state"] = "pending"
            waiting.append(step)
    active = find(steps, current)
    if waiting:
        selected = waiting[0]
    elif active and active.get("state") != "checked":
        selected = active
    else:
        selected = next((s for s in steps if s.get("state") != "checked"), None)
    for s in steps:
        if s is selected:
            s["state"] = "running"
        elif s.get("state") == "running":
            s["state"] = "pending"
    return selected


def related(steps, active, response):
    """Agents can finish closely related work together and share a real test receipt."""
    if not active:
        return []
    others = response.get("completed_subtasks") or []
    if isinstance(others, str):
        others = [others]
    if not isinstance(others, list):
        others = []
    return [s for s in steps if s is active or (s["id"] in others and s.get("state") != "checked")]


def shareable(batch, fingerprint, scope, response):
    """The next step may explicitly cite a successful batch on this exact development snapshot."""
    if not batch or not scope or batch["fingerprint"] != fingerprint:
        return False
    completed = response.get("completed_subtasks") or []
    if isinstance(completed, str):
        completed = [completed]
    return bool(
        isinstance(completed, list)
        and all(tid in completed and tid not in batch["scope"] for tid in scope)
        and response.get("summary")
        and not response.get("test_change")
        and not response.get("strategy")
    )


def receipt(group, records, sha, paths, attempt, summary, problem, *, source=None):
    for s in group:
        s.pop("evidence_from", None)
        if source:
            s["evidence_from"] = list(source)
        s.update(
            state="failed" if problem else "checked",
            commit=sha,
            paths=paths,
            attempt=attempt,
            summary=summary,
            checks=len(records),
            passed=sum(c["status"] == "passed" for c in records),
            check_ids=[c["check_id"] for c in records],
            problem=problem,
            shared_with=[item["id"] for item in group if item is not s],
        )


def context(steps, current):
    if not steps:
        return {}
    context = dict(subtasks=brief(steps), current_subtask=current and current["id"])
    for before, active in zip(steps, steps[1:]):
        if active is current and before.get("state") == "checked":
            note = before.get("repair_note")
            if (isinstance(note, dict) and note.get("subtask") == before["id"]
                    and note.get("commit") and note["commit"] == before.get("commit")):
                context["previous_repair"] = note
            break
    return context


GUIDE = """子任务属于同一分支。沿用已有改动，优先完成 current_subtask 并给出该项最小、可复现的验证。
已有可测逻辑时，优先用单元测试定位边界条件，不必每步启动整套产品；有跨模块影响再增加相应验证。
通过后工作台会自动记下该项的提交和实测，继续下一项。若一次已实现并实测多个紧密关联的小项，可在 completed_subtasks 列出它们的编号，共用这次实测。
若上一子任务在同一提交上的整批单测也覆盖了当前子任务，可在摘要中解释覆盖依据，在 completed_subtasks 中列出本项，提交同一组检查来引用原实测。缺少对应断言时补充验证。
如果没有 current_subtask，依据全部记录完成剩余整合或处理复核意见。子任务编号与分支尝试次数无关。"""
