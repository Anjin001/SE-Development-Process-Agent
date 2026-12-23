"""Append-only, task-scoped Git landmarks. Inspecting a point never checks it out."""

import difflib
import json
import re
import time
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
from uuid import uuid4

from ..contracts import InvalidReference, InvalidState
from .branches import changed, checked_file, git, validate_tree
from .protocol import Blocked, digest, dump, project_name, redact

OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
FIELDS = ("candidate", "tree", "checkout", "base", "spec_ref", "workspace", "inputs", "origin")


def remember(db, run, task, attempt, stamp, kind, data, request=None):
    source = {k: data[k] for k in FIELDS if k in data}
    if not all(OID.fullmatch(str(source.get(k))) for k in ("candidate", "checkout", "tree")):
        return
    key = digest(kind, stamp, source, request)
    source["request"] = request
    source["after"] = db.execute(
        "SELECT max(seq) FROM outcome_journal WHERE run=? AND task=? AND attempt=?",
        (run, task, attempt),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO outcome_points VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(attempt,identity) DO NOTHING",
        (uuid4().hex, run, task, attempt, stamp, kind, dump(redact(source)), time.time(), key),
    )


def history(db, run, task, attempt=None):
    # Read-only desktop monitors can be connected to a pre-upgrade library.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='outcome_points'").fetchone():
        return []
    return [
        dict(id=uid, attempt=aid, number=number, kind=kind, created=created, **{
            k: v for k, v in json.loads(raw).items() if k not in ("workspace", "request")
        })
        for uid, aid, number, kind, created, raw in db.execute(
            "SELECT p.id,p.attempt,a.number,p.kind,p.created,p.source FROM outcome_points p "
            "JOIN attempts a ON a.run_id=p.run AND a.task_id=p.task AND a.id=p.attempt "
            "WHERE p.run=? AND p.task=? AND (? IS NULL OR p.attempt=?) ORDER BY p.rowid DESC",
            (run, task, attempt, attempt),
        )
    ]


def load(db, run, task, point, attempt=None):
    item = db.execute(
        "SELECT p.attempt,p.stamp,p.kind,p.source FROM outcome_points p "
        "JOIN outcome_attempts a ON a.attempt=p.attempt AND a.run=p.run AND a.task=p.task AND a.stamp=p.stamp "
        "WHERE p.id=? AND p.run=? AND p.task=? AND (? IS NULL OR p.attempt=?)",
        (point, run, task, attempt, attempt),
    ).fetchone()
    if not item:
        raise InvalidReference("这份记录不属于所选项目、轮次和节点。")
    return dict(json.loads(item[3]), attempt=item[0], stamp=item[1], kind=item[2], point=point)


def folder(repo, data):
    old = Path(data.get("workspace") or ".")
    if (not repo or not old.is_absolute() or old.name != "source"
            or old.parent.parent != Path(repo).resolve() / ".se_agent_worktrees"
            or not re.fullmatch("[0-9a-f]{12}", old.parent.name)
            or old.resolve() != old or not (old / ".git").is_dir()
            or (old / ".git").resolve() != old / ".git"):
        raise InvalidState("原独立工作区已移走或路径不符，仅保留历史说明。")
    return old


def _git(root, *args, **kw):
    return git(root, "--no-replace-objects", "--no-optional-locks", *args, **kw)


def verify(root, point):
    sha, base = point["candidate"], point["checkout"]
    if (not OID.fullmatch(sha) or not OID.fullmatch(base)
            or _git(root, "merge-base", "--is-ancestor", base, sha, check=False).returncode
            or _git(root, "rev-parse", sha + "^{tree}") != point["tree"]):
        raise InvalidState("该次提交已缺失或与原始记录不符，无法从这里恢复。")
    validate_tree(root, sha)


def _work(root):
    """A content fingerprint, including deletes and untracked files. Never refresh the live index."""
    head = _git(root, "rev-parse", "HEAD")
    paths = changed(root, head)
    files = {}
    for name in paths:
        path = checked_file(root, name)
        files[name] = (_git(root, "hash-object", "--no-filters", "--", name),
                       path.stat().st_mode & 0o111) if path.exists() else None
    return head, files


def protect(root, data):
    """Retain a recoverable object for handback without altering HEAD, index or working files."""
    head, files = _work(root)
    sha = head
    if files:
        with TemporaryDirectory(dir=root.parent, prefix="point-") as tmp:
            index = Path(tmp) / "index"
            _git(root, "read-tree", head, private_index=index)
            paths = list(files)
            for pos in range(0, len(paths), 100):
                _git(root, "add", "-A", "--", *paths[pos:pos + 100], private_index=index)
            tree = _git(root, "write-tree", private_index=index)
            if _git(root, "diff", "--no-ext-diff", "--quiet", tree, "--", private_index=index,
                    check=False).returncode:
                raise InvalidState("无法核对所保存的文件，请检查工作区。")
            if tree != _git(root, "rev-parse", head + "^{tree}"):
                sha = _git(root, "commit-tree", tree, "-p", head, "-m", "Preserve handback")
    saved = {k: data[k] for k in FIELDS if k in data}
    saved.update(candidate=sha, tree=_git(root, "rev-parse", sha + "^{tree}"))
    verify(root, saved)
    if (head, files) != _work(root):
        raise InvalidState("保存期间工作区有变化，已保留原文件。请等待写入完成再交还。")
    _git(root, "update-ref", "refs/se-agent/points/" + sha, sha)
    return saved


