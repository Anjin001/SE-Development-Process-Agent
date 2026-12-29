"""Ask for a repair handoff, or a referral to the run's own coordinator."""

import json

from ..agent_client import AgentError
from ..codebuddy_runtime import CodeBuddyRecoveryRequired, cli_node
from ..studio import assignment, brief_strategy, decisions, repair, transfer, triage
from ..studio.briefing import Reading
from . import closeout, desktop_support
from .protocol import Blocked, category, digest, dump, redact

GUIDE = brief_strategy.GUIDES[brief_strategy.BASE]


def guidance(issue, strategy=brief_strategy.BASE):
    guide = brief_strategy.GUIDES[strategy]
    if issue.get("failure_stage") == "expectation":
        return guide + (
            "\n命令已正常退出，输出与预期不符。先辨别产品偏差和过期断言。若需修订，"
            "给出验证原行为和反例的稳定依据，避免直接把预期换成本次观测值。"
        )
    return guide


def _interpret(answer, *, repeat_candidates=()):
    """Ordinary prose is the default. Never execute embedded data as a directive."""
    raw = answer
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("```") and text.endswith("```") and "\n" in text:
            text = text.split("\n", 1)[1][:-3].strip()
        try:
            raw = json.loads(text)
        except ValueError:
            pass
    if isinstance(raw, dict):
        number = raw.get("repeat_of")
        if (raw.keys() == {"repeat_of", "reason"} and type(number) is int and number in repeat_candidates
                and isinstance(raw["reason"], str) and raw["reason"].strip()):
            return dict(text=redact(raw["reason"].strip())[:480], repeat_of=number)
        reason = raw.get("coordinate")
        if isinstance(reason, str) and reason.strip():
            return dict(text=redact(reason.strip()), coordinate=True)
        advice = raw.get("brief") or raw.get("answer") or raw.get("summary") or raw.get("text")
        result = dict(text=redact(advice.strip()) if isinstance(advice, str) else "")
        extra = raw.get("read_also")
        if isinstance(extra, list) and extra and all(isinstance(k, str) for k in extra):
            result["read_also"] = list(dict.fromkeys(extra))
        return result
    return dict(text=redact(answer.strip()) if isinstance(answer, str) else "")


def _direction(worker):
    from . import supplements

    queued = worker.board.pending(worker.run, worker.tid)
    instructions = [m["payload"].get("text") for m in queued]
    resolutions = decisions.effective(worker.board.store, worker.run, worker.tid)
    brief = assignment.prepare(worker.policy, worker.task, entries=worker.board.entries(worker.run, worker.tid),
                               step=worker.current, resolutions=resolutions, instructions=instructions)
    notes = [n for n in brief["notes"] if n["origin"] in ("planner", "steward") and n["text"] not in instructions]
    evidence = supplements.observations(worker.board.info(worker.run), worker.tid)
    scope = closeout.active(worker.policy, worker.run)
    return dict(requests=[m["request_id"] for m in queued], instructions=instructions,
                **({"observations": evidence} if evidence else {}),
                **({"focus": scope["seq"]} if scope else {}),
                directed=any(r.get("owner") == "steward" and r.get("intent") in ("repair", "amend")
                             for r in queued),
                resolutions=resolutions, notes=notes, version=brief["version"])


