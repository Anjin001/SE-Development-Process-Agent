"""Proposal assessment, synthesis and explicit confirmation."""
from .contracts import Conflict
from .limits import MODEL_TIMEOUT_SECONDS
from .project_profile import project_profile, profile_support_issue
from copy import deepcopy
import re


def assess(drafts):
    return [
        {"draft_id": draft["id"], "value": 4, "feasibility": 4 if draft["id"] == "A" else 3,
         "cost": 3 if draft["id"] == "A" else 4,
         "reason": "统一接口便于并行" if draft["id"] == "A" else "先交付主链路可以缩短反馈周期"}
        for draft in drafts
    ]


def confirm(requirement, drafts, decision):
    if decision not in {"A", "B", "merge"}:
        raise ValueError("请选择 A、B 或融合")
    selected = [d for d in drafts if decision == "merge" or d["id"] == decision]
    if not selected:
        raise Conflict("缺少对应草案")
    strategy = ("采用 A 的统一接口约定和 B 的主链路优先策略。" if decision == "merge"
                else selected[0]["summary"])
    return {"id": "SPEC-01", "version": 1, "requirement_id": requirement["id"],
            "source_draft_ids": [d["id"] for d in selected],
            "markdown": requirement["markdown"] + "\n\n## 实施策略\n" + strategy}


class SynthesisError(ValueError):
    """A local v2 validation error, without changing the shared v1 contract."""

    def __init__(self, message, path="", code="INVALID_REFERENCE"):
        super().__init__(message)
        self.code, self.path = code, path


def _check(condition, message, path="", code="INVALID_REFERENCE"):
    if not condition:
        raise SynthesisError(message, path, code)


def _text(value, path):
    _check(isinstance(value, str) and bool(value.strip()), "必须是非空文本", path)


def _object(value, path):
    _check(isinstance(value, dict), "必须是对象", path)


def _rows(value, path, nonempty=False):
    _check(isinstance(value, list) and (bool(value) or not nonempty), "必须是列表" + ("且不能为空" if nonempty else ""), path)


def _unique(rows, path):
    ids = []
    for i, row in enumerate(rows):
        _object(row, f"{path}[{i}]")
        _text(row.get("id"), f"{path}[{i}].id")
        ids.append(row["id"])
    _check(len(ids) == len(set(ids)), "编号重复", path)
    return set(ids)


def _refs(value, known, path, nonempty=True):
    _rows(value, path, nonempty)
    _check(all(isinstance(ref, str) and ref in known for ref in value), "引用了不存在的编号", path)
    _check(len(value) == len(set(value)), "引用编号重复", path)


def validate_requirement(requirement):
    _object(requirement, "requirement")
    _text(requirement.get("id"), "requirement.id")
    _check(type(requirement.get("version")) is int and requirement["version"] > 0, "版本必须是正整数", "requirement.version")
    _text(requirement.get("markdown"), "requirement.markdown")
    items = requirement.get("items")
    _rows(items, "requirement.items", True)
    known = _unique(items, "requirement.items")
    line_count = len(requirement["markdown"].splitlines())
    for i, item in enumerate(items):
        path = f"requirement.items[{i}]"
        for key in ("title", "text"):
            _text(item.get(key), f"{path}.{key}")
        source = item.get("source")
        _object(source, path + ".source")
        _text(source.get("section"), path + ".source.section")
        start, end = source.get("start_line"), source.get("end_line")
        _check(type(start) is int and type(end) is int and 1 <= start <= end <= line_count,
               "来源行号超出原文范围", path + ".source")
    return known


def validate_draft(requirement, draft):
    known = validate_requirement(requirement)
    _object(draft, "draft")
    _check(isinstance(draft.get("id"), str) and re.fullmatch(r"[A-Z]+", draft["id"]),
           "草案编号须为大写字母", "draft.id")
    ref = draft.get("requirement_ref")
    _object(ref, "draft.requirement_ref")
    _check(type(ref.get("version")) is int and ref == {"id": requirement["id"], "version": requirement["version"]},
           "草案与需求快照版本不一致", "draft.requirement_ref")
    for key in ("title", "summary"):
        _text(draft.get(key), "draft." + key)
    _rows(draft.get("claims"), "draft.claims", True)
    claims = _unique(draft["claims"], "draft.claims")
    for i, claim in enumerate(draft["claims"]):
        _text(claim.get("text"), f"draft.claims[{i}].text")
        _refs(claim.get("requirement_ids"), known, f"draft.claims[{i}].requirement_ids")
    return claims


