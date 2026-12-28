"""Reconcile a requested change with an immutable parent. Keep unrelated decisions."""

from copy import deepcopy

from ..codebuddy_runtime import cli_node
from ..contracts import InvalidState
from ..outcome import references
from ..outcome.dialog import invoke
from ..outcome.protocol import dump, object_reply, redact
from .briefing import Reading
from .documents import binding, read_pinned, revision_map, select

REVIEW = """你是迭代项目的独立评审。比较本轮目标、原始需求、父版本的决定与文档。
只指出这次变更实际涉及的行为、可能的冲突、保留范围和需要回归的用户路径。
讨论摘要只用于理解用户的指代，未被采纳的建议不构成本轮需求。
不修改文件，不执行命令。与目标无关的建议留到以后。用简洁中文，不需要固定模板。"""
DECIDE = """你是项目主理人。根据本轮的明确要求和独立评审决定变更范围，之前无关的用户承诺继续有效。
只提出本轮变化、例外和验收结果，技术选择留给规划。可直接写可确认的变更正文，
或用 {"changes":[{"scope":"场景","choice":"新的完整行为","reason":"理由"}]}。修订已存在的决定请沿用旧 id，保留无关承诺。
只改一部分时可附 previous_text 指出被替换的连续原文，choice 只写该段替代文字。完整修订写清保留部分与环境例外，避免追加相互矛盾的决定。
本轮企划确认前主动检查新目标的多种解释、与旧承诺的冲突、未说明的数据去留和验收边界。尽量一次列明相互独立的关键取舍。
确需用户判断时用 {"question":"简短说明实际影响、可选做法和推荐理由，询问本轮要如何选择"}。
可逆事项写入 open_items 并说明验证时机。已答复或明确授权自行决定的事项不要反复提问。
保留用户实际选定的主稿和辅助稿，创作参考与初稿名称不能覆盖它们。如果用户要求重新挑选或探索视觉方向，可加 revisit_visual 简述要比较的变化。
沿用仍适用的验证建议。验证途径需要变化时，可用 approach 对象给出新的 samples（每项含 question、sample、check）或 interactive（是否需要可点击示意稿）。只改动确实受影响的部分。
讨论摘要仅供解析本轮指代，不得将历史建议自动列为本轮承诺。
日常功能修订无需重选。遇到影响主稿身份的矛盾先说明并反问，不要暗改用户选择。不要修改文件或执行命令。"""


def text(value):
    return value.strip() if isinstance(value, str) else ""


def rows(value):
    return value if isinstance(value, list) else [value] if value else []


def available(prefix, known):
    return next(f"{prefix}-{n:02d}" for n in range(1, len(known) + 2) if f"{prefix}-{n:02d}" not in known)


def reconcile(review, reply, feedback):
    """Allow prose deltas. New decisions inherit references, never invented associations."""
    from ..steward_pipeline import sync_revised_resolutions

    spec = review["specification"]
    try:
        data = object_reply(reply)
    except ValueError:
        data = {"markdown": text(reply)}
    if text(data.get("question")) and not feedback.get("user_choice"):
        return {"question": text(data["question"])}
    changes = rows(
        data.get("changes") or data.get("decisions") or data.get("markdown") or data.get("summary")
    )
    decisions = deepcopy(spec["decisions"])
    index = {v["id"]: v for v in decisions}
    req = [r["id"] for r in review["requirement"]["items"]]
    drafts = [d["id"] for d in review.get("drafts", [])]
    applied = []
    for item in changes:
        entry = item if isinstance(item, dict) else {"choice": item}
        value = text(entry.get("choice") or entry.get("text") or entry.get("change"))
        if not value:
            continue
        previous_id = text(entry.get("replaces")) or text(entry.get("id"))
        old = index.get(previous_id)
        if "previous_text" in entry:
            fragment = entry.get("previous_text")
            previous = (old or {}).get("choice") or ""
            if isinstance(fragment, str) and fragment.strip() and previous.count(fragment) == 1:
                value = previous.replace(fragment, value, 1)
            else:
                # A doubtful range must not erase an unrelated promise. Surface
                # the proposed exception in the pending draft for reconciliation.
                old = None
                if previous_id:
                    value = f"对 {previous_id} 的局部补充，保留无关部分。{value}"
        if not old:
            old = dict(
                id=available("DEC", index),
                scope=text(entry.get("scope")) or "本轮改进",
                requirement_ids=req,
                draft_ids=drafts,
            )
            decisions.append(old)
            index[old["id"]] = old
        if old.get("choice") == value:
            continue
        if text(entry.get("scope")) and "previous_text" not in entry:
            old["scope"] = text(entry["scope"])
        old.update(choice=value, reason=text(entry.get("reason")) or "根据本轮用户目标与评审修订。")
        applied.append(value)
    # Even if an advisor only submitted an advisory question, the user's own
    # requested change remains visible for confirmation.
    if not applied:
        requested = feedback["reason"] + (
            "\n用户答复：" + feedback["user_choice"] if feedback.get("user_choice") else ""
        )
        decisions.append(
            dict(
                id=available("DEC", index),
                scope="本轮改进",
                choice=requested,
                reason="用户提出的本轮目标。",
                requirement_ids=req,
                draft_ids=drafts,
            )
        )
        applied.append(requested)
    opened = sync_revised_resolutions(spec, decisions)
    known = {o["id"] for o in opened}
    for issue in rows(data.get("open_items")):
        question = text(issue.get("question") if isinstance(issue, dict) else issue)
        if not question or any(o["question"] == question for o in opened):
            continue
        oid = available("OPEN", known)
        known.add(oid)
        opened.append(
            dict(id=oid, question=question, affected_requirement_ids=req, blocking=False, resolution=None)
        )
    return dict(decisions=decisions, open_items=opened, applied=applied,
                revisit_visual=text(data.get("revisit_visual")), approach=data.get("approach"))