def _request(worker, details, issue, direction, reading):
    from . import supplements

    task = worker.task
    step = worker.current or {}
    packet = dict(action="rebrief", task={"id": worker.tid, "title": task["title"]},
                  goal=repair.excerpt(task.get("completion_condition") or task["title"], 600),
                  incident=issue)
    if step:
        packet["subtask"] = {k: step[k] for k in ("id", "title", "acceptance", "tests") if step.get(k)}
    if direction["notes"]:
        packet["assignment"] = [dict(origin=n["origin"], text=repair.excerpt(n["text"], 360))
                                for n in direction["notes"]]
    if reading.enabled:
        index = {r["id"]: r.get("scope", "") for r in worker.policy.get("decisions") or ()
                 if isinstance(r, dict) and isinstance(r.get("id"), str)}
        if index:
            packet["decision_index"] = index
    checkpoint = worker.board.get(worker.aid) or {}
    prior = transfer.prior_returns(worker.board, worker.run, worker.tid, worker.aid, worker.previous,
                                   checkpoint.get("pending_diagnosis"), details["recent"][-1])
    if prior:
        packet["prior_returns"] = prior
    graph = details.get("blackboard")
    if work := triage.workload(graph, worker.tid):
        packet["remaining_work"] = work
    related = triage.related(worker.board, worker.run, worker.tid, graph, before=checkpoint.get("pending_diagnosis"),
                             steps=details["recent"][-1].get("subtask_ids"))
    if related:
        packet["related_observations"] = related
    peers = triage.peer_work(worker.board, worker.run, worker.tid, graph, checkpoint.get("paths"))
    if peers:
        packet["peer_work"] = peers
    info = worker.board.info(worker.run)
    if isinstance(info, dict) and {"max_calls", "calls", "max_seconds", "seconds"} <= info.keys():
        packet["run_budget"] = dict(calls_left=max(0, info["max_calls"] - info["calls"]),
                                    seconds_left=max(0, int(info["max_seconds"] - info["seconds"])))
    if checkpoint.get("summary") and checkpoint["summary"] not in (packet["goal"], issue.get("tried"), task["title"]):
        packet["last_summary"] = repair.excerpt(checkpoint["summary"], 380)
    paths = checkpoint.get("paths", (worker.previous or {}).get("paths"))
    if paths:
        packet["changed"] = repair.excerpt(paths, 420)
    for k in ("instructions", "resolutions"):
        if direction[k]:
            packet[k] = direction[k]
    for k in ("failed_assertion", "review_feedback"):
        if details.get(k):
            packet[k] = repair.excerpt(details[k], 600)
    feedback = repair.distinct_feedback(details)
    if feedback:
        packet["feedback"] = repair.excerpt(feedback, 600)
    source = dump(redact(details.get("recent") or []))
    reading.catalog["repair_evidence"] = source
    hints, note = reading.repair_notes(details["recent"][-1].get("checks") or [],
                                       dump([task["title"], step.get("title"), issue]))
    packet.update(hints)
    strategy = brief_strategy.resolve(worker.policy)
    scope = closeout.active(worker.policy, worker.run)
    guide = guidance(issue, strategy) + note + closeout.direction(scope, worker.tid)
    repeat_candidates = ()
    guide += supplements.describe(direction.get("observations"), reading, packet)
    if peers:
        guide += "\n" + triage.PEER_NOTE
    if related:
        guide += "\nrelated_observations 只说明依赖或子任务有关，可能已经过时。核对版本再判断有无共同原因。"
    if work:
        guide += "\nremaining_work 按待办节点的开发与复核估算基本调用量，未计入额外返工。考虑下游等待和交付余量，必要时调整分工。"
    if prior:
        guide += ("\nprior_returns 是此前独立复核退回次数和节选，可能涉及不同问题。对照本阶段承诺，判断还在收敛、"
                  "需要统一解决一类问题，还是验收范围有分歧。若需协调，说明证据和分工，别逐例打补丁。")
        if "recent_failures" in reading.sources:
            guide += "近期原文可查 recent_failures。"
    # The operator may have just authorized a fix for an existing diagnosis.
    seq = checkpoint.get("pending_diagnosis")
    if (scope and scope.get("stop_on_repeat") and not direction["requests"]
            and type(seq) is int and seq > scope["seq"]):
        if prior:
            repeat_candidates = tuple(row["seq"] for row in prior["examples"])
        elif match := desktop_support.prior_failure(
                worker.board, worker.run, worker.tid, worker.aid, seq, details["recent"][-1].get("checks") or ()):
            packet["prior_desktop_failure"] = match
            repeat_candidates = (match["seq"],)
            guide += ("\nprior_desktop_failure 是同轮同隔离模式的旧失败，错误码同时出现在本次命令和空白对照中。"
                      "旧记录只作证据。仅错误码相同不足以归因，不得放宽隔离或据此判定项目通过。")
        if repeat_candidates:
            guide += ('\n用户要求同一阻点再现即暂停。仅当本次与 prior_returns.examples 或 prior_desktop_failure 中的'
                      '记录有相同根因和实际影响时，单独回复 {"repeat_of":历史记录的seq整数,"reason":"两次具体证据"}。'
                      '证据不足、仅命令或功能名称相同、新发现的另一故障都按正常简报处理。')
    if "run_budget" in packet:
        guide += "\nrun_budget 是发问前全项目共享的剩余调用和执行秒数，给后续复验留余量。"
    if reading.enabled:
        reading.sources["repair_evidence"] = source
        packet["incident"] = repair.locate_check(issue, details["recent"], "repair_evidence", source)
        guide += "\n确有必要才用 project_reference 查 repair_evidence 现场原文或确认资料（如 product、specification）。"
        if "read_check" in packet["incident"]:
            guide += repair.READ_HINT
    prefix = guide + "\n"
    prompt = prefix + dump(redact(packet))
    reading.selection = dict(action="rebrief", brief_strategy=brief_strategy.describe(strategy),
                             earlier_attempts=hints.get("earlier_attempts"),
                             parts={"guide": len(prefix), **{
        k: len(dump(redact(v))) for k, v in packet.items()
    }})
    # Do not count unrelated available documents as hypothetical savings.
    return prompt, reading.trace(reading.metadata(len(prompt), len(prompt))), repeat_candidates


