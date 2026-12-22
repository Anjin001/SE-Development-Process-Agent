"""Narrative assignments owned by the existing planner and steward calls.

A brief can explain a verified input, never change it. Its identity deliberately
excludes attempt numbers and chat history. A retry alone is not new scope.
"""

from ..outcome.protocol import digest, redact


def _scope(task):
    return digest(*(task.get(k) for k in (
        "id", "title", "completion_condition", "phase", "role", "depends_on",
        "requirement_ids", "decision_ids", "open_item_ids"
    )))


def capture(proposal, tasks):
    """Use normalized IDs, even when the planner chose symbolic task names."""
    briefs = {}
    units = proposal.get("tasks") or proposal.get("modules") or []
    notes = [u.get("brief") if isinstance(u, dict) else None for u in units]
    notes.extend([proposal.get("integration_brief"), proposal.get("acceptance_brief")])
    for task, text in zip(tasks, notes):
        if isinstance(text, str) and text.strip():
            briefs[task["id"]] = dict(scope=_scope(task), text=redact(text.strip()))
    return briefs


def prepare(policy, task, *, entries=(), step=None, resolutions=(), instructions=()):
    """Only applied, task-scoped direction can revise the next operational handoff."""
    task_id = task["id"]
    current = step and step.get("id")
    saved = (policy.get("task_briefs") or {}).get(task_id) or {}
    base = saved.get("text") if saved.get("scope") == _scope(task) else None
    notes = []
    if base:
        notes.append(dict(origin="planner", text=base))
    updated = next((
        item for item in reversed(entries)
        if item.get("owner") == "steward" and item.get("task", task_id) == task_id
        and item.get("state") in ("queued", "applied", "attempted")
        and item.get("intent") in ("repair", "amend", "note")
        and item["payload"].get("text")
        and item["payload"].get("subtask") in (None, "", current)
    ), None)
    if updated:
        notes.append(dict(origin="steward", text=updated["payload"]["text"], request=updated["request_id"]))
    if not notes:
        action = "\n".join(dict.fromkeys(str(step[k]) for k in ("acceptance", "tests") if step and step.get(k)))
        notes.append(dict(origin="task", text=action or task.get("completion_condition") or task["title"]))
    revisions = [r["uid"] for r in resolutions if isinstance(r, dict) and r.get("uid")]
    heading = (step or task).get("title") or task["title"]
    body = []
    for item in notes:
        if item["text"] in instructions:
            body.append("主理人已补充处理策略，见本次 instructions。")
        elif item["origin"] == "task" or item["text"] == task.get("completion_condition") or item["text"] == heading:
            body.append("按当前任务的完成条件与实际反馈继续。")
        else:
            body.append(("主理人跟进　" if item["origin"] == "steward" else "") + item["text"])
    if revisions:
        body.append("用户已有补充决定，以当前作用范围内的 resolutions 为准，简报中冲突的部分失效。")
    origin = notes[-1]["origin"]
    label = "任务摘要" if origin == "task" else "主理人简报"
    caption = f"{label} · {current or task_id}　{heading}"
    return redact(dict(
        task=task_id, focus=current, title=heading, origin=origin, notes=notes,
        step_goal=step.get("acceptance") if step and origin != "task" else None,
        resolutions=revisions, version=digest(_scope(task), notes, step and {
            k: step.get(k) for k in ("id", "title", "acceptance", "tests")
        }, list(resolutions), policy.get("documents"), list(instructions))[:12],
        message=caption + "\n" + "\n".join(body)
    ))
