"""An interview between parallel drafting and cross-review. No fixed questionnaire."""

from pathlib import Path

from ..contracts import InvalidState
from .protocol import digest, dump, object_reply, redact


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
    raw = invoke(agent, guide + "\n" + dump(redact(context)), mode="ask")
    if str(raw).strip().lower() in ("ok", "无", "通过"):
        data = {}
    else:
        data = object_reply(raw)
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
    with pipeline.db.tx():
        row = pipeline._read(key)
        issue = row.get("boundary")
        if not issue or row["status"] != "gate" or row["gate"] != "boundary" or confirmation != ref(row):
            raise InvalidState("问题已变化或其他窗口已答复，请查看最新讨论。")
        decision = {**issue, "answer": message}
        history = row.get("boundary_answers", []) + [decision]
        preserve = {k: v for k, v in row["drafts"].items() if k not in issue["groups"]}
        pipeline._message(key, "user", message)
        pipeline._update(
            key,
            boundary=None,
            boundary_answers=history,
            drafts=preserve,
            boundary_rounds=[*row.get("boundary_rounds", []), row["drafts"]],
            race_progress={},
            status="running",
            gate=None,
        )
        pipeline._event(key, "已把决定发回 " + "、".join(issue["groups"]) + " 组，修订后再交叉评审")
    pipeline._spawn(key)
    return pipeline.public(key)


def ref(row):
    return dict(
        gate="boundary",
        id=row["boundary"]["id"],
        version=len(row.get("boundary_answers", [])) + 1,
        project_id=row.get("project_id"),
    )
