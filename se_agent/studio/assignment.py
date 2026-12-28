"""Narrative assignments owned by the existing planner and steward calls.

A brief can explain a verified input, never change it. Its identity deliberately
excludes attempt numbers and chat history. A retry alone is not new scope.
"""

from ..outcome.protocol import digest, redact
from .repair import excerpt


def task_scope(task):
    return digest(*(task.get(k) for k in (
        "id", "title", "completion_condition", "phase", "role", "depends_on",
        "requirement_ids", "decision_ids", "open_item_ids"
    )))


def _distribution(units, shared, decisions):
    """Index only explicit, unambiguous allocations by the planner.

    A task's storage default is all decisions. Never infer ownership from it.
    Unallocated decisions, like explicit shared decisions, go to everybody.
    """
    if not isinstance(shared, list) or not decisions:
        return {}
    keys = [r.get("id") for r in decisions if isinstance(r, dict)]
    if (len(keys) != len(decisions) or not all(isinstance(k, str) and k for k in keys)
            or len(set(keys)) != len(keys)):
        return {}
    if any(k not in keys for k in shared):
        return {}
    by_task = {}
    for i, unit in enumerate(units):
        selected = unit.get("decision_ids") if isinstance(unit, dict) else None
        if isinstance(selected, list) and selected and all(k in keys for k in selected):
            by_task[i] = selected
    covered = {k for group in by_task.values() for k in group}
    common = [k for k in keys if k in shared or k not in covered]
    revision = digest(redact(decisions))
    return {i: dict(shared=common, assigned=selected, revision=revision)
            for i, selected in by_task.items() if any(k not in common and k not in selected for k in keys)}


def _shared_cases(agreements, units, tasks, decisions):
    """Resolve only explicit planning IDs. Preserve prose agreements as general background."""
    if not isinstance(agreements, list):
        return
    names = {}
    for unit, task in zip(units, tasks):
        alias = str((unit.get("id") if isinstance(unit, dict) else None) or task["id"])
        names[alias] = task["id"] if alias not in names else None
    for entry in agreements:
        if not isinstance(entry, dict) or not isinstance(entry.get("tasks"), list):
            continue
        named = entry["tasks"]
        if not all(isinstance(x, (str, int)) and names.get(str(x)) for x in named):
            continue
        members = list(dict.fromkeys(names[str(x)] for x in named))
        examples = {k: redact(entry[k].strip()) for k in ("example", "counterexample")
                    if isinstance(entry.get(k), str) and entry[k].strip()}
        if len(members) > 1 and examples:
            scope = entry.get("scope")
            yield dict(members=members, topic=redact(scope.strip()) if isinstance(scope, str) else "",
                       revision=digest(redact(decisions or [])), **examples)


def capture(proposal, tasks, decisions=None, *, samples=()):
    """Use normalized IDs, even when the planner chose symbolic task names."""
    briefs = {}
    units = proposal.get("tasks") or proposal.get("modules") or []
    notes = [u.get("brief") if isinstance(u, dict) else None for u in units]
    notes.extend([proposal.get("integration_brief"), proposal.get("acceptance_brief")])
    scopes = _distribution(units, proposal.get("shared_decision_ids"), decisions)
    # Use the very same ordering as normalize(). Never infer a dependency from prose.
    aliases = {task["id"]: str(unit["id"]).strip() for task, unit in zip(tasks, units)
               if isinstance(unit, dict) and unit.get("id") and str(unit["id"]).strip() != task["id"]}
    use_examples = any(isinstance(item, dict) and (item.get("example") or item.get("counterexample"))
                       for item in units)
    for i, (task, text) in enumerate(zip(tasks, notes)):
        saved = dict(scope=task_scope(task))
        links = {dep: aliases[dep] for dep in task.get("depends_on", ()) if dep in aliases}
        if links:
            saved["upstream_aliases"] = links
        if isinstance(text, str) and text.strip():
            saved["text"] = redact(text.strip())
        if i in scopes and task.get("role") == "develop":
            saved["reading"] = scopes[i]
        if i < len(units) and isinstance(units[i], dict):
            unit = units[i]
            requested_samples = unit.get("sample_ids")
            if isinstance(requested_samples, list):
                relevant = [v for v in samples if v["id"] in requested_samples]
                if relevant:
                    saved["samples"] = relevant
            examples = {
                k: redact(unit[k].strip()) for k in ("example", "counterexample")
                if isinstance(unit.get(k), str) and unit[k].strip()
            }
            # Task storage defaults to all clauses. Only explicit links imply a shared scenario.
            requested = unit.get("decision_ids")
            explicit = [k for k in task.get("decision_ids", ()) if isinstance(requested, list) and k in requested]
            if use_examples and explicit:
                saved["example_links"] = explicit
            if examples:
                saved["examples"] = dict(**examples, decisions=explicit, revision=digest(redact(decisions or [])))
        if len(saved) > 1:
            briefs[task["id"]] = saved
    for case in _shared_cases(proposal.get("agreements"), units, tasks, decisions):
        for task in tasks:
            if task["id"] in case["members"]:
                briefs.setdefault(task["id"], dict(scope=task_scope(task)))
        cases = briefs[case["members"][0]].setdefault("shared_cases", [])
        if case not in cases:
            cases.append(case)
    return briefs


