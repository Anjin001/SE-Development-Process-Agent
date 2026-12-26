"""Prepare → archive → compare-and-set ref → receipt. Each step can be replayed."""

import json
import posixpath
import re
from pathlib import Path
from shutil import copyfile, copyfileobj
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from ..contracts import InvalidState
from .branches import git, names
from .evidence import delivery_proof
from . import launch_evidence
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


def _result_meta(check, item, index):
    name = item["name"]
    if name in (check.get("spec") or {}).get("produces", []):
        kind = "product"
    elif name in (check.get("downloads") or []):
        kind = "download"
    else:
        kind = "evidence"
    return dict(kind=kind, check=index, size=item.get("size"), sha256=item["sha256"])


def result_info(store, receipt):
    """Recover the roles of historical attachments without rewriting an old release."""
    if "result_meta" in receipt:
        return receipt["result_meta"]
    labels = receipt.get("products") or {}
    if not labels or not receipt.get("verification_attempt"):
        return {}
    attempt = store.db.execute(
        "SELECT data FROM outcome_attempts WHERE run=? AND attempt=?",
        (receipt["run_id"], receipt["verification_attempt"]),
    ).fetchone()
    if not attempt:
        return {}
    meta = {}
    for index, check in enumerate(json.loads(attempt[0]).get("verified_checks") or [], 1):
        for item in check.get("files") or []:
            for target, name in labels.items():
                if (
                    target.startswith(f"result-{index}-")
                    and name == item["name"]
                    and receipt.get("hashes", {}).get(target) == item["sha256"]
                ):
                    meta[target] = _result_meta(check, item, index)
    return meta


def _bundle_entries(labels, meta):
    """Keep relative links intact. Don't mix tool attachments or overwrite conflicting outputs."""
    chosen = {}
    for target, name in labels.items():
        if meta[target]["kind"] != "product":
            continue
        key = name.casefold()
        if key in chosen:
            prior = chosen[key]
            if name != labels[prior] or meta[prior]["sha256"] != meta[target]["sha256"]:
                return {}
        chosen[key] = target
    if len(chosen) < 2:
        return {}
    if any(parent in chosen for path in chosen for parent in _parents(path)):
        return {}
    shared = posixpath.commonpath([labels[key] for key in chosen.values()])
    return {key: posixpath.relpath(labels[key], shared or ".") for key in chosen.values()}


def _parents(path):
    while path and "/" in path:
        path = path.rsplit("/", 1)[0]
        yield path


def _zip_products(folder, entries):
    # Stable metadata makes an interrupted archive reproducible on the next start.
    with ZipFile(folder / "deliverables.zip", "x") as archive:
        for target, member in sorted(entries.items()):
            item = ZipInfo(member)
            item.create_system = 3
            item.compress_type = ZIP_DEFLATED
            item.external_attr = 0o100644 << 16
            with (folder / target).open("rb") as source, archive.open(item, "w") as out:
                copyfileobj(source, out)


