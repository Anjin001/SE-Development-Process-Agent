"""A read-only, job-scoped projection. Journal entries are observations, never authority to dispatch."""
from __future__ import annotations

import json

from ..contracts import InvalidReference
from ..outcome.protocol import redact
from .activity import command_name

# Labels are presentation only. Unknown actions are still visible.
LABELS = {
    "checkout": "领取工作区", "restore": "恢复工作区", "prompt": "发出任务", "reply": "收到回复",
    "subtask": "推进子任务", "subtask_result": "子任务反馈", "test_change": "调整测试",
    "check_plan": "安排实测", "check_stage": "继续复测", "diagnosis": "发现问题",
    "consult_request": "请求协调", "consultation": "收到建议，待核实", "coordination": "主理人协调",
    "change": "保存改动", "blocked": "执行中断", "handoff": "保存交接", "verified": "复核记录",
    "brief_unavailable": "沿用现场资料", "repair_seed": "接收修复任务", "resolution": "解决冲突",
    "strategy": "调整处理方法", "repair_brief": "准备修复简报",
}
ACTIONS = {"review": "独立复核", "rebrief": "调整简报", "implement": "开发", "repair": "修复",
           "diagnosis": "诊断", "merge": "合并", "consultation": "协调"}
PAGE = 36


def budget_at_stop(db, run):
    """Only report an earlier limit when an actual budget stop preceded a change."""
    last = db.execute(
        "SELECT seq FROM events WHERE run_id=? AND type='node.blocked' "
        "AND json_extract(payload,'$.category')='budget' ORDER BY seq DESC LIMIT 1", (run,)
    ).fetchone()
    if not last or not db.execute(
        "SELECT 1 FROM events WHERE run_id=? AND seq>? AND type='budget.adjusted'", (run, last[0])
    ).fetchone():
        return {}
    prior = db.execute(
        "SELECT payload FROM events WHERE run_id=? AND seq<? AND type='budget.adjusted' ORDER BY seq DESC LIMIT 1",
        (run, last[0]),
    ).fetchone() or db.execute(
        "SELECT o.settings FROM outcome_plans o JOIN runs r ON o.project=r.project_id AND o.plan=r.plan_id "
        "AND o.version=r.plan_version WHERE r.id=?", (run,)
    ).fetchone()
    if not prior:
        return {}
    data = _object(prior[0])
    return {k: data[k] for k in ("max_calls", "max_seconds") if type(data.get(k)) is int}


def _text(value, size=320):
    if not isinstance(value, str):
        return ""
    text = redact(" ".join(value.split()))
    return text[:size-1].rstrip() + "…" if len(text) > size else text


def _headline(value, lines=1):
    lead = [line.strip() for line in value.splitlines() if line.strip()] if isinstance(value, str) else []
    return _text(" ".join(lead[:lines]), 116)


def _object(raw):
    try:
        item = json.loads(raw)
        return item if isinstance(item, dict) else {}
    except (TypeError, ValueError):
        return {}


def _scope(db, job, node):
    run = job.get("run_id")
    if not run or not db.execute(
        "SELECT 1 FROM runs WHERE id=? AND project_id=?", (run, job.get("project_id"))
    ).fetchone():
        raise InvalidReference("没有找到该项目的这一轮记录。")
    if node and not db.execute(
        "SELECT 1 FROM run_tasks WHERE run_id=? AND task_id=?", (run, node)
    ).fetchone():
        raise InvalidReference("本轮没有这个节点。")
    return run


def _source(db, run, row, data):
    """Accept only an explicit back-reference with matching scope and version."""
    seq, task, attempt, kind = row[:4]
    target, expected = {
        "check": ("plan_seq", "check_plan"),
        "reply": ("prompt_seq", "prompt"),
        "consultation": ("request_seq", "consult_request"),
    }.get(kind, (None, None))
    if not target:
        return None
    ref = data.get(target)
    if type(ref) is not int or ref >= seq or not attempt:
        return None
    before = db.execute(
        "SELECT body FROM outcome_journal WHERE run=? AND task=? AND attempt=? AND kind=? AND seq=?",
        (run, task, attempt, expected, ref),
    ).fetchone()
    if not before:
        return None
    prev = _object(before[0])
    if kind == "check":
        if (not data.get("commit_sha") or not data.get("batch") or prev.get("commit") != data["commit_sha"]
                or prev.get("batch") != data.get("batch")
                or prev.get("subtask_ids", []) != data.get("subtask_ids", [])):
            return None
        if data.get("plan_item") and not any(
            isinstance(item, dict) and item.get("key") == data["plan_item"]
            and item.get("when") in ("planned", "remaining") for item in (prev.get("items") or [])
        ):
            return None
    elif kind == "reply":
        if not data.get("action") or prev.get("action") != data["action"]:
            return None
    elif not data.get("key") or data["key"] != prev.get("key"):
        return None
    return ref


def _check_state(data):
    if data.get("execution") == "not_started" or data.get("failure_stage") == "declaration":
        return "unrun"
    if (data.get("tool") != "workbench" or not data.get("check_id") or not data.get("commit_sha")
            or data.get("status") == "passed" and data.get("exit_code") != 0):
        return "unknown"
    return data.get("status")


