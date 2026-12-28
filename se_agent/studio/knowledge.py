"""Project facts are versioned material, never behavioural instructions or lessons."""

from __future__ import annotations

import hashlib
import json
import zlib

from ..contracts import InvalidReference, InvalidState
from ..outcome import references
from ..outcome.protocol import agent_task, dump, redact
from . import assignment, documents, lessons, obligations, retrieval, working_memory

LABELS = {
    "scenarios": "主理人建议核对的场景",
    "code_map": "源码符号与行号", "asset_map": "文件资源与配置", "dependency_map": "跨文件引用线索",
    "working_memory": "本轮工作记忆", "incident_index": "项目待核实线索",
    "decision_history": "相对父版本的决定变化", "decision_links": "决定关联与变更说明",
    "assignment": "本次任务简报", "repair_evidence": "本次失败现场", "repair_context": "本次修复的补充材料",
    "steward_followup": "主理人转述全文与引用的历史实测",
    "tool_help": "命令和协作示例", "review_feedback": "上次独立复核意见", "entry_changes": "复核后入口文件改动",
    "concepts": "项目别名", "requirement": "原始需求", "specification": "已确认规格", "product": "产品企划",
    "technology": "技术规划", "interface": "界面试用稿", "workflow": "编排与验收",
    "agreements": "决定与开放问题", "resolutions": "用户补充决定",
    "coordination": "协作变更", "handoffs": "上游结论", "instructions": "用户跟进",
    "prior_version": "上一轮交付", "recent_failures": "最近的失败与诊断",
    "checks": "本次实测", "regression": "回归清单", "evidence": "诊断证据",
    "transfer": "续接记录", "test_revisions": "测试变更", "blackboard": "协作黑板",
    "board": "协作黑板", "recent": "近期实测", "plan": "编排现场",
}


def _series(items):
    return "\n".join(f"## {i}\n{v if isinstance(v, str) else dump(v)}" for i, v in enumerate(items, 1))


def _artifacts(db, run, project):
    return [
        dict(task=r["task_id"], commit=r["commit_sha"], summary=r["content"], files=json.loads(r["changed_paths"]))
        for r in db.execute(
            "SELECT a.* FROM artifacts a JOIN runs r ON a.run_id=r.id WHERE a.run_id=? "
            "AND r.project_id=? AND a.status='approved' ORDER BY a.rowid", (run, project)
        )
    ]


def snapshot(store, run, task=None, *, project=None, pinned=None):
    """Resolve the run's plan/spec, never the newest draft in the workspace."""
    with store._lock:
        db = store.db
        binding = db.execute(
            "SELECT r.project_id, r.plan_id, r.plan_version, p.spec_version, p.base_commit, "
            "s.id, s.requirement_version, s.markdown, q.markdown AS requirement FROM runs r "
            "JOIN plans p ON p.project_id=r.project_id AND p.id=r.plan_id AND p.version=r.plan_version "
            "JOIN specifications s ON s.project_id=p.project_id AND s.version=p.spec_version AND s.id=p.spec_id "
            "LEFT JOIN requirements q ON q.project_id=s.project_id AND q.version=s.requirement_version "
            "WHERE r.id=?", (run,)
        ).fetchone()
        if not binding or (project and project != binding["project_id"]):
            raise InvalidReference("当前项目中没有这个运行版本。")
        project = binding["project_id"]
        info = store.board.info(run) or {}
        docs = documents.read_pinned(store, info) if pinned is None else pinned
        tasks = store.plan_tasks(project, binding["plan_id"], binding["plan_version"])
        versions = dict(
            requirement=binding["requirement_version"], specification=binding["spec_version"],
            workflow=binding["plan_version"], base=binding["base_commit"], run=run,
            **(info.get("documents") or {}).get("revisions", {})
        )
        sources = dict(
            requirement=binding["requirement"] or info.get("goal"),
            specification=binding["markdown"], **docs,
            workflow="\n".join(
                "## " + t["id"] + " " + t["title"] + "\n" +
                dump(dict(agent_task(t), subtasks=(info.get("subtasks") or {}).get(t["id"], [])))
                for t in tasks
            ),
            agreements="\n".join(
                "## " + name + "\n" + dump(info[key])
                for key, name in (("decisions", "决定"), ("answers", "开放问题"), ("clarification", "反问答复"), ("agreements", "可调整的协作约定"))
                if info.get(key)
            ),
            handoffs=_series(_artifacts(db, run, project)),
        )
        from .decisions import effective, revised_tasks

        choices = effective(store, run, task)
        if choices:
            sources["resolutions"] = _series(choices)
        elif info.get("task_briefs") and (examples := assignment.examples(
            info, tasks, task, changed=revised_tasks(db, run)
        )):
            # A new product choice takes precedence over examples written under the old scope.
            sources["scenarios"] = "\n".join(dump(e) for e in examples)
            versions["scenarios"] = binding["plan_version"]
        if info.get("concepts"):
            sources["concepts"] = dump(info["concepts"])
        related = info.get("decision_updates") or obligations.links(info.get("decisions"))
        if related:
            sources["decision_links"] = dump(related)
        actions = store.board.entries(run)
        sources["coordination"] = _series([r["payload"] for r in actions if r["intent"] == "amend"])
        sources["instructions"] = _series([
            dict(task=r["task"], state=r["state"], text=r["payload"]["text"])
            for r in actions if r["intent"] != "amend" and r["payload"].get("text") and (not task or task == r["task"])
        ])
        previous = info.get("parent_run")
        if previous:
            sources["prior_version"] = _series(_artifacts(db, previous, project))
            if sources["prior_version"]:
                versions["prior_version"] = previous
            parent = db.execute("SELECT 1 FROM runs WHERE id=? AND project_id=?", (previous, project)).fetchone()
            if parent:
                prior = store.board.info(previous) or {}
                diff = obligations.history(info.get("decisions"), prior.get("decisions"))
                if any(diff.values()):
                    sources["decision_history"] = dump(diff)
                    versions["decision_history"] = previous
        issues = db.execute(
            "SELECT seq,task,kind,body FROM outcome_journal WHERE run=? AND (? IS NULL OR task=?) "
            "AND (kind IN ('diagnosis','blocked') OR (kind='check' AND json_extract(body,'$.status')='failed')) "
            "ORDER BY seq DESC LIMIT 16", (run, task, task)
        ).fetchall()
        sources["recent_failures"] = _series([
            dict(seq=r["seq"], task=r["task"], kind=r["kind"], record=json.loads(r["body"])) for r in issues
        ])
        for key, rows in (("working_memory", working_memory.recent(db, run)),
                          ("incident_index", list(lessons.incident_index(db, project)))):
            if rows:
                sources[key] = "\n".join(dump(item) for item in rows)
    return redact({k: v for k, v in sources.items() if v}), versions


