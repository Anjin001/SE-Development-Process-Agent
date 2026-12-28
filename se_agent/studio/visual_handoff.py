"""Freeze confirmed asset identities, then materialize only job-owned bytes in each checkout."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from ..contracts import InvalidState
from ..outcome.protocol import Blocked, digest, dump, file_sha256, project_path
from . import design

# Compatibility with project-local handoff lists explicitly linked by pinned plans.
# The list selects numbered cards. Neither file paths nor image bytes come from it.
_INDEX = re.compile(r"(?<![\w./\\:-])design-references/(?:[\w.-]+/)*manifest\.json(?![\w./\\-])")
_LIMIT = 1024 * 1024


def _links(documents):
    return dict.fromkeys(path for kind in ("product", "technology")
                         for path in _INDEX.findall((documents or {}).get(kind) or ""))


def _index(store, name, primary):
    with store._lock:
        directory = next((r[2] for r in store.db.execute("PRAGMA database_list") if r[1] == "main"), "")
    if not directory:
        raise ValueError
    path = project_path(Path(directory).parent, name)
    if not path.is_file() or path.stat().st_size > _LIMIT:
        raise ValueError
    with path.open("rb") as stream:
        raw = stream.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise ValueError
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict) or type(data.get("primary")) is not int or data["primary"] != primary["number"]:
        raise ValueError
    entries = data.get("assets")
    if not isinstance(entries, list) or not all(isinstance(e, dict) and type(e.get("id")) is int for e in entries):
        raise ValueError
    main = [e.get("sha256") for e in entries if e["id"] == primary["number"]]
    if not main or any(h != (primary.get("image") or {}).get("sha") or not h for h in main):
        raise ValueError
    return entries


def freeze(store, visual, art, documents):
    """No inference from card ancestry, draft groups, conversation or an unconfirmed shortlist."""
    main = visual["card"]
    images, issues, unresolved = {}, [], set()

    def add(card, role):
        image = card.get("image")
        if not image:
            return
        item = images.setdefault(card["number"], dict(number=card["number"], title=card["title"],
                                                       sha256=image["sha"], use=""))
        if role and not item["use"]:
            item["use"] = role

    add(main, visual.get("primary_use"))
    for ref in visual.get("companions", []):
        add(ref["card"], ref["use"] or ref["card"].get("summary", ""))
    cards = {c["number"]: c for c in art.get("cards", [])}
    if not visual.get("companions") and art.get("winner") == main["id"]:
        by_id = {c["id"]: c for c in cards.values()}
        for ref in design.selected(art):
            card = by_id.get(ref["id"])
            if card:
                add(card, ref.get("use", ""))
            else:
                issues.append("已确认组合中有稿件无法在本项目定位。")
    if art.get("adopted_view_set") and not visual.get("view_set"):
        from . import visual_sets
        if not visual_sets.matching(art, design.selected(art)):
            issues.append("原图组记录不完整或已更换主稿，仅使用能核对的已选图。")
    for path in _links(documents):
        try:
            entries = _index(store, path, main)
        except (Blocked, OSError, ValueError, RecursionError):
            issues.append("无法核对企划中引用的图组清单或其主稿：" + path)
            continue
        for entry in entries:
            number = entry["id"]
            card = cards.get(number)
            image = (card or {}).get("image")
            if not image or image["sha"] != entry.get("sha256"):
                unresolved.add(number)
                issues.append(f"清单中的 #{number} 与本项目原图不符，未从清单引入。")
                continue
            add(card, design._clean(entry.get("role"), 480))
    return dict(primary=main["number"], images=list(images.values()), issues=list(dict.fromkeys(issues)),
                unresolved=sorted(unresolved.difference(images)))


def for_task(store, policy, card, documents):
    """Old run snapshots may only have a cover. Bind upgrades to the exact signed revision."""
    visual = policy["visual"]
    if card["id"] != visual["card"]["id"]:
        return freeze(store, {"card": card}, {}, {})
    if "handoff" in visual:
        return visual["handoff"]
    bound = (policy.get("documents") or {}).get("binding")
    if bound and documents:
        with store._lock:
            row = store.db.execute("SELECT payload FROM steward_jobs WHERE id=?", (policy["job"],)).fetchone()
        job = json.loads(row[0]) if row else {}
        art = job.get("design") or {}
        revision = policy["documents"].get("revisions", {}).get("interface")
        if (art.get("binding") == bound and art.get("winner") == card["id"]
                and (not revision or revision == art.get("revision"))
                and job.get("id") == policy["job"] and job.get("project_id")
                and art.get("owner", job["project_id"]) == job["project_id"]
                and design._same_phase(store, job, art)):
            return freeze(store, visual, art, documents)
    handoff = freeze(store, visual, {}, {})
    if _links(documents):
        handoff["issues"].append("企划版本或主稿已变化，未追加旧清单中的参考图。")
    return handoff


def cache(folder, uid, ext, load, *, stem=None):
    """Never follow a link, trust a cache hit by name, or pass error text as an image path."""
    if not re.fullmatch("[0-9a-f]{64}", uid or ""):
        return None
    name = ".se-local/design/" + (stem or uid) + ext
    temporary = None
    try:
        path = project_path(folder, name, allow_cache=True)
        if path.is_file() and file_sha256(path) == uid:
            return name
        data = load()
        if design.skills.sha(data) != uid:
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        # Repair torn or modified disposable copies from the original, never links.
        os.replace(temporary, project_path(folder, name, allow_cache=True))
        temporary = None
        if file_sha256(path) == uid:
            return name
    except (Blocked, InvalidState, OSError, ValueError):
        pass
    finally:
        if temporary:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
    return None


def stage(store, job, folder, handoff):
    """Small prompt, full local manifest. Identical images can have distinct roles."""
    issues = list(handoff["issues"])
    paths, assets = {}, []

    def read(uid):
        with store._lock:
            return design._bytes(store.db, job, uid)

    group = digest(handoff)[:16]
    for image in handoff["images"]:
        uid = image["sha256"]
        if uid not in paths:
            paths[uid] = cache(folder, uid, ".png", lambda: read(uid), stem=f"{group}/{image['number']}")
        name = paths[uid]
        if not name:
            issues.append(f"#{image['number']} 原图缺失、校验失败或无法写入当前工作区。")
        assets.append(dict(image, path=name))
    result = {}
    if assets:
        body = dump(dict(primary=handoff["primary"], assets=assets, issues=issues,
                         unresolved=handoff.get("unresolved", []))).encode()
        index = cache(folder, design.skills.sha(body), ".json", lambda: body, stem=group+"/manifest")
        if index:
            result["reference_index"] = index
        else:
            issues.append("无法写入图组索引，请按已提供的相对路径核对。")
        result["ready_images"] = sum(bool(a["path"]) for a in assets)
        result["expected_images"] = len(assets) + len(handoff.get("unresolved", []))
    for entry in assets:
        if entry["number"] == handoff["primary"]:
            result["primary_number"] = entry["number"]
            if entry["path"]:
                result["visual_anchor"] = entry["path"]
            if entry["use"]:
                result["primary_use"] = entry["use"]
        else:
            view = dict(number=entry["number"], title=entry["title"], use=entry["use"])
            if entry["path"]:
                view["image"] = entry["path"]
            result.setdefault("supporting_views", []).append(view)
    if issues:
        result["reference_issues"] = issues
    return result