def _subsequent(db, where, args, seq, attempt):
    """Report observations in time order, independently of whether a plan link can be proven."""
    if not attempt:
        return {}
    data = dict(passed=0, failed=0)
    events = db.execute(
        "SELECT seq,kind,body FROM outcome_journal WHERE " + where +
        " AND attempt=? AND seq>? AND kind IN ('check_plan','check') ORDER BY seq", (*args, attempt, seq)
    )
    for key, kind, raw in events:
        body = _object(raw)
        if kind == "check_plan":
            data["plan"] = dict(seq=key, deferred=body.get("deferred"))
        elif (state := _check_state(body)) in ("passed", "failed"):
            data[state] += 1
            data["last"] = key
    return data


def _event(db, run, row, approved):
    seq, task, attempt, kind, stamp, body = row
    data = _object(body)
    commit = _text(data.get("commit_sha") or data.get("commit") or data.get("candidate"), 64)
    source = _source(db, run, row, data)
    label = LABELS.get(kind, kind)
    state = "info"
    concurrent = None
    note = data.get("summary") or data.get("reason") or data.get("problem") or data.get("strategy")
    if kind == "strategy" and data.get("proposal"):
        note = "。".join(filter(None, [note, data["proposal"]]))
    if kind == "check":
        state = _check_state(data)
        label = {"passed": "该项实测通过", "failed": "实测失败", "blocked": "实测受阻",
                 "unrun": "未实际执行"}.get(state, "回执不完整")
        note = command_name(data.get("command"))
        pair = data.get("concurrent")
        if isinstance(pair, dict) and isinstance(pair.get("peer"), dict):
            peer = pair["peer"]
            concurrent = dict(observed=bool(pair.get("observed_at")), status=peer.get("status"),
                              command=_text(command_name(peer.get("command")), 100))
        if state != "passed" and data.get("detail"):
            note += "　" + _text(data["detail"])[-220:]
    elif kind == "verified":
        if commit and (task, attempt, commit) in approved:
            label, state = "该版本已通过节点验收", "approved"
        else:
            label = "有复核记录，未确认当前批准版本"
    elif kind in {"prompt", "reply"}:
        label = ACTIONS.get(data.get("action"), "") + ("请求" if kind == "prompt" else "回复")
        # Never send a full prompt or a machine envelope to the summary view.
        note = "可到调用上下文查阅原文" if kind == "prompt" else "回复已记录，请以实际操作和检查为准"
    elif kind in {"consult_request", "consultation"}:
        note = data.get("question") if kind == "consult_request" else data.get("answer")
    elif kind in {"diagnosis", "blocked"}:
        state = "attention"
        if kind == "diagnosis" and data.get("verify_next"):
            label = "复核提出补测"
    elif kind == "checkout":
        note = data.get("branch")
    return dict(
        seq=seq, task=task, attempt=attempt, kind=kind, stamp=stamp, title=label, state=state,
        note=_text(note), commit=commit, steps=data.get("subtask_ids") or [], source=source,
        unlinked=kind in {"check", "reply", "consultation"} and not source,
        next_test=_text(data.get("verify_next")),
        elapsed=round(max(0, data["finished"] - data["started"]), 2) if kind == "check" and all(
            isinstance(data.get(k), (float, int)) for k in ("finished", "started")) else None,
        progress=(data.get("browser") or {}).get("steps_done") if isinstance(data.get("browser"), dict) else None,
        steps_total=(data.get("browser") or {}).get("steps_total") if isinstance(data.get("browser"), dict) else None,
        check=data.get("check_id"), batch=data.get("batch"), deferred=data.get("deferred"),
        plan=data.get("planned"), action=data.get("action"), reason=_text(data.get("order_reason")),
        items=data.get("items") if kind == "check_plan" else None,
        launch=data.get("launch") if kind == "check" else None,
        concurrent=concurrent,
        plan_item=data.get("plan_item") if kind == "check" else None,
    )


def _finding(db, run, task, attempt, seq, data):
    from .history import explain

    result = dict(seq=seq, note=_headline(data.get("problem"), 2))
    key = data.get("failed_check")
    if not isinstance(key, str) or not key or not attempt or not data.get("commit"):
        return result
    matches = db.execute(
        "SELECT seq,body FROM outcome_journal WHERE run=? AND task=? AND attempt=? AND kind='check' AND seq<? "
        "AND json_extract(body,'$.check_id')=? LIMIT 2", (run, task, attempt, seq, key)
    ).fetchall()
    if len(matches) != 1:
        return result
    target, raw = matches[0]
    check = _object(raw)
    if (check.get("tool") != "workbench" or check.get("commit_sha") != data["commit"]
            or check.get("subtask_ids", []) != data.get("subtask_ids", [])
            or check.get("status") not in ("failed", "blocked")):
        return result
    info = explain(check, check.get("detail"))
    result.update(check=target, command=_text(command_name(check.get("command")), 80),
                  note=_text(info.get("title")) or result["note"],
                  impact=_text(info.get("impact"), 132), advice=_text(info.get("advice"), 148),
                  expected=_text(info.get("expected"), 96), actual=_text(info.get("actual"), 96))
    return result