def saved_for(policy, task):
    """Return the planner's original allocation only while the whole task still matches."""
    saved = (policy.get("task_briefs") or {}).get(task["id"]) or {}
    return saved if saved.get("scope") == task_scope(task) else {}


def examples(policy, tasks, focus=None, *, changed=()):
    """Advisory scenarios from this revision. Never infer agreement from a title or a green test."""
    revision = digest(redact(policy.get("decisions") or []))
    here = next((t for t in tasks if t["id"] == focus), None)
    if focus and not here:
        return []
    selected, shared = set(), set()
    if here and here.get("phase") == "development":
        selected = {focus, *here.get("depends_on", ())}
        own = saved_for(policy, here)
        shared = set(own.get("example_links", ()))
    result = []
    for task in tasks:
        brief = saved_for(policy, task)
        for case in brief.get("shared_cases", ()):
            members = case["members"]
            if case["revision"] != revision or (selected and selected.isdisjoint(members)):
                continue
            current = {t["id"] for t in tasks if t["id"] in members and t["id"] not in changed
                       and saved_for(policy, t)}
            if len(current) != len(members):
                continue
            # When a reader has a producing predecessor, link the scenario to that
            # predecessor's handoff. Siblings may share a case without a dependency.
            upstream = next((k for k in (here or {}).get("depends_on", ()) if k in members), None)
            result.append(dict(task=upstream or members[0], decisions=[],
                               **{k: v for k, v in case.items() if k != "revision"}))
        hint = brief.get("examples")
        if not hint or task["id"] in changed or hint.get("revision") != revision:
            continue
        if selected and task["id"] not in selected and not shared.intersection(hint["decisions"]):
            continue
        result.append(dict(task=task["id"], **{k: v for k, v in hint.items() if k != "revision"}))
    return result


def _updates(entries, task_id, current):
    for item in reversed(entries):
        if (item.get("owner") == "steward" and item.get("task", task_id) == task_id
                and item.get("intent") in ("repair", "amend", "note")
                and item["payload"].get("text")
                and item["payload"].get("subtask") in (None, "", current)):
            if item.get("state") == "verified":
                break
            yield item


def directions(entries, task_id, step):
    """Return the current tactic and the last in-scope conversation handoff.

    A later automated fix may address a different problem. It does not resolve
    the user's concern. Conversely a closed or replaced handoff is not revived.
    """
    latest = None
    for item in _updates(entries, task_id, step and step.get("id")):
        state = item.get("state")
        if latest is None and state in ("queued", "applied", "attempted"):
            latest = item
        if item.get("from_dialogue"):
            return latest, item if state in ("applied", "attempted") else None
    return latest, None


def prepare(policy, task, *, entries=(), step=None, resolutions=(), instructions=()):
    """Only applied, task-scoped direction can revise the next operational handoff."""
    task_id = task["id"]
    current = step and step.get("id")
    saved = saved_for(policy, task)
    base = saved.get("text")
    reading = saved.get("reading")
    notes = []
    if base:
        notes.append(dict(origin="planner", text=base))
    updated, prior = directions(entries, task_id, step)
    if prior and updated and prior["payload"]["text"] != updated["payload"]["text"]:
        text = prior["payload"]["text"]
        if text not in instructions:
            notes.append(dict(origin="steward", request=prior["request_id"], from_dialogue=True,
                              text="此前对话中待核对的意见，结合新证据判断是否仍适用。" + excerpt(text, 480)))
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
        resolutions=revisions, **({"reading": reading} if reading else {}),
        **({"upstream_aliases": saved["upstream_aliases"]} if saved.get("upstream_aliases") else {}),
        version=digest(task_scope(task), notes, reading, saved.get("upstream_aliases"), step and {
            k: step.get(k) for k in ("id", "title", "acceptance", "tests")
        }, list(resolutions), policy.get("documents"), list(instructions))[:12],
        message=caption + "\n" + "\n".join(body)
    ))
