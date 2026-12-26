"""Local desktop read models and commands, bound to real jobs and projects."""

from __future__ import annotations

import json
import math
import sqlite3
from urllib.parse import parse_qs, urlsplit

from ..agent_client import AgentError
from ..cli_records import command_record
from ..codebuddy_runtime import message_blocks
from ..contracts import DomainError, InvalidReference, InvalidState, NotFound
from ..outcome.changes import amend
from ..outcome.operations import _active, identify
from ..outcome.protocol import redact
from . import documents, reconsider, usage
from .activity import completion, describe
from .activity import failed as tool_failed


def project_cards(connection, rows, preference):
    """Shared projection for mounted workspaces and read-only catalog snapshots."""
    by_project = {}
    decisions = bool(connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='studio_decisions'"
    ).fetchone())
    for row in rows:
        key = row.get("project_id") or row["id"]
        by_project.setdefault(key, []).append(row)
    cards = []
    for group in by_project.values():
        current = next((j for j in group if j["status"] not in ("completed", "cancelled")), group[0])
        original = group[-1]
        # Preferences survive initial project creation, which happens only after discussion.
        config = preference("project:" + original["id"])
        rid = current["run_id"]
        waiting = []
        if decisions and rid and current["status"] not in ("completed", "cancelled"):
            waiting = [dict(uid=uid, task=task) for uid, task in connection.execute(
                "SELECT uid,task FROM studio_decisions WHERE run=? AND state='open' ORDER BY created", (rid,)
            )]
        progress, active = {}, []
        if rid:
            rows = connection.execute(
                """SELECT t.task_id,t.state,p.title FROM run_tasks t
                JOIN runs r ON r.id=t.run_id
                LEFT JOIN plan_tasks p ON p.project_id=r.project_id AND p.plan_id=r.plan_id
                  AND p.plan_version=r.plan_version AND p.id=t.task_id
                WHERE t.run_id=? AND t.state!='retired' ORDER BY p.position,t.task_id""",
                (rid,),
            )
            for task, state, title in rows:
                progress[state] = progress.get(state, 0) + 1
                if state == "running":
                    active.append(dict(id=task, title=title or task))
        cards.append(
            dict(
                id=current["id"],
                project=current.get("project_id"),
                title=config.get("title") or original["title"],
                pinned=config.get("pinned", False),
                archived=config.get("archived", False),
                description=original["markdown"].strip()[:260],
                created=original["created"],
                updated=current.get("activity_at") or current["created"],
                activity=current["activity"],
                status=current["status"],
                gate=current["gate"],
                stage=current["stage"],
                phase=current["phase"],
                provider=current.get("outcome_provider"),
                progress=progress,
                active_tasks=active,
                choices=waiting,
                run=rid,
                versions=[
                    dict(
                        id=j["id"],
                        title=j["title"],
                        phase=j["phase"],
                        status=j["status"],
                        run=j["run_id"],
                        parent_release=j.get("revision_parent_release"),
                        created=j["created"],
                    )
                    for j in group
                ],
            )
        )
    return cards


def library(pipeline):
    store = pipeline.db
    with store._lock:
        rows = pipeline._all()
        cards = project_cards(store.db, rows, lambda owner: usage.pref(store, owner, {}))
        by_project = {c["project"] for c in cards}
        # Some pre-steward workspaces contain only reviews.
        for pid, entry in pipeline.workspace.reviews.projects.items():
            if pid in by_project:
                continue
            req = entry.get("requirement", {})
            if not req.get("markdown"):
                continue
            cards.append(
                dict(
                    id=None,
                    project=pid,
                    title=((req.get("items") or [{}])[0].get("title") or "历史需求"),
                    description=req["markdown"][:260],
                    archived=True,
                    status="legacy",
                    versions=[],
                )
            )
        return redact(
            sorted(cards, key=lambda c: (c.get("pinned", False), c.get("updated") or 0), reverse=True)
        )


