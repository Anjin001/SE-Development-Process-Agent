"""Run-scoped issue inbox and forward-only amendments to the boundary contract."""
import json
import re

from .contracts import InvalidReference, InvalidState, VersionConflict


def _text(value, label, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise InvalidReference(f"请填写{label}（最多 {limit} 字）。")
    return value.strip()


# Only a deliberately small, data-only snapshot goes to the native builder.
# Secret-looking fields are omitted rather than truncated into the prompt.
_ROLE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
_PRIVATE_TEXT = re.compile(
    r"(?i)(?:\bbearer\s+\S{8,}|\b(?:api[_ -]?key|access[_ -]?token|password|passwd|"
    r"client[_ -]?secret|authorization)\s*[:=]\s*\S|(?:密码|密钥|访问令牌)\s*[:：=]\s*\S|"
    r"\b(?:sk-|ghp_|github_pat_)[A-Za-z0-9_-]{12,}|-----BEGIN [^-\n]{0,40}PRIVATE KEY-----)"
)


def _role_text(value, limit):
    if not isinstance(value, str) or not value.strip() or _PRIVATE_TEXT.search(value):
        return None
    if any(ord(char) < 32 and char not in "\r\n\t" for char in value):
        return None
    try:
        return value if len(value.encode("utf-8")) <= limit else None
    except UnicodeError:
        return None


def _role_id(value):
    return isinstance(value, str) and _ROLE_ID.fullmatch(value) is not None


def native_role_context(scope, task, coordination, approved_inputs):
    """Versioned communication facts only; never paths, tools or permissions."""
    amendments = []
    published = coordination["contract_amendments"]
    for item in published[-3:]:
        if (item.get("outcome") != "amend" or task["id"] not in item.get("audience", [])
                or type(item.get("version")) is not int or type(item.get("issue_id")) is not int):
            continue
        clause = _role_text(item.get("clause"), 2048)
        amendments.append({"version":item["version"], "issue_id":item["issue_id"],
                           **({"clause":clause} if clause is not None else {"clause_unavailable":True})})
    artifacts = []
    for item in approved_inputs:
        owner, output, version = (item.get(k) for k in ("task_id", "output_id", "version"))
        if (item.get("status") != "approved" or owner not in task["depends_on"] or not _role_id(owner)
                or not _role_id(output) or type(version) is not int or version < 1
                or item.get("kind") not in ("text", "git_commit")):
            continue
        ref = {"task_id":owner, "output_id":output, "version":version, "kind":item["kind"]}
        if item["kind"] == "git_commit":
            sha = item.get("commit_sha")
            if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", sha):
                continue
            ref["commit_sha"] = sha
        artifacts.append(ref)
        if len(artifacts) == 12:
            break
    notes = coordination.get("native_direct_notes", [])
    if not (notes or amendments or artifacts):
        return None
    return {"scope":scope, "direct_notes":notes, "published_interface_amendments":amendments,
            "omitted_amendment_count":len(published) - len(amendments),
            "approved_upstream_artifacts":artifacts}


def failed_test_cases(evidence):
    """Stable IDs for actual failing checks, independent of traceback line numbers."""
    matches = re.findall(r"(?m)^(?:FAIL|ERROR): ([^\n]+)|^(?:FAILED|ERROR) ([^\s]+::[^\s]+)",
                         evidence.replace("\\n","\n"))
    return tuple(sorted({unittest_case.strip() or pytest_case for unittest_case,pytest_case in matches}))


def failure_key(evidence):
    cases = failed_test_cases(evidence)
    if cases:
        return cases
    return " ".join(re.sub(r"(?<=line )\d+", "#", evidence).split())


class Arbitration:
    def __init__(self, store):
        self.store = store

    def read(self, run_id):
        issues, amendments, messages = {}, [], []
        for row in self.store.db.execute(
            "SELECT seq,type,payload,created_at FROM events WHERE run_id=?"
            " AND type IN ('contract.issue','contract.decision','room.message') ORDER BY seq", (run_id,)
        ):
            payload = json.loads(row["payload"])
            if row["type"] == "contract.issue":
                issues[row["seq"]] = {**payload, "id": row["seq"], "created_at": row["created_at"]}
            elif row["type"] == "contract.decision":
                payload["seq"] = row["seq"]
                issues[payload["issue_id"]]["decision"] = payload
                if payload["outcome"] == "amend":
                    amendments.append(payload)
            else:
                messages.append({**payload, "id":row["seq"], "created_at":row["created_at"]})
        return {"version": 1 + len(amendments), "issues": list(issues.values()),
                "amendments": amendments, "messages": messages}

    def report(self, run_id, body, *, actor="你", deduplicate=False):
        with self.store.tx() as db:
            _, tasks = self.store._task_map(db, run_id)
            source, owner = body.get("source"), body.get("owner") or None
            if not isinstance(source, str) or source not in tasks:
                raise InvalidReference("选择发现问题的节点。")
            if owner is not None and (not isinstance(owner, str) or owner == source or owner not in tasks):
                raise InvalidReference("请选择其他责任节点。")
            attempt = body.get("attempt_id")
            if attempt and not db.execute(
                "SELECT 1 FROM attempts WHERE run_id=? AND task_id=? AND id=?", (run_id,source,attempt)
            ).fetchone():
                raise InvalidReference("证据不属于本节点。")
            evidence = _text(body.get("evidence"),"问题和证据",3000)
            current = self.read(run_id)
            if deduplicate and any(issue.get("attempt_id") == attempt and issue["source"] == source
                                   for issue in current["issues"]):
                return current
            self.store._emit(db,run_id,"contract.issue",task_id=source,attempt_id=attempt,payload={
                "source":source, "owner":owner, "evidence":evidence, "attempt_id":attempt, "author":actor,
            })
            self.store._bump(db,run_id)
            return self.read(run_id)

    def message(self, run_id, body, *, author="你", reply_to=None):
        message = _text(body.get("message"),"消息",3000)
        with self.store.tx() as db:
            _, tasks = self.store._task_map(db,run_id)
            recipient = body.get("recipient") or "team"
            if not isinstance(recipient,str) or (recipient not in ("team","arbiter") and recipient not in tasks):
                raise InvalidReference("找不到消息接收人。")
            issue_id = body.get("issue_id")
            if issue_id is not None and (recipient != "arbiter" or type(issue_id) is not int or not db.execute(
                    "SELECT 1 FROM events WHERE run_id=? AND seq=? AND type='contract.issue'",
                    (run_id, issue_id)).fetchone()):
                raise InvalidReference("请选择当前运行中的仲裁问题。")
            self.store._emit(db,run_id,"room.message",payload={"message":message,"recipient":recipient,
                "author":author,"reply_to":reply_to, **({"issue_id":issue_id} if issue_id is not None else {})})
            self.store._bump(db,run_id)
            return self.read(run_id)

    def decide(self, run_id, body, *, actor="人工仲裁"):
        with self.store.tx() as db:
            run, tasks = self.store._task_map(db,run_id)
            current = self.read(run_id)
            issue = next((item for item in current["issues"] if item["id"] == body.get("issue_id")),None)
            if issue is None:
                raise InvalidReference("找不到仲裁问题。")
            if issue.get("decision") or body.get("version") != current["version"]:
                raise VersionConflict("仲裁记录已更新，请核对最新版本。", current_version=current["version"])
            outcome = body.get("outcome")
            if outcome not in ("amend","keep","defer"):
                raise InvalidReference("请选择修改契约、维持契约或留到下轮。")
            decision = {"issue_id":issue["id"], "outcome":outcome, "author":actor,
                        "reason":_text(body.get("reason"),"仲裁理由",1600), "version":current["version"]}
            target = body.get("repair_task_id") or (issue.get("owner") if outcome == "keep" else None)
            if target is not None:
                if outcome != "keep" or not isinstance(target,str) or target not in tasks:
                    raise InvalidReference("请选择本轮能处理该问题的节点。")
                if target != issue["source"]:
                    definitions = {item["id"]:item for item in self.store.plan_tasks(
                        run["project_id"],run["plan_id"],run["plan_version"])}
                    if issue["source"] not in self.store._descendants(definitions,target):
                        raise InvalidReference("修复负责人须是当前节点的上游，避免新增循环依赖。")
                    if issue.get("owner") and target != issue["owner"]:
                        raise InvalidReference("修复负责人必须拥有证据指向的上游产物。")
                elif issue.get("owner"):
                    raise InvalidReference("该问题涉及上游产物，不能交给发现问题的节点重复执行。")
                decision["repair_task_id"] = target
            diagnosis = body.get("diagnosis")
            if diagnosis is not None:
                if diagnosis not in ("test","implementation","contract","environment","uncertain"):
                    raise InvalidReference("诊断类型无效。")
                decision["diagnosis"] = diagnosis
            repair_paths = body.get("repair_paths")
            if repair_paths:
                if outcome != "keep" or not isinstance(repair_paths,list) or any(
                        not isinstance(path,str) for path in repair_paths):
                    raise InvalidReference("只有维持契约时才能指定本次修复的文件。")
                definition = next(item for item in self.store.plan_tasks(
                    run["project_id"],run["plan_id"],run["plan_version"])
                    if item["id"] == (target or issue["source"]))
                allowed = {item["path"] for item in definition["outputs"] if item["kind"] == "git_commit"}
                if not set(repair_paths) <= allowed:
                    raise InvalidReference("修复文件必须是负责节点的现有交付文件。")
                decision["repair_paths"] = list(dict.fromkeys(repair_paths))
            if outcome == "amend":
                if run["state"] != "active":
                    raise InvalidState("本轮已归档。可以记录下轮事项。")
                if body.get("compatible") is not True:
                    raise InvalidReference("本轮契约更新须兼容已经通过的交付。破坏性变更请留到下轮。")
                audience = body.get("audience")
                if not isinstance(audience,list) or not audience or any(
                    not isinstance(task_id,str) or task_id not in tasks for task_id in audience
                ):
                    raise InvalidReference("请选择需要收到新约定的节点。")
                definition = self.store.plan_tasks(run["project_id"], run["plan_id"], run["plan_version"])
                # Delivery and acceptance must always see the current boundary.
                audience = list(dict.fromkeys([issue["source"], *audience, *(
                    task["id"] for task in definition if task["phase"] in ("integration","verification","documentation")
                )]))
                decision.update(version=current["version"]+1, audience=audience,
                                clause=_text(body.get("clause"),"更新后的边界约定",2000))
            self.store._emit(db,run_id,"contract.decision",task_id=issue["source"],payload=decision)
            self.store._bump(db,run_id)
            return self.read(run_id)

    def context(self, run_id, task_id, *, include_native_notes=False):
        state = self.read(run_id)
        result = {
            "contract_amendments": [item for item in state["amendments"] if task_id in item["audience"]],
            "room_messages": [item["message"] for item in state["messages"]
                              if item["recipient"] in ("team",task_id) and not item.get("reply_to")][-8:],
        }
        if include_native_notes:
            notes = []
            authors = {"你":"human", "主理人":"steward"}
            for item in reversed(state["messages"]):
                if (item["recipient"] != task_id or item.get("reply_to") is not None
                        or "issue_id" in item or item.get("author") not in authors):
                    continue
                text = _role_text(item.get("message"), 768)
                if text is not None:
                    notes.append({"message_id":item["id"], "source":authors[item["author"]], "text":text})
                if len(notes) == 3:
                    break
            result["native_direct_notes"] = list(reversed(notes))
        return result
