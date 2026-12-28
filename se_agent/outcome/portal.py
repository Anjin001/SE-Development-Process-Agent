"""Local HTTP projection of a run. Every read resolves project → run → task → attempt."""

import difflib
import json
import shutil
from base64 import b64encode
from subprocess import TimeoutExpired
from urllib.parse import parse_qs, quote, urlsplit

from ..agent_client import AgentError
from ..contracts import InvalidReference, InvalidState, NotFound
from . import subtasks, task_models, toolchain
from .branches import changed, git
from .changes import impact, temporary_tasks
from .evidence import verified_kinds
from .operations import adjust_budget, adjust_parallel, dispatch, file_hash, identify, locate, manual, parallel_status
from . import followup
from .protocol import Blocked, project_path, redact
from .reassignment import active_attempt, preview, withdraw
from .recovery import guidance

TEXT_LIMIT = 384 * 1024


def _owner(hold, owner):
    if not hold:
        return None
    return dict(
        state=hold["state"], mine=bool(owner and owner == hold["owner"]), request_id=hold["request_id"]
    )


def _visible(row, owner):
    return dict(
        request_id=row["request_id"],
        intent=row["intent"],
        attempt=row["attempt"],
        state=row["state"],
        payload=row["payload"],
        created=row["created"],
        task=row["task"],
        actor=(
            "主理人"
            if row["owner"] in ("steward", "lead-local")
            else "产品决定"
            if row["owner"] == "user-decision"
            else "本窗口"
            if row["owner"] == owner
            else "其他窗口"
        ),
    )


def _task_actions(board, run, task, owner):
    """Match the latest prompt by request ID even when the chat page no longer contains it."""
    actions = [_visible(row, owner) for row in board.entries(run, task)]
    if not actions:
        return actions
    by_id = {r["request_id"]: r for r in actions}
    for uid, attempt, seq, created in board.db.execute(
        "SELECT i.value, j.attempt, j.seq, j.created FROM outcome_journal AS j, "
        "json_each(j.body, '$.instruction_ids') AS i "
        "WHERE j.run=? AND j.task=? AND j.kind='prompt' ORDER BY j.seq",
        (run, task),
    ):
        if uid in by_id:
            by_id[uid].update(prompt_attempt=attempt, prompt_seq=seq, prompt_time=created)
    # Older journals bound requests to an attempt, but had no per-prompt IDs.
    # An exact, unambiguous instruction in that attempt is the only fallback.
    legacy = {}
    for action in actions:
        text = action["payload"].get("text")
        if (
            "prompt_seq" not in action and action["attempt"] and isinstance(text, str) and text
            and action["intent"] in ("note", "repair", "amend")
        ):
            legacy.setdefault((action["attempt"], text), []).append(action)
    if legacy:
        matches = {}
        for attempt, seq, created, text in board.db.execute(
            "SELECT attempt,seq,created,json_extract(body,'$.text') FROM outcome_journal "
            "WHERE run=? AND task=? AND kind='prompt' AND json_type(body,'$.instruction_ids') IS NULL "
            "AND json_extract(body,'$.action') IN ('implement','repair')",
            (run, task),
        ):
            if not isinstance(text, str):
                continue
            try:
                payload = json.loads(text.rstrip().rpartition("\n")[-1])
            except ValueError:
                continue
            instructions = payload.get("instructions") if isinstance(payload, dict) else None
            if isinstance(instructions, list):
                for msg in instructions:
                    if isinstance(msg, str) and (attempt, msg) in legacy:
                        matches.setdefault((attempt, msg), []).append((seq, created))
        for key, hits in matches.items():
            if len(hits) == len(legacy[key]) == 1:
                action, (seq, created) = legacy[key][0], hits[0]
                if created >= action["created"]:
                    action.update(prompt_attempt=key[0], prompt_seq=seq, prompt_time=created, matched_text=True)
    return followup.attach(board.db, run, actions, task)


def verified_count(task, last, artifact, data):
    """A closed action alone is not proof. Only report checks of the current approval."""
    sha = artifact.get("commit_sha")
    if (task.get("state") != "done" or not sha or not last.get("id")
            or artifact.get("attempt_id") != last["id"]):
        return 0
    records = data.get("verified_checks") or []
    if not all(verified_kinds([check], sha) for check in records):
        return 0
    return len(records)