def configure(pipeline, job, body):
    store = pipeline.db
    with store.tx():
        row = pipeline._read(job)
        pid = row.get("project_id")
        if pid:
            row = [j for j in pipeline._all() if j.get("project_id") == pid][-1]
        owner = "project:" + row["id"]
        config = usage.pref(store, owner, {})
        if "title" in body:
            if not isinstance(body["title"], str) or not 1 <= len(body["title"].strip()) <= 180:
                raise InvalidReference("项目名称请填写 1 到 180 个字符。")
            config["title"] = redact(body["title"].strip())
        for field in ("pinned", "archived"):
            if field in body:
                if type(body[field]) is not bool:
                    raise InvalidReference("请选择是否启用。")
                config[field] = body[field]
        return usage.save(store, owner, config)


def layout(pipeline, job, body):
    with pipeline.db.tx():
        row = pipeline._read(job)
        run = body.get("run")
        if not run or row.get("run_id") != run:
            raise InvalidReference("请重新选择要排版的运行。")
        state = pipeline.db.snapshot(run)
        positions = body.get("positions")
        if not isinstance(positions, dict):
            raise InvalidReference("未提供节点位置。")
        for task, coord in positions.items():
            if (
                task not in state["tasks"]
                or not isinstance(coord, list)
                or len(coord) != 2
                or any(
                    type(n) not in (int, float) or not 0 <= n <= 100000 or not math.isfinite(n) for n in coord
                )
            ):
                raise InvalidReference("无效节点位置。")
        return usage.save(pipeline.db, "layout:" + run, positions)


def workflow(pipeline, job):
    store = pipeline.db
    with store._lock:
        row = pipeline._read(job)
        run = row.get("run_id")
        if not run:
            return {}
        state = store.snapshot(run)
        if state["project_id"] != row["project_id"]:
            raise NotFound("本轮没有关联运行。")
        ref = state["plan_ref"]
        plans = [
            dict(x)
            for x in store.db.execute(
                "SELECT version,created_at FROM plans WHERE project_id=? AND id=? AND version<=? ORDER BY version DESC",
                (row["project_id"], ref["id"], ref["version"]),
            )
        ]
        changes = [
            dict(
                seq=r["seq"],
                task=r["task_id"],
                kind=r["type"],
                created=r["created_at"],
                payload=json.loads(r["payload"]),
            )
            for r in store.db.execute(
                "SELECT * FROM events WHERE run_id=? AND type IN ('plan.adjusted','technology.revised') ORDER BY seq DESC",
                (run,),
            )
        ]
        return dict(
            positions=usage.pref(store, "layout:" + run, {}),
            reviews=reconsider.history(store, run),
            versions=plans,
            changes=changes,
        )


def _document_updates(con, key, seq):
    """Read only public text for this call. Never surface tool payloads, reasoning or diagnostics."""
    parts, updates = [], {}
    for stamp, raw in con.execute(
        "SELECT CAST(strftime('%s',stamp) AS INTEGER),body FROM node_events "
        "WHERE scope='workflow' AND owner=? AND node=? AND seq>? AND kind='cli' ORDER BY seq",
        (*key, seq),
    ):
        try:
            event = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(event, dict):
            continue
        event_type = event.get("type")
        event_kind = None
        if event_type == "assistant":
            message = event.get("message")
            if not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            for block in message.get("content") or []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and isinstance(block.get("text"), str):
                    parts.append(block["text"])
                    event_kind = "text"
                elif block.get("type") == "tool_use":
                    event_kind = "tool"
        elif event_type in ("item.started", "item.completed"):
            item = event.get("item")
            if not isinstance(item, dict):
                continue
            if item.get("type") == "agent_message" and event_type == "item.completed":
                text = item.get("text")
                if not isinstance(text, str):
                    continue
                if item.get("phase") == "commentary":
                    updates["note"] = redact(text.strip())[:260]
                    event_kind = "note"
                elif item.get("phase") == "final_answer":
                    parts.append(text)
                    event_kind = "text"
            elif item.get("type") in ("tool_call", "mcp_tool_call", "command_execution", "web_search"):
                event_kind = "tool" if event_type == "item.started" else "tool_done"
        elif event_type == "turn.failed" or (event_type == "result" and event.get("is_error")):
            event_kind = "interrupted"
        elif event_type in ("turn.completed", "result"):
            event_kind = "received"
        if event_kind:
            updates.update(event=event_kind, updated=stamp)
    return redact("".join(parts)), updates