def validate_handoff(requirement, drafts):
    validate_requirement(requirement)
    _rows(drafts, "drafts", True)
    _unique(drafts, "drafts")
    _check(len(drafts) >= 2, "至少需要两份不同小组的草案", "drafts")
    seen = set()
    for draft in drafts:
        claims = validate_draft(requirement, draft)
        _check(not seen.intersection(claims), "两组主张编号重复", "drafts.claims")
        seen.update(claims)


def validate_evaluation(requirement, draft, evaluation):
    claims = validate_draft(requirement, draft)
    _object(evaluation, "evaluation")
    _check(evaluation.get("draft_id") == draft["id"], "评价对象与草案不一致", "evaluation.draft_id")
    if evaluation.get("mode") == "narrative":
        _text(evaluation.get("assessment"), "evaluation.assessment")
        return
    criteria = evaluation.get("criteria")
    _rows(criteria, "evaluation.criteria", True)
    names = []
    for i, criterion in enumerate(criteria):
        path = f"evaluation.criteria[{i}]"
        _object(criterion, path)
        names.append(criterion.get("criterion"))
        _check(type(criterion.get("score")) is int and 1 <= criterion["score"] <= 5, "评分须为 1～5 的整数", path + ".score")
        _text(criterion.get("reason"), path + ".reason")
        _refs(criterion.get("claim_ids"), claims, path + ".claim_ids")
    _check(len(names) == 3 and all(isinstance(n, str) for n in names) and set(names) == {"value", "feasibility", "cost"},
           "必须且只能包含 value、feasibility、cost 三项", "evaluation.criteria")


def validate_proposal(requirement, drafts, proposal, *, goal_only=False):
    """Also validate human edits; semantic agreement remains a human review."""
    if goal_only:
        validate_requirement(requirement)
    else:
        validate_handoff(requirement, drafts)
    _object(proposal, "proposal")
    _text(proposal.get("markdown"), "proposal.markdown")
    known = {item["id"] for item in requirement["items"]}
    covered = set()
    group_ids = {draft["id"] for draft in drafts}
    claims = {claim["id"]: (draft["id"], claim) for draft in drafts for claim in draft["claims"]}
    for key in ("decisions", "open_items"):
        _rows(proposal.get(key), "proposal." + key)
        _unique(proposal[key], "proposal." + key)
    for i, decision in enumerate(proposal["decisions"]):
        path = f"proposal.decisions[{i}]"
        for key in ("scope", "choice", "reason"):
            _text(decision.get(key), path + "." + key)
        _refs(decision.get("requirement_ids"), known, path + ".requirement_ids")
        _refs(decision.get("draft_ids"), group_ids, path + ".draft_ids", nonempty=not goal_only)
        covered.update(decision["requirement_ids"])
    for i, item in enumerate(proposal["open_items"]):
        path = f"proposal.open_items[{i}]"
        _text(item.get("question"), path + ".question")
        _check(type(item.get("blocking")) is bool, "blocking 必须是布尔值", path + ".blocking")
        _check("resolution" in item, "缺少 resolution（未解决时为 null）", path + ".resolution")
        _refs(item.get("affected_requirement_ids"), known, path + ".affected_requirement_ids")
        affected = set(item["affected_requirement_ids"])
        options = item.get("options", [])
        _rows(options, path + ".options")
        for option in options:
            _object(option, path + ".options")
            key = option.get("claim_id")
            _check(isinstance(key, str) and key in claims, "选项引用了未知主张", path + ".options")
            group, claim = claims[key]
            _check(option.get("draft_id") == group and option.get("text") == claim["text"]
                   and affected.intersection(claim["requirement_ids"]),
                   "候选选项与原始草案不一致", path + ".options")
        if item["resolution"] is None:
            _check(not item.get("decision_id"), "请撤销已关联的取舍后再保留未决。",
                   path + ".decision_id", "RESOLUTION_NOT_APPLIED")
        else:
            _text(item["resolution"], path + ".resolution")
            linked = item.get("decision_id")
            _check(any(d["choice"].strip() == item["resolution"].strip()
                       and affected <= set(d["requirement_ids"])
                       and (linked is None or d["id"] == linked)
                       for d in proposal["decisions"]),
                   "请先把 "+item["id"]+" 的人工答复写入决策，再保存或确认。",
                   path + ".resolution", "RESOLUTION_NOT_APPLIED")
        covered.update(affected)
    _check(covered == known, "部分需求未关联决策或未决事项：" + "、".join(sorted(known - covered)), "proposal.decisions", "INVALID_OUTPUT")


