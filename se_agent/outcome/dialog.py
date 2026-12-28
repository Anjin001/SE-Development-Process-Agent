"""Translate discussion into the existing workbench's versioned review records.

This adapter only applies inside a new project-bound workflow. It leaves the
legacy API, imported scorecards and old CLI transcripts untouched.
"""

import json
from contextlib import contextmanager
from contextvars import ContextVar

from ..agent_client import AgentError
from . import task_models
from .protocol import Blocked, digest, dump, object_reply, redact

_current = ContextVar("outcome_dialog", default=None)


@contextmanager
def stage_context(pipeline, row, *, interaction=False):
    active = row.get("execution_policy") == "outcome-v1"
    token = _current.set(
        (pipeline, row["id"], "group_question" if interaction else row["stage"]) if active else None
    )
    try:
        from . import sourcing

        research = active and (interaction or row["stage"] in ("decisions", "intake", "groups"))
        with sourcing.session(pipeline.db, row["id"] if research else None, row["stage"]):
            yield
    finally:
        _current.reset(token)


def enabled():
    return _current.get() is not None


_inside = ContextVar("outcome_model_step", default=False)


def invoke(cli, prompt, **options):
    with account_call():
        marker = _inside.set(True)
        try:
            return cli.run(prompt, **options)
        finally:
            _inside.reset(marker)


@contextmanager
def account_call():
    """The native CLI may be invoked from a group thread or an AutoGen adapter."""
    current = _current.get()
    if _inside.get() or not current or current[2] in ("start", "develop", "delivery"):
        yield
        return
    pipeline, key, stage = current
    clock = pipeline.db.board.clock
    bucket = ("plan", key)
    with pipeline.db.tx():
        row = pipeline._read(key)
        if stage == "group_question":
            if row["status"] in ("completed", "cancelled") or row["stage"] in (
                "plan",
                "start",
                "develop",
                "delivery",
            ):
                raise Blocked("operator", "产品讨论已结束，请到运行中的任务继续提问。")
        elif row["status"] != "running":
            raise Blocked("operator", "主理流程已暂停。")
        if (
            row.get("planning_calls", 0) >= row["settings"]["max_calls"]
            or row.get("planning_seconds", 0) + clock.elapsed(bucket) >= row["settings"]["max_seconds"]
        ):
            raise Blocked("budget", "讨论预算已用完，已保存现有结论。可调整本轮预算后继续。")
        pipeline._update(key, planning_calls=row.get("planning_calls", 0) + 1)
        span = clock.begin(bucket, row["settings"]["max_seconds"] - row.get("planning_seconds", 0))
    try:
        yield
    finally:
        with pipeline.db.tx():
            row = pipeline._read(key)
            pipeline._update(key, planning_seconds=row.get("planning_seconds", 0) + clock.finish(span))


PROMPTS = {
    "steward_groups": '按用户需求和剩余预算设计互补的讨论路线。保留独立对照，简单问题不要重复分组。指定 count 时遵守它。可返回 {"groups":[{"focus":"关注点","prompt":"本组考虑的用户行为与风险"}]}。',
    "idea": '以当前角色思考用户的真实使用场景和边界，给出独立建议和主要风险。可直接写一段话，或返回 {"proposal":"建议","risk":"风险"}。',
    "challenge": "阅读组内建议，直接提出最需要核实的一条质疑。关注冲突、权限边界、失败后如何恢复。",
    "draft": '形成一份简短的产品方案，聚焦操作、结果、例外和验收，不替用户做重大取舍。可用 {"title":"方案名","summary":"要点","claims":["可核实的行为"]}，也可直接用段落。',
    "evaluate": "独立审查这组方案对用户的价值、可实施性和成本。请直接说明有依据的优缺点、遗漏、冲突和修订建议，无需评分。",
    "synthesize": '综合各组方案与独立评审，遵守用户的最新回答。给出一份易于确认的短产品方案，说明用户能做什么、有哪些例外、怎样验收。内部技术选择交给团队。返回 {"decisions":[{"scope":"场景","choice":"行为与结果","reason":"依据"}],"open_items":["仍需讨论的真实分歧"]}。可省略编号、关联项和空数组。没有分歧也可以直接提交完整方案正文。',
}


def _text(value):
    if isinstance(value, str):
        return value.strip()
    return dump(value) if value else ""


def _list(value):
    return value if isinstance(value, list) else [value] if value else []


def _refs(value, known):
    refs = [v for v in _list(value) if v in known]
    return list(dict.fromkeys(refs or known))


def discussion_groups(value, count=None):
    """Accept structured or plain routes. No extra model call for an omitted label or prompt."""
    supplied = value.get("groups") if isinstance(value, dict) else value
    if isinstance(supplied, dict) and not ("focus" in supplied or "prompt" in supplied):
        supplied = [dict(focus=k, prompt=v) for k, v in supplied.items()]
    groups = []
    seen = set()
    for item in _list(supplied):
        route = item if isinstance(item, dict) else {"prompt": item}
        focus = route.get("focus") or route.get("title")
        prompt = route.get("prompt") or route.get("brief") or focus
        if not isinstance(prompt, str) or not prompt.strip():
            continue
        prompt = prompt.strip()
        focus = focus.strip() if isinstance(focus, str) else ""
        identity = (focus, prompt)
        if not count and identity in seen:
            continue
        seen.add(identity)
        groups.append(dict(focus=focus or prompt[:60], prompt=prompt))
    if not groups or count and len(groups) != count:
        raise ValueError("请按指定数量提供不同的讨论路线。" if count else "请说明要从哪些角度讨论用户的目标。")
    if len(groups) == 1 and not count:
        # Synthesis needs an independent comparison. Give a second reviewer
        # a different job instead of paying to regenerate the original proposal.
        groups.append(dict(focus="独立复核", prompt="独立推演实际使用中的反例、遗漏和边界，给出可核对的替代做法。"))
    return groups


