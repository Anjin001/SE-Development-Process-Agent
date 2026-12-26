"""Restore unlisted files in this job only. A portable index contains no paths or payloads."""

from __future__ import annotations

import json
import re

from ..contracts import InvalidReference, InvalidState
from . import art_images, design, visual_sets

FORMAT = "se-agent.visual-index.v1"


def remember(db, row, art):
    """Keep the last complete local gallery separate from the current workflow cursor.

    Only identifiers and display metadata are saved. Original bytes stay in studio_art.
    A fresh/empty view must not replace the last recoverable catalogue.
    """
    if not art.get("cards"):
        return
    record = {k: art[k] for k in ("cards", "batches", "keep", "dialog", "view_sets") if k in art}
    record["reference_group"] = (
        art.get("adopted_view_set") if art.get("winner") else art.get("previous_view_set")
    )
    record["references"] = (
        design.selected(art)
        or art.get("previous_set")
        or ([dict(id=art["previous_choice"], use="")] if art.get("previous_choice") else [])
    )
    db.execute(
        "INSERT INTO studio_visual_index(job,project,payload) VALUES(?,?,?) "
        "ON CONFLICT(job,project) DO UPDATE SET payload=excluded.payload "
        "WHERE NOT EXISTS (SELECT 1 FROM json_each(studio_visual_index.payload,'$.cards') old "
        "WHERE json_extract(old.value,'$.image.sha') IS NOT NULL AND "
        "json_extract(old.value,'$.image.sha') NOT IN (SELECT coalesce(json_extract(fresh.value,'$.image.sha'),'') "
        "FROM json_each(excluded.payload,'$.cards') fresh))",
        (row["id"], row["project_id"], json.dumps(record, ensure_ascii=False)),
    )


def _checkpoint(db, row):
    # Read-only views may be inspecting a library opened by an older desktop build.
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='studio_visual_index'"
    ).fetchone():
        return {}
    found = db.execute(
        "SELECT payload FROM studio_visual_index WHERE job=? AND project=?", (row["id"], row["project_id"])
    ).fetchone()
    return json.loads(found[0]) if found else {}


def recoverable(db, row, orphaned):
    if not orphaned:
        return False
    available = {(card.get("image") or {}).get("sha") for card in _checkpoint(db, row).get("cards", [])}
    return bool(available.intersection(orphaned))


def _restore_checkpoint(db, row, art, orphaned):
    stored = _checkpoint(db, row)
    if not stored:
        raise InvalidState("本轮未保存独立索引，可导入已有索引或找回原图。")
    _verify(db, row, export(dict(row, design=stored)), orphaned)
    old_cards = stored["cards"]
    cards = art["cards"]
    count = len(cards)
    by_key = {(c["sha"], (c.get("image") or {}).get("sha")): c for c in cards}
    by_id = {c["id"]: c for c in cards}
    mapping = {}
    for source in old_cards:
        key = (source["sha"], (source.get("image") or {}).get("sha"))
        prev = by_id.get(source["id"]) or by_key.get(key)
        if prev and key == (prev["sha"], (prev.get("image") or {}).get("sha")):
            mapping[source["id"]] = prev["id"]
            continue
        new = dict(source, number=len(cards) + 1)
        if count:
            # Preserve recent numbers and batch ownership, even if an older batch
            # used the same ordinal. Source links refer to the restored card ids.
            new.update(archived_number=source["number"])
            new.pop("batch", None)
            new.pop("slot", None)
            if source["id"] in by_id:
                new["id"] = design.digest(source["id"], art["binding"], new["number"])[:18]
        if new.get("parent"):
            new["parent"] = mapping[new["parent"]]
        if new.get("refs"):
            new["refs"] = [dict(r, id=mapping[r["id"]]) for r in new["refs"]]
        mapping[source["id"]] = new["id"]
        cards.append(new)
    if not count:
        for name in ("dialog", "keep", "batches"):
            if stored.get(name) and not art.get(name):
                art[name] = stored[name]
        for batch in art.get("batches", []):
            if batch["state"] in ("drawing", "partial"):
                batch.update(state="archived", notice="已按历史记录恢复，未重新派发。")
    groups = {}
    if stored.get("view_sets"):
        numbers = {c["id"]: c["number"] for c in cards}
        groups = visual_sets.restore(
            art, stored["view_sets"], {c["number"]: numbers[mapping[c["id"]]] for c in old_cards}
        )
    refs = [dict(r, id=mapping[r["id"]]) for r in stored.get("references", [])]
    if refs and not art.get("winner") and not art.get("previous_choice"):
        art.update(previous_set=refs, previous_choice=refs[0]["id"])
        art["previous_view_set"] = groups.get(stored.get("reference_group"))
        if not art.get("picks"):
            art["picks"] = refs
    return len(cards) - count, len({(c.get("image") or {}).get("sha") for c in cards}.intersection(orphaned))


def missing(db, row):
    art = row.get("design") or {}
    if row.get("stage") != "confirm" or not art or art.get("mode") not in ("concept", "art"):
        return []
    used = [c["image"]["sha"] for c in art.get("cards", []) if c.get("image")]
    # Filter indexed digests before examining blob headers, including in the live overview.
    return [
        sha
        for (sha,) in db.execute(
            "SELECT digest FROM studio_art WHERE job=? AND digest NOT IN (SELECT value FROM json_each(?)) "
            "AND substr(content,1,8)=? ORDER BY rowid",
            (row["id"], json.dumps(used), b"\x89PNG\r\n\x1a\n"),
        )
    ]