def _cancellation_suggestion(requirement, claim):
    """Narrow demonstration rule, not a general semantic entailment checker."""
    return ("自动取消" in claim["text"] and "预约" in claim["text"]
            and "取消" not in "\n".join(item["text"] for item in requirement["items"]))


def _known_behavior_conflict(options):
    """Catch exact opposing rules without treating all different wording as conflict."""
    positive = set()
    negative = set()
    for option in options:
        text = re.sub(r"[。；\s]+$", "", option["text"].strip())
        match = re.fullmatch(r"(允许|支持|禁止|不允许|不支持)([^。；！？]+)", text)
        if match:
            verb, behavior = match.groups()
            (positive if verb in ("允许", "支持") else negative).add(behavior.strip())
    return bool(positive & negative)


def render_spec_markdown(requirement, decisions, open_items, notes=""):
    parts = ["# 综合开发方案", "## 需求原文与约束", requirement["markdown"]]
    sections = {}
    for row in decisions:
        scope = row["scope"]
        heading = next((name for name in ("交付形态", "技术选型", "交付验收")
                        if scope.startswith(name)), "模块设计" if scope.startswith("模块") else "方案决策")
        sections.setdefault(heading, []).append(row)
    for heading in ("交付形态", "模块设计", "技术选型", "方案决策", "交付验收"):
        if heading in sections:
            parts.append("## " + heading)
            for row in sections[heading]:
                parts.append(f"### {row['id']} · {row['scope']}\n{row['choice']}\n\n理由：{row['reason']}\n\n来源："
                             + "、".join(row["requirement_ids"] + row["draft_ids"]))
    parts.append("## 待处理事项")
    for row in open_items:
        if row["resolution"]:
            status = "已确定 · " + row["resolution"]
        elif row["blocking"]:
            status = "相关任务需要先解决这个分歧。"
        else:
            status = "可继续开发，实施时结合实测再核实。"
        affected = "、".join(row["affected_requirement_ids"])
        parts.append(f"- {row['id']} · {row['question']}\n  影响 {affected}　{status}")
        if row["resolution"] is None:
            parts.extend(f"  - {option['claim_id']} · {option['text']}" for option in row.get("options", []))
    if not open_items:
        parts.append("当前没有待决定的事项。")
    if notes.strip():
        parts.extend(["## 人工补充说明", notes.strip()])
    return "\n\n".join(parts)


def mock_agent(stage, context):
    """Offline adapter: source coverage, neutral estimates and one demo rule."""
    requirement = context["requirement"]
    if stage == "evaluate":
        draft = context["draft"]
        covered = {ref for claim in draft["claims"] for ref in claim["requirement_ids"]}
        refs = [claim["id"] for claim in draft["claims"]]
        return {"draft_id": draft["id"], "criteria": [
            {"criterion": "value", "score": 1 + round(4 * len(covered) / len(requirement["items"])),
             "reason": f"模拟：主张引用覆盖 {len(covered)}/{len(requirement['items'])} 项需求，仅衡量来源覆盖，不代表真实用户价值。", "claim_ids": refs},
            {"criterion": "feasibility", "score": 3,
             "reason": "模拟中性值：尚未核实技术和外部依赖，须人工复查。", "claim_ids": refs},
            {"criterion": "cost", "score": 3,
             "reason": "模拟中性值：缺少可信工时和预算依据，不能据此断言更省。", "claim_ids": refs}]}
    _check(stage == "synthesize", "不支持的 Agent 阶段", "stage")
    selected = [d for d in context["drafts"] if context["selection"] == "merge" or d["id"] == context["selection"]]
    decisions, open_items = [], []

    def pending(item, question, candidates=()):
        row = {"id": f"OPEN-{len(open_items) + 1:02d}", "question": question, "blocking": True,
               "affected_requirement_ids": [item["id"]], "resolution": None}
        if candidates:
            row["options"] = [{"claim_id": c["id"], "draft_id": group, "text": c["text"]}
                              for group, c in candidates]
        open_items.append(row)

    for item in requirement["items"]:
        candidates = [(d["id"], c) for d in selected for c in d["claims"] if item["id"] in c["requirement_ids"]]
        if re.search(r"[？?]\s*$", item["text"]) or any(word in item["source"]["section"] for word in ("待澄清", "待确认")):
            pending(item, item["text"])
            continue
        unsafe = [(group, c) for group, c in candidates if _cancellation_suggestion(requirement, c)]
        if unsafe:
            pending(item, "示例复查：" + "、".join(c["id"] for _, c in unsafe)
                    + "提出自动取消已有预约，原需求未确认该规则。请选择保留仍可履约的预约并处理改期、取消受影响预约并告知用户，或暂缓决定；补充理由。", unsafe)
        safe = [(group, c) for group, c in candidates if not _cancellation_suggestion(requirement, c)]
        if not safe:
            if not unsafe:
                pending(item, "所选草案尚未覆盖此需求，请补充实现规则：" + item["text"])
            continue
        alternatives = [(d["id"], c) for d in context["drafts"] for c in d["claims"]
                        if item["id"] in c["requirement_ids"] and not _cancellation_suggestion(requirement, c)]
        if len({c["text"] for _, c in alternatives}) > 1 and len({g for g, _ in alternatives}) > 1:
            pending(item, "多组对该需求提出了不同做法。请核对依据，选择或改写最终规则。", alternatives)
            continue
        texts = list(dict.fromkeys(c["text"] for _, c in safe))
        decisions.append({"id": f"DEC-{len(decisions) + 1:02d}", "scope": item["title"],
                          "choice": "\n".join(texts), "reason": "模拟整合：按人工选择整理候选主张 "
                          + "、".join(c["id"] for _, c in safe) + "，未自动判定语义一致性；确认前需人工复查。",
                          "requirement_ids": [item["id"]], "draft_ids": list(dict.fromkeys(group for group, _ in safe))})
    return {"markdown": render_spec_markdown(requirement, decisions, open_items), "decisions": decisions, "open_items": open_items}