def _draft(worker, details, issue, direction, docs):
    board, run = worker.board, worker.run
    reading = Reading(worker.cli).bind(board, run, worker.tid, pinned=docs)
    prompt, meta, repeat_candidates = _request(worker, details, issue, direction, reading)
    worker.guard()
    remaining = triage.workload(details.get("blackboard"), worker.tid)
    if not board.reserve(run, leave_calls=remaining.get("baseline_calls", 2)):
        return dict(text=""), "budget", None
    seq = worker.log("prompt", dict(role="steward", action="rebrief", text=prompt, **meta))
    worker.progress("主理人正在根据这次失败调整修复简报")
    started = board.begin(run)
    try:
        from . import sourcing

        info = board.info(run)
        with (reading.attached(seq),
              sourcing.session(board.store, worker.policy.get("job"), "repair", task=worker.tid, run=run),
              cli_node("task", run, worker.tid, project_id=worker.project,
                       steward_job=worker.policy.get("job"),
                       remaining=info["max_seconds"] - info["seconds"])):
            answer = worker.cli.run(prompt, mode="ask", progress=worker.progress)
    except (Blocked, CodeBuddyRecoveryRequired):
        raise
    except (AgentError, TimeoutError, OSError) as error:
        # An optional handoff is not an extra acceptance gate. Never retry
        # the same draft, mask a quota/auth boundary or consume operator input.
        if category(error) in ("login", "quota", "permission"):
            raise
        worker.log("brief_unavailable", dict(prompt=seq, reason=redact(str(error))[:360]))
        return dict(text=""), "unavailable", seq
    finally:
        board.charge(run, started)
    result = _interpret(answer, repeat_candidates=repeat_candidates)
    worker.log("reply", dict(role="steward", action="rebrief", prompt_seq=seq, **result))
    return result, "steward" if result["text"] else "empty", seq


def restore(worker, prior, row):
    """A pause can replace the outer error. Refer back to the actual diagnosis."""
    seq = prior.get("pending_diagnosis")
    if not seq or prior.get("verified"):
        return row
    events = worker.board.journal(worker.run, worker.tid, after=seq - 1, before=seq + 1, limit=1)
    if not events or events[0]["kind"] != "diagnosis":
        return row
    event = events[0]["body"]
    records = prior.get("last_results") if event.get("has_checks") else []
    return dict(row, problem=event["problem"], commit=event.get("commit"), strategy=event.get("strategy"),
                 checks=records, diagnosis=None, subtask_ids=event.get("subtask_ids"),
                 **({"verify_next": event["verify_next"]} if event.get("verify_next") else {}))


def prepare(worker, details, docs):
    issue = repair.incident(details)
    if not issue:
        return None
    latest = details["recent"][-1]
    if latest.get("subtask_ids") and worker.current and worker.current["id"] not in latest["subtask_ids"]:
        return None
    direction = _direction(worker)
    # Keep the full failure in the identity even if the excerpts look alike.
    failure = [(r.get("spec"), r.get("detail")) for r in latest.get("checks") or ()
               if r.get("status") not in (None, "passed")]
    key = digest(worker.stamp, worker.tid, {k: v for k, v in issue.items() if k not in ("check", "earlier")},
                 failure, latest.get("problem"), direction, details.get("review_feedback"),
                 repair.distinct_feedback(details), latest.get("verify_next"), brief_strategy.resolve(worker.policy))
    previous = (worker.board.get(worker.aid) or {}).get("repair_brief")
    if previous and previous["key"] == key:
        return dict(previous, reused=True)
    note, source, seq = dict(text=""), "evidence", None
    if direction["directed"]:
        # A coordinator has already reviewed this candidate. Give their actual
        # dispatch to the writer before considering another referral.
        source = "directed"
    elif (latest.get("verify_next") and latest.get("commit") and not direction["requests"]
          and not failure and not repair.distinct_feedback(details)
          and not any(r.get("verify_next") for r in details["recent"][:-1])):
        # A reviewer may identify the missing observation. This can save one
        # paraphrasing call, never the actual check, the writer or the next review.
        note, source = dict(text=latest["verify_next"]), "verification"
    elif getattr(worker.cli, "supports_repair_briefs", False) is True:
        note, source, seq = _draft(worker, details, issue, direction, docs)
        if direction != _direction(worker):
            # New directions will be read by the actual writer immediately.
            note, source = dict(text=""), "superseded"
    result = dict(key=key, source=source, seq=seq, issue=issue, **note)
    if source == "steward" and note.get("repeat_of"):
        reason = f"主理人确认与记录 #{note['repeat_of']} 为同一阻点，已停止自动返工。" + note["text"]
        worker.log("strategy", dict(summary=reason, source=source, brief_seq=seq, repeat_of=note["repeat_of"]))
        worker.guard()
        raise Blocked("closeout", reason)
    decision = {
        "verification": "已指出缺少的证据，保留候选先补测",
        "directed": "沿用主理人刚派发的处理办法",
        "budget": "为后续开发和验收留出额度，直接使用失败现场",
        "steward": "主理人请求协调" if note.get("coordinate") else "主理人已整理新的处理建议",
    }.get(source, "沿用现场证据，继续核实")
    worker.log("strategy", dict(summary=decision, source=source, brief_seq=seq, commit=latest.get("commit"),
                                proposal=repair.excerpt(note.get("text") or "", 420)))
    worker.record(repair_brief=result)
    worker.guard()
    return result