def descriptor(sources, versions):
    return [
        dict(source=k, title=LABELS.get(k, k), version=versions.get(k),
             characters=len(v), sha256=hashlib.sha256(v.encode()).hexdigest())
        for k, v in sources.items()
    ]


def archive(db, seq, run, task, materials):
    """Content-addressed per project. Repeated calls do not duplicate long documents."""
    project = db.execute("SELECT project_id FROM runs WHERE id=?", (run,)).fetchone()[0]
    manifest = {}
    for key, text in materials.items():
        encoded = text.encode()
        digest = hashlib.sha256(encoded).hexdigest()
        if not db.execute("SELECT 1 FROM studio_material WHERE project=? AND hash=?", (project, digest)).fetchone():
            db.execute("INSERT INTO studio_material VALUES(?,?,?)", (project, digest, zlib.compress(encoded, 3)))
        manifest[key] = digest
    db.execute(
        "INSERT INTO studio_contexts(seq,run,task,project,manifest) VALUES(?,?,?,?,?)",
        (seq, run, task, project, dump(manifest))
    )


def audit(board, seq):
    def record(reads):
        with board.store.tx() as db:
            db.execute("UPDATE studio_contexts SET reads=? WHERE seq=?", (dump(redact(reads)), seq))
    return record


def archived(store, run, seq, project):
    with store._lock:
        row = store.db.execute(
            "SELECT c.*,j.body,j.attempt FROM studio_contexts c JOIN outcome_journal j ON c.seq=j.seq AND c.run=j.run "
            "WHERE c.run=? AND c.project=? AND c.seq=?", (run, project, seq)
        ).fetchone()
        if not row:
            raise InvalidReference("这次调用没有可回看的资料快照。")
        sources = {}
        for key, digest in json.loads(row["manifest"]).items():
            material = store.db.execute(
                "SELECT content FROM studio_material WHERE project=? AND hash=?", (project, digest)
            ).fetchone()
            if not material:
                raise InvalidState("这次调用的资料快照不完整。")
            try:
                raw = zlib.decompress(material[0])
                if hashlib.sha256(raw).hexdigest() != digest:
                    raise ValueError("content hash")
                sources[key] = raw.decode()
            except (TypeError, ValueError, zlib.error) as exc:
                raise InvalidState("资料内容与当时的快照不符，无法作为本次调用的原文展示。") from exc
        body = json.loads(row["body"])
        extra = {}
        if body.get("action") == "question":
            extra.update({k: body[k] for k in ("question", "role", "forwarded_by", "handoff_required") if k in body})
            if body.get("role") == "steward":
                # Match only this call. Other user questions can interleave with a running repair.
                linked = store.db.execute(
                    "SELECT kind,seq,body FROM outcome_journal WHERE seq>? AND run=? AND task=? AND attempt IS ? "
                    "AND kind IN ('prompt','reply') AND json_extract(body,'$.action')='question' AND "
                    "((kind='prompt' AND json_extract(body,'$.forwarded_by')=?) OR "
                    "(kind='reply' AND json_extract(body,'$.prompt_seq')=?)) ORDER BY seq LIMIT 2",
                    (seq, run, row["task"], row["attempt"], seq, seq),
                )
                for event in linked:
                    response = json.loads(event["body"])
                    if event["kind"] == "prompt" and response.get("role") == "node":
                        extra["forwarded_to"] = event["seq"]
                        extra["draft"] = response.get("text")
                    elif event["kind"] == "reply" and response.get("role") == "steward":
                        try:
                            packet = json.loads(response.get("text", ""))
                        except (TypeError, ValueError):
                            packet = None
                        if (not body.get("handoff_required") and response.get("text")
                                and not (isinstance(packet, dict) and "ask_node" in packet)):
                            extra["answered_by"] = "steward"
        if body.get("action") in ("rebrief", "diagnosis"):
            # Referrals may survive a pause. Link by the original prompt.
            action = store.db.execute(
                "SELECT body FROM outcome_journal WHERE run=? AND task=? AND seq>? AND kind='coordination' "
                "AND (json_extract(body,'$.diagnosis')=? OR json_extract(body,'$.brief_seq')=?) "
                "ORDER BY seq LIMIT 1", (run, row["task"], seq, seq, seq)
            ).fetchone()
            if action:
                extra["coordination"] = json.loads(action[0])
                receipt = store.db.execute(
                    "SELECT state FROM outcome_actions WHERE run=? AND request_id=? AND owner='steward'",
                    (run, extra["coordination"]["request_id"]),
                ).fetchone()
                if receipt:
                    extra["dispatch_state"] = receipt["state"]
        if body.get("action") == "rebrief":
            # Do not attach a later worker answer (or the next attempt's advice)
            # to an interrupted call. Stay on this exact invocation.
            event = store.db.execute(
                "SELECT kind,body FROM outcome_journal WHERE seq>? AND run=? AND task=? AND attempt IS ? "
                "AND kind IN ('prompt','reply','brief_unavailable','blocked') ORDER BY seq LIMIT 1",
                (seq, run, row["task"], row["attempt"]),
            ).fetchone()
            response = json.loads(event["body"]) if event else {}
            if event and event["kind"] == "reply" and response.get("action") == "rebrief":
                extra["advice"] = dict(state="returned" if response.get("text") else "empty", text=response.get("text"))
                for key in ("read_also", "coordinate"):
                    if response.get(key):
                        extra["advice"][key] = response[key]
            elif event and event["kind"] == "brief_unavailable":
                extra["advice"] = dict(state="unavailable", reason=response.get("reason"))
            else:
                extra["advice"] = dict(state="interrupted" if event else "pending")
    return sources, body.get("versions", {}), dict(
        seq=seq, task=row["task"], reads=json.loads(row["reads"]), action=body.get("action"),
        prompt=body.get("text", body.get("prompt")), strategy=body.get("selection"), access=body.get("access"),
        full_chars=body.get("full_chars"), inline_chars=body.get("inline_chars"),
        lessons=body.get("recalled", []), transfer=body.get("transfer"), **extra
    )