def evaluate_draft(requirement, draft, *, agent=mock_agent, progress=None):
    """Evaluate exactly one draft with an isolated, replaceable Agent context."""
    from .agent_client import EvaluationFormatError

    validate_draft(requirement, draft)
    context = {"requirement": requirement, "draft": draft}
    max_attempts = 1 if agent is mock_agent else 3
    for attempt in range(max_attempts):
        try:
            result = deepcopy(agent("evaluate", deepcopy(context)))
            criteria = result.get("criteria") if isinstance(result, dict) else None
            for criterion in criteria if isinstance(criteria, list) else ():
                score = criterion.get("score") if isinstance(criterion, dict) else None
                if ((isinstance(score, str) and re.fullmatch("[1-5]", score.strip()))
                        or (type(score) is float and 1 <= score <= 5 and score.is_integer())):
                    criterion["score"] = int(score)
            validate_evaluation(requirement, draft, result)
        except EvaluationFormatError:
            last_error = SynthesisError(
                "未得到可校验的完整 JSON 评分对象。请直接返回一份 JSON，理由中的双引号必须转义；不要加代码围栏或正文。",
                "evaluation.json", "INVALID_OUTPUT")
        except SynthesisError as failure:
            last_error = failure
        else:
            return result
        context["validation_error"] = {"path": last_error.path, "message": str(last_error)}
        if progress and attempt + 1 < max_attempts:
            progress(f"{draft['id']} 组评审未通过校验，正在修正 {last_error.path}（{attempt + 1}/{max_attempts - 1}）",
                     MODEL_TIMEOUT_SECONDS)
    raise SynthesisError(f"{draft['id']} 组评审的 {last_error.path} 校验失败（已尝试 {max_attempts} 次）：{last_error}",
                         last_error.path, last_error.code) from last_error