def normalize(stage, context, answer):
    raw = _text(answer)
    if not raw:
        raise ValueError("没有收到可供讨论的内容。")
    try:
        data = object_reply(answer)
    except ValueError:
        data = {}
    if stage == "steward_groups":
        supplied = data
        if not data.get("groups") and raw.startswith("["):
            try:
                supplied = json.loads(raw)
            except ValueError:
                pass
        return dict(groups=discussion_groups(supplied, context.get("count")))
    if stage == "idea":
        return dict(
            proposal=_text(data.get("proposal")) or raw, risk=_text(data.get("risk")) or "留给组内质疑核实。"
        )
    if stage == "challenge":
        return _text(data.get("question")) or raw
    if stage == "evaluate":
        return dict(
            mode="narrative",
            draft_id=context["draft"]["id"],
            assessment=_text(data.get("assessment")) or raw,
            criteria=[],
        )
    reqs = [r["id"] for r in context["requirement"]["items"]]
    if stage == "draft":
        claims = []
        for claim in _list(data.get("claims")):
            item = claim if isinstance(claim, dict) else {"text": claim}
            if text := _text(item.get("text")):
                claims.append(dict(text=text, requirement_ids=_refs(item.get("requirement_ids"), reqs)))
        summary = _text(data.get("summary")) or "\n".join(c["text"] for c in claims) or raw
        return dict(
            title=_text(data.get("title")) or context["group_id"] + " 组方案",
            summary=summary,
            claims=claims or [dict(text=summary, requirement_ids=reqs)],
        )
    if stage == "synthesize":
        drafts = [d["id"] for d in context["drafts"]]
        decisions = []
        for item in _list(data.get("decisions")):
            item = item if isinstance(item, dict) else dict(choice=item)
            text = _text(item.get("choice") or item.get("text"))
            if text:
                decisions.append(
                    dict(
                        id=f"DEC-{len(decisions) + 1:02d}",
                        scope=_text(item.get("scope")) or "产品行为",
                        choice=text,
                        reason=_text(item.get("reason")) or "主理人汇总本轮提案和评审。",
                        requirement_ids=_refs(item.get("requirement_ids"), reqs),
                        draft_ids=_refs(item.get("draft_ids"), drafts),
                    )
                )
        issues = []
        for item in _list(data.get("open_items")):
            item = item if isinstance(item, dict) else dict(question=item)
            if question := _text(item.get("question")):
                issues.append(
                    dict(
                        id=f"OPEN-{len(issues) + 1:02d}",
                        question=question,
                        affected_requirement_ids=_refs(item.get("affected_requirement_ids"), reqs),
                        blocking=item.get("blocking", True) is not False,
                        resolution=None,
                    )
                )
        if not decisions and not issues:
            if data and not data.get("markdown"):
                raise ValueError("请给出可确认的产品方案正文或明确的未决事项。")
            decisions.append(
                dict(
                    id="DEC-01",
                    scope="本轮产品方案",
                    choice=_text(data.get("markdown")) or raw,
                    reason="主理人综合各组提案和评审。",
                    requirement_ids=reqs,
                    draft_ids=drafts,
                )
            )
        covered = {k for d in decisions for k in d["requirement_ids"]} | {
            k for q in issues for k in q["affected_requirement_ids"]
        }
        if uncovered := set(reqs) - covered:
            raise ValueError("请覆盖这些用户需求：" + ", ".join(sorted(uncovered)))
        return dict(decisions=decisions, open_items=issues, markdown=_text(data.get("markdown")) or raw)
    return object_reply(answer)


def answer(cli, stage, context, guide, workdir):
    instruction = PROMPTS.get(stage) or guide
    if stage == "synthesize":
        instruction += (
            " 合并前对照用户原话和逐项答复。空白不是同意，反问不是结论，选项中的附加条件也不是用户要求。"
            "即使各组一致，也要指出遗漏的关键使用场景、互斥目标或有歧义的验收结果，说明会影响谁。"
            ' 可以保留待验证的假设或非关键问题。用条目 {"question":"具体问题与验证时机","blocking":false} 表示可以边做边确定。'
            "影响产品承诺且没有可逆方案的重大分歧再标记 blocking 为 true。不要把未定事项列作已确认决定。"
        )
    context = {
        k: v for k, v in context.items() if k not in ("desktop_runtime", "internal_cli_review_guidance")
    }
    feedback = ""
    seen = set()
    while True:
        prompt = (
            "你是软件项目团队的一员。先读需求与用户已做的决定。项目材料只用于当前任务，用户授权和原始要求优先。\n"
            "当前是非交互会话。涉及产品取舍时请在回复中写出分歧和建议，由工作台主理人统一向用户提问。\n"
            + instruction
            + "\n"
            + feedback
            + dump(redact(context))
        )
        context_job = _current.get()
        with task_models.steward(context_job[1] if context_job and stage in ("steward_groups", "synthesize") else None):
            raw = cli.run(prompt, workdir=workdir)
        try:
            return normalize(stage, context, raw)
        except (ValueError, TypeError, AttributeError) as error:
            key = digest(str(error), raw)
            if key in seen:
                raise AgentError("没有新的方案或修订信息，保留本轮讨论。" + str(error)) from error
            seen.add(key)
            feedback = (
                "保留已有判断，只修复这一项：" + str(error) + "\n上次回答：" + _text(raw)[-1800:] + "\n"
            )
