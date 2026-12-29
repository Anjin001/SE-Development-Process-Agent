"""Proof belongs to the exact candidate and direct input set that produced it."""

import json
from pathlib import PurePosixPath

from ..contracts import InvalidState
from . import launch_evidence
from .protocol import file_sha256, project_path
from .regression import matches, proof


def test_inputs(root, spec):
    """Bind directly executed test files to their content, irrespective of names or frameworks."""
    other = spec.get("alongside")
    sources = test_inputs(root, other) if isinstance(other, dict) else {}
    if spec.get("kind") != "test":
        return sources
    folder = spec.get("cwd") or "."
    for arg in spec.get("argv", []):
        if not arg or arg.startswith("-") or len(arg) > 1024:
            continue
        try:
            name = (PurePosixPath(folder) / arg.replace("\\", "/")).as_posix()
            file = project_path(root, name)
            if file.is_file():
                sources[name] = file_sha256(file)
        except (ValueError, OSError):
            # Positional arguments can be literal data. The runner independently
            # validates paths and the project command before any execution.
            continue
    return sources


def entry_arguments(specs):
    """Potential inputs for a reviewer. Entry commands can also launch the product."""
    result = set()
    for spec in specs:
        if isinstance(spec.get("alongside"), dict):
            result.update(entry_arguments([spec["alongside"]]))
        if spec.get("kind") != "entry":
            continue
        folder = spec.get("cwd") or "."
        if not isinstance(folder, str) or not isinstance(spec.get("argv"), list):
            continue
        cwd = PurePosixPath(folder.replace("\\", "/"))
        for arg in spec["argv"]:
            if isinstance(arg, str) and arg and not arg.startswith("-"):
                path = cwd / arg.replace("\\", "/")
                if not path.is_absolute() and ".." not in path.parts:
                    result.add(path.as_posix())
    return result


def changed_inputs(root, known):
    changed = []
    for name, previous in known.items():
        file = project_path(root, name)
        if not file.is_file() or file_sha256(file) != previous:
            changed.append(name)
    return changed


