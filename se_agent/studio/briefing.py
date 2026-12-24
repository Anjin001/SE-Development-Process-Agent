"""Build small per-call reading lists. Full originals remain versioned and addressable."""

from __future__ import annotations

from collections import Counter
import json
import re

from ..outcome.protocol import dump, redact
from ..outcome import references
from ..outcome.references import HINT
from . import context_budget, focus, obligations, repair, source_map, working_memory
from .retrieval import aliases, blocks as _blocks, terms as _terms


def extract(text, topic, budget):
    blocks = list(_blocks(text))
    terms = _terms(topic)
    scores = []
    outline = []
    for index, (start, title, body) in enumerate(blocks):
        if body.startswith(("# ", "## ")):
            outline.append(f"{start} {title[:50]}")
        shared = terms.intersection(_terms(body))
        heading = terms.intersection(_terms(title))
        score = sum(min(6, len(word)) for word in shared) + sum(min(10, len(word) * 2) for word in heading)
        # Prefer one opening passage to explain the project and its terminology.
        scores.append((0 if index == 0 else 1, -score, index))
    outline = "\n".join(outline)[: min(1250, budget // 4)]
    used = len(outline)
    selected = []
    counts = Counter()
    while scores and used + 50 < budget:
        scores = [x for x in scores if len(blocks[x[2]][2]) + used + 50 <= budget]
        if not scores:
            break
        _, _, idx = min(scores, key=lambda x: (x[0], x[1] / (1 + counts[blocks[x[2]][1]] * 0.42), x[2]))
        scores = [x for x in scores if x[2] != idx]
        start, heading, body = blocks[idx]
        if used + len(body) + 50 > budget and selected:
            continue
        selected.append((start, body))
        counts[heading] += 1
        used += len(body) + 50
    return dict(
        characters=len(text), index=outline, excerpts=[dict(start=k, text=v) for k, v in sorted(selected)]
    )


def _clip(text, size):
    if len(text) <= size:
        return text
    return text[: size // 3] + " …（中间略，见原记录）… " + text[-(size - size // 3) :]


def _index(item):
    """Index successful replays without restating hundreds of UI assertions."""
    if item.get("status") not in (None, "passed"):
        return _check(item)
    spec = item.get("spec") or item
    if not isinstance(spec, dict):
        return _check(item)
    index = {
        k: spec[k]
        for k in ("kind", "file", "path", "cwd", "workspace", "desktop", "network", "expect_no_external", "produces")
        if k in spec
    }
    index.update({k: item[k] for k in ("status", "exit_code") if k in item})
    if spec.get("steps"):
        index["steps_total"] = len(spec["steps"])
    if spec.get("argv"):
        index["command_preview"] = _clip(dump(spec["argv"]), 155)
    if spec.get("expect"):
        index["expected_preview"] = _clip(dump(spec["expect"]), 155)
    return index


def _check(item):
    """Leave each decision and failure visible. Collapse repeated execution metadata."""
    spec = item.get("spec") or item
    if not isinstance(spec, dict):
        return {"record": _clip(dump(item), 900)}
    summary = {
        k: spec[k]
        for k in ("kind", "file", "path", "cwd", "workspace", "desktop", "network", "expect", "produces", "expect_no_external")
        if k in spec
    }
    if spec.get("argv") or item.get("command"):
        cmd = spec.get("argv") or item.get("command")
        summary["argv"] = cmd if len(dump(cmd)) < 580 else _clip(dump(cmd), 540)
    if spec.get("steps"):
        steps = spec["steps"]
        summary["steps_total"] = len(steps)
        assertions = [
            s
            for s in steps
            if isinstance(s, dict)
            and s.get("action") in ("contains", "value", "visible", "hidden", "download")
        ]
        summary["assertions"] = assertions if len(dump(assertions)) < 630 else _clip(dump(assertions), 580)
    for k in ("kind", "status", "exit_code", "commit_sha", "downloads", "check_id", "tool", "hint",
              "execution", "failure_stage", "requested", "network_evidence",
              "batch", "carried_from", "workspace_mode", "workspace_note", "shared_predecessors"):
        if k in item:
            summary[k] = item[k]
    if item.get("status") == "failed" and isinstance(item.get("timing"), dict):
        summary["timing"] = {k: item["timing"][k] for k in ("prepare_seconds", "command_seconds", "limit_seconds")
                             if k in item["timing"]}
    if isinstance(item.get("browser"), dict):
        browser = item["browser"]
        summary["browser"] = {
            k: browser[k]
            for k in (
                "steps_done",
                "steps_total",
                "protocol",
                "page_errors",
                "external_requests",
                "blocked_requests",
            )
            if k in browser
        }
    if item.get("files"):
        summary["outputs"] = [
            f.get("name") for f in item["files"] if isinstance(f, dict) and f.get("name") != "output.log"
        ]
    if item.get("detail"):
        summary["detail"] = _clip(str(item["detail"]), 360 if item.get("status") == "passed" else 1450)
    elif item.get("result"):
        summary["result"] = _clip(str(item["result"]), 360 if item.get("status") == "passed" else 1450)
    return summary


def _receipt_table(name, records, pointers):
    """One index for a long, successful batch. All evidence stays in the original."""
    columns = ["index", "start", "length", "kind", "preview"]
    rows = []
    for number, (record, pointer) in enumerate(zip(records, pointers), 1):
        spec = record.get("spec") or record
        if record.get("status") != "passed" or record.get("exit_code") != 0 or not isinstance(spec, dict):
            return None
        argv = spec.get("argv") or record.get("command")
        label = " ".join(argv) if isinstance(argv, list) and all(isinstance(a, str) for a in argv) else ""
        label = label or spec.get("file") or spec.get("path") or spec.get("url") or record.get("check_id") or ""
        rows.append([number, pointer["start"], pointer["length"], spec.get("kind") or record.get("kind"),
                     repair.excerpt(redact(label), 56)])
    return dict(reference=name, status="passed", exit_code=0, columns=columns, rows=rows,
                note="预览仅用于定位。查单条实测用对应 start 和 length。超长记录按 next_start 读到该条末尾。")


def _expectations(checks):
    """Compare declared observations, not similar-looking action sequences or test outcomes."""
    for number, item in enumerate(checks, 1):
        if not isinstance(item, dict):
            continue
        spec = item.get("spec", item)
        if not isinstance(spec, dict):
            continue
        for key in ("expect", "produces", "expect_no_external"):
            if key in spec:
                yield str(number), dump({key: spec[key]})
        steps = spec.get("steps")
        if isinstance(steps, list):
            for i, step in enumerate(steps, 1):
                if isinstance(step, dict) and step.get("action") in ("contains", "value", "visible", "hidden", "download"):
                    yield f"{number}.{i}", dump(step)


def _unmatched(records, other):
    # Compare multisets. Duplicates matter, but an unchanged expectation
    # moving to a later step does not itself prove a change or equivalence.
    matches = Counter(value for _, value in other)
    count, examples = 0, []
    for position, value in records:
        if matches[value]:
            matches[value] -= 1
        else:
            count += 1
            if len(examples) < 3:
                examples.append(position + " " + _clip(value, 160))
    return dict(count=count, examples=examples)


def _revision_index(revisions):
    """An addressable change log rather than two large command lists per edit."""
    lines, rows, start = [], [], 0
    for number, original in enumerate(revisions, 1):
        record = redact(original)
        before, after = record.get("previous"), record.get("replacement")
        if not isinstance(before, list) or not isinstance(after, list):
            return None
        # Keep one JSON object per edit. Address long sections directly, even
        # when an earlier patch contains the same key or a quoted JSON example.
        sections, fields = {}, []
        offset = start + 1
        for key in sorted(record):
            prefix = dump(key) + ":"
            if record[key] and key in ("patch", "previous", "replacement", "reason"):
                sections[key] = offset + len(prefix)
            field = prefix + dump(record[key])
            fields.append(field)
            offset += len(field) + 1
        raw = "{" + ",".join(fields) + "}\n"
        lines.append(raw)
        row = dict(reference="test_revisions", start=start, length=len(raw), index=number,
                   previous_count=len(before), replacement_count=len(after))
        if len(raw) > 3600:
            row["section_starts"] = sections
        start += len(raw)
        for k in ("commit", "compared_to", "files", "entry_inputs", "explanation_source", "reason"):
            if k in record:
                value = record[k]
                row[k] = _clip(value, 480) if isinstance(value, str) else value
        if before:
            old, new = list(_expectations(before)), list(_expectations(after))
            lost = _unmatched(old, new)
            if lost["count"]:
                row["only_before"] = lost
                row["only_after"] = _unmatched(new, old)
        rows.append(row)
    return rows, "".join(lines)


class Reading:
    """One ephemeral set of references, never shared across parallel tasks or users."""

    def __init__(self, cli, topic="", *, compact=False):
        self.enabled = getattr(cli, "supports_references", False) is True
        self.topic = topic
        self.compact = compact
        self.sources = {}
        self.catalog = {}
        self.versions = {}
        self.selection = {}
        self.board = None
        self.read_budget = getattr(cli, "prompt_char_budget", None)
        self.pressure = False
        self.recalled = []
        self.memory = []
        self.code = {}
        self.assignment = None
        self.review_scope = None
        self.lesson_signals = []
        self.transfer = None

    def bind(self, board, run, task, *, pinned=None):
        from . import knowledge

        self.board = board
        self.run, self.task_id = run, task
        self.catalog, self.versions = knowledge.snapshot(board.store, run, task, pinned=pinned)
        self.equivalents = aliases(self.topic, self.catalog.get("concepts"))
        if self.equivalents:
            self.topic += " " + " ".join(self.equivalents)
        if self.enabled:
            self.sources.update(self.catalog)
        return self

    def attach_followup(self, note, *, shortened=False, review_repo=None):
        """Keep the full handoff and any cited check receipts available on demand.

        The handoff is an assertion from the conversation. The journal is a
        separate historical source. Neither modifies the current check list.
        """
        if not self.enabled or not note or not self.task_id:
            return False
        receipts = []
        # Only explicit references in this one message, never a project-wide
        # search for similar outputs. Do not read paths supplied by the sender.
        cited = dict.fromkeys(re.findall(r"[#＃]([1-9][0-9]{0,17})(?![0-9])", note))
        for ref in list(cited)[:12]:
            seq = int(ref)
            rows = self.board.journal(self.run, self.task_id, after=seq - 1, before=seq + 1, limit=1)
            if not rows or rows[0]["kind"] != "check":
                continue
            row = rows[0]
            item = row["body"]
            if not isinstance(item, dict) or not isinstance(item.get("files", []), list):
                continue
            files = [
                {k: f[k] for k in ("name", "sha256", "size") if k in f}
                for f in item.get("files") or [] if isinstance(f, dict)
            ]
            receipt = dict(seq=seq, attempt=row["attempt"], files=files, check=_check(item))
            if review_repo and files:
                from ..outcome.review_files import cited_members

                members = cited_members(review_repo, self.board.get(row["attempt"]), item, note)
                if members:
                    receipt["rechecked_members"] = members
            receipts.append(receipt)
        if not (receipts or shortened):
            return False
        self.sources["steward_followup"] = dump(redact(dict(
            message=note, historical_checks=receipts,
        )))
        return True

    def repository(self, repo, commit=None, cache=None):
        source_map.attach(self, repo, commit, cache)
        return self

    def trace(self, metadata):
        if not self.board:
            return metadata
        return dict(metadata, recalled=self.recalled, lesson_signals=self.lesson_signals,
                    transfer=self.transfer, _materials={**self.catalog, **self.sources}, versions=self.versions,
                    selection=self.selection, access="lookup" if self.enabled else "inline")

    def repair_notes(self, records, topic):
        """Put earlier attempts and verified lessons in distinct parts of a diagnosis."""
        from . import lessons

        content = {}
        if not self.board or self.versions.get("run") != self.run:
            return content, ""
        prompt = ""
        earlier = lessons.earlier_methods(self.board.store, self.run, self.task_id, records)
        if earlier:
            content["earlier_attempts"] = earlier
            prompt += "\nearlier_attempts 是同项检查曾失败的做法和当时结果。对照这次差异，别仅改措辞重试。"
        self.recalled = lessons.recall(self.board.store, self.run, self.task_id, topic, failed=records)
        if self.recalled:
            self.lesson_signals = lessons.signals(records)
            content["lessons"] = self.recalled
            prompt += "\n" + lessons.NOTE
        return content, prompt

    def attached(self, seq):
        from .knowledge import audit

        return references.attached(self.sources, audit(self.board, seq) if self.board and seq else None)

    def _reduce(self, name, values, mode):
        if not self.enabled or not self.pressure or not values:
            return values
        raw = dump(redact(values))
        if len(raw) < (700 if self.compact else 1200):
            return values
        info = dict(reference=name, characters=len(raw), total=len(values))
        if isinstance(values, list) and all(isinstance(r, dict) for r in values):
            info["by_type"] = dict(Counter(str(r.get("kind", "?")) for r in values))
            if mode == "history":
                info["unresolved_or_unknown"] = [
                    dict(index=i, record=_check(r)) for i, r in enumerate(values, 1) if r.get("status") != "passed"
                ]
        info["note"] = {
            "plan": "待核对清单，完整保留。可按关键字查原操作，计划不等于实测。",
            "diff": "核查验证依据与边界时读取完整变更。",
            "history": "已完成的实测见原文，历史结论只对当时版本有效。",
        }[mode]
        if len(dump(info)) >= len(raw) * 0.86:
            return values
        self.sources[name] = raw
        return info

    def _board(self, name, value, common):
        if not self.enabled or not isinstance(value, dict) or not self.pressure or len(dump(value)) < 4200:
            return value
        # Internal notes are separate from signed decisions and user requests.
        task = common.get("task") or {}
        related = set(task.get("depends_on", [])) | {task.get("id")} if isinstance(task, dict) else {task}
        view = dict(value)
        for k in ("results", "consultations"):
            if k in value:
                view[k] = [r for r in value[k] if any(r.get(t) in related for t in ("task", "source", "target"))]
        decisions = value.get("decisions") or []
        if len(dump(decisions)) > 2400:
            terms = _terms(self.topic)
            candidates = sorted(range(len(decisions)-1), key=lambda i: (
                len(_terms(str(decisions[i])) & terms), i), reverse=True)
            view["decisions"] = [decisions[i] for i in sorted(candidates[:1] + [len(decisions)-1])]
        if len(dump(view)) + 180 >= len(dump(value)):
            return value
        self.sources[name] = dump(redact(value))
        return dict(view, reference=name, note="为当前任务选取的协作记录。完整变更及其他分支结论可查原文。")

    def document(self, name, value, limit=5100):
        if self.compact:
            limit = max(1600, limit // 2)
        if not self.enabled or not isinstance(value, str) or len(value) <= limit:
            return value
        raw = redact(value)
        self.sources[name] = raw
        return dict(reference=name, **extract(raw, self.topic, limit))

    def planning_prompt(self, guide, context, documents, *, review=False):
        """Budget document excerpts after counting this proposal, corrections and decisions."""
        if not documents:
            return self.guide(guide) + "\n" + dump(redact(context))
        confirmed = context["confirmed"] if review else context
        target = self.read_budget if type(self.read_budget) is int and self.read_budget > 0 else 24000
        remaining = target - len(guide) - len(HINT) - len(dump(redact(context))) - 64
        parts = {}
        # Short documents give their unused space to the longer one. Excerpts
        # always have an addressable original, even when the proposal is large.
        for name, value in sorted(documents.items(), key=lambda kv: len(kv[1])):
            share = remaining // (len(documents) - len(parts))
            if name == "interface":
                from .ui_design import summary

                if self.enabled:
                    self.sources[name] = value
                part = summary(value)
                if self.enabled and len(part) > max(1200, share):
                    part = dict(reference=name, pages=part[:max(1200, min(share, 3600))])
            else:
                part = self.document(name, value, min(6400, max(1200, share)))
            remaining -= len(dump(redact({name: part})))
            parts[name] = part
        confirmed = dict(confirmed, documents=parts)
        view = dict(context, confirmed=confirmed) if review else confirmed
        return self.guide(guide) + "\n" + dump(redact(view))

    def chapters(self, material, *, drawing=False):
        # Carry the previous screen map into business and engineering discussions.
        # Only the designer needs the actual markup in the primary prompt.
        if not drawing and isinstance(material.get("prior_interface"), str):
            from .ui_design import summary

            raw = material["prior_interface"]
            brief = summary(raw)
            if self.enabled:
                self.sources["previous_interface"] = redact(raw)
                brief = dict(reference="previous_interface", overview=extract(brief, self.topic, 2400))
            material = dict(material, prior_interface=brief)
        refs = {
            "product": "product",
            "prior_product": "previous_product",
            "prior_technical_plan": "previous_technology",
            "prior_interface": "previous_interface",
            "technology": "technology",
        }
        return {
            key: self.document(refs[key], v, 6400 if key == "product" else 3200) if key in refs else v
            for key, v in material.items()
        }

    def checks(self, name, values):
        if not self.enabled or not isinstance(values, list) or not all(isinstance(v, dict) for v in values):
            return values
        if name == "regression" or name.startswith(("recent_", "previous_", "revision_")):
            mode = "plan" if name == "regression" else "diff" if name.startswith("revision_") else "history"
            reduced = self._reduce(name, values, mode)
            if reduced is not values:
                return reduced
        if len(dump(values)) < (1900 if self.pressure else 2600 if self.compact else 6000):
            return values
        start = 0
        summary = []
        lines = []
        for i, record in enumerate(values, 1):
            raw = f"#{i}\n" + dump(redact(record)) + "\n"
            lines.append(raw)
            summary.append(dict(reference=name, start=start, length=len(raw), **_check(record)))
            start += len(raw)
        original = "".join(lines)
        limit = 4000 if self.pressure else 6000 if self.compact or name.startswith(("recent_", "previous_")) else 14500
        if len(dump(summary)) > limit:
            summary = [
                dict(reference=name, start=row["start"], length=row["length"], **_index(record))
                for row, record in zip(summary, values)
            ]
        if self.pressure and len(dump(summary)) > 4800:
            summary = _receipt_table(name, values, summary) or [
                {k: v for k, v in row.items() if k in (
                    "reference", "start", "length", "status", "kind", "check_id", "exit_code", "file", "path", "steps_total"
                )} if row.get("status") == "passed" else row for row in summary
            ]
        if len(dump(summary)) > len(original) * 0.9:
            return values
        self.sources[name] = original
        return summary

    def _revisions(self, revisions):
        return [
            {
                k: (
                    self.checks(f"revision_{i}_{k}", v)
                    if k in ("previous", "replacement")
                    else self._reduce(f"patch_{i}", v, "diff") if k == "patch" and self.pressure
                    else self.document(f"patch_{i}", v, 2400)
                    if k == "patch"
                    else v
                )
                for k, v in record.items()
            }
            for i, record in enumerate(revisions, 1)
        ]

    def task(self, details, documents, *, include_product=False):
        result = dict(details)
        review = result.get("review_feedback")
        if isinstance(review, dict) and review.get("problem"):
            result["review_feedback"] = dict(
                review, problem=self.document("review_feedback", review["problem"], 1800)
            )
        if documents:
            result["implementation_plan"] = self.document("technology", documents.get("technology"), 3200 if self.pressure else 5400)
            if include_product or self.sources:
                result["product_proposal"] = self.document(
                    "product", documents.get("product"), (3200 if include_product else 1850) if self.pressure else (5000 if include_product else 2700)
                )
        for name in ("checks", "regression", "evidence"):
            if name in result:
                result[name] = self.checks(name, result[name])
        revisions = result.get("test_revisions")
        if self.enabled and isinstance(revisions, list) and all(isinstance(v, dict) for v in revisions):
            index = _revision_index(revisions) if self.pressure and len(dump(revisions)) > 6000 else None
            if index and len(dump(index[0])) < len(index[1]) * 0.86:
                result["test_revisions"], self.sources["test_revisions"] = index
                result["revision_note"] = (
                    "变更索引按检查编号.步骤编号列出部分原文差异。only_before 是旧检查中未原样匹配的预期，"
                    "only_after 是新检查中未原样匹配的预期。只比较显式断言及其次数，未比较执行顺序、"
                    "前置操作、命令语义或文件内容。不能据此认定等效或降级，请调阅变更原文和实测。"
                    "start 是本条起点，section_starts 可直接作为 start 查对应部分。"
                )
            else:
                result["test_revisions"] = self._revisions(revisions)
        for name in ("recent", "previous"):
            if isinstance(result.get(name), list):
                result[name] = [
                    {**v, "checks": self.checks(f"{name}_{i}", v["checks"])}
                    if isinstance(v, dict) and v.get("checks")
                    else v
                    for i, v in enumerate(result[name], 1)
                ]
        return result

    def task_prompt(self, guide, common, details, documents, *, include_product=False):
        if self.catalog.get("interface"):
            from .ui_design import summary

            screens = summary(self.catalog["interface"])
            if self.enabled:
                self.sources["interface"] = self.catalog["interface"]
                screens = dict(reference="interface", overview=extract(screens, self.topic, 980))
            common = dict(common, interface_preview=screens)
            guide += ("\n界面相关工作按同版界面稿核对布局、文字、状态与去向。用实际交付入口复现操作和错误恢复，"
                      "试用稿只表达设计，不是交付程序或通过证据。有更新决定时以新决定为准。")
        examples = self.catalog.get("scenarios")
        if examples and common.get("action") in ("implement", "merge", "review"):
            guide += "\nscenarios 是规划时的举例。以确认原文为准，独立换一组输入核对结果，勿把示例当作新增承诺。"
            if self.enabled and len(examples) > 720:
                guide += "可按任务或决定编号查阅 scenarios。"
            else:
                common = dict(common, scenarios=[json.loads(line) for line in examples.splitlines()])
        if self.code.get("files"):
            common = dict(common, repository_index=self.code)
            guide += ("\n索引绑定所示提交。符号、文件资源和引用是查找线索，请结合当前工作区核对，未提交的改动不在索引内。")
        if self.assignment:
            self.versions["assignment"] = self.assignment["version"]
            self.catalog["assignment"] = dump(self.assignment)
            if self.enabled:
                self.sources["assignment"] = self.catalog["assignment"]
            guide += "\n\n" + self.assignment["message"]
        if self.board and common.get("action") in ("implement", "repair", "diagnosis", "merge"):
            from . import lessons

            recent = list(details.get("evidence") or []) if isinstance(details.get("evidence"), list) else []
            for item in details.get("recent") or []:
                if isinstance(item, dict) and item.get("checks"):
                    recent.extend(item["checks"])
            def notes(name):
                return [json.loads(line) for line in self.catalog.get(name, "").split("\n") if line]

            self.memory = working_memory.relevant(
                self.task_id, self.topic, notes("working_memory"), notes("incident_index"),
                failures=recent, budget=740 if self.compact else 1250,
                lookup="working_memory" in self.sources,
            )
            if self.memory:
                common = dict(common, working_memory=self.memory)
                guide += "\n" + working_memory.NOTE
                if any(note.get("verified_after") for note in self.memory):
                    guide += "verified_after 指向该观察之后的验收记录，旧状态以最新实测为准。"
            if common.get("action") == "diagnosis":
                hints, note = self.repair_notes(recent, self.topic)
                common = {**common, **hints}
                guide += note
            else:
                self.recalled = lessons.recall(self.board.store, self.run, self.task_id, self.topic, failed=recent)
                if self.recalled:
                    self.lesson_signals = lessons.signals(recent)
                    common = dict(common, lessons=self.recalled)
                    guide += "\n" + lessons.NOTE
        if self.transfer:
            handoff = dict(self.transfer)
            if self.enabled and "transfer" in self.sources:
                # The full handoff stays pinned. Only remove literal copies of
                # text already present in this same call, never similar advice.
                task = common.get("task")
                if isinstance(task, dict) and handoff.get("next") == task.get("completion_condition"):
                    handoff.pop("next", None)
                if handoff.get("summary") == details.get("summary"):
                    handoff.pop("summary", None)
            common = dict(common, handoff=handoff)
        full = {**common, **details}
        if documents:
            full["implementation_plan"] = documents.get("technology")
            if include_product:
                full["product_proposal"] = documents.get("product")
        plain = guide + "\n" + dump(redact(full))
        before = len(plain)
        role = common.get("action")
        dedup = {}
        precedence = {}
        allocation = {}
        if "confirmed" in common:
            original = common["confirmed"]
            related = json.loads(self.catalog.get("decision_links", "[]"))
            delta = json.loads(self.catalog.get("decision_history", "{}"))
            precedence = obligations.precedence(original, related, delta)
            confirmed, dedup = obligations.concise(original, self.sources if self.enabled else None)
            task = common.get("task") or {}
            scope = None
            if self.assignment and not include_product and role in ("implement", "repair"):
                scope = self.assignment.get("reading")
            elif role == "review" and not self.assignment and not common.get("previous_instructions"):
                scope = self.review_scope
            if (self.enabled and scope
                    and isinstance(task, dict) and task.get("role") == "develop" and task.get("phase") == "development"
                    and common.get("role") in (None, "develop") and not common.get("instructions")):
                advice = (self.assignment or {}).get("repair") or {}
                confirmed, allocation = obligations.distribute(
                    original, confirmed, scope, precedence, self.sources,
                    extra=advice.get("read_also") or (),
                )
            common = dict(common, confirmed=confirmed)
            if precedence:
                common["decision_context"] = precedence
                guide += ("\n执行本轮已确认原文和适用的最新用户决定。decision_context 中 changes 是主理人对变更范围的说明，"
                          "read_together 是需一起核对的引用。两者均不授权取消其他承诺。仅对确实无法兼顾的产品决定请求协调。")
        target = 24000 if role in ("review", "diagnosis") else 18000
        if type(self.read_budget) is int and self.read_budget > 0:
            target = self.read_budget
        if self.compact:
            target //= 2
        self.pressure = self.enabled and (before > target or self.compact)
        focused = self.enabled and self.board and (self.assignment or {}).get("repair")
        prior = (self.enabled and self.board and role == "review"
                 and repair.review_history(details.get("previous"), self.sources))
        scoped = (role == "review" and allocation and self.pressure and self.board
                  and common["confirmed"].get("goal") and "product" in self.sources
                  and "technology" in self.sources and "specification" in self.sources)
        if scoped:
            guide += ("\n这是节点复核。随附本节点、共享和变更决定。其他决定仍有效，按范围查 agreements。"
                      "涉及边界、跨模块或依据不全时，查 product、specification、technology 原文核对。")
        # Keep the actual recent evidence for the repair snapshot. Building
        # a second, pre-truncated history here would lose its original middle.
        inputs = details
        if focused:
            inputs = {k: v for k, v in details.items() if k != "recent"}
        material = self.task(inputs, documents, include_product=include_product)
        if focused:
            material["recent"] = details["recent"]
        elif prior:
            material["previous"] = details["previous"]
        for field in ("blackboard", "board", "plan"):
            if field in material:
                material[field] = self._board(field, material[field], common)
        if role == "question" and "recent" in details:
            material["recent"] = self.checks("recent", details["recent"])
        if self.board:
            # Non-tool clients receive relevant passages inline, without
            # dangling lookup instructions or access to an external directory.
            spec = self.catalog.get("specification", "")
            if spec and spec != self.catalog.get("requirement"):
                size = 1100 if self.pressure else 2050
                material["specification"] = (
                    self.document("specification", spec, size) if self.enabled else spec
                )
            if not self.enabled and not include_product and self.catalog.get("product"):
                raw = self.catalog["product"]
                material["product_excerpt"] = extract(raw, self.topic, 2600) if len(raw) > 2600 else raw
            if self.enabled:
                material["available_sources"] = list(self.sources)
        prefix = self.guide(guide) + "\n"
        payload = redact({**common, **material})
        moved = []
        if focused or prior or scoped:
            unfocused = len(prefix) + len(dump(payload))
            if focused:
                payload, moved = repair.focused(payload, focused, self.sources)
            else:
                if prior:
                    payload["previous"] = prior
                    moved.append("previous")
                final = isinstance(payload.get("task"), dict) and payload["task"].get("phase") == "verification"
                moved.extend(repair.link_documents(payload, self.sources, keep_product=final or bool(scoped)))
            rows = payload.get("recent" if focused else "previous") if focused or prior else None
            if isinstance(rows, list) and rows and "read_check" in rows[-1]:
                prefix += repair.READ_HINT + "\n"
        selections = []
        if self.enabled and self.board:
            payload, selections = focus.select(payload, self.sources)
        sent, usage = context_budget.fit(payload, self.sources, target, len(prefix), enabled=self.enabled and self.board)
        if focused or prior or scoped:
            usage.update(initially=unfocused, saved=unfocused - usage["used"])
        elif selections:
            saved = sum(note["saved"] for note in selections)
            usage.update(initially=usage["initially"] + saved, saved=usage["saved"] + saved)
        usage["moved"] = list(dict.fromkeys(moved + usage["moved"]))
        prompt = prefix + dump(sent)
        if not self.sources and not self.board:
            return prompt, {}
        if before <= len(prompt) and not self.board and not self.assignment and "interface" not in self.sources and not any(k.startswith("skill_") for k in self.sources):
            self.sources.clear()
            return plain, {}
        # Baseline: equivalent information with companion documents inline.
        # Keep the old prompt length separate, so added facts aren't savings.
        equivalent = dict(full)
        for k, src in (("specification", "specification"), ("product_proposal", "product")):
            if k in material and src in self.catalog:
                equivalent[k] = self.catalog[src]
        comparable = len(guide) + 1 + len(dump(redact(equivalent)))
        self.selection = dict(
            budget=usage,
            earlier_attempts=common.get("earlier_attempts"),
            passages=selections,
            availability=focus.availability(sent, self.catalog, lookup=self.enabled),
            repository=self.code,
            memory=self.memory,
            decision_context=precedence,
            allocation=allocation,
            assignment=self.assignment,
            dedup=dedup,
            reason="按最近一次失败重新交接，保留用户决定和复验要求" if focused else
                   "按已确认的节点分工复核，共享约束和修改后的决定随附，其他材料可回查" if scoped else
                   "复核当前代码与实测，前次失败原文可按需查阅" if prior else
                   "上次上下文不足，优先保留当前问题" if self.compact else
                   "历史实测与回归清单较长，优先保留失败和当前步骤" if self.pressure else
                   "按当前任务、用户跟进和验收目标选择资料",
            aliases=getattr(self, "equivalents", []), target=target, original_chars=before, action=role, focus=details.get("current_subtask"),
            parts={"guide": len(prefix), **{k: len(dump(v)) for k, v in sent.items() if v}},
            excerpts={k: [p["start"] for p in v["excerpts"]] for k, v in sent.items()
                      if isinstance(v, dict) and v.get("excerpts") and v.get("reference")},
        )
        return prompt, self.metadata(comparable, len(prompt))

    def guide(self, original):
        return original + "\n" + HINT if self.sources else original

    def metadata(self, original, actual):
        if not self.sources and not self.board:
            return {}
        return dict(
            references={k: len(v) for k, v in self.sources.items()}, full_chars=original, inline_chars=actual
        )