def overview(pipeline, pid, rid, owner, after=0):
    store = pipeline.db
    board = store.board
    with store._lock:
        state, policy, job = identify(pipeline, pid, rid)
        ref = state["plan_ref"]
        tasks = store.plan_tasks(pid, ref["id"], ref["version"])
        from ..studio import assignment, decisions, triage
        from ..studio.trace import budget_at_stop

        examples = assignment.examples(
            policy, tasks, changed=decisions.revised_tasks(store.db, rid)
        ) if policy.get("task_briefs") else []
        nodes = []
        latest_models = task_models.last_calls(store, rid) if task_models.supported(policy, job) else {}
        temporary = temporary_tasks(store, rid)
        for spec in tasks:
            tid = spec["id"]
            task = state["tasks"][tid]
            last = active_attempt(task)
            data = (board.get(last["id"]) or {}) if last else {}
            checks = data.get("last_results") or last.get("validation_checks") or []
            artifact = next((f for f in reversed(task["artifacts"]) if f["status"] == "approved"), {})
            nodes.append(
                dict(
                    id=tid,
                    title=spec["title"],
                    temporary=tid in temporary,
                    phase=spec["phase"],
                    role=spec["role"],
                    completion_condition=spec["completion_condition"],
                    scenario=next((x for x in examples if x["task"] == tid and not x.get("members")), None),
                    shared_cases=[x for x in examples if tid in x.get("members", [])],
                    samples=assignment.saved_for(policy or {}, spec).get("samples", []),
                    depends_on=spec["depends_on"],
                    state=task["state"],
                    suspended=task["state"] == "failed" and data.get("category") == "suspended",
                    hold=_owner(board.hold(rid, tid), owner),
                    summary=artifact.get("content") or data.get("summary"),
                    activity=task.get("activity"),
                    blockers=task["blockers"],
                    attempt=last.get("id"),
                    steps=subtasks.progress(policy, tid, data, task["state"]),
                    milestone=toolchain.stage(policy, spec),
                    model_choice=task_models.select(policy, job, spec),
                    model_call=latest_models.get(tid),
                    check_plan=data.get("check_plan"),
                    count=len(task["attempts"]),
                    adopted=last.get("number") if last and last is not task["attempts"][-1] else None,
                    commit=artifact.get("commit_sha") or data.get("candidate"),
                    error=last.get("error"),
                    issue=guidance(data.get("category")) if task["state"] == "failed" else None,
                    paths=artifact.get("changed_paths") or data.get("paths", []),
                    passed=sum(c.get("status") == "passed" for c in checks),
                    checks=len(checks),
                    verified=verified_count(task, last, artifact, data),
                    waiting=len(board.pending(rid, tid)),
                )
            )
        versions = [
            dict(row)
            for row in store.db.execute(
                "SELECT id,started_at,ended_at,plan_id,plan_version,state "
                "FROM runs WHERE project_id=? ORDER BY rowid DESC",
                (pid,),
            )
        ]
        releases = pipeline.workspace.delivery.releases(pid)
        result = {
            k: v
            for k, v in state.items()
            if k
            in (
                "id",
                "state",
                "dispatch",
                "project_id",
                "plan_ref",
                "mode",
                "revision",
                "latest_event_seq",
                "started_at",
                "ended_at",
                "outcome",
            )
        }
        active = bool(
            policy
            and job
            and job["run_id"] == rid
            and job["stage"] == "develop"
            and state["state"] == "active"
            and job["status"] in ("paused", "pausing", "failed", "running")
        )
        result.update(
            nodes=nodes,
            runs=versions,
            releases=releases,
            active=active,
            **parallel_status(store, state, active=active),
            forecast=triage.forecast(store.db, rid, nodes) if active else {},
            budget_at_stop=budget_at_stop(store.db, rid) if active and job["status"] != "running" else {},
            parent=(policy or {}).get("base"),
            job=(policy or {}).get("job"),
            job_status=(job or {}).get("status"),
            goal=(policy or {}).get("goal"),
            events=store.events(rid, after, 150),
            environment=(policy or {}).get("environment"),
            evidence_inputs=(policy or {}).get("evidence_inputs", []),
            fallback=(policy or {}).get("fallback"),
            repair_preview=preview(store, rid) if active and job["status"] == "paused" else None,
            fallback_ready=rid in pipeline.workspace.dispatch.spares,
            instructions=followup.attach(store.db, rid, [_visible(x, owner) for x in board.entries(rid)]),
            latest_journal=store.db.execute(
                "SELECT max(seq) FROM outcome_journal WHERE run=?", (rid,)
            ).fetchone()[0],
        )
        if policy and policy.get("workshop"):
            result["workshop"] = dict(policy["workshop"], verified=toolchain.approved(store, policy, tasks, state))
        return redact(result)