def revise(pipeline, row, cli, review):
    key = row["id"]
    pid = row["project_id"]
    feedback = row["spec_return"]
    spec = review["specification"]
    db = pipeline.db
    parent = db.board.info(row["revision_base_run"]) if row.get("revision_base_run") else None
    prior = read_pinned(db, parent or {})
    local = select(db, key, binding(row, spec))
    context = dict(
        original_goal=row["markdown"],
        iteration_goal=feedback["reason"],
        user_reply=feedback.get("user_choice"),
        previous_decisions=spec["decisions"],
        previous_questions=spec["open_items"],
        approved_product=local.get("product", {}).get("content") or prior.get("product"),
        prior_run=row.get("revision_base_run"),
    )
    reading = Reading(cli, topic=dump([feedback["reason"], feedback.get("user_choice")]))
    if feedback.get("discussion_context"):
        context["discussion_context"] = reading.document("prior_discussion", feedback["discussion_context"], 1800)
    update = row.get("source_update")
    if row.get("build_material"):
        from ..outcome.materials import describe

        context["build_material"] = describe(row["build_material"])
    if update and row.get("revision_base_commit") == update["commit"]:
        reading.repository(row["target"]["repo"], update["commit"])
        context["repository"] = dict(
            source_update=update, index=reading.code,
            note="交付后还有外部提交。当前代码可能已实现部分目标，按实际差异修订方案，不沿用这部分的旧验收结论。",
        )
    from . import design, visual_brief

    art = row.get("design") or {}
    if art.get("binding") == binding(row, spec) and art.get("samples"):
        context["samples"] = art["samples"]
    if art.get("binding") == binding(row, spec) and design.selected(art):
        context["approved_visual"] = visual_brief.describe(art, design.selected(art), detail=True)
    interface = local.get("interface", {}).get("content") or prior.get("interface")
    if interface:
        from .ui_design import summary

        context["approved_interface"] = reading.document("previous_interface_summary", summary(interface), 2500)
    context["approved_product"] = reading.document("previous_product", context["approved_product"], 6500)
    opinion = feedback.get("assessment")
    if not opinion:
        pipeline._event(key, "评审本轮变化和需要保留的功能")
        with (
            references.attached(reading.sources),
            cli_node("workflow", key, "decisions:revision_review", project_id=pid),
        ):
            opinion = invoke(cli, reading.guide(REVIEW) + "\n" + dump(redact(context)), mode="ask")
        with db.tx():
            current = pipeline._read(key)
            if current.get("spec_return") != feedback or current["stage"] != "decisions":
                return
            feedback = {**feedback, "assessment": redact(opinion)}
            pipeline._update(key, spec_return=feedback)
    if pipeline._current_status(key) != "running":
        return
    pipeline._event(key, "核对本轮要求，更新产品决定")
    with (
        references.attached(reading.sources),
        cli_node("workflow", key, "decisions:revision", project_id=pid, steward_job=key),
    ):
        reply = invoke(
            cli, reading.guide(DECIDE) + "\n" + dump(redact({**context, "assessment": opinion})), mode="ask"
        )
    result = reconcile(review, reply, feedback)
    with pipeline.review_lock, db.tx():
        current = pipeline._read(key)
        if (
            current["status"] != "running"
            or current["stage"] != "decisions"
            or current.get("spec_return") != feedback
        ):
            return
        if pipeline.workspace.reviews.get(pid)["versions"][-1]["version"] != spec["version"]:
            raise InvalidState("修订过程中方案已发生变化，请重新核对最新版本。")
        if result.get("question"):
            pipeline._update(
                key,
                stage="confirm",
                status="gate",
                gate="spec",
                spec_return={**feedback, "pending": False, "question": result["question"]},
            )
            pipeline._message(key, "steward", result["question"])
            return
        content = {
            **spec,
            "decisions": result["decisions"],
            "open_items": result["open_items"],
            "expected_version": spec["version"],
        }
        saved = pipeline.workspace.reviews.change(pid, "save", content, actor="steward")["specification"]
        design.inherit_revision(
            pipeline, current, spec, saved, local, result.get("revisit_visual"),
            approach=result.get("approach"),
        )
        pipeline._update(
            key,
            stage="confirm",
            spec_return={
                **feedback,
                "pending": False,
                "changes": result["applied"],
                "revised_version": saved["version"],
                # On a pre-confirmation edit there may be no release yet. Keep
                # exactly the documents read during review, including user edits.
                "base_documents": {"binding": binding(row, spec), "revisions": revision_map(local)} if local else None,
            },
            summary=pipeline._summary(saved),
        )
        pipeline._message(
            key, "steward", f"已将本轮要求写入方案 v{saved['version']}，接下来更新企划书和实施规划。"
        )