def drafting(index, row, data):
    """A read-only projection of public text chunks from this document's latest call."""
    if row["status"] not in ("running", "pausing") or row.get("execution_policy") != "outcome-v1":
        return None
    pending = documents.pending(row, data["documents"])
    path = index.paths.get(row.get("outcome_provider"))
    if not pending or not path or not path.is_file():
        return None
    kind = pending[0]
    node = "confirm:" + kind
    progress = row.get("document_progress") or {}
    prefix = ""
    if (
        progress.get("kind") == kind
        and data.get("specification")
        and documents.binding(row, data["specification"]) == progress.get("binding")
    ):
        if progress["topics"]:
            node += f":part:{len(progress['sections']) + 1}"
            prefix = "\n\n".join(progress["sections"])
        else:
            node += ":outline"
    key = (row["id"], node)
    con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
    try:
        prompt = con.execute(
            "SELECT seq,CAST(strftime('%s',stamp) AS INTEGER) FROM node_events WHERE scope='workflow' "
            "AND owner=? AND node=? AND kind='prompt' ORDER BY seq DESC LIMIT 1",
            key,
        ).fetchone()
        if not prompt or (prompt[1] or 0) + 2 < int(row.get("activity_at") or 0):
            return (
                dict(kind=kind, node=node, started=row.get("activity_at"), content=prefix) if prefix else None
            )
        text, updates = _document_updates(con, key, prompt[0])
        if node.endswith(":outline"):
            text = ""
        return dict(
            kind=kind, node=node, started=prompt[1], content="\n\n".join(x for x in (prefix, text) if x),
            **updates,
        )
    finally:
        con.close()