def branch_changes(folder, base):
    """List working files without disclosing private paths or following links."""
    result = []
    for name in changed(folder, base):
        try:
            path = project_path(folder, name)
            if path.is_file():
                info = path.stat()
                result.append(dict(path=name, size=info.st_size, updated=int(info.st_mtime * 1000)))
            elif not path.exists():
                result.append(dict(path=name, deleted=True))
        except (Blocked, OSError):
            continue
    return sorted(result, key=lambda f: (-f.get("updated", 0), f["path"]))


def working(pipeline, pid, rid):
    """Only queried by the open assets view. No filesystem walk under a DB lock."""
    state, _, _ = identify(pipeline, pid, rid)
    result = {}
    for tid, node in state["tasks"].items():
        if not node["attempts"] or node["state"] not in ("running", "failed", "blocked"):
            continue
        aid = node["attempts"][-1]["id"]
        try:
            _, data, folder = locate(pipeline, pid, rid, tid, aid)
            base = data.get("checkout") or data.get("base")
            if not folder or not base or not (folder / ".git").is_dir():
                continue
            files = branch_changes(folder, base)
            result[tid] = dict(attempt=aid, count=len(files), files=files[:8])
        except (NotFound, InvalidState, TimeoutExpired, OSError, ValueError):
            # A checkout may be replaced between the snapshot and the Git read.
            result[tid] = dict(attempt=aid, pending=True)
    return redact(dict(run=rid, nodes=result))


def detail(pipeline, pid, rid, task, attempt, owner, after, subtask=None, *, tail=False, before=None):
    from .trials import listing as comparisons

    store = pipeline.db
    board = store.board
    with store._lock:
        state, policy, job = identify(pipeline, pid, rid, task)
        ref = state["plan_ref"]
        node = state["tasks"][task]
        spec = next(t for t in store.plan_tasks(pid, ref["id"], ref["version"]) if t["id"] == task)
        item, data, folder = locate(pipeline, pid, rid, task, attempt)
        # History pages run backwards. Polling for new rows keeps the old forward cursor.
        backward = not after and (tail or before is not None)
        journal = board.journal(
            rid, task, after=after, limit=121, attempt=attempt, subtask=subtask,
            newest=backward, before=before,
        )
        result = dict(
            spec=spec,
            task=node,
            attempt=item,
            checkpoint=data,
            subtasks=subtasks.outline(policy, task, data),
            workspace=str(folder) if folder else None,
            hold=_owner(board.hold(rid, task), owner),
            impact=impact(store, rid, task),
            busy=bool(board.tool_locks.get((rid, task))),
            journal=journal[:120][::-1] if backward else journal[:120],
            more=not backward and len(journal) > 120,
            older=backward and len(journal) > 120,
            actions=_task_actions(board, rid, task, owner),
            trials=comparisons(store.db, rid, task, attempt),
        )
    hold = result["hold"]
    if (
        hold
        and hold["mine"]
        and hold["state"] == "requested"
        and item
        and item["id"] == node["attempts"][-1]["id"]
    ):
        from .control import interruptible

        hold.update(interruptible(pipeline, pid, rid, task))
    result["paths"] = list(data.get("paths", []))
    if folder:
        try:
            base = data.get("checkout") or data.get("base")
            if base and (folder / ".git").is_dir():
                files = branch_changes(folder, base)
                result["paths"] = [f["path"] for f in files]
                result["recent_files"] = files[:8]
        except (OSError, TimeoutExpired, ValueError):
            result["listing_pending"] = True
    return redact(result)


