"""Prepare → archive → compare-and-set ref → receipt. Each step can be replayed."""

import json
import re
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from ..contracts import InvalidState
from .branches import git, names
from .evidence import delivery_proof
from .protocol import digest, dump, file_sha256, project_path, redact

SCHEMA = """
CREATE TABLE IF NOT EXISTS release_receipts(
 project_id TEXT, release_id TEXT, run_id TEXT, payload TEXT,
 PRIMARY KEY(project_id,release_id));
CREATE TABLE IF NOT EXISTS release_intent(
 project_id TEXT, release_id TEXT, run_id TEXT, commit_sha TEXT, phase TEXT, payload TEXT,
 PRIMARY KEY(project_id,release_id));
"""


def verify(folder, hashes):
    folder = Path(folder)
    if not folder.is_dir() or folder.is_symlink() or folder.resolve() != folder:
        raise InvalidState("归档位置异常。请检查发布目录。")
    for name, sha in hashes.items():
        f = folder / name
        if not f.is_file() or f.is_symlink() or f.resolve().parent != folder or file_sha256(f) != sha:
            raise InvalidState("归档文件缺失或内容变化，已阻止复用：" + name, failure_code="ARCHIVE_MISMATCH")


def _phase(store, receipt, phase):
    with store.tx() as db:
        db.execute(
            "INSERT INTO release_intent VALUES (?,?,?,?,?,?) ON CONFLICT(project_id,release_id) "
            "DO UPDATE SET phase=excluded.phase,payload=excluded.payload",
            (
                receipt["project_id"],
                receipt["release_id"],
                receipt["run_id"],
                receipt["git_commit"],
                phase,
                dump(receipt),
            ),
        )


def _publish_ref(repo, branch, tip):
    ref = "refs/heads/" + branch
    old = git(repo, "rev-parse", "--verify", "--quiet", ref, check=False)
    if old.returncode == 0:
        if old.stdout.decode().strip() != tip:
            raise InvalidState("发布分支已指向不同版本，保留原分支。")
        return
    git(repo, "update-ref", ref, tip, "0" * len(tip))


def _evidence_files(store, proof, parent):
    checkpoint = store.board.get(proof["attempt_id"])
    workspace = Path(checkpoint["workspace"])
    if workspace.parent.parent != Path(parent) / ".se_agent_worktrees" or workspace.resolve() != workspace:
        raise InvalidState("验证工作区与仓库不匹配")
    result, labels = {}, {}
    for index, c in enumerate(checkpoint["verified_checks"], 1):
        for item in c["files"]:
            name = item["name"]
            if name == "output.log":
                continue
            source = project_path(workspace.parent / "evidence" / c["folder"], name)
            if (
                source.resolve() != source
                or not source.is_relative_to(workspace.parent)
                or file_sha256(source) != item["sha256"]
            ):
                raise InvalidState("实测后的产物有变化，请重新验证：" + name)
            short = re.sub("[^A-Za-z0-9._-]", "_", Path(name).name)[-110:]
            target = f"result-{index}-{len(result) + 1}-{short}"
            result[target] = source
            labels[target] = name
    return result, labels