def _entries(root, sha):
    entries = {}
    for item in _git(root, "ls-tree", "-rz", sha).split("\0"):
        if item:
            meta, name = item.split("\t", 1)
            mode, _, blob = meta.split()
            entries[project_name(name, allow_cache=True)] = (mode, blob)
    return entries


def _blob(root, entry, name, *, dirty=False):
    if not entry:
        return ""
    limit = 128 * 1024
    if dirty:
        path = checked_file(root, name)
        if path.stat().st_size > limit:
            return None
        raw = path.read_bytes()
    else:
        oid = entry[1]
        if int(_git(root, "cat-file", "-s", oid)) > limit:
            return None
        raw = _git(root, "cat-file", "blob", oid, raw=True)
    return raw.decode("utf8", "replace") if b"\0" not in raw else None


def compare(old, saved, current, path=None):
    head, dirty = _work(current)
    before, now = _entries(old, saved["candidate"]), _entries(current, head)
    for name, value in dirty.items():
        if value:
            now[name] = ("100755" if value[1] else "100644", value[0])
        else:
            now.pop(name, None)
    differences = [
        dict(path=k, kind="added" if k not in before else "deleted" if k not in now else "modified",
             pending=k in dirty)
        for k in sorted(before.keys() | now.keys()) if before.get(k) != now.get(k)
    ]
    result = dict(head=head, state_id=digest(head, dirty), pending=list(dirty), changes=differences)
    if path:
        if not any(d["path"] == path for d in differences):
            raise InvalidReference("所选文件不在本次差异中。")
        left = _blob(old, before.get(path), path)
        right = _blob(current, now.get(path), path, dirty=path in dirty)
        if left is None or right is None:
            result["notice"] = "二进制或较大文件，仅显示改动状态。"
        else:
            lines = difflib.unified_diff(left.splitlines(), right.splitlines(),
                                         fromfile="保存时", tofile="当前", lineterm="")
            patch = "\n".join(lines)
            result.update(diff=patch[:40000], truncated=len(patch) > 40000)
    return result


def _evidence(db, run, task, saved):
    """Only count the last measured plan for this exact point, never a later attempt."""
    from ..studio.trace import _check_state, _source

    attempt = saved["attempt"]
    proofs = {}
    for seq, raw in db.execute(
        "SELECT seq,body FROM outcome_journal WHERE run=? AND task=? AND attempt=? AND kind='check' "
        "AND json_extract(body,'$.commit_sha')=? ORDER BY seq DESC",
        (run, task, attempt, saved["candidate"]),
    ):
        record = json.loads(raw)
        plan = _source(db, run, (seq, task, attempt, "check"), record)
        if not plan:
            continue
        if proofs and proofs["plan"] != plan:
            break
        if not proofs:
            proofs = dict(plan=plan, seq=seq, passed=0, failed=0, other=0)
        status = _check_state(record) if record.get("started") is not None else None
        proofs[status if status in ("passed", "failed") else "other"] += 1
    return proofs


def preview(pipeline, project, run, task, *, attempt=None, point=None, path=None):
    from .operations import identify
    from .reassignment import active_attempt

    store = pipeline.db
    with store._lock:
        state, _, _ = identify(pipeline, project, run, task)
        db = store.db
        node = state["tasks"][task]
        active = active_attempt(node)
        if attempt and not any(item["id"] == attempt for item in node["attempts"]):
            raise InvalidReference("所选尝试不属于这个节点。")
        items = history(db, run, task, attempt)
        info = dict(points=items, current=active and active["id"], available=False, same_inputs=False)
        if not items and not point:
            info["reason"] = "仅保留尝试和实测记录，没有可独立核对的代码版本。"
            return info
        saved = load(db, run, task, point or items[0]["id"], attempt)
        info.update(selected=saved["point"], archived=saved["attempt"] in store.board.parked(run))
        info["evidence"] = _evidence(db, run, task, saved)
        info["handoff"] = {
            kind: json.loads(raw) for kind, raw in db.execute(
                "SELECT kind,body FROM outcome_journal WHERE run=? AND task=? AND attempt=? "
                "AND kind IN ('impact_comparison','handoff_scope') ORDER BY seq",
                (run, task, saved["attempt"]),
            )
        }
        current = db.execute(
            "SELECT stamp,data FROM outcome_attempts WHERE run=? AND task=? AND attempt=?",
            (run, task, info["current"]),
        ).fetchone()
        info["same_inputs"] = bool(current and current[0] == saved["stamp"])
        info["approved_then"] = bool(db.execute(
            "SELECT 1 FROM artifacts WHERE run_id=? AND task_id=? AND attempt_id=? AND commit_sha=? "
            "AND status='approved' AND origin='agent'",
            (run, task, saved["attempt"], saved["candidate"]),
        ).fetchone())
        repo = pipeline.workspace.delivery.target(project)["repo"]
    try:
        old = folder(repo, saved)
        verify(old, saved)
        info["available"] = True
        live = folder(repo, json.loads(current[1]) if current else {})
        info.update(compare(old, saved, live, path))
    except InvalidReference:
        raise
    except (InvalidState, Blocked) as exc:
        info["reason"] = str(exc)
    except (OSError, ValueError, TimeoutExpired):
        info["reason"] = "当前无法核对本机提交或工作区。原目录未改变，可以继续查阅当时的记录。"
    return redact(info)