def transcript(server, row, q):
    """Read full prompts and replies or a concise live tool stream. Owners are derived server-side."""
    provider = usage.provider_name(q.get("provider") or row.get("outcome_provider"))
    scope = q.get("scope", "workflow")
    if scope not in ("workflow", "task"):
        raise InvalidReference("未知对话范围。")
    owner = row["id"] if scope == "workflow" else row.get("run_id")
    path = server.usage_index.paths.get(provider)
    if not owner or not path or not path.is_file():
        return {"events": [], "more": False}
    node = q.get("node")
    after = max(0, int(q.get("after") or 0))
    params = [scope, owner, after]
    sql = "SELECT seq,node,kind,body,stamp FROM node_events WHERE scope=? AND owner=? AND seq>?"
    backward = not after and (q.get("tail") == "1" or q.get("before"))
    if q.get("before"):
        sql += " AND seq<?"
        params.append(max(0, int(q["before"])))
    if node:
        sql += " AND node=?"
        params.append(node)
    if q.get("stream") == "tools":
        sql += (
            " AND kind='cli' AND (json_extract(body,'$.message.content[0].type') IN ('tool_use','tool_result')"
            " OR json_extract(body,'$.type') IN ('turn.failed','error')"
            " OR (json_extract(body,'$.type')='item.completed' AND json_extract(body,'$.item.type') IN"
            " ('command_execution','file_change','mcp_tool_call')))"
        )
    else:
        sql += " AND (kind IN ('human','prompt','failure') OR (kind='cli' AND json_extract(body,'$.type')='result'))"
    con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=4)
    try:
        order = " ORDER BY seq DESC LIMIT 41" if backward else " ORDER BY seq LIMIT 41"
        entries = con.execute(sql + order, params).fetchall()
        data = entries[:40][::-1] if backward else entries[:40]
        titles = {}
        if q.get("stream") == "tools":
            # Resolve a result even when its request was on the previous page.
            wanted = {
                entry.get("tool_use_id")
                for _, _, _, body, _ in data[:40]
                for entry in message_blocks(json.loads(body))[:1]
                if isinstance(entry, dict) and isinstance(entry.get("tool_use_id"), str)
            }
            if wanted:
                placeholders = ",".join("?" for _ in wanted)
                for request_node, raw in con.execute(
                    "SELECT node,body FROM node_events WHERE scope=? AND owner=? AND kind='cli' AND seq<=? "
                    "AND json_extract(body,'$.message.content[0].type')='tool_use' "
                    f"AND json_extract(body,'$.message.content[0].id') IN ({placeholders}) ORDER BY seq",
                    (scope, owner, data[-1][0], *wanted),
                ):
                    entry = json.loads(raw)["message"]["content"][0]
                    titles[request_node, entry["id"]] = describe(entry)
    finally:
        con.close()
    events = []
    for seq, name, kind, body, stamp in data[:40]:
        payload = json.loads(body)
        title = ""
        if kind == "failure":
            kind = "error"
            title = "这次调用已中断"
            payload = payload.get("message") if isinstance(payload, dict) else payload
        if kind == "cli":
            payload = command_record(payload)
            if payload.get("type") == "result":
                kind = "error" if payload.get("is_error") else "reply"
                payload = payload.get("result") or payload.get("errors") or "没有返回正文"
            else:
                content = message_blocks(payload)
                if payload.get("type") == "item.completed":
                    item = payload["item"] if isinstance(payload.get("item"), dict) else {}
                    failed = item.get("status") in ("failed", "error") or item.get("exit_code") not in (
                        0,
                        None,
                    )
                    title = completion(
                        {"is_error": failed}, describe({"name": item.get("type"), "input": item})
                    )
                    kind = "error" if failed else "tool"
                elif content:
                    payload = content[0]
                    if payload.get("type") == "tool_result":
                        kind = "error" if tool_failed(payload) else "tool"
                        title = completion(payload, titles.get((name, payload.get("tool_use_id"))))
                    else:
                        kind = "tool"
                        title = describe(payload)
                else:
                    kind = "error"
        events.append(dict(seq=seq, node=name, kind=kind, title=title, body=redact(payload), stamp=stamp))
    result = dict(events=events, more=not backward and len(entries) > 40)
    if backward:
        result["older"] = len(entries) > 40
    return result


