"""Resolve open questions in plain language while retaining the existing version graph."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from copy import deepcopy

from ..codebuddy_runtime import cli_node
from ..contracts import InvalidState
from . import task_models
from .dialog import invoke
from .protocol import digest, dump, object_reply, redact
from .questions import answered_topics

REVIEW = """各组方案已汇总。请代表本组阅读争议与其他方案，直接用简短的话说明建议、依据和对用户的影响。
可认同另一组，可以提出新做法。不得推翻用户已回答的问题，不必打分、填表或选择预设选项。"""
MODERATE = """请主理人归纳各组意见。遵守用户原始目标和已回答的问题。
纯内部实现分歧、已经明确的行为，可以直接确定做法，返回 {"choice":"做法","reason":"理由"}。
企划阶段逐一核实仍未回答的产品分歧。用一个具体反例说明哪两个目标不能同时满足，指出各选择会改变什么。
此处只讨论传入的这一项。返回 {"question":"要请用户决定什么","impact":"场景和后果","recommendation":"建议和理由","options":["可选做法"]}。选项可省略。"""


def _review(pipeline, cli, row, marker, group, context):
    key, name = row["id"], group["id"]
    with cli_node("workflow", key, row["stage"] + ":" + name):
        pipeline._event(key, name + " 组正在核对未决问题")
        text = invoke(cli, REVIEW + "\n" + dump(redact(dict(group=group, **context))), mode="ask")
    if not text or not str(text).strip():
        raise InvalidState(name + " 组没有返回讨论意见，其他组进度已保留。")
    with pipeline.db.tx():
        latest = pipeline._read(key)
        if latest["stage"] != row["stage"] or latest["phase"] != row["phase"]:
            return
        record = latest.setdefault("deliberations", {}).setdefault(marker, {"views": {}})
        record["question"] = context["question"]
        record["views"][name] = redact(str(text).strip())
        pipeline._save(latest)


def _choices(pipeline, row, agent, review, issue):
    key = row["id"]
    spec = review["specification"]
    marker = digest(spec["id"], spec["version"], issue["id"], issue["question"])[:20]
    with pipeline.db._lock:
        latest = pipeline._read(key)
        saved = latest.get("deliberations", {}).get(marker, {})
        answers = latest.get("boundary_answers", [])
    answered = next((a for a in answers if a["id"] == marker), None)
    if answered:
        return {"choice": answered["answer"], "reason": "用户在小组讨论中明确选择。"}
    if saved.get("choice"):
        return saved
    groups = row.get("groups") or []
    context = dict(
        requirement=row["markdown"],
        decisions=spec["decisions"],
        question=issue["question"],
        drafts=review["drafts"],
        user_decisions=answers,
        notes=(row.get("discussion") or {}).get("notes", []),
    )
    missing = [g for g in groups if g["id"] not in saved.get("views", {})]
    if missing:
        with ThreadPoolExecutor(max_workers=row["settings"]["race_parallel"]) as pool:
            calls = [
                pool.submit(copy_context().run, _review, pipeline, agent, row, marker, group, context)
                for group in missing
            ]
            for call in calls:
                call.result()
    with pipeline.db._lock:
        latest = pipeline._read(key)
        if latest["status"] != "running" or latest["stage"] != row["stage"]:
            return None
        views = latest.get("deliberations", {}).get(marker, {}).get("views", {})
    pipeline._event(key, "主理人正在核对各组依据和你的决定")
    with task_models.steward(key):
        result = invoke(agent, MODERATE + "\n" + dump(redact(dict(views=views, **context))), mode="ask")
    try:
        verdict = object_reply(result)
    except ValueError:
        # No reliable decision in the reply. Keep the unresolved question visible.
        verdict = {"question": issue["question"], "recommendation": str(result)}
    question = str(verdict.get("question") or "").strip()
    choice = str(verdict.get("choice") or "").strip()
    if not question and not choice:
        question = issue["question"]
    if question:
        # If synthesis reintroduced the very same decision, carry forward the answer.
        def normalized(text):
            return "".join(str(text).split()).rstrip("?？。")

        previous = next(
            (a for a in reversed(list(answered_topics(answers))) if normalized(a["question"]) == normalized(question)), None
        )
        if previous:
            question, choice = "", previous["answer"]
            verdict["reason"] = "用户已在本轮明确回答。"
    with pipeline.review_lock, pipeline.db.tx():
        latest = pipeline._read(key)
        if latest["status"] != "running" or latest["stage"] != row["stage"]:
            return None
        if pipeline.workspace.reviews.get(row["project_id"])["versions"][-1]["version"] != spec["version"]:
            raise InvalidState("产品方案已更新，请从最新版本继续讨论。")
        record = latest.setdefault("deliberations", {}).setdefault(marker, {"views": {}})
        if question:
            suggestion = str(verdict.get("recommendation") or "").strip()
            options = verdict.get("options")
            problem = dict(
                id=marker,
                question=question,
                groups=list(views),
                recommendation=suggestion,
                impact=str(verdict.get("impact") or "").strip(),
                options=[str(v) for v in options] if isinstance(options, list) else [],
                source_version=spec["version"],
                source="deliberation",
            )
            latest.update(
                boundary=redact(problem),
                gate="boundary",
                status="gate",
                activity="请确认讨论中发现的产品分歧",
            )
            pipeline._save(latest)
            pipeline._message(
                key, "steward", redact(question + ("\n建议：" + suggestion if suggestion else ""))
            )
            return None
        record.update(
            choice=redact(choice), reason=redact(str(verdict.get("reason") or "主理人综合各组意见。"))
        )
        pipeline._save(latest)
        return record


def converge(pipeline, row, agent):
    key, pid = row["id"], row["project_id"]
    with pipeline.review_lock:
        project = pipeline.workspace.reviews
        review = deepcopy(project.snapshot(project.get(pid)))
    spec = review["specification"]
    issues = [item for item in spec["open_items"] if item["blocking"] and item["resolution"] is None]
    used = {d["id"] for d in spec["decisions"]}
    for issue in issues:
        choice = _choices(pipeline, row, agent, review, issue)
        if not choice:
            return
        next_id = next(f"DEC-{n:02d}" for n in range(1, len(used) + 2) if f"DEC-{n:02d}" not in used)
        used.add(next_id)
        spec["decisions"].append(
            dict(
                id=next_id,
                scope=issue["question"],
                choice=choice["choice"],
                reason=choice["reason"],
                requirement_ids=issue["affected_requirement_ids"],
                draft_ids=[d["id"] for d in review["drafts"]],
            )
        )
        issue.update(resolution=choice["choice"], decision_id=next_id)
    with pipeline.review_lock, pipeline.db.tx():
        current = pipeline._read(key)
        if (
            current["status"] != "running"
            or current["stage"] != row["stage"]
            or current["phase"] != row["phase"]
        ):
            return
        if project.get(pid)["versions"][-1]["version"] != spec["version"]:
            raise InvalidState("方案已改变，已保留各组意见。请按最新版本继续。")
        if issues:
            payload = {k: spec[k] for k in ("decisions", "open_items", "markdown", "notes_markdown")}
            review = project.change(
                pid, "save", dict(payload, expected_version=spec["version"]), actor="steward"
            )
            spec = review["specification"]
        data = current.get("discussion")
        if data and data.get("latest"):
            data.update(step="handoff", active=None, revision=data["revision"] + 1)
            if issues:
                data["latest"] = {k: spec[k] for k in ("id", "version", "decisions", "open_items")}
                data.setdefault("version_marks", []).append(
                    dict(version=spec["version"], label="讨论后的方案")
                )
                for topic in data.get("topics", []):
                    issue = next((i for i in issues if i["id"] == topic["id"]), None)
                    if issue:
                        topic["resolved"] = issue["decision_id"]
        current.update(
            stage="confirm",
            summary=pipeline._summary(spec),
            timeout=0,
            activity="已汇总方案，等你确认产品行为",
        )
        pipeline._save(current)
        pipeline._event(key, "已汇总讨论结果，交给你确认产品方案")