def export(row):
    cards = (row.get("design") or {}).get("cards", [])
    numbers = {c["id"]: c["number"] for c in cards}
    items = []
    for c in cards:
        refs = c.get("refs") or ([dict(id=c["parent"])] if c.get("parent") else [])
        items.append(
            dict(
                number=c["number"],
                text=c["sha"],
                image=(c.get("image") or {}).get("sha"),
                parents=[numbers[r["id"]] for r in refs if r.get("id") in numbers],
                receipt=c.get("receipt"),
            )
        )
    result = dict(format=FORMAT, job=row["id"], project=row["project_id"], cards=items)
    if (row.get("design") or {}).get("view_sets"):
        result["view_sets"] = row["design"]["view_sets"]
    return result


def _read(db, job, key):
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
        raise InvalidReference("选稿索引中存在无效文件摘要。")
    return design._bytes(db, job, key)


def _verify(db, row, index, orphaned):
    if (
        not isinstance(index, dict)
        or index.get("format") != FORMAT
        or index.get("job") != row["id"]
        or index.get("project") != row["project_id"]
        or not isinstance(index.get("cards"), list)
    ):
        raise InvalidReference("请选择当前项目、本轮导出的选稿索引。")
    known = set()
    result = []
    for number, entry in enumerate(index["cards"], 1):
        if not isinstance(entry, dict) or type(entry.get("number")) is not int or entry["number"] != number:
            raise InvalidReference("索引中的编号不连续，未改动现有候选。")
        refs = entry.get("parents", [])
        if not isinstance(refs, list) or not all(type(n) is int and 0 < n < number for n in refs):
            raise InvalidReference("请核对索引中的参考关系。")
        text, image, proof = entry.get("text"), entry.get("image"), entry.get("receipt")
        try:
            title = _read(db, row["id"], text).decode()
            if not title.strip():
                raise ValueError
            try:
                metadata = json.loads(title)
            except ValueError:
                metadata = None
            if isinstance(metadata, (list, dict)):
                raise ValueError
            if proof:
                receipt = json.loads(_read(db, row["id"], proof))
                if not image or not isinstance(receipt, dict) or receipt.get("sha") != image:
                    raise ValueError
        except (ValueError, UnicodeError) as exc:
            raise InvalidReference("索引与本轮的原始说明或出图记录不一致。") from exc
        if image is not None:
            if not isinstance(image, str):
                raise InvalidReference("索引里的原图标识无效。")
            if image not in known:
                art_images.validate(_read(db, row["id"], image))
                known.add(image)
        result.append((title, image, refs, proof, text))
    if not known.intersection(orphaned):
        raise InvalidReference("这份索引没有对应到尚未列出的原图。")
    return result


def restore(pipeline, key, body):
    """Never dispatch, re-approve, import a file path or overwrite a newer candidate."""
    with pipeline.review_lock, pipeline.db.tx() as db:
        row, art, _ = design._current(pipeline, key, body)
        orphaned = missing(db, row)
        if not orphaned or art.get("task"):
            raise InvalidState("当前没有可找回的原图，请刷新后核对。")
        index = body.get("index")
        original = len(art["cards"])
        local = body.get("checkpoint") is True
        if local:
            added, total = _restore_checkpoint(db, row, art, orphaned)
        else:
            if index is not None:
                items = _verify(db, row, index, orphaned)
            elif body.get("images_only") is True:
                items = []
                for sha in orphaned:
                    art_images.validate(_read(db, key, sha))
                    items.append((f"# 历史原图 · {sha[:8]}\n\n原说明与编号未核对。", sha, [], None, None))
            else:
                raise InvalidReference("请先选择选稿索引，或明确选择只恢复图片。")
            cards = art["cards"]
            by_content = {}
            for c in cards:
                pair = (c["sha"], (c.get("image") or {}).get("sha"))
                by_content.setdefault(pair, []).append(c)
            images = set()
            restored = {}
            for num, (title, image, parents, proof, text) in enumerate(items, 1):
                # A single visual source can have several distinct layouts and annotations.
                # Consume each existing match once, preserving multiplicity and parent order.
                matches = by_content.get((text, image))
                card = matches.pop(0) if matches else None
                if image:
                    images.add(image)
                if not card:
                    refs = [dict(id=restored[n]["id"], use="") for n in parents]
                    meta = dict(sha=image, model="本轮存档", description="") if image else None
                    card = design._append(db, key, art, title, refs[0]["id"] if refs else None, "", "", meta)
                    if refs:
                        card["refs"] = refs
                    if proof:
                        card["receipt"] = proof
                    if index is not None:
                        card["archived_number"] = num
                restored[num] = card
            if index:
                visual_sets.restore(
                    art, index.get("view_sets"), {n: c["number"] for n, c in restored.items()}
                )
            added = len(cards) - original
            total = len(images.intersection(orphaned))
        design._write(pipeline, row, art)
        note = f"从本轮存档找回 {total} 张原图，新增 {added} 份候选。"
        if original:
            note += "已有稿件编号未动，找回的候选已追加。"
        if local and art.get("previous_choice"):
            main = design._card(art, art["previous_choice"])
            note += f"上次选稿为 #{main['number']}，已保留出处和用途。"
        elif not local and index is None:
            note += "未导入编号索引，请按原图核对。"
        note += "请在「视觉与技能」核对。没有采用新稿或开始开发。"
        pipeline._message(key, "steward", note)
        pipeline._event(key, "已从本轮存档找回视觉候选", note)
        return dict(updated=True, added=added, images=total, token=design._token(key, art))