def read(server, q):
    pipeline = server.steward
    store = pipeline.db
    view = q.get("view", "projects")
    if view == "libraries" and getattr(server, "catalog", None):
        return dict(server.catalog.listing(), notice=getattr(server, "catalog_notice", ""))
    if view == "projects":
        return dict(
            projects=library(pipeline),
            provider=getattr(server.agent, "execution_backend", None),
            providers=usage.SUPPORTED,
            model=getattr(server.agent, "model_id", ""),
            capabilities=getattr(server.agent, "project_capabilities", None),
            desktop=getattr(server, "desktop", False),
            has_catalog=getattr(server, "catalog", None) is not None,
            unified=getattr(server, "hub", None) is not None,
            selected_library=getattr(server, "database_title", ""),
            library_backup=getattr(server, "backup_path", ""),
        )
    if view == "rates":
        return {p: usage.pref(store, "rates:" + p, usage.EMPTY_RATES) for p in usage.SUPPORTED}
    key = q.get("job")
    with store._lock:
        row = pipeline._read(key)
        if view == "timeline":
            from .timeline import page
            return page(store.db, row, q)
    if view in ("sources", "source_preview"):
        from ..outcome import sourcing
        if view == "source_preview":
            return sourcing.preview(store, key, q.get("seq"))
        return sourcing.listing(store, row, q)
    if view == "design":
        from .design import listing
        return listing(pipeline, row, q)
    if view == "decisions" and row.get("run_id"):
        from .decisions import listing

        return listing(store, row["run_id"])
    if view == "trace" and row.get("run_id"):
        from .trace import listing

        return listing(store, row, q)
    if view == "transfers" and row.get("run_id"):
        from .transfer import listing

        return listing(store, row["run_id"], q.get("task") or None, int(q["before"]) if q.get("before") else None)
    if view == "brief_strategy" and row.get("project_id"):
        from . import brief_strategy

        return brief_strategy.view(store, row["project_id"], row.get("run_id"))
    if view in ("lessons", "lesson") and row.get("project_id"):
        from . import lessons

        if view == "lesson":
            return lessons.detail(store, row["project_id"], q.get("id"))
        return lessons.listing(store, row["project_id"])
    if view == "context_usage" and row.get("run_id") and getattr(server, "desktop", False):
        from . import context_usage

        return context_usage.inspect(store, server.usage_index, row["run_id"], row["project_id"], int(q.get("seq") or 0))
    if view in ("knowledge", "contexts") and row.get("run_id"):
        from . import knowledge

        run = row["run_id"]
        if view == "contexts":
            before = int(q["before"]) if q.get("before") else None
            return knowledge.history(store, run, q.get("task") or None, before)
        return knowledge.view(store, run, row["project_id"], q)
    if view == "interface":
        from . import ui_design

        doc = documents.listing(pipeline, key, int(q.get("revision") or 0))
        if doc["kind"] != "interface":
            raise InvalidReference("请选择有效的界面稿。")
        text = redact(doc["content"])
        if q.get("export") == "1":
            return {"html": ui_design.standalone(text)}
        return ui_design.parse(text)
    if view == "documents":
        data = redact(documents.listing(pipeline, key, int(q["revision"]) if q.get("revision") else None))
        # A signed picture can share the interface revision history with playable
        # prototypes. Only actual parsed pages warrant the interactive controls.
        interface = data if q.get("revision") else data.get("documents", {}).get("interface")
        if interface and interface.get("kind") == "interface" and q.get("compact") != "1":
            from .ui_design import parse
            interface["preview_pages"] = len(parse(interface["content"])["pages"])
            if not interface["preview_pages"]:
                interface["title"] = "视觉说明"
        if not q.get("revision"):
            data["pending"] = documents.pending(row, data["documents"])
            try:
                live = drafting(server.usage_index, row, data)
            except sqlite3.OperationalError:
                # The event store can be busy during a write. Keep saved documents accessible.
                data["live_unavailable"] = True
                live = None
            if live:
                data["drafting"] = live
            if q.get("compact") == "1":
                if live:
                    live["characters"] = len(live.pop("content"))
                data["documents"] = {k: dict(revision=v["revision"]) for k, v in data["documents"].items()}
                return {k: data[k] for k in ("documents", "pending", "drafting", "live_unavailable") if k in data}
        return data
    if view in ("usage", "meter"):
        report = usage.report(store, server.usage_index, key)
        return report["providers"] if view == "meter" else report
    if view == "release_preview":
        from .preview import preview

        return preview(pipeline, row["project_id"], q)
    if view == "compare":
        from .comparison import compare

        return compare(pipeline, row["project_id"], q)
    if view == "result_info":
        from ..outcome.delivery import result_info

        with store._lock:
            return {
                item["release_id"]: result_info(store, item)
                for item in pipeline.workspace.delivery.releases(row["project_id"])
                if item.get("products") and "result_meta" not in item
            }
    if view == "workflow":
        return redact(workflow(pipeline, key))
    if view == "log_summary":
        from .history import summary

        return summary(server, row, q)
    if view == "transcript":
        return transcript(server, row, q)
    if view == "history" and row["run_id"]:
        with store._lock:
            ref = store.snapshot(row["run_id"])["plan_ref"]
            version = int(q["version"])
            if not 0 < version <= ref["version"]:
                raise InvalidReference("编排版本无效。")
            return redact(store.get_plan(row["project_id"], ref["id"], version)["plan"])
    raise InvalidReference("无法识别工作区视图。")