def history(store, run, task=None, before=None):
    with store._lock:
        rows = store.db.execute(
            "SELECT c.seq,c.task,j.created,j.body,c.reads,j.kind FROM studio_contexts c "
            "JOIN outcome_journal j ON c.seq=j.seq WHERE c.run=? AND (? IS NULL OR c.task=?) "
            "AND (? IS NULL OR c.seq<?) ORDER BY c.seq DESC LIMIT 31", (run, task, task, before, before)
        ).fetchall()
    entries = []
    for row in rows[:30]:
        data = json.loads(row["body"])
        entries.append(dict(
            seq=row["seq"], task=row["task"], created=row["created"], action=data.get("action") or row["kind"],
            **{k: data[k] for k in ("role", "forwarded_by", "handoff_required")
               if data.get("action") == "question" and k in data},
            steps=data.get("subtask_ids", []), reads=len(json.loads(row["reads"])),
            full_chars=data.get("full_chars"), inline_chars=data.get("inline_chars"),
            lessons=len(data.get("recalled", [])), versions=data.get("versions", {})
        ))
    return dict(calls=entries, before=entries[-1]["seq"] if len(rows) > 30 else None)


def view(store, run, project, params):
    """Resolve identifiers server-side. A URL can never name a local file."""
    seq = int(params["seq"]) if params.get("seq") else None
    if seq:
        sources, versions, call = archived(store, run, seq, project)
    else:
        sources, versions = snapshot(store, run, params.get("task") or None, project=project)
        call = None
    key = params.get("source")
    if key and key not in sources:
        raise InvalidReference("当前快照中没有这份资料。")
    query = params.get("query", "").strip()
    if query:
        return references.read(sources, dict(
            source=key or None, query=query, mode=params.get("mode", "hybrid"), skip=int(params.get("skip", 0))
        ))
    if key:
        offset = max(0, int(params.get("start", 0)))
        if params.get("mode") == "outline":
            return retrieval.outline(key, sources[key], offset)
        return references.read(sources, dict(source=key, start=offset, length=12000))
    return dict(sources=descriptor(sources, versions), versions=versions, call=call)