def listing(pipeline, pid, rid, task, attempt, directory=""):
    _, _, folder = locate(pipeline, pid, rid, task, attempt)
    if not folder:
        raise NotFound("这个节点没有可浏览的独立工作区。")
    root = project_path(folder, directory) if directory else folder
    if not root.is_dir():
        raise NotFound("未找到此目录。")
    entries = []
    for f in root.iterdir():
        name = f.relative_to(folder).as_posix()
        try:
            f = project_path(folder, name)
            if f.is_dir() or f.is_file():
                entries.append(
                    dict(path=name, directory=f.is_dir(), size=f.stat().st_size if f.is_file() else None)
                )
        except (Blocked, OSError):
            continue
    return dict(
        directory=directory, entries=sorted(entries, key=lambda x: (not x["directory"], x["path"].lower()))
    )


def _source(pipeline, pid, rid, task, attempt, seq, name):
    item, data, folder = locate(pipeline, pid, rid, task, attempt)
    if not folder:
        raise NotFound("工作区不存在。可从对应的历史交付下载源码。")
    if seq:
        checks = pipeline.db.board.journal(rid, task, after=int(seq) - 1, limit=1, attempt=item["id"])
        if not checks or checks[0]["seq"] != int(seq) or checks[0]["kind"] not in ("check", "manual"):
            raise NotFound("没有找到对应的实测记录。")
        check = checks[0]["body"]
        expected = next((f for f in check.get("files", []) if f["name"] == name), None)
        if not expected or not check.get("folder"):
            raise NotFound("文件不在实测记录内。")
        root = folder.parent / "evidence" / check["folder"]
        if root.resolve() != root or root.parent != folder.parent / "evidence":
            raise InvalidState("文件目录有变化。")
        path = project_path(root, name)
        if file_hash(path) != expected["sha256"]:
            raise InvalidState("实测文件已被改动或移走，无法作为原始证据。")
        return path, None, None
    return project_path(folder, name), folder, data.get("checkout") or data.get("base")


def read_file(pipeline, pid, rid, task, attempt, seq, name, handler=None):
    path, folder, base = _source(pipeline, pid, rid, task, attempt, seq, name)
    exists = path.is_file()
    if handler:
        if not exists:
            raise NotFound("这个文件已被移除。")
        if not seq:
            raise InvalidReference("请在版本记录下载完整的代码归档。")
        with path.open("rb") as fp:
            handler.send_response(200)
            handler.send_header("Content-Type", "application/octet-stream")
            handler.send_header("X-Content-Type-Options", "nosniff")
            handler.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(path.name))
            handler.send_header("Cache-Control", "no-store")
            handler.send_header("Content-Length", str(path.stat().st_size))
            handler.end_headers()
            shutil.copyfileobj(fp, handler.wfile)
        return
    size = path.stat().st_size if exists else 0
    response = dict(
        name=name,
        size=size,
        exists=exists,
        sha256=file_hash(path),
        updated=int(path.stat().st_mtime * 1000) if exists else None,
    )
    if exists:
        with path.open("rb") as fp:
            raw = fp.read(4 * 1024 * 1024 + 1)
    else:
        raw = b""
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP" and size <= 4 * 1024 * 1024:
        return {**response, "image": "data:image/webp;base64," + b64encode(raw).decode("ascii")}
    for magic, mime in [
        (b"\x89PNG\r\n\x1a\n", "image/png"),
        (b"\xff\xd8\xff", "image/jpeg"),
        (b"GIF8", "image/gif"),
    ]:
        if raw.startswith(magic) and size <= 4 * 1024 * 1024:
            return {**response, "image": "data:" + mime + ";base64," + b64encode(raw).decode("ascii")}
    try:
        if b"\x00" in raw[:4096]:
            return response
        text = raw[:TEXT_LIMIT].decode("utf-8", "replace" if size > TEXT_LIMIT else "strict")
    except UnicodeError:
        return response
    response.update(
        truncated=size > TEXT_LIMIT,
        content=redact(text),
        editable=redact(text) == text and size <= TEXT_LIMIT,
    )
    if folder and base and size <= TEXT_LIMIT:
        ref = base + ":" + name
        stat = git(folder, "cat-file", "-s", ref, check=False)
        if not stat.returncode and int(stat.stdout) <= TEXT_LIMIT:
            old = git(folder, "show", ref, raw=True).decode("utf-8", "replace")
            diff = difflib.unified_diff(
                old.splitlines(), text.splitlines(), "上游/" + name, "当前/" + name, lineterm=""
            )
            response["diff"] = redact("\n".join(diff)[:TEXT_LIMIT])
    return response