def _evidence_files(store, proof, parent):
    checkpoint = store.board.get(proof["attempt_id"])
    workspace = Path(checkpoint["workspace"])
    if workspace.parent.parent != Path(parent) / ".se_agent_worktrees" or workspace.resolve() != workspace:
        raise InvalidState("验证工作区与仓库不匹配")
    result, labels, meta = {}, {}, {}
    observations, problem = launch_evidence.index(checkpoint["verified_checks"], proof.get("commit"))
    if problem:
        raise InvalidState(problem)
    sealed = {row["id"]: row for row in proof.get("checks", [])}
    for index, c in enumerate(checkpoint["verified_checks"], 1):
        if sealed:
            original = sealed.get(c.get("check_id"))
            if (not original or c.get("files") != original.get("files")
                    or c.get("launch") != original.get("launch")
                    or c.get("concurrent") != original.get("concurrent")):
                raise InvalidState("实际归档文件或入口与本次验收凭据不符。")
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
            meta[target] = _result_meta(c, item, index)
            launches = observations.get(name.replace("\\", "/"))
            if meta[target]["kind"] == "product" and launches:
                meta[target]["launches"] = launches
    return result, labels, meta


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
    update = settings.get("source_update")
    baseline = plan["base_commit"]
    if update:
        if update["commit"] != baseline or not verifier.is_ancestor(update["parent"], baseline):
            raise InvalidState("接入的历史版本与本轮开发起点不一致。")
        baseline = update["parent"]
    prior = next(
        (
            r
            for r in previous
            if r["run_id"] != rid
            and r.get("git_commit") == baseline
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
    if update:
        if not prior:
            raise InvalidState("接入历史的原交付记录已缺失。")
        manifest["source_update"] = update
    if settings.get("build_material"):
        manifest["build_material"] = settings["build_material"]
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
        products, labels, meta = _evidence_files(store, proof, repo)
        # Honour pre-upgrade publication intents byte-for-byte.
        modern = not receipt or "result_meta" in receipt
        entries = _bundle_entries(labels, meta) if modern else {}
        details = {"result_meta": meta} if modern else {}
        if update:
            details["source_update"] = update
        if settings.get("build_material"):
            details["build_material"] = settings["build_material"]
        if entries:
            details.update(product_archive="deliverables.zip", bundle_entries=entries)
        files = {
            "requirement.md": settings["goal"],
            "specification.md": spec["markdown"],
            "task.md": project["planning"]["task_markdown"],
            "workflow.json": dump(plan),
            "release-" + release_id + ".json": json.dumps(
                {**manifest, "products": labels, **details}, ensure_ascii=False, indent=2
            ),
        }
        if settings.get("documents"):
            from ..studio.documents import read_pinned

            document_names = {"product": "product-brief.md", "technology": "implementation-plan.md",
                     "interface": "interface-design.md"}
            for kind, text in read_pinned(store, settings).items():
                files[document_names[kind]] = text
        if settings.get("workshop"):
            from . import toolchain
            notes = toolchain.approved(store, settings, plan["tasks"], run)
            files["early-validation.json"] = json.dumps(
                dict(settings["workshop"], verified=notes), ensure_ascii=False, indent=2)
        visual = settings.get("visual")
        image = None
        baselines = {}
        if visual:
            from ..studio import art_review, design
            chosen = visual.get("card")
            decisions = art_review.history(store, rid)
            with store._lock:
                for anchor in art_review.anchors(decisions).values():
                    name = "approved-" + anchor["sha"] + art_review.suffix(anchor)
                    baselines[name] = design._bytes(store.db, settings["job"], anchor["sha"])
            for decision in decisions:
                adopted = decision["visual"].get("adopted")
                if adopted:
                    with store._lock:
                        job = json.loads(store.db.execute("SELECT payload FROM steward_jobs WHERE id=?",
                                                         (settings["job"],)).fetchone()[0])
                        chosen = design._card(job["design"], adopted)
            if chosen and chosen.get("image"):
                with store._lock:
                    image = design._bytes(store.db, settings["job"], chosen["image"]["sha"])
            audit = dict(selected=chosen, skills=[dict(title=s["title"], sha=s["sha"], scope=s["scope"],
                         source=s["source"]) for s in visual.get("skills", [])],
                         review=[dict(task=d["task"], detail=d["visual"], decision=d["resolution"]) for d in decisions])
            original = chosen and chosen["id"] == (visual.get("card") or {}).get("id")
            if original and visual.get("view_set"):
                audit["view_set"] = visual["view_set"]
            if original and visual.get("primary_use"):
                audit["primary_use"] = visual["primary_use"]
            if original and visual.get("companions"):
                audit["companions"] = []
                with store._lock:
                    for item in visual["companions"]:
                        support = dict(item)
                        ref = item["card"]
                        if ref.get("image"):
                            name = "concept-reference-" + str(ref["number"]) + ".png"
                            baselines[name] = design._bytes(store.db, settings["job"], ref["image"]["sha"])
                            support["file"] = name
                        audit["companions"].append(support)
            files["design-record.json"] = json.dumps(audit, ensure_ascii=False, indent=2)
        releases.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".stage-", dir=releases) as tmp:
            staging = Path(tmp) / "archive"
            staging.mkdir()
            for name, text in files.items():
                (staging / name).write_text(redact(text), "utf8")
            if image:
                (staging / "concept-reference.png").write_bytes(image)
            for name, data in baselines.items():
                (staging / name).write_bytes(data)
            if "interface-design.md" in files:
                from ..studio.ui_design import standalone

                view = standalone(redact(files["interface-design.md"]))
                (staging / "interface-preview.html").write_bytes(view.encode("utf8"))
            for name, source in products.items():
                copyfile(source, staging / name)
                if file_sha256(staging / name) != meta[name]["sha256"]:
                    raise InvalidState("归档过程中实测产物发生变化，请重新验证：" + labels[name])
            if entries:
                _zip_products(staging, entries)
            git(repo, "archive", "--format=zip", "-o", str(staging / "source.zip"), tip)
            if settings.get("job") and (not receipt or "resources.json" in receipt.get("hashes", {})):
                from . import sourcing

                inventory = sourcing.release(store, settings["job"], staging / "source.zip", tip)
                if inventory:
                    (staging / "resources.json").write_text(json.dumps(inventory, ensure_ascii=False, indent=2), "utf8")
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
                **details,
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
