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


def _separate_answers(requirement, answers):
    """Avoid repeating the same history inside the requirement and its sibling field."""
    if answers and isinstance(requirement, dict) and requirement.get("user_decisions") == answers:
        return {k: v for k, v in requirement.items() if k != "user_decisions"}
    return requirement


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
        task=("按本组视角推演一次完整使用和一个最容易失败的反例。留意原话中可能有多种解释、前提不成立或互相矛盾的地方，"
              "说明具体影响、建议及仍需用户决定的事。已有草案时只修订新决定影响的部分，保留其余有效结论。"),
    )
    if row.get("boundary_answers") and requirement.get("user_decisions") != row["boundary_answers"]:
        context["user_answers"] = row["boundary_answers"]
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
    if data.get("questions") and not isinstance(data["questions"], list):
        data.setdefault("question", data.pop("questions"))
    if isinstance(data.get("question"), list):
        data["questions"] = data.pop("question")
    if data.get("questions") and isinstance(data["questions"], list):
        items = [item if isinstance(item, dict) else {"question": item} for item in data["questions"]]
        if not all(isinstance(v.get("question"), str) and v["question"].strip() for v in items):
            raise ValueError("问题列表中有缺少说明的条目，请保留每项决策的问题。")
        data["questions"] = items
    if data and "question" not in data and not data.get("questions") and data.get("ok") is not True:
        raise ValueError("未找到待确认的产品问题。请在回复中保留问题，或在末行写 OK。")
    return data


def answered_topics(history):
    """Preserve explicit per-topic decisions without turning blank fields into consent."""
    for previous in history:
        if not previous.get("topics") or not any("reply" in t for t in previous["topics"]):
            yield previous
            continue
        for topic in previous["topics"]:
            if topic.get("reply"):
                yield {"question": topic["question"], "answer": topic["reply"]}


def _issue(data, row, drafts, previous, marker):
    """One answer can cover independent decisions. Only ask for affected drafts once."""
    groups = [g["id"] for g in row["groups"]]
    def normalized(text):
        return str(text).strip(" ？?。\n").strip()

    seen = {normalized(item["question"]) for item in answered_topics(previous)}
    entries = data.get("questions") or [data]
    topics = []
    for entry in entries:
        question = str(entry.get("question") or "").strip()
        key = normalized(question)
        if not key or key in seen:
            continue
        seen.add(key)
        selected = entry.get("groups", data.get("groups"))
        if isinstance(selected, str):
            selected = [selected]
        affected = [g for g in groups if isinstance(selected, list) and g in selected]
        if not affected and selected != []:
            affected = [d["id"] for d in drafts]
        options = entry.get("options")
        topics.append(dict(question=question, groups=affected, impact=str(entry.get("impact") or "").strip(),
                           recommendation=str(entry.get("recommendation") or ""),
                           options=[str(o) for o in options] if isinstance(options, list) else []))
    if not topics:
        return None
    if len(topics) == 1:
        return dict(id=marker[:20], **topics[0])
    question = "\n".join(f"{i}. {item['question']}" for i, item in enumerate(topics, 1))
    if any(normalized(entry["question"]) == normalized(question) for entry in answered_topics(previous)):
        return None
    return dict(id=marker[:20], topics=topics, question=question,
                groups=[g for g in groups if any(g in it["groups"] for it in topics)],
                options=[], recommendation="")


def review_drafts(pipeline, row, agent, requirement, drafts):
    key = row["id"]
    if row.get("clarification_hold"):
        return False
    previous = row.get("boundary_answers", [])
    context = dict(requirement=_separate_answers(requirement, previous), drafts=drafts, answers=previous)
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
    issue = _issue(data, row, drafts, previous, marker)
    if not issue:
        if data.get("question") or data.get("questions"):
            pipeline._event(key, "该问题已有答复，沿用原决定")
        pipeline._update(key, boundary_reviewed=marker)
        return False
    question = issue["question"]
    count = len(issue.get("topics", []))
    activity = f"小组讨论有 {count} 项可以一起决定的产品问题" if count else "小组讨论需要你决定一项产品行为"
    with pipeline.db.tx():
        if pipeline._current_status(key) != "running":
            return True
        pipeline._update(
            key, status="gate", gate="boundary", boundary=issue, activity=activity
        )
        pipeline._message(
            key,
            "steward",
            question + ("\n建议：" + issue["recommendation"] if issue["recommendation"] else ""),
        )
    return True


