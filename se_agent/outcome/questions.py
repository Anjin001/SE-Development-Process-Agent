"""An interview between parallel drafting and cross-review. No fixed questionnaire."""

from pathlib import Path

from ..contracts import InvalidState
from .protocol import digest, dump, final_ok, object_reply, redact


def resume_drafts(pipeline, row):
    """Keep good work when retrying a job saved by a pre-fix desktop adapter."""
    from ..codebuddy_runtime import interrupted_reply

    incomplete = {k for k, draft in row["drafts"].items() if interrupted_reply(draft.get("summary"))}
    if not incomplete:
        return row
    with pipeline.db.tx():
        current = pipeline._read(row["id"])
        if current["status"] != "running" or current["stage"] != "race":
            return current
        archived = {}
        for k in sorted(incomplete):
            draft = current["drafts"].get(k)
            if draft and interrupted_reply(draft.get("summary")):
                archived[k] = current["drafts"].pop(k)
                current.get("race_progress", {}).pop(k, None)
        if archived:
            current.setdefault("boundary_rounds", []).append(archived)
            pipeline._save(current)
            pipeline._event(row["id"], "中断标记不算交稿，仅恢复受影响的小组：" + "、".join(archived))
        return current


def focused_draft(row, group, requirement, call):
    """A single authored proposal per independent route, followed by external peer review."""
    from ..intake import _validated_draft

    gid = group["id"]
    previous = next((r[gid] for r in reversed(row.get("boundary_rounds", [])) if gid in r), None)
    context = dict(
        group_id=gid,
        group_prompt=group["prompt"],
        requirement=requirement,
        previous_draft=previous,
        user_answers=row.get("boundary_answers", []),
        task="按本组独立视角推演用户操作与例外，自查风险。已有草案时只修订新决定影响的部分，保留其余有效结论。",
    )
    draft = call("draft", context)
    return _validated_draft(requirement, gid, {i["id"] for i in requirement["items"]}, draft)


def boundary_reply(raw):
    if final_ok(raw) or str(raw).strip() in ("无", "通过"):
        return {}
    try:
        data = object_reply(raw)
    except ValueError:
        text = str(raw or "").strip()
        if text.endswith(("?", "？")):
            return {"question": text}
        raise ValueError("尚无法判断小组是否还有产品问题。请明确给出问题，或在末行写 OK。") from None
    if data and "question" not in data and data.get("ok") is not True:
        raise ValueError("未找到待确认的产品问题。请在回复中保留问题，或在末行写 OK。")
    return data


def review_drafts(pipeline, row, agent, requirement, drafts):
    key = row["id"]
    if row.get("clarification_hold"):
        return False
    previous = row.get("boundary_answers", [])
    context = dict(requirement=requirement, drafts=drafts, answers=previous)
    marker = digest(context)
    if row.get("boundary_reviewed") == marker:
        return False
    if row.get("planning_calls", 0) >= row["settings"]["max_calls"]:
        raise InvalidState("本轮提问预算已用完，草案已保存。")
    pipeline._event(key, "比较各组草案，检查边界条件和相互冲突的行为")
    from .dialog import invoke

    guide = Path(__file__).with_name("clarification.md").read_text("utf8")
    if row["settings"].get("studio"):
        guide += "\n可以暂定、可以撤销的内部选择保留为开放问题，在企划与实施规划中说明。用户已明确授权留待实施的事项不必反复询问。"
    raw = invoke(agent, guide + "\n" + dump(redact(context)), mode="ask")
    try:
        data = boundary_reply(raw)
    except ValueError as error:
        pipeline._event(key, "保留小组草稿，主理人正在澄清复核结论")
        prompt = guide + "\n" + str(error) + "\n" + dump(redact({**context, "previous_review": raw}))
        data = boundary_reply(invoke(agent, prompt, mode="ask"))
    question = str(data.get("question") or "").strip()
    if not question:
        pipeline._update(key, boundary_reviewed=marker)
        return False
    if any(item["question"].strip(" ？?。") == question.strip(" ？?。") for item in previous):
        pipeline._event(key, "该问题已有答复，沿用原决定")
        pipeline._update(key, boundary_reviewed=marker)
        return False
    groups = [g["id"] for g in row["groups"] if g["id"] in (data.get("groups") or [])]
    options = data.get("options")
    issue = dict(
        id=marker[:20],
        question=question,
        groups=groups or [d["id"] for d in drafts],
        recommendation=str(data.get("recommendation") or ""),
        options=[str(o) for o in options] if isinstance(options, list) else [],
    )
    with pipeline.db.tx():
        if pipeline._current_status(key) != "running":
            return True
        pipeline._update(
            key, status="gate", gate="boundary", boundary=issue, activity="小组讨论需要你决定一项产品行为"
        )
        pipeline._message(
            key,
            "steward",
            question + ("\n建议：" + issue["recommendation"] if issue["recommendation"] else ""),
        )
    return True


def answer(pipeline, key, message, confirmation):
    with pipeline.review_lock, pipeline.db.tx():
        row = pipeline._read(key)
        issue = row.get("boundary")
        if not issue or row["status"] != "gate" or row["gate"] != "boundary" or confirmation != ref(row):
            raise InvalidState("问题已变化或其他窗口已答复，请查看最新讨论。")
        decision = {**issue, "answer": message}
        history = row.get("boundary_answers", []) + [decision]
        extra = {}
        if issue.get("source") == "deliberation":
            spec = pipeline.workspace.reviews.get(row["project_id"])["versions"][-1]
            if spec["version"] != issue["source_version"]:
                raise InvalidState("方案已在其他窗口更新。请核对新的问题后再提交。")
            label = "已记录你的决定，将纳入本轮产品方案"
        else:
            extra = dict(
                drafts={k: v for k, v in row["drafts"].items() if k not in issue["groups"]},
                boundary_rounds=[*row.get("boundary_rounds", []), row["drafts"]],
                race_progress={},
            )
            label = "已把决定发回 " + "、".join(issue["groups"]) + " 组，修订后再交叉评审"
        pipeline._message(key, "user", message)
        pipeline._update(key, boundary=None, boundary_answers=history, status="running", gate=None, **extra)
        pipeline._event(key, label)
    pipeline._spawn(key)
    return pipeline.public(key)


def ref(row):
    return dict(
        gate="boundary",
        id=row["boundary"]["id"],
        version=len(row.get("boundary_answers", [])) + 1,
        project_id=row.get("project_id"),
    )