def handle(handler):
    try:
        if not handler._local_release_access():
            raise PermissionError("请从本机工作台访问。")
        steward = handler.server.steward
        if handler.command == "GET":
            q = {k: v[0] for k, v in parse_qs(urlsplit(handler.path).query).items()}
            pid, rid, task, aid = (q.get(k) for k in ("project", "run", "task", "attempt"))
            view = q.get("view", "overview")
            owner = handler.headers.get("X-Window-Id", "")
            after = max(0, int(q.get("after", 0)))
            if view == "overview":
                result = overview(steward, pid, rid, owner, after)
            elif view == "working":
                result = working(steward, pid, rid)
            elif view == "recovery" and task:
                from .landmarks import preview as recovery_preview

                result = recovery_preview(steward, pid, rid, task, attempt=aid, point=q.get("point"),
                                          path=q.get("path"))
            elif view == "task" and task:
                result = detail(
                    steward, pid, rid, task, aid, owner, after, q.get("subtask"),
                    tail=q.get("tail") == "1",
                    before=max(0, int(q["before"])) if q.get("before") else None,
                )
            elif view == "tree" and task:
                result = listing(steward, pid, rid, task, aid, q.get("path", ""))
            elif view in ("file", "download") and task:
                result = read_file(
                    steward,
                    pid,
                    rid,
                    task,
                    aid,
                    q.get("seq"),
                    q.get("path"),
                    handler if view == "download" else None,
                )
                if result is None:
                    return
            else:
                raise InvalidReference("请指定正确的视图。")
        else:
            # Drain the size-bounded body before rejecting a cross-origin POST.
            # Otherwise Windows can reset the socket before the client reads 403.
            body = handler.body()
            handler.require_local_json()
            pid, rid, task, intent = (body.get(k) for k in ("project", "run", "task", "intent"))
            if intent in ("delete", "write", "command", "question") and task:
                result = manual(steward, pid, rid, task, body)
            elif intent == "interrupt" and task:
                from .control import interrupt

                if handler.headers.get("X-Window-Id") != body.get("owner"):
                    raise InvalidState("请在原接管窗口停止本次调用。")
                result = interrupt(steward, pid, rid, task, body)
            elif intent == "evidence" and task:
                from .supplements import submit

                if not body.get("owner") or handler.headers.get("X-Window-Id") != body["owner"]:
                    raise InvalidState("请在核对资料的窗口中提交。")
                result = submit(steward, pid, rid, task, body)
            elif intent == "fallback":
                from .executors import authorize

                result = authorize(steward, pid, rid, body)
            elif intent == "iterate":
                from .iterations import begin

                if ("history_ticket" in body or "material_ticket" in body) and (
                    handler.headers.get("X-Window-Id") != body.get("owner")
                ):
                    raise InvalidState("请在核对文件的窗口中发起迭代。")
                result = begin(steward, pid, rid, body)
            elif intent == "withdraw_repair":
                result = withdraw(steward, pid, rid, body)
            elif intent == "budget":
                result = adjust_budget(steward, pid, rid, body)
            elif intent == "parallel":
                result = adjust_parallel(steward, pid, rid, body)
            elif intent == "rebuild":
                from .delivery import publish

                with steward.review_lock, steward.db._lock:
                    state, policy, job = identify(steward, pid, rid)
                    if not policy or state["state"] != "completed" or not body.get("release_id"):
                        raise InvalidState("当前运行没有可重建的交付。")
                    service = steward.workspace.delivery
                    prior = next((r for r in service.releases(pid) if r["run_id"] == rid), None)
                    if not prior or prior["release_id"] != body["release_id"]:
                        raise InvalidState("本次交付已更新，请刷新版本列表。")
                    result = publish(
                        service, steward.workspace.delivery_project(pid, rid), policy, rebuild=True
                    )
                    if job["run_id"] == rid:
                        steward._update(job["id"], delivery=result)
            elif task:
                result = dispatch(steward, pid, rid, task, body)
            else:
                raise InvalidReference("请选择要操作的节点。")
        try:
            handler.respond(200, result)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            # Navigating to another node cancels in-flight reads. Never try sending
            # another HTTP response to an already closed socket.
            handler.close_connection = True
    except (ValueError, TypeError, PermissionError, OSError, KeyError, AgentError) as error:
        try:
            handler.problem(error)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            handler.close_connection = True