def _current(pipeline, key, confirmation):
    row = pipeline._read(key)
    if not row.get("boundary") or row["status"] != "gate" or row["gate"] != "boundary" or confirmation != ref(row):
        raise InvalidState("问题已变化或其他窗口已答复，请查看最新讨论。")
    return row


def consult(pipeline, key, message, confirmation):
    """Let the user explore a tradeoff without approving it or revising the drafts."""
    from ..agent_client import AgentError
    from ..codebuddy_runtime import cli_node
    from .dialog import invoke, stage_context
    from .executors import for_job

    with pipeline.db._lock:
        row = _current(pipeline, key, confirmation)
    agent = for_job(pipeline, row) if row.get("switched_executor") else pipeline.agent()
    if not agent:
        raise InvalidState("主理人尚未连接执行器，问题和原稿已保留。")
    context = dict(message=message, current_questions=row["boundary"], requirement=row["markdown"][:6000],
                   recent=[dict(role=m["role"], text=m["text"][:800]) for m in row["messages"][-6:]])
    prompt = (
        "你是项目主理人。用户在企划反问中先咨询，尚未做决定。直接回答问题，先核实用户的前提，"
        "用实际场景说明各选项的后果和代价，给出有根据的建议或更好的选项。信息不够时指出关键疑点。"
        "不要修改文件、派发任务、代表用户表态或宣称已执行。简短回答即可。\n"
    )
    try:
        with stage_context(pipeline, row, interaction=True), cli_node(
            "workflow", key, "discussion:steward:questions", steward_job=key
        ):
            reply = invoke(agent, prompt + dump(redact(context)), mode="ask")
    except (AgentError, ValueError, OSError) as exc:
        raise InvalidState("咨询未完成，问题和原稿已保留。" + redact(str(exc))[:420]) from exc
    if isinstance(reply, dict):
        reply = reply.get("reply") or reply.get("answer")
    if not isinstance(reply, str) or not reply.strip():
        raise InvalidState("主理人没有返回解释，问题和原稿已保留。")
    with pipeline.db.tx():
        # A concurrent answer in a second window must win over this stale conversation.
        _current(pipeline, key, confirmation)
        pipeline._message(key, "user", "先咨询，暂不决定\n" + redact(message))
        pipeline._message(key, "steward", redact(reply.strip()))
    return pipeline.public(key)


def answer(pipeline, key, message, confirmation, settings=None):
    with pipeline.review_lock, pipeline.db.tx():
        row = _current(pipeline, key, confirmation)
        issue = row["boundary"]
        affected = issue["groups"]
        decision = {**issue, "answer": message}
        replies = (settings or {}).get("topic_replies") if isinstance(settings, dict) else None
        if replies is not None:
            topics = issue.get("topics") or []
            if not isinstance(replies, list) or len(replies) != len(topics) or not all(
                    isinstance(value, str) for value in replies):
                raise InvalidState("逐项答复与当前问题不一致，请核对后再提交。")
            numbered = "\n".join(f"第 {n} 项　{value.strip()}" for n, value in enumerate(replies, 1)
                                 if value.strip())
            if numbered and message != numbered and not message.startswith(numbered + "\n"):
                raise InvalidState("逐项答复与当前问题不一致，请核对后再提交。")
            decision["topics"] = [dict(topic, reply=value.strip()) for topic, value in zip(topics, replies)]
            if message == numbered:
                involved = {g for t in decision["topics"] if t["reply"] for g in t.get("groups", affected)}
                affected = [g for g in affected if g in involved]
                decision["groups"] = affected
        history = row.get("boundary_answers", []) + [decision]
        extra = {}
        if issue.get("source") == "deliberation":
            spec = pipeline.workspace.reviews.get(row["project_id"])["versions"][-1]
            if spec["version"] != issue["source_version"]:
                raise InvalidState("方案已在其他窗口更新。请核对新的问题后再提交。")
            label = "已记录你的决定，将纳入本轮产品方案"
        else:
            extra = dict(
                drafts={k: v for k, v in row["drafts"].items() if k not in affected},
                boundary_rounds=[*row.get("boundary_rounds", []), row["drafts"]],
                race_progress={k: v for k, v in row.get("race_progress", {}).items() if k not in affected},
            )
            label = ("已把决定发回 " + "、".join(affected) + " 组，修订后再交叉评审"
                     if affected else "已保留全部草稿，主理人会把答复带入评审")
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
