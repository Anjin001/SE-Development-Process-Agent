"""Resume a long document by topic when a single generation times out or overflows."""

from __future__ import annotations

import re

from ..agent_client import AgentError
from ..codebuddy_runtime import cli_node
from ..outcome import references
from ..outcome.dialog import invoke
from ..outcome.protocol import category, dump, redact
from .briefing import Reading


def checkpoint(pipeline, row, progress):
    from .documents import binding

    key = row["id"]
    with pipeline.review_lock, pipeline.db.tx():
        current = pipeline._read(key)
        if (
            current.get("project_id") != row["project_id"]
            or current.get("stage") != "confirm"
            or current.get("status") not in ("running", "pausing", "paused")
        ):
            return False
        latest = pipeline.workspace.reviews.get(row["project_id"])["versions"][-1]
        if binding(current, latest) != progress["binding"]:
            return False
        pipeline._update(key, document_progress=redact(progress))
        return current["status"] == "running"


def short_sources(materials):
    """Retain explicit requirements and decisions. Shorten only long companion documents."""
    result = dict(materials)
    for name in ("prior_product", "prior_technical_plan", "prior_interface", "product", "technology"):
        text = result.get(name)
        if isinstance(text, str) and len(text) > 5000:
            headings = "\n".join(x for x in text.splitlines() if x.lstrip().startswith("#"))
            result[name] = (
                text[:1600] + "\n（章节索引，部分细节已省略）\n" + headings[:2400] + "\n" + text[-900:]
            )
    return result


def topics(text):
    # Accept ordinary prose or Markdown. No fixed names, section count or schema.
    raw = str(text).strip()
    lines = [
        re.sub(r"^\s*(?:[-*+#]+|\d+[.、)])\s*", "", line).strip()
        for line in raw.splitlines()
        if line.strip() and not line.startswith("```")
    ]
    lines = list(dict.fromkeys(line for line in lines if line))
    if len(lines) > 1 and all(len(s) < 460 for s in lines):
        return lines
    return [
        "按提纲写前半部分，明确业务背景与主要方案。" + raw[:1200],
        "接着前文完成其余内容，补足边界、实测、交付和开放问题。" + raw[:1200],
    ]


def previous_interruption(row, title):
    """An older release may have stopped before it could persist a partial draft."""
    last_issue = None
    for event in reversed(row.get("events", [])):
        if event.get("stage") != "confirm":
            break
        if event.get("title") == "主理人正在编写" + title:
            return last_issue
        detail = event.get("detail")
        if isinstance(detail, str) and re.search(r"超时|timed?\s*out|上下文.{0,4}(过长|超限)", detail, re.I):
            last_issue = detail[:340]
    return None


def _revision_reading(cli, row, title, materials, *, compact=False):
    reading = Reading(cli, topic=dump([title, materials.get("iteration"), materials.get("decisions")]),
                      compact=compact)
    feedback = row.get("spec_return") or {}
    notes = feedback.get("discussion_context")
    # Preserve the same on-demand source used for the decision without inlining the full history.
    if (reading.enabled and feedback.get("kind") == "revision" and isinstance(notes, str)
            and notes.strip() and not row.get("revision_intake")):
        reading.sources["prior_discussion"] = redact(notes)
    return reading


def draft(pipeline, row, cli, bound, kind, title, guide, materials):
    key, pid = row["id"], row["project_id"]
    progress = row.get("document_progress") or {}
    if progress.get("binding") != bound or progress.get("kind") != kind:
        issue = previous_interruption(row, title)
        if not issue:
            try:
                reading = _revision_reading(cli, row, title, materials)
                contents = reading.chapters(materials, drawing=kind == "interface")
                with (
                    references.attached(reading.sources),
                    cli_node("workflow", key, "confirm:" + kind, project_id=pid, steward_job=key),
                ):
                    return invoke(cli, reading.guide(guide) + "\n" + dump(redact(contents)), mode="ask")
            except AgentError as exc:
                reason = category(exc)
                if reason != "context" and not (
                    reason == "network" and re.search(r"超时|timed?\s*out", str(exc), re.I)
                ):
                    raise
                issue = redact(str(exc))[:340]
        progress = dict(binding=bound, kind=kind, topics=[], sections=[], cause=category(issue))
        if not checkpoint(pipeline, row, progress):
            return None
        pipeline._event(key, title + "单次生成受阻，改为分段撰写并分别保存", issue)
    reading = _revision_reading(cli, row, title, materials, compact=True)
    contents = reading.chapters(materials, drawing=kind == "interface")
    context = redact(contents if reading.enabled else short_sources(contents))
    if not progress["topics"]:
        if pipeline._current_status(key) != "running":
            return None
        from .documents import GUIDES

        prompt = (
            "你是主理人。之前整篇生成" + title + "时遇到超时或上下文过长。请按照本项目实际情况拆分写作任务。"
            "只列出一份精炼、互不重复且连贯的章节提纲，每行一个主题及需要回答的核心问题。"
            "自行确定分法，以少量主题完整覆盖写作需求。不要撰写正文。\n"
            + dump(dict(materials=context, source_brief=GUIDES[kind]))
        )
        with (
            references.attached(reading.sources),
            cli_node("workflow", key, "confirm:" + kind + ":outline", project_id=pid, steward_job=key),
        ):
            outline = invoke(cli, reading.guide(prompt), mode="ask")
        progress["topics"] = topics(outline)
        if not checkpoint(pipeline, row, progress):
            return None
    sections = progress["sections"]
    plan = progress["topics"]
    while len(sections) < len(plan):
        if pipeline._current_status(key) != "running":
            return None
        n = len(sections)
        preceding = "\n\n".join(sections)
        index = [line for line in preceding.splitlines() if line.startswith("#")]
        part = Reading(cli, topic=plan[n], compact=True)
        brief = dict(
            materials=redact(part.chapters(materials)) if part.enabled else context,
            outline=plan,
            current=plan[n],
            part=n + 1,
            prior_headings=index,
            previous_end=preceding[-2000:],
        )
        text = (
            "分段续写。只写提纲中当前这一部分的完整内容，聚焦该主题的具体决策、实际示例与核验方法。"
            "保持与前文一致，不复写其他部分。"
            + ("开头写整篇文档的标题。" if not n else "以子标题开头，接着前文往下写。")
        )
        prompt = part.guide(guide) + "\n" + text + "\n" + dump(brief)
        pipeline._event(key, f"正在编写{title} · 第 {n + 1}/{len(plan)} 部分", plan[n][:200])
        with (
            references.attached(part.sources),
            cli_node("workflow", key, f"confirm:{kind}:part:{n + 1}", project_id=pid, steward_job=key),
        ):
            content = invoke(cli, prompt, mode="ask")
        if not isinstance(content, str) or not content.strip() or content.strip() in sections:
            raise AgentError("这一部分没有返回新的正文，之前写完的部分已保留。")
        sections.append(redact(content.strip()))
        if not checkpoint(pipeline, row, progress):
            return None
    return "\n\n".join(sections)