def publish(service, project, settings, *, rebuild=False):
    store = service.database
    run = project["run"]
    pid, rid = run["project_id"], run["id"]
    plan = project["planning"]["plan"]
    spec = project["review"]["specification"]
    if (
        run["state"] != "completed"
        or run["plan_ref"] != {"id": plan["id"], "version": plan["version"]}
        or plan["spec_ref"] != {"id": spec["id"], "version": spec["version"]}
    ):
        raise InvalidState("只可发布已完成且版本匹配的运行。")
    target = service.target(pid)
    repo = Path(target["repo"])
    root = Path(target["path"]) / service.delivery_name(pid)
    releases = root / "releases"
    if releases.resolve() != releases or root.is_symlink() or releases.is_symlink():
        raise InvalidState("交付路径不能指向其他目录")
    approved = [
        dict(task=t["task_id"], commit=a["commit_sha"], paths=a["changed_paths"])
        for t in run["tasks"].values()
        for a in t["artifacts"]
        if a["status"] == "approved"
    ]
    terminal = next(t["id"] for t in plan["tasks"] if t["phase"] == "verification")
    tip = next((item["commit"] for item in approved if item["task"] == terminal), None)
    verifier = service.verifier(pid)
    if (
        not tip
        or not verifier.exists(tip)
        or not all(verifier.is_ancestor(a["commit"], tip) for a in approved)
    ):
        raise InvalidState("当前验收提交没有包含全部已批准改动")
    proof = delivery_proof(store, run, plan, tip)
    previous = service.releases(pid)
    prior = next(
        (
            r
            for r in previous
            if r["run_id"] != rid
            and r.get("git_commit") == plan["base_commit"]
            and (not settings.get("parent_release") or r["release_id"] == settings["parent_release"])
            and (not settings.get("parent_run") or r["run_id"] == settings["parent_run"])
        ),
        None,
    )
    manifest = dict(
        project_id=pid,
        run_id=rid,
        plan_ref=run["plan_ref"],
        spec_ref=plan["spec_ref"],
        baseline=plan["base_commit"],
        parent_release=(prior or {}).get("release_id"),
        changed_paths=sorted(names(repo, "diff", "--name-only", "--no-renames", plan["base_commit"], tip)),
        integrated_commit=tip,
        approved_outputs=approved,
        verification=proof,
        source_archive="source.zip",
    )
    if settings.get("documents"):
        manifest["documents"] = settings["documents"]
    if rebuild:
        manifest["rebuild_of"] = next((r["release_id"] for r in previous if r["run_id"] == rid), None)
    release_id = digest(manifest)[:16]
    folder = releases / release_id
    branch = "se-agent/releases/" + release_id
    saved = next((r for r in previous if r.get("release_id") == release_id), None)
    if saved:
        verify(saved["release_directory"], saved["hashes"])
        _publish_ref(repo, branch, tip)
        return saved
    intent = store.db.execute(
        "SELECT payload FROM release_intent WHERE project_id=? AND release_id=?", (pid, release_id)
    ).fetchone()
    receipt = json.loads(intent["payload"]) if intent else {}
    if receipt and folder.is_dir():
        verify(folder, receipt["hashes"])
    else:
        products, labels = _evidence_files(store, proof, repo)
        files = {
            "requirement.md": settings["goal"],
            "specification.md": spec["markdown"],
            "task.md": project["planning"]["task_markdown"],
            "workflow.json": dump(plan),
            "release-" + release_id + ".json": json.dumps(
                {**manifest, "products": labels}, ensure_ascii=False, indent=2
            ),
        }
        if settings.get("documents"):
            from ..studio.documents import read_pinned

            for kind, text in read_pinned(store, settings).items():
                files[{"product": "product-brief.md", "technology": "implementation-plan.md"}[kind]] = text
        releases.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".stage-", dir=releases) as tmp:
            staging = Path(tmp) / "archive"
            staging.mkdir()
            for name, text in files.items():
                (staging / name).write_text(redact(text), "utf8")
            for name, source in products.items():
                copyfile(source, staging / name)
            git(repo, "archive", "--format=zip", "-o", str(staging / "source.zip"), tip)
            hashes = {f.name: file_sha256(f) for f in staging.iterdir()}
            receipt = dict(
                project_id=pid,
                run_id=rid,
                release_id=release_id,
                git_commit=tip,
                git_branch=branch,
                baseline=plan["base_commit"],
                spec_ref=plan["spec_ref"],
                plan_ref=run["plan_ref"],
                parent_release=manifest["parent_release"],
                changed_paths=manifest["changed_paths"],
                rebuild_of=manifest.get("rebuild_of"),
                directory=str(root),
                release_directory=str(folder),
                files=list(hashes),
                release_files=list(hashes),
                source_archive="source.zip",
                hashes=hashes,
                products=labels,
                verification_attempt=proof["attempt_id"],
            )
            if intent and json.loads(intent["payload"])["hashes"] != hashes:
                raise InvalidState("恢复发布时发现内容变化，保留原始记录。")
            _phase(store, receipt, "prepared")
            if not folder.exists():
                staging.rename(folder)
            verify(folder, hashes)
    _phase(store, receipt, "archived")
    _publish_ref(repo, branch, tip)
    _phase(store, receipt, "referenced")
    with store.tx():
        service.remember_release(pid, rid, receipt)
        _phase(store, receipt, "completed")
        store._emit(store.db, rid, "release.completed", payload=dict(release_id=release_id, commit=tip))
    return receipt