def propose_spec(requirement, drafts, evaluations, selection, *, agent=mock_agent, planning_notes=None, progress=None, recover_invalid=False, cli_review_guidance=None, intake_answers=None, iteration_context=None):
    """Return content only; the calling service owns identity and confirmation."""
    validate_handoff(requirement, drafts)
    group_ids = {d["id"] for d in drafts}
    _check(isinstance(selection, str) and (selection == "merge" or selection in group_ids),
           "请选择已参赛的小组或融合", "selection")
    _rows(evaluations, "evaluations", True)
    _check(len(evaluations) == len(drafts) and all(isinstance(e, dict) for e in evaluations),
           "每份草案都需要一份独立评价", "evaluations")
    _check({e.get("draft_id") for e in evaluations if isinstance(e.get("draft_id"), str)} == group_ids,
           "评价对象须与参赛草案一致", "evaluations")
    for draft in drafts:
        validate_evaluation(requirement, draft, next(e for e in evaluations if e["draft_id"] == draft["id"]))
    context = {"requirement": requirement, "drafts": drafts, "evaluations": evaluations, "selection": selection}
    if planning_notes is not None:
        context["poker_suggestions"] = planning_notes
    if iteration_context:
        context["iteration_context"] = iteration_context
        context["iteration_constraint"] = ("这是从已交付版本做的增量，不是从零重做。"
            "先识别本轮明确新增、修改或删除的规则，再保留未改变的已确认行为与验收；"
            "本轮明确覆盖的规则和本轮已保存的人类答复优先，不把旧规则与替代的新规则并列为有效要求。")
    if intake_answers:
        context["confirmed_intake_answers"] = intake_answers
        context["intake_constraint"] = "这些是逐项保存并确认的用户业务规则，不可覆盖、否定或重新作为讨论备选。"
    if cli_review_guidance is not None:
        context["internal_cli_review_guidance"] = cli_review_guidance
    from .outcome.dialog import enabled as outcome_dialog
    if not outcome_dialog() and recover_invalid and project_profile(requirement) == "desktop" and not profile_support_issue(requirement):
        context["desktop_runtime"] = "内置桌面实现、窗口探针和打包均使用 Tkinter。对未指定框架的需求采用 Tkinter。"
    source = "mock" if agent is mock_agent else "model"

    def ask(extra=None):
        payload = deepcopy(context)
        if extra:
            payload.update(extra)
        value = deepcopy(agent("synthesize", payload))
        if agent is not mock_agent and isinstance(value, dict) and isinstance(value.get("open_items"), list):
            # Model-written answers are drafts, never an accepted resolution.
            for item in value["open_items"]:
                if isinstance(item, dict):
                    if "resolution" in item:
                        item["resolution"] = None
                    item.pop("decision_id", None)
        return value

    def verified_fallback(error):
        if agent is mock_agent or not recover_invalid or outcome_dialog():
            raise error
        fallback = mock_agent("synthesize", context)
        validate_proposal(requirement, drafts, fallback)
        if progress:
            progress("模型草稿未通过校验，已按需求和已评审草案重建：" + str(error), 0)
        fallback["markdown"] = ("_本版本由系统按已评审草案重建：模型输出未通过校验。_\n\n"
                                + fallback["markdown"])
        fallback["synthesis_source"] = "fallback"
        return {key: deepcopy(fallback[key]) for key in ("markdown", "decisions", "open_items", "synthesis_source")}

    result = ask()
    try:
        validate_proposal(requirement, drafts, result)
    except SynthesisError as error:
        if agent is mock_agent or not recover_invalid:
            return verified_fallback(error)
        if progress:
            progress("模型草稿未通过校验，要求定向修正 " + (error.path or "proposal") + "：" + str(error), 0)
        result = ask({"previous_proposal": result,
                      "validation_error": {"path": error.path, "message": str(error)}})
        source = "model_repair"
        try:
            validate_proposal(requirement, drafts, result)
        except SynthesisError as repeated:
            return verified_fallback(repeated)

    if agent is not mock_agent and not outcome_dialog():
        guard = mock_agent("synthesize", context)
        for issue in guard["open_items"]:
            if "options" not in issue:
                continue
            if (issue["question"].startswith("多组对该需求提出了不同做法")
                    and not _known_behavior_conflict(issue["options"])):
                continue
            affected = set(issue["affected_requirement_ids"])
            covered_options = {o["claim_id"] for o in issue["options"]}
            result["decisions"] = [d for d in result["decisions"]
                                   if not affected.intersection(d["requirement_ids"])]
            if not any(covered_options <= {o["claim_id"] for o in row.get("options", [])}
                       and row["resolution"] is None for row in result["open_items"]):
                used = {row["id"] for row in result["open_items"]}
                number = next(n for n in range(1, len(used) + 2) if f"OPEN-{n:02d}" not in used)
                result["open_items"].append({**issue, "id": f"OPEN-{number:02d}"})
    result["markdown"] = render_spec_markdown(requirement, result["decisions"], result["open_items"])
    try:
        validate_proposal(requirement, drafts, result)
    except SynthesisError as error:
        return verified_fallback(error)
    result["synthesis_source"] = source
    return {key: deepcopy(result[key]) for key in ("markdown", "decisions", "open_items", "synthesis_source")}