def _cursor(value):
    if not value:
        return 0
    try:
        seq = int(value)
        if 0 < seq < 2**63:
            return seq
    except (ValueError, TypeError):
        pass
    raise InvalidReference("请从本轮记录选择时间位置。")


def listing(store, job, query):
    node = query.get("node") or None
    before, anchor = _cursor(query.get("before")), _cursor(query.get("anchor"))
    with store._lock:
        db = store.db
        run = _scope(db, job, node)
        where = "run=? AND (? IS NULL OR task=?)"
        args = (run, node, node)
        if query.get("attempt"):
            where += " AND attempt=?"
            args += (query["attempt"],)
        if query.get("step"):
            where += " AND EXISTS (SELECT 1 FROM json_each(body,'$.subtask_ids') WHERE value=?)"
            args += (query["step"],)
        if anchor:
            if not db.execute("SELECT 1 FROM outcome_journal WHERE " + where + " AND seq=?",
                              (*args, anchor)).fetchone():
                raise InvalidReference("这条记录不属于所选范围。")
            before = anchor + 1
        rows = db.execute(
            "SELECT seq,task,attempt,kind,created,body FROM outcome_journal WHERE " + where
            + " AND (?=0 OR seq<?) ORDER BY seq DESC LIMIT ?", (*args, before, before, PAGE+1)
        ).fetchall()
        approved = set(tuple(r) for r in db.execute(
            "SELECT a.task_id,a.attempt_id,a.commit_sha FROM artifacts a JOIN attempts t ON t.id=a.attempt_id "
            "AND t.task_id=a.task_id AND t.run_id=a.run_id WHERE a.run_id=? AND t.state='succeeded' "
            "AND a.status='approved' AND a.origin='agent'", (run,)
        ))
        events = [_event(db, run, r, approved) for r in rows[:PAGE]]
        summary = {}
        if node and not before and not query.get("step"):
            from ..outcome.landmarks import history

            points = history(db, run, node, query.get("attempt") or None)
            if points:
                summary["points"] = points
        if node and not before:
            latest = {key: seq for key, seq in db.execute(
                "SELECT kind,max(seq) FROM outcome_journal WHERE " + where +
                " AND kind IN ('diagnosis','consultation','check','verified','blocked','handoff') GROUP BY kind",
                args,
            )}
            if latest.get("diagnosis"):
                seq = latest["diagnosis"]
                raw, attempt = db.execute("SELECT body,attempt FROM outcome_journal WHERE run=? AND seq=?",
                                          (run, seq)).fetchone()
                summary["finding"] = _finding(db, run, node, attempt, seq, _object(raw))
                summary["after"] = _subsequent(db, where, args, seq, attempt)
            if latest.get("consultation", 0) > latest.get("verified", 0):
                from ..outcome.followup import links

                seq = latest["consultation"]
                aid, raw = db.execute("SELECT attempt,body FROM outcome_journal WHERE run=? AND seq=?",
                                      (run, seq)).fetchone()
                body = _object(raw)
                bound = links(db, run, origin="advice", task=node, uid=seq).get((node, str(seq)))
                actual = db.execute(
                    "SELECT 1 FROM outcome_journal WHERE " + where +
                    " AND kind='check' AND seq>? AND attempt=? AND json_extract(body,'$.tool')='workbench' "
                    "AND json_extract(body,'$.check_id') IS NOT NULL "
                    "AND coalesce(json_extract(body,'$.execution'),'')<>'not_started' "
                    "AND coalesce(json_extract(body,'$.failure_stage'),'')<>'declaration' "
                    "AND json_extract(body,'$.started') IS NOT NULL LIMIT 1", (*args, seq, aid),
                ).fetchone()
                summary["advice"] = _headline(body.get("answer"))
                if bound and bound["attempt"] == aid:
                    summary["followup"] = dict(bound, advice=seq)
                elif not actual or body.get("linked"):
                    summary["awaiting"] = seq
                else:
                    summary["unlinked"] = seq
            summary["approved"] = any(n == node and (not query.get("attempt") or query["attempt"] == a)
                                      for n, a, _ in approved) if not query.get("step") else False
            summary["saved"] = latest.get("handoff")
        budget = db.execute(
            "SELECT calls,seconds,settings,stop_reason FROM outcome_runs WHERE run=?", (run,)
        ).fetchone()
        info = {}
        if budget:
            limits = _object(budget[2])
            info = dict(calls=budget[0], max_calls=limits.get("max_calls"), seconds=budget[1],
                        max_seconds=limits.get("max_seconds"), stop=_text(budget[3]))
            if info["stop"]:
                info["at_stop"] = budget_at_stop(db, run)
    return redact(dict(run=run, node=node, events=events, budget=info, summary=summary,
                       before=events[-1]["seq"] if len(rows)>PAGE else None))