def write(server, body):
    pipeline = server.steward
    store = pipeline.db
    action = body.get("action")
    if action == "forget_library" and getattr(server, "catalog", None):
        if getattr(server, "hub", None):
            from ..desktop import busy

            return server.hub.forget(body.get("id"), busy)
        return server.catalog.forget(body.get("id"))
    if action == "rates":
        return usage.rates(store, body)
    if action == "local_check":
        from .doctor import local_check

        return local_check()
    key = body.get("job")
    with store._lock:
        row = pipeline._read(key)
    if action == "task_models":
        from ..outcome import task_models
        return task_models.configure(pipeline, key, body)
    if action == "source_mode":
        from ..outcome import sourcing
        return sourcing.set_mode(pipeline, key, body)
    if action == "binding":
        from .before_run import bind
        return bind(pipeline, key, body)
    if action == "design":
        from .design import command
        return command(pipeline, key, body)
    if action == "tool_choice":
        from ..outcome.toolchain import update
        return update(pipeline, key, body)
    if action == "brief_strategy" and row.get("project_id"):
        from . import brief_strategy

        return brief_strategy.choose(store, row["project_id"], body)
    if action == "lesson" and row.get("project_id"):
        from . import lessons

        return lessons.manage(store, row["project_id"], body)
    if action == "project":
        return configure(pipeline, key, body)
    if action == "interface":
        return documents.request_preview(pipeline, key, body)
    if action == "edit":
        return documents.edit(pipeline, key, body)
    if action == "debit":
        return usage.record_debit(store, key, body)
    if action == "layout":
        return layout(pipeline, key, body)
    pid, run, task = row.get("project_id"), row.get("run_id"), body.get("task")
    if not pid or not run or run != body.get("run"):
        raise InvalidReference("请先选择当前运行。")
    if action in ("decision_open", "decision_discuss", "decision_confirm", "decision_withdraw"):
        from . import decisions

        if action == "decision_open":
            with store._lock:
                identify(pipeline, pid, run, task)
            raw = body.get("text")
            if body.get("kind") == "visual":
                raw = dict(kind="visual", question=raw, scene=body.get("scene"))
            return decisions.propose(pipeline, run, task, raw, manual=True)
        return decisions.submit(pipeline, pid, run, body)
    if action == "preview":
        with store._lock:
            state, policy, job = identify(pipeline, pid, run, task)
            _active(state, policy, job)
            if state["plan_ref"]["version"] != body.get("version"):
                raise InvalidState("编排已更新，请重新查看。")
            return amend(
                store,
                run,
                task,
                reason=body.get("text") or "预览",
                depends_on=body.get("depends_on"),
                repair=body.get("repair"),
                withdraw=body.get("withdraw"),
                fields=body.get("fields"),
                preview=True,
            )
    if action == "review":
        return reconsider.start(pipeline, pid, run, task, body)
    if action == "apply":
        return reconsider.apply(pipeline, pid, run, body.get("request_id"))
    raise InvalidReference("未知操作。")


def handle(handler):
    try:
        if handler.command == "GET" and handler._local_release_access():
            q = {k: v[0] for k, v in parse_qs(urlsplit(handler.path).query).items()}
            data = read(handler.server, q)
        elif handler.command == "POST":
            handler.require_local_json()
            if not handler._local_release_access():
                raise PermissionError("请在本地工作台中操作。")
            if urlsplit(handler.path).query == "design-reference":
                # Only one PNG per request. Other JSON endpoints retain their original limits.
                size = int(handler.headers.get("Content-Length", 0))
                if not 0 < size <= 16_100_000:
                    handler.close_connection = True
                    raise InvalidReference("请单张上传 12 MB 以内的 PNG。")
                payload = json.loads(handler.rfile.read(size))
                if not isinstance(payload, dict) or not isinstance(payload.get("data"), str):
                    raise InvalidReference("请上传有效的参考图。")
                body = dict(action="design", op="reference", job=payload.get("job"), token=payload.get("token"),
                            data=payload["data"], title=payload.get("title"), note=payload.get("note"))
            else:
                body = handler.body()
            data = write(handler.server, body)
        else:
            raise PermissionError("仅支持本地工作台。")
        handler.respond(200, data)
    except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
        handler.close_connection = True
    except (DomainError, ValueError, TypeError, KeyError, AgentError, PermissionError, OSError) as error:
        handler.problem(error)
    except sqlite3.Error:
        handler.problem(InvalidState("暂时无法读取工作台记录，请稍后刷新。"))
