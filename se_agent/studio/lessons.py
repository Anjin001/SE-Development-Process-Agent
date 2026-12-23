"""Evidence-backed, revocable advice. These records never authorize actions.

Only the workbench's own retest and the approved artifact can graduate a
repair. Free-form explanations supply context, never a pass/fail decision.
"""

from __future__ import annotations

import json
import math
import re
import time
from uuid import uuid4

from ..contracts import InvalidReference, InvalidState
from ..outcome.protocol import digest, dump, redact, stable_problem
from .retrieval import scores, terms

FIELDS = ("symptom", "cause", "when", "action", "avoid", "exception", "tags")
NOTE = "以下经验只供排查。先核实当前版本、适用条件与例外，尊重本轮需求和源码。不得凭经验跳过实测、降低要求或改变权限。"


def clean(value, size=440):
    if isinstance(value, list):
        value = "、".join(str(item) for item in value)
    if not isinstance(value, str):
        return ""
    text = redact(value)
    text = re.sub(r"(?i)\b(?:https?|ftp|ssh)://[^\s，。]+", "[地址]", text)
    text = re.sub(r"(?i)(?<!\w)(?:[a-z]:[\\/]|\\\\|/(?:home|Users|tmp|var|mnt)/)[^\s，。]+", "[路径]", text)
    text = re.sub(r"(?i)\b\S+?@\S+\.\S+|\b\d{1,3}(?:\.\d{1,3}){3}\b", "[地址]", text)
    text = re.sub(r"(?i)\b(?:cookie|passwd|authorization|credential|refresh_token|client_secret)\s*[:=]\s*\S+", "[已隐藏]", text)
    text = re.sub(r"(?<![\w.-])[-a-zA-Z0-9_+/=]{28,}(?![\w.-])", "[长标识]", text)
    text = re.sub(r"\x1b\[[\d;]*[a-zA-Z]", "", text)
    return " ".join(text.split())[:size]


def _proposal(value):
    if isinstance(value, str):
        value = {"action": value}
    if not isinstance(value, dict):
        return {}
    return {k: text for k in FIELDS if (text := clean(value.get(k), 180 if k == "tags" else 440))}


def _problem(record):
    detail = str(record.get("detail", "")).strip()
    return clean(record.get("hint") or (detail if len(detail) < 360 else detail[:130] + " … " + detail[-200:]))


def _check_signature(record):
    return digest(record.get("spec"))


def _workspace_change(before, after):
    """Link environment-only retests for review, never for automatic recall."""
    left, right = before.get("spec"), after.get("spec")
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    if left.get("workspace") == right.get("workspace"):
        return False
    return {k: v for k, v in left.items() if k != "workspace"} == {
        k: v for k, v in right.items() if k != "workspace"
    }


def _family(record):
    return digest(_check_signature(record), stable_problem(_problem(record)))


def _failed_method(data, change, seq):
    """Only link a strategy reported for the actual failing candidate."""
    if (not change or not data.get("commit_sha") or data["commit_sha"] != change.get("commit")
            or not data.get("check_id") or data.get("tool") != "workbench" or data.get("status") != "failed"):
        return None
    strategy = explanation(change.get("strategy"))
    if strategy:
        return dict(seq=seq, commit=data["commit_sha"][:10], tried=strategy[:180],
                    observed=_problem(data)[:160])


def earlier_methods(store, run, task, records, *, budget=800):
    """Find earlier failures of the same operation in the still-open episode.

    Do not infer causality from nearby messages, a later proposal or a
    different attempt. A successful replay closes that operation's history.
    """
    current = {_check_signature(r): r["check_id"] for r in records if isinstance(r, dict)
               and r.get("spec") and r.get("check_id") and r.get("status") == "failed"}
    if not current:
        return []
    with store._lock:
        rows = store.db.execute(
            "SELECT seq,attempt,kind,body FROM outcome_journal WHERE run=? AND task=? "
            "AND kind IN ('change','check','verified') ORDER BY seq DESC LIMIT 256", (run, task)
        ).fetchall()
    seen, pending, matches = set(), [], []
    for row in rows:
        if row["kind"] == "verified":
            break
        data = _mapping(row["body"])
        if row["kind"] == "change":
            for attempt, seq, failed, key in pending:
                if attempt == row["attempt"]:
                    item = _failed_method(failed, data, seq)
                    if item:
                        matches.append(dict(item, check=key))
            pending.clear()
            continue
        key = _check_signature(data)
        if key not in current or data.get("tool") != "workbench":
            continue
        if data.get("status") == "passed":
            del current[key]
        elif data.get("check_id") == current[key]:
            seen.add(key)
        elif key in seen and data.get("status") == "failed":
            pending.append((row["attempt"], row["seq"], data, current[key]))
    selected, unique = [], set()
    for item in matches:
        marker = (item["check"], item["tried"], item["observed"])
        size = len(dump(item))
        if marker not in unique and size <= budget:
            unique.add(marker)
            selected.append(item)
            budget -= size
    return selected