def rationale(value):
    """Keep prose, per-file explanations and lists intact for the independent reviewer."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (dict, list)):
        parts = value.values() if isinstance(value, dict) else value
        if any(rationale(item) for item in parts):
            return json.dumps(value, ensure_ascii=False)
    return ""


def change_explanation(response, previous="", text=None):
    """Surface new rationale to the reviewer without requiring a particular JSON key."""
    explicit = rationale(response.get("test_change"))
    if explicit:
        return explicit, True
    parts = []
    if isinstance(text, str) and "```json" in text:
        parts.append(text.partition("```json")[0].strip())
    for key in ("reason", "strategy", "summary"):
        value = rationale(response.get(key))
        if value and value != previous and value not in parts:
            parts.append(value)
    return "\n".join(filter(None, parts)).strip(), False


def verified_kinds(records, sha):
    return {
        c.get("kind")
        for c in records
        if c.get("status") == "passed"
        and c.get("exit_code") == 0
        and c.get("commit_sha") == sha
        and c.get("check_id")
        and c.get("tool") == "workbench"
    }


def entry_kinds(task, settings):
    """The same entry requirement applies when planning and checking final evidence."""
    if task.get("phase") != "verification":
        return ()
    return ("browser",) if settings.get("browser") else ("entry", "browser")


def missing_proof(task, settings, records, sha):
    if not records or any(c.get("status") != "passed" or c.get("commit_sha") != sha for c in records):
        return "本次候选还有未通过或未绑定的检查"
    for record in records:
        side = (record.get("spec") or {}).get("alongside")
        if side is None:
            continue
        pair = record.get("concurrent") or {}
        peer = pair.get("peer") or {}
        observed = pair.get("observed_at")
        if (not verified_kinds([record], sha) or not isinstance(observed, (int, float))
                or not all(x.get("started", float("inf")) <= observed <= x.get("finished", 0)
                           for x in (record, peer))
                or pair.get("primary_status") != "passed"
                or peer.get("status") != "passed" or peer.get("exit_code") != 0
                or not peer.get("check_id") or peer["check_id"] == record["check_id"]
                or peer.get("spec") != side
                or pair.get("log") != "alongside-" + peer["check_id"] + ".log"
                or not any(f["name"] == pair["log"] and f.get("sha256") for f in record.get("files", []))):
            return "缺少同一批次的并发实测记录，分别运行成功不能替代。"
    kinds = verified_kinds(records, sha)
    if not kinds.intersection({"test", "entry", "browser"}):
        return "需要至少一条实际执行的功能检查"
    if required := entry_kinds(task, settings):
        if not kinds.intersection(required):
            if "entry" in kinds:
                return "尚未完成所选浏览器场景"
            return "本次验收尚未运行真实入口"
        _, mismatch = launch_evidence.index(records, sha)
        if mismatch:
            return mismatch
    return ""


def check_report(store, run, task, attempt, artifacts, checks, checkout):
    candidate = store.board.get(attempt["id"]) or {}

    def reject(reason, kind="EVIDENCE_MISSING"):
        return dict(code=kind, message=reason, details={"category": "evidence"})

    if store.board.hold(run["id"], task["id"]):
        return reject("已按要求停稳，交还后复验。", "OPERATOR_HOLD")
    if store.board.pending(run["id"], task["id"]):
        return reject("本次收到新的补充要求，保留当前改动并继续。", "NEW_INSTRUCTION")
    if len(artifacts or []) != 1:
        return reject("需要与该次尝试绑定的提交")
    item = artifacts[0]
    sha = item.get("commit_sha")
    inputs = json.loads(attempt["input_refs"])
    current = store._approved_inputs(store.db, run["id"], task["depends_on"])
    if [(i["id"], i["version"], i["commit_sha"]) for i in current] != [
        (i["id"], i["version"], i["commit_sha"]) for i in inputs
    ]:
        return reject("上游已更新，请以最新提交复验。")
    manifest = candidate.get("regression_manifest")
    if manifest is not None and task["phase"] == "verification" and not matches(manifest, checks):
        return reject("最终验收有未实测或与清单不符的项目")
    if (
        not sha
        or candidate.get("verified") != sha
        or not checkout
        or candidate.get("checkout") != checkout
        or candidate.get("proof") != proof(sha, checks, inputs, item.get("changed_paths"), manifest)
    ):
        return reject("验证与当前候选或输入组合不匹配")
    reason = missing_proof(task, store.board.info(run["id"]), checks, sha)
    if reason:
        return reject(reason)
    return None


def delivery_proof(store, run, plan, tip):
    for task in plan["tasks"]:
        if task["phase"] != "verification":
            continue
        for item in run["tasks"][task["id"]]["artifacts"]:
            if item["status"] != "approved" or item.get("commit_sha") != tip:
                continue
            attempt = store.db.execute(
                "SELECT a.*,v.checks FROM attempts a JOIN attempt_validation v ON v.attempt_id=a.id "
                "WHERE a.run_id=? AND a.task_id=? AND a.id=? AND a.state='succeeded'",
                (run["id"], task["id"], item["attempt_id"]),
            ).fetchone()
            if not attempt:
                break
            checks = json.loads(attempt["checks"])
            problem = check_report(store, run, task, attempt, [item], checks, attempt["checkout_commit"])
            if not problem:
                return dict(
                    task_id=task["id"],
                    attempt_id=attempt["id"],
                    commit=tip,
                    input_refs=json.loads(attempt["input_refs"]),
                    checks=[
                        dict(
                            id=c["check_id"],
                            kind=c["kind"],
                            command=c["command"],
                            exit_code=c["exit_code"],
                            files=c.get("files"),
                            **({"concurrent": c["concurrent"]} if c.get("concurrent") else {}),
                            **({"browser": c["browser"]} if c.get("browser") else {}),
                            **({"launch": c["launch"]} if c.get("launch") else {}),
                        )
                        for c in checks
                    ],
                )
            raise InvalidState(problem["message"], failure_code="DELIVERY_REGRESSION_MISSING")
    raise InvalidState("最终提交缺少对应的真实入口复验。", failure_code="DELIVERY_REGRESSION_MISSING")