def _change(db, row, action, *, state=None, guidance=None):
    item = dict(row)
    version = item["version"] + 1
    now = time.time()
    if guidance is not None:
        item["guidance"] = dump(guidance)
    if state:
        item["state"] = state
    db.execute(
        "UPDATE studio_lessons SET state=?,guidance=?,version=?,updated=? WHERE id=?",
        (item["state"], item["guidance"], version, now, item["id"])
    )
    # A shared summary never silently inherits edits, withdrawals or disputes.
    db.execute("DELETE FROM studio_shared_lessons WHERE id=?", (item["id"],))
    db.execute("INSERT INTO studio_lesson_history VALUES(?,?,?,?,?)", (
        item["id"], version, action, dump(dict(state=item["state"], guidance=json.loads(item["guidance"]))), now
    ))


def _mapping(text):
    try:
        data = json.loads(text)
    except (TypeError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def explanation(value):
    """A short description for the reader. Keep the complete change in the journal."""
    if isinstance(value, str) and value.lstrip().startswith("{"):
        value = _mapping(value)
    if isinstance(value, dict):
        value = value.get("reason") or value.get("action") or value.get("summary")
    return clean(value) if isinstance(value, str) else ""


def step_repair(step, response, sha):
    """Pass only the repaired sibling's experience, never its verdict or transcript."""
    if not step.get("failed_checks") or not step.get("problem"):
        return None
    action = next((s for k in ("test_change", "strategy", "reason", "summary")
                   if (s := explanation(response.get(k)))), "")
    if not action:
        return None
    return dict(subtask=step["id"], commit=sha, symptom=clean(step["problem"], 1000)[-180:],
                action=action[:270], use="上一步自测后留下的线索。核对当前输入和原需求，保留有效断言，重新实测。")


def _headline(db, row, proof):
    """Use the same diagnosis as the incident panel, keeping raw output out of list titles."""
    if (row["version"] != 1 or proof.get("basis") != "change"
            or type(proof.get("failed_seq")) is not int or not 0 < proof["failed_seq"] < 2**63
            or not all(isinstance(proof.get(k), str) for k in ("run", "task", "failed_id"))):
        return ""
    failure = db.execute(
        "SELECT j.body FROM outcome_journal j JOIN runs r ON r.id=j.run "
        "WHERE j.seq=? AND j.kind='check' AND r.project_id=? AND j.run=? AND j.task=?",
        (proof["failed_seq"], row["project"], proof["run"], proof["task"])
    ).fetchone()
    if not failure:
        return ""
    data = _mapping(failure["body"])
    if data.get("check_id") != proof["failed_id"] or data.get("status") != "failed":
        return ""
    from .history import explain

    try:
        info = explain(data, data.get("detail"))
    except (AttributeError, IndexError, TypeError, ValueError):
        return ""
    expected = clean(info.get("expected"), 80)
    return clean(info["title"] + " · 预期 " + expected, 125) if expected else ""


def _display_advice(db, row, proof):
    """Old candidates may contain a clipped dict repr. Read the original rather than parsing it."""
    advice = _mapping(row["guidance"])
    action = advice.get("action")
    if (row["state"] != "candidate" or row["version"] != 1 or proof.get("basis") != "change"
            or not isinstance(action, str) or not action.startswith("{") or not proof.get("fix")
            or type(proof.get("change_seq")) is not int or not 0 < proof["change_seq"] < 2**63):
        return advice
    if not all(isinstance(proof.get(k), str) for k in ("run", "task")):
        return advice
    events = db.execute(
        "SELECT j.seq,j.attempt,j.kind,j.body FROM outcome_journal j JOIN runs r ON r.id=j.run "
        "WHERE r.project_id=? AND j.run=? AND j.task=? AND j.seq>=? ORDER BY j.seq LIMIT 2",
        (row["project"], proof["run"], proof["task"], proof["change_seq"])
    ).fetchall()
    if (len(events) != 2 or events[0]["seq"] != proof["change_seq"] or events[0]["kind"] != "change"
            or events[1]["kind"] != "test_change" or events[0]["attempt"] != events[1]["attempt"]):
        return advice
    change, revision = (_mapping(e["body"]) for e in events)
    if (change.get("commit") != proof["fix"] or revision.get("commit") != proof["fix"]
            or clean(change.get("strategy")) != action):
        return advice
    reason = explanation(revision.get("reason"))
    return dict(advice, action=reason) if reason else advice


def _trusted(db, row):
    evidence = _mapping(row["evidence"])
    if not evidence.get("commit") or not evidence.get("run") or not evidence.get("task"):
        return False
    return bool(db.execute(
        "SELECT 1 FROM artifacts a JOIN attempts t ON t.id=a.attempt_id "
        "JOIN runs r ON r.id=a.run_id WHERE a.attempt_id=? AND a.status='approved' "
        "AND t.state='succeeded' AND r.project_id=? AND a.commit_sha=?",
        (row["source_attempt"], row["project"], evidence["commit"])
    ).fetchone())


def _insert(db, project, attempt, failure, advice, evidence, tested):
    family = _family(failure)
    key = digest(project, attempt, evidence["failed_seq"], evidence["passed_seq"])
    # An older release may have chosen a different approved retest for this
    # failure. Rebuilding must preserve the original record and any edits.
    for old in db.execute("SELECT id,evidence FROM studio_lessons WHERE project=? AND source_attempt=?",
                          (project, attempt)):
        earlier = _mapping(old["evidence"])
        if old["id"] == key or (earlier.get("failed_seq") == evidence["failed_seq"]
                                and earlier.get("failed_id") == evidence["failed_id"]):
            return 0
    state = "active" if evidence["comparable"] and evidence["basis"] == "agent" else "candidate"
    siblings = db.execute(
        "SELECT * FROM studio_lessons WHERE project=? AND family=? AND state IN ('active','conflict','disabled')",
        (project, family)
    ).fetchall()
    if state == "active":
        for row in siblings:
            if row["state"] == "disabled":
                # A new replay cannot undo a user's decision to stop a suggestion.
                state = "candidate"
                continue
            other = json.loads(row["guidance"])
            if not _trusted(db, row):
                continue
            if row["state"] == "active" and (
                other.get("action") == advice.get("action") and other.get("exception") == advice.get("exception")
            ):
                # Re-checks refresh age without invalidating a hand-edited explanation.
                db.execute("UPDATE studio_lessons SET tested=max(tested,?) WHERE id=?", (tested, row["id"]))
                return 0
            if row["state"] == "active":
                _change(db, row, "遇到不同解决方案", state="conflict")
            state = "conflict"
    now = time.time()
    db.execute(
        "INSERT INTO studio_lessons VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (key, project, family, 1, state, dump(advice), dump(evidence), attempt, now, now, tested)
    )
    db.execute("INSERT INTO studio_lesson_history VALUES(?,?,?,?,?)", (
        key, 1, "实测复盘", dump(dict(state=state, guidance=advice)), now
    ))
    return 1


def observations(proofs, specs):
    """Only pair a failed probe with a later success from this invocation.
    Do not infer ordering from random filenames, overlapping commands or prose.
    """
    from ..outcome.replay import operation

    if not proofs:
        return []
    matches = {}
    for p in proofs:
        if (isinstance(p, dict) and isinstance(p.get("operation"), str) and isinstance(p.get("check_id"), str)
                and p.get("status") in ("failed", "passed")
                and isinstance(p.get("started"), (float, int)) and isinstance(p.get("finished"), (float, int))
                and p["finished"] >= p["started"]):
            matches.setdefault(p["operation"], []).append(p)
    found = []
    for spec in specs:
        if spec.get("kind") not in ("test", "entry", "browser"):
            continue
        records = matches.pop(operation(spec), [])
        if len(records) < 2:
            continue
        success = max(records, key=lambda p: p["finished"])
        failures = [p for p in records if p["status"] == "failed"]
        if not failures or success["status"] != "passed":
            continue
        last = max(failures, key=lambda p: p["finished"])
        if (last["finished"] >= success["started"] or last["check_id"] == success["check_id"]
                or not _problem(last)):
            continue
        found.append(dict(signature=digest(spec), problem=_problem(last),
                          failed=last["check_id"], recovered=success["check_id"],
                          ended=last["finished"], retried=success["started"]))
    return found


def learn(db, run, task, attempt):
    """Match failed operations to receipts actually approved on this commit."""
    item = db.execute(
        "SELECT r.project_id, r.plan_version, a.commit_sha, o.data, p.title, p.phase, l.spec_version "
        "FROM runs r JOIN artifacts a ON a.run_id=r.id JOIN attempts t ON t.id=a.attempt_id "
        "JOIN outcome_attempts o ON o.attempt=t.id JOIN plans l ON l.project_id=r.project_id "
        "AND l.id=r.plan_id AND l.version=r.plan_version JOIN plan_tasks p ON p.project_id=r.project_id "
        "AND p.plan_id=r.plan_id AND p.plan_version=r.plan_version AND p.id=a.task_id "
        "WHERE r.id=? AND a.task_id=? AND a.attempt_id=? AND t.state='succeeded' AND a.status='approved'",
        (run, task, attempt)
    ).fetchone()
    if not item:
        return 0
    final = json.loads(item["data"])
    commit = item["commit_sha"]
    if not commit or final.get("verified") != commit:
        return 0
    valid = {r["check_id"]: _check_signature(r) for r in final.get("verified_checks") or []
             if r.get("tool") == "workbench" and r.get("check_id") and r.get("spec")
             and r.get("status") == "passed" and r.get("commit_sha") == commit}
    if not valid:
        return 0
    reviewed = set(valid.values())
    approved = db.execute(
        "SELECT seq FROM outcome_journal WHERE run=? AND task=? AND attempt=? AND kind='verified' "
        "AND json_extract(body,'$.commit')=? ORDER BY seq DESC LIMIT 1", (run, task, attempt, commit)
    ).fetchone()
    if not approved:
        return 0
    since = db.execute(
        "SELECT coalesce(max(seq),0) FROM outcome_journal WHERE run=? AND task=? AND kind='verified' AND seq<?",
        (run, task, approved[0])
    ).fetchone()[0]
    rows = db.execute(
        "SELECT seq,attempt,kind,body,created FROM outcome_journal WHERE run=? AND task=? AND seq>? AND seq<? "
        "AND kind IN ('check','change','diagnosis','test_change') ORDER BY seq",
        (run, task, since, approved[0])
    )
    pending, history, attempts, count = {}, {}, {}, 0
    change = None
    for row in rows:
        kind, data = row["kind"], json.loads(row["body"])
        if kind == "change":
            change = {**data, "seq": row["seq"], "attempt": row["attempt"]}
            for probe in change.get("trials") or []:
                if (not isinstance(probe, dict) or
                        not all(isinstance(probe.get(k), str) for k in ("signature", "failed", "recovered", "problem"))):
                    continue
                key = probe["signature"]
                # A versioned failure always has priority over a local probe.
                pending.setdefault(key, dict(key=key, seq=row["seq"], attempt=row["attempt"], trial=probe,
                                             tried=[], alternatives=set()))
            continue
        if kind == "diagnosis":
            strategy = clean(data.get("strategy"), 220)
            if strategy:
                for pos in pending.values():
                    if strategy not in pos["tried"]:
                        pos["tried"].append(strategy)
            continue
        if kind == "test_change":
            for pos in pending.values():
                if any(digest(s) == pos["key"] for s in data.get("previous") or []):
                    pos["alternatives"] = {digest(s) for s in data.get("replacement") or []}
                    pos["reason"] = clean(data.get("reason"))
            continue
        if (not data.get("spec") or data.get("tool") != "workbench" or not data.get("check_id")
                or data.get("kind") in ("inspect", "setup")):
            continue
        signature = _check_signature(data)
        if data.get("status") == "failed" and data.get("commit_sha") and _problem(data):
            tried = history.setdefault(signature, [])
            failed_methods = attempts.setdefault(signature, [])
            if change and change["attempt"] == row["attempt"]:
                method = _failed_method(data, change, row["seq"])
                if method:
                    failed_methods.append(method)
            pending[signature] = dict(key=signature, failed=data, seq=row["seq"], attempt=row["attempt"],
                                      tried=tried, methods=failed_methods, alternatives=set())
            continue
        if data.get("status") == "passed":
            attempts.pop(signature, None)
        if data.get("status") != "passed" or not change or change.get("commit") != data.get("commit_sha"):
            continue
        for key, pos in list(pending.items()):
            if change["seq"] < pos["seq"]:
                continue
            if key != signature:
                # A replacement batch can include unrelated probes and the
                # original check. Prefer the latter regardless of output order.
                if key in reviewed:
                    continue
                if signature not in pos["alternatives"] and not _workspace_change(pos.get("failed", {}), data):
                    continue
            trial = pos.get("trial")
            if trial:
                # This exact operation must also pass on the frozen candidate
                # from the same turn. A subsequent fix is a different event.
                if key != signature or ("first" not in pos and change["seq"] != pos["seq"]):
                    continue
                before = dict(spec=data["spec"], detail=trial["problem"], check_id=trial["failed"],
                              commit_sha=None, kind=data["kind"])
            else:
                before = pos["failed"]
            if before["check_id"] == data["check_id"]:
                continue
            first, first_pass, fix = pos.setdefault("first", (row["seq"], data, change))
            if (data.get("commit_sha") != commit or row["attempt"] != attempt
                    or valid.get(data["check_id"]) != signature):
                continue
            different = (
                key != signature or pos.get("reason") or
                _check_signature(first_pass) != key or
                any((before.get(k) or {}) != (receipt.get(k) or {})
                    for k in ("test_inputs", "runtime_inputs") for receipt in (first_pass, data))
            )
            changed = before["commit_sha"] not in (commit, first_pass.get("commit_sha"))
            comparable = bool(not trial and changed and not different)
            proposal = _proposal(fix.get("lesson"))
            action = (proposal.get("action") or explanation(fix.get("strategy"))
                      or explanation(fix.get("summary")))
            if not action:
                continue
            symptom = _problem(before)
            guidance = dict(
                symptom=proposal.get("symptom") or symptom, action=action,
                when=proposal.get("when") or clean(item["title"]), exception=proposal.get("exception", ""),
                avoid=proposal.get("avoid", ""), tags=proposal.get("tags", "")
            )
            if proposal.get("cause"):
                guidance["cause"] = proposal["cause"]
            evidence = dict(
                run=run, task=task, attempt=attempt, phase=item["phase"], commit=commit,
                spec=item["spec_version"], plan=item["plan_version"], failed_seq=pos["seq"], failed=symptom,
                failed_attempt=pos["attempt"], original=before["commit_sha"], failed_id=before["check_id"],
                passed_id=data["check_id"], passed_seq=row["seq"], change_seq=fix["seq"], verified_seq=approved[0],
                first_seq=first, fix=fix["commit"],
                comparable=comparable, signature=key, kind=before["kind"], tried=pos["tried"][-4:],
                note=("同一检查已转为通过，尚无专门的修复解释" if comparable and not proposal.get("action") else
                      "原检查在新提交通过并获独立复核" if comparable else
                      "验证方式或测试输入发生变化，需要核对覆盖范围" if different else
                      "同一提交重复运行后通过，修复原因尚未证实"),
                basis="agent" if proposal.get("action") else "change", reason=pos.get("reason", "")
            )
            if pos.get("methods"):
                evidence["failed_methods"] = pos["methods"][-4:]
            if _workspace_change(before, data):
                evidence["note"] = "同一检查更换了工作区模式后通过，需核实数据是否沿用。仅供复盘，不自动推荐。"
            if trial:
                evidence.update(basis="trial", trial=trial,
                                note="同次对话内的调试先失败后通过，提交后也已复测。最初失败未冻结版本，仅供复盘，不自动推荐。")
            count += _insert(db, item["project_id"], attempt, before, guidance, evidence, row["created"])
            del pending[key]
    return count


def _age(row):
    return max(0, (time.time() - row["tested"]) / 86400)


def _status(db, row):
    if row["state"] != "active":
        return row["state"]
    if not _trusted(db, row):
        return "superseded"
    # Keep history available instead of making stale guidance executable.
    if _age(row) > 180:
        return "stale"
    return "active"


def _shared_opt_in(db, project):
    value = db.execute("SELECT shared FROM studio_lesson_preferences WHERE project=?", (project,)).fetchone()
    return bool(value and value[0])


def _published(db, project):
    if not _shared_opt_in(db, project):
        return
    rows = db.execute(
        "SELECT l.*,p.token,p.guidance AS published FROM studio_shared_lessons p "
        "JOIN studio_lessons l ON p.id=l.id AND p.version=l.version WHERE l.state='active' "
        "AND l.project<>? AND NOT EXISTS (SELECT 1 FROM studio_lesson_skips WHERE project=? AND token=p.token)",
        (project, project)
    )
    for row in rows:
        public = _mapping(row["published"])
        if _status(db, row) == "active" and public.get("action") and all(isinstance(v, str) for v in public.values()):
            yield dict(id=row["token"], origin="shared", version=row["version"], state="active",
                       guidance=public)


def incident_index(db, project):
    """Recall a previous symptom without endorsing an unverified fix.

    This private index contains no proposed actions. It cannot be published
    and does not count as a recommendation in the lesson effectiveness stats.
    """
    rows = db.execute(
        "SELECT * FROM studio_lessons WHERE project=? AND state='candidate' "
        "ORDER BY tested DESC LIMIT 80", (project,)
    )
    seen = set()
    for row in rows:
        if row["family"] in seen or _age(row) > 180 or not _trusted(db, row):
            continue
        proof = _mapping(row["evidence"])
        symptom = clean(proof.get("failed"), 235)
        if not symptom or not proof.get("failed_seq"):
            continue
        inactive = db.execute("SELECT 1 FROM studio_lessons WHERE project=? AND family=? AND "
                              "state IN ('disabled','conflict','active')", (project, row["family"])).fetchone()
        if inactive:
            continue
        seen.add(row["family"])
        yield dict(observation=symptom, reason=clean(proof.get("note"), 128), run=proof["run"],
                   task=proof["task"], seq=proof["failed_seq"], lesson=row["id"], commit=proof.get("original"))


def _pool(db, project):
    for row in db.execute("SELECT * FROM studio_lessons WHERE project=? AND state='active'", (project,)):
        if _status(db, row) != "active":
            continue
        guidance = _mapping(row["guidance"])
        if not guidance.get("action") or not all(isinstance(v, str) for v in guidance.values()):
            continue
        yield dict(id=row["id"], version=row["version"], guidance=guidance,
                   origin="private", age=_age(row), evidence=_mapping(row["evidence"]), family=row["family"])
    yield from _published(db, project)


def current_faults(records):
    """Use only unresolved observations as retrieval hints. Never change the evidence log."""
    resolved = set()
    open_faults = []
    for row in reversed(list(records or [])):
        if not isinstance(row, dict) or not row.get("spec"):
            continue
        key = _check_signature(row)
        if (row.get("status") == "passed" and row.get("tool") == "workbench"
                and row.get("exit_code") == 0 and row.get("check_id") and row.get("commit_sha")):
            resolved.add(key)
        elif row.get("status") == "failed" and key not in resolved:
            open_faults.append(row)
    return open_faults[::-1]


def signals(records):
    """Keep only local hashes. A different failure of the same command is not a recurrence."""
    return sorted({_family(row) for row in current_faults(records) if _problem(row)})


def recall(store, run, task, topic, *, failed=None, budget=1500):
    """Retrieve only when the current question, task or real fault has relevant evidence."""
    with store._lock:
        db = store.db
        project = db.execute("SELECT project_id FROM runs WHERE id=?", (run,)).fetchone()[0]
        pool = list(_pool(db, project))
        if not pool:
            return []
        # Avoid looping on a suggestion that did not prevent the same fault.
        prior = {
            (r["id"], r["version"]) for r in db.execute(
                "SELECT u.id,u.version FROM studio_lesson_uses u JOIN outcome_journal j ON j.seq=u.seq "
                "WHERE j.run=? AND j.task=? AND u.outcome='recurred'", (run, task)
            )
        }
        # Only this project's observations about this particular revision.
        # A shared opt-in never exposes another project's history.
        recurrence = {
            (row["id"], row["version"]): row["n"] for row in db.execute(
                "SELECT u.id,u.version,COUNT(*) AS n FROM studio_lesson_uses u "
                "JOIN outcome_journal j ON j.seq=u.seq JOIN runs r ON j.run=r.id "
                "WHERE r.project_id=? AND u.outcome='recurred' GROUP BY u.id,u.version", (project,)
            )
        }
    failed = current_faults(failed)
    failures = set(signals(failed))
    fault = " ".join(_problem(r) for r in (failed or []) if isinstance(r, dict) and r.get("status") == "failed")
    query = (fault + " " + topic).strip()
    documents = [" ".join(r["guidance"].get(k, "") for k in ("when", "symptom", "cause", "tags", "action")) for r in pool]
    ranked = []
    for item, doc, (match, related, bridge) in zip(pool, documents, scores(query, documents)):
        if (item["id"], item["version"]) in prior:
            continue
        evidence = item.get("evidence", {})
        same = item.get("family") in failures
        overlap = sorted(terms(query) & terms(doc), key=lambda t: (-len(t), t))
        relevance = (match + 0.22 * related) * math.exp(-item.get("age", 0) / 160)
        if not same and (relevance < 0.07 or (len(overlap) < 2 and not any(len(t) >= 4 for t in overlap)
                                              and not (bridge and related > 0.4))):
            continue
        if same:
            why = "本次失败与历史记录的检查和问题一致"
        elif match:
            why = "当前问题与经验都提到" + "、".join(overlap[:3])
        else:
            why = "项目内关联表达" + "、".join(bridge)
        payload = dict(id=item["id"], version=item["version"], origin=item["origin"],
                       reason=why, match="same_fault" if same else "clue", **item["guidance"])
        count = recurrence.get((item["id"], item["version"]), 0)
        if count:
            payload["caution"] = f"本项目收到此版建议后有 {count} 次记录仍出现同类故障。先核对适用条件。"
            relevance /= 1 + math.log1p(count)
        if evidence and evidence.get("passed_seq"):
            payload["source"] = dict(run=evidence["run"], task=evidence["task"], commit=str(evidence["commit"])[:10],
                                     check=evidence["passed_seq"])
        if same and not payload.get("avoid") and evidence.get("failed_methods"):
            past = list(dict.fromkeys(m["tried"] for m in evidence["failed_methods"]
                                      if isinstance(m, dict) and m.get("tried") and m.get("tried") != payload["action"]))
            if past:
                payload["previously_failed"] = past[-2:]
        ranked.append((relevance + int(same), payload))
    chosen, seen = [], set()
    for _, item in sorted(ranked, key=lambda x: -x[0]):
        identity = tuple(item.get(k) for k in FIELDS)
        if identity in seen:
            continue
        if len(dump(item)) > budget and not chosen:
            # Never cut off the action's preconditions, exception or counterexample.
            item = {k: v for k, v in item.items() if k not in ("tags", "previously_failed", "cause", "symptom")}
        size = len(dump(item))
        if size <= budget:
            chosen.append(item)
            seen.add(identity)
            budget -= size
    return chosen


def track(db, seq, data):
    for item in data.get("recalled", []):
        db.execute("INSERT OR IGNORE INTO studio_lesson_uses(seq,id,version,reason) VALUES(?,?,?,?)",
                   (seq, item["id"], item["version"], item["reason"]))


def observed(db, run, task, attempt, record):
    if record.get("status") != "failed" or not record.get("spec"):
        return
    family = _family(record)
    # Private lessons have a local originating failure. Shared suggestions only
    # have an opaque token. Compare them to symptoms in this project's prompt,
    # without reading the publishing project's evidence or identifying it.
    db.execute(
        "UPDATE studio_lesson_uses AS u SET outcome='recurred' WHERE outcome='presented' AND EXISTS ("
        "SELECT 1 FROM outcome_journal j LEFT JOIN studio_lessons l ON l.id=u.id "
        "WHERE j.seq=u.seq AND j.run=? AND j.task=? AND j.attempt=? "
        "AND (l.family=? OR (l.id IS NULL AND ? IN "
        "(SELECT value FROM json_each(j.body, '$.lesson_signals')))))",
        (run, task, attempt, family, family)
    )


def settle(store, db, run, task, attempt, passed):
    # Memory is optional. A corrupt historical record cannot roll back an approved artifact.
    try:
        with store.tx():
            db.execute(
                "UPDATE studio_lesson_uses SET outcome=? WHERE outcome='presented' AND seq IN "
                "(SELECT seq FROM outcome_journal WHERE run=? AND task=? AND attempt=?)",
                ("approved" if passed else "interrupted", run, task, attempt)
            )
            if passed:
                learn(db, run, task, attempt)
    except Exception as exc:
        from logging import getLogger

        getLogger(__name__).warning("Skipped project retrospective for %s/%s (%s)", run, task, type(exc).__name__)


def _stats(db, key):
    return dict(db.execute("SELECT outcome,count(*) FROM studio_lesson_uses WHERE id=? GROUP BY outcome", (key,)))


def _revision_stats(db, project, row):
    """A later approval is correlation, not evidence that the advice was used."""
    return dict(db.execute(
        "SELECT u.outcome,COUNT(*) FROM studio_lesson_uses u JOIN outcome_journal j ON j.seq=u.seq "
        "JOIN runs r ON r.id=j.run WHERE r.project_id=? AND u.id=? AND u.version=? GROUP BY u.outcome",
        (project, row["id"], row["version"]),
    ))


def _exceptions(db, project, row):
    """Report only subsequent, independently observed repetitions in this project."""
    events = db.execute(
        "SELECT DISTINCT c.seq,c.run,c.task,c.body,u.version FROM studio_lesson_uses u "
        "JOIN outcome_journal j ON u.seq=j.seq JOIN runs r ON r.id=j.run "
        "JOIN outcome_journal c ON c.run=j.run AND c.task=j.task AND c.attempt=j.attempt AND c.seq>j.seq "
        "WHERE r.project_id=? AND u.id=? AND u.outcome='recurred' AND c.kind='check' "
        "AND json_extract(c.body,'$.status')='failed' "
        "AND NOT EXISTS (SELECT 1 FROM studio_lesson_uses n JOIN outcome_journal h ON h.seq=n.seq "
        "WHERE n.id=u.id AND n.seq>j.seq AND n.seq<c.seq AND h.run=j.run AND h.task=j.task "
        "AND h.attempt=j.attempt) ORDER BY c.seq DESC",
        (project, row["id"]),
    )
    results = []
    for seq, run, task, body, version in events:
        record = json.loads(body)
        if record.get("spec") and _family(record) == row["family"]:
            results.append(dict(seq=seq, run=run, task=task, version=version, commit=record.get("commit_sha"),
                                check=record.get("check_id"), problem=_problem(record)))
            if len(results) == 12:
                break
    return results


def listing(store, project, *, include_shared=True):
    with store._lock:
        db = store.db
        rows = []
        for row in db.execute("SELECT * FROM studio_lessons WHERE project=? ORDER BY updated DESC", (project,)):
            published = db.execute("SELECT guidance FROM studio_shared_lessons WHERE id=?", (row["id"],)).fetchone()
            proof = _mapping(row["evidence"])
            rows.append(dict(
                id=row["id"], origin="private", version=row["version"], state=_status(db, row),
                guidance=_display_advice(db, row, proof), evidence=proof, headline=_headline(db, row, proof),
                updated=row["updated"], tested=row["tested"], stats=_stats(db, row["id"]),
                  current_stats=_revision_stats(db, project, row),
                published=_mapping(published[0]) if published else None
            ))
        if include_shared:
            rows.extend(_published(db, project))
        return dict(lessons=rows, shared=_shared_opt_in(db, project))


def detail(store, project, key):
    with store._lock:
        db = store.db
        row = db.execute("SELECT * FROM studio_lessons WHERE project=? AND id=?", (project, key)).fetchone()
        if not row:
            raise InvalidReference("当前项目中没有这条经验。")
        proof = _mapping(row["evidence"])
        history = [dict(version=h["version"], action=h["action"], created=h["created"], **json.loads(h["data"]))
                   for h in db.execute("SELECT * FROM studio_lesson_history WHERE id=? ORDER BY version DESC", (key,))]
        sources = []
        for s in ("failed_seq", "change_seq", "first_seq", "passed_seq", "verified_seq"):
            if not proof.get(s) or any(v["seq"] == proof[s] for v in sources):
                continue
            event = db.execute(
                "SELECT kind,body,created FROM outcome_journal WHERE run=? AND task=? AND seq=?",
                (proof["run"], proof["task"], proof[s])
            ).fetchone()
            if event:
                raw = json.loads(event["body"])
                sources.append(dict(seq=proof[s], kind=event["kind"], created=event["created"], data={
                    k: v for k, v in raw.items() if k in
                    ("spec", "detail", "hint", "check_id", "status", "summary", "files", "commit_sha", "commit", "strategy")
                }))
        uses = [dict(r) for r in db.execute(
            "SELECT u.seq,u.version,u.reason,u.outcome,j.run,j.task,j.created FROM studio_lesson_uses u "
            "JOIN outcome_journal j ON u.seq=j.seq JOIN runs r ON r.id=j.run WHERE u.id=? AND r.project_id=? "
            "ORDER BY u.seq DESC LIMIT 60", (key, project)
        )]
        return redact(dict(history=history, sources=sources, uses=uses,
                           counterexamples=_exceptions(db, project, row)))


def manage(store, project, body):
    command, key = body.get("operation"), body.get("id")
    with store.tx() as db:
        if command == "shared":
            if type(body.get("enabled")) is not bool:
                raise InvalidReference("请选择是否接收共享经验。")
            db.execute("INSERT OR REPLACE INTO studio_lesson_preferences VALUES(?,?)", (project, body["enabled"]))
        elif command == "rebuild":
            added = 0
            for record in db.execute(
                "SELECT DISTINCT a.run_id,a.task_id,a.attempt_id FROM artifacts a JOIN runs r ON r.id=a.run_id "
                "WHERE r.project_id=? AND a.status='approved' AND a.attempt_id IS NOT NULL ORDER BY a.created_at", (project,)
            ).fetchall():
                added += learn(db, *record)
            return dict(added=added)
        elif command == "dismiss":
            if not any(item["id"] == key for item in _published(db, project)):
                raise InvalidReference("共享摘要已失效。")
            db.execute("INSERT OR IGNORE INTO studio_lesson_skips VALUES(?,?)", (project, key))
        else:
            row = db.execute("SELECT * FROM studio_lessons WHERE project=? AND id=?", (project, key)).fetchone()
            if not row or body.get("version") != row["version"]:
                raise InvalidState("经验已更新，请刷新后再操作。")
            proof = _mapping(row["evidence"])
            if command == "disable":
                _change(db, row, "停止推荐", state="disabled")
            elif command in ("enable", "choose"):
                if not proof.get("comparable") or not _trusted(db, row) or _age(row) > 180:
                    raise InvalidState("缺少仍然有效的同条件复验证据，保留为历史记录。")
                if proof.get("basis") != "agent" and not db.execute(
                    "SELECT 1 FROM studio_lesson_history WHERE id=? AND action='人工纠正'", (key,)
                ).fetchone():
                    raise InvalidState("请先补充具体的修复办法，避免把通用的交付摘要当成经验。")
                siblings = db.execute(
                    "SELECT * FROM studio_lessons WHERE project=? AND family=? AND id<>? AND state IN ('active','conflict')",
                    (project, row["family"], key)
                ).fetchall()
                if siblings and command != "choose":
                    raise InvalidState("同一问题还有其他建议，请选择要保留的做法。")
                for sibling in siblings:
                    _change(db, sibling, "同一问题已选择其他做法", state="disabled")
                _change(db, row, "选用此建议", state="active")
            elif command in ("edit", "publish"):
                guidance = _proposal(body.get("guidance"))
                if not all(guidance.get(k) for k in ("when", "symptom", "action")):
                    raise InvalidReference("请说明适用情况、问题和处理办法。")
                if command == "edit":
                    _change(db, row, "人工纠正", guidance=guidance)
                else:
                    if _status(db, row) != "active":
                        raise InvalidState("只能共享已复验且有效的经验。")
                    if (body.get("sanitized") is not True
                            or not isinstance(body.get("guidance"), dict)
                            or not all(isinstance(v, str) for v in body["guidance"].values())):
                        raise InvalidReference("请只共享已脱敏的文本。")
                    if any(
                        val != body["guidance"].get(k, "").strip() or "[已隐藏]" in val or "[长标识]" in val
                        for k, val in guidance.items()
                    ):
                        raise InvalidReference("共享只接受重新撰写且确认脱敏的摘要，请移除身份、路径、地址和凭据。")
                    if guidance == json.loads(row["guidance"]):
                        raise InvalidReference("请单独撰写通用摘要，不直接复制项目经验。")
                    db.execute("INSERT OR REPLACE INTO studio_shared_lessons VALUES(?,?,?,?,?)",
                               (uuid4().hex, key, row["version"], dump(guidance), time.time()))
            elif command == "unpublish":
                db.execute("DELETE FROM studio_shared_lessons WHERE id=?", (key,))
            else:
                raise InvalidReference("无法识别的经验操作。")
    return dict(ok=True)
