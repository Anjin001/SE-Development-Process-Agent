"""Separate visual choices from test outcomes, even when reviewing an accepted task."""
from __future__ import annotations

import base64
import json
from pathlib import Path

from ..contracts import InvalidReference, InvalidState
from ..outcome.protocol import Blocked, digest, object_reply, project_path
from . import design

REVIEW = """
有选稿时对照可用的实测截图，标出对应画面、设计意图、真实差异和缺测范围。不能看图时明说。
功能、资源加载、遮挡、越权、点击和数据保护等客观问题按原验收处理。仅审美偏差不冒充功能失败。
当客观检查满足时，可答 {"ok":true,"visual":{"scene":"页面或场景","difference":"主观偏差或无","advice":"建议","needs_user":false}}。
有实质风格分歧、缺少新的改善思路时将 needs_user 设为 true。已确认的同一处偏差不再反复否决。"""
LABELS = {"accept": "仅本次允许此偏差", "baseline": "将该处效果作为新视觉基准",
          "defer": "本轮暂缓，记入后续优化", "revise": "按意见继续修改", "history": "采用指定历史视觉稿"}


def shots(store, run, task=None, *, limit=100):
    if not run:
        return []
    with store._lock:
        rows = store.db.execute(
            "SELECT seq,task,attempt,body FROM outcome_journal WHERE run=? AND kind='check' "
            "AND (? IS NULL OR task=?) AND (json_extract(body,'$.screenshots') IS NOT NULL "
            "OR json_extract(body,'$.browser.screenshot') IS NOT NULL) ORDER BY seq DESC LIMIT ?",
            (run, task, task, limit))
        result = []
        for seq, tid, aid, raw in rows:
            body = json.loads(raw)
            names = set(body.get("screenshots") or [])
            browser = body.get("browser")
            if isinstance(browser, dict):
                names.add(browser.get("screenshot"))
            for file in body.get("files", []):
                if file.get("name") in names and file.get("sha256") and file.get("name"):
                    result.append(dict(seq=seq, task=tid, attempt=aid, name=file["name"], sha=file["sha256"],
                                       commit=body.get("commit_sha"), status=body.get("status")))
        return result


def read_shot(pipeline, row, ref):
    from ..outcome.portal import read_file

    shot = next((s for s in shots(pipeline.db, row["run_id"], ref.get("task"))
                 if s["seq"] == int(ref["seq"]) and s["name"] == ref.get("name")), None)
    if not shot:
        raise InvalidReference("未找到本轮对应的观察。")
    data = read_file(pipeline, row["project_id"], row["run_id"], shot["task"], shot["attempt"],
                     shot["seq"], shot["name"])
    if (not data.get("image") or data["sha256"] != shot["sha"]
            or design.skills.sha(base64.b64decode(data["image"].split(",", 1)[1])) != shot["sha"]):
        raise InvalidState("原图无法核对，仍可查看实测记录。")
    return dict(shot, image=data["image"])


def history(store, run):
    with store._lock:
        return [d for r in store.db.execute(
            "SELECT body FROM studio_decisions WHERE run=? AND state='decided' ORDER BY rowid", (run,))
                if (d := json.loads(r[0])).get("visual")]


def question(board, run, task, verdict, commit, final, policy, tree=None, *, approved=True):
    """A request for a discussion cannot grant a pass, even if the reviewer reports mixed findings."""
    target = policy.get("visual") or {}
    if not target.get("card"):
        return None
    try:
        report = object_reply(verdict).get("visual")
    except ValueError:
        report = None
    report = report if isinstance(report, dict) else {}
    mode = target["preference"]
    if not approved and (mode == "auto" or report.get("needs_user") is not True):
        return None
    refs = [s for s in shots(board.store, run, task) if s["commit"] == commit]
    mandatory = (mode == "strict" and final) or (mode == "manual" and (final or refs or report))
    if not mandatory and (mode == "auto" or report.get("needs_user") is not True):
        return None
    scene = design._clean(report.get("scene"), 160) or ("成品整体" if final else task)
    difference = design._clean(report.get("difference")) or "请核对整体观感，当前没有更具体的偏差说明。"
    # Identical output and signed-off scope. A different picture is new evidence.
    decisions = history(board.store, run)
    selected = next((d["visual"]["adopted"] for d in reversed(decisions)
                     if d["visual"].get("adopted")), target["card"]["id"])
    signature = digest(selected, task, scene, sorted({s["sha"] for s in refs}) or tree or commit)
    for prev in reversed(decisions):
        visual = prev["visual"]
        if visual.get("signature") == signature:
            if visual.get("outcome") in ("accept", "baseline", "defer"):
                return None
            break
    if not approved:
        difference += "（独立复核尚未通过，决定后仍须复验。）"
    return dict(kind="visual", question=scene + " · " + difference, scene=scene, signature=signature,
                commit=commit, recommendation=design._clean(report.get("advice")) or "请核对实测证据，仅决定风格取舍。",
                impact="只处理主观观感。客观检查与未实测项保持原记录。")


def resolve(pipeline, job, item, body):
    visual = item["visual"]
    mode = body.get("visual_action")
    if mode not in LABELS:
        raise InvalidReference("请选择要如何处理这处视觉差异。")
    if body.get("evidence"):
        proof = read_shot(pipeline, job, body["evidence"])
        if proof["task"] != item["task"] or (visual.get("commit") and proof["commit"] != visual["commit"]):
            raise InvalidState("该图来自其他节点或提交，请核对本次成果。")
        visual["evidence"] = {k: v for k, v in proof.items() if k != "image"}
        if mode == "baseline":
            header, content = proof["image"].split(",", 1)
            sha = design._put(pipeline.db.db, job["id"], base64.b64decode(content))
            visual["anchor"] = dict(sha=sha, mime=header.split(";")[0][5:])
    if mode == "history":
        art = job.get("design") or {}
        card = design._card(art, body.get("card"))
        visual["adopted"] = card["id"]
        item["resolution"] += "\n采用 " + card["title"] + " · " + card["id"] + "\n" + design.ui_design.summary(
            design._asset(pipeline.db.db, job["id"], card))[:1700]
        from . import documents

        spec = pipeline.workspace.reviews.get(job["project_id"])["versions"][-1]
        documents.insert(pipeline.db, job, spec, "interface", design._asset(pipeline.db.db, job["id"], card),
                         "用户选稿", item["resolution"][:160])
        art["winner"] = card["id"]
        pipeline._update(job["id"], design=art)
    visual["outcome"] = mode
    item["resolution"] = ("美术决定 · " + visual["scene"] + " · " + LABELS[mode] + "\n" + item["resolution"]
                          + "\n不改变任何功能、可操作性和实测要求。")


def anchors(decisions):
    current = {}
    for item in decisions:
        v = item["visual"]
        if v["outcome"] == "history":
            current.clear()
        elif v["outcome"] == "baseline":
            current[v["scene"]] = v.get("anchor")
    return {s: a for s, a in current.items() if a}


def suffix(anchor):
    return {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}[anchor["mime"]]


def task_context(board, run, task, workdir, reviewing, reading, policy, interface=None):
    target = policy.get("visual") or {}
    if not target:
        return "", {}
    guide = "\n" + design.GUIDANCE
    stage = "review" if reviewing else "develop"
    result = {}
    with board.store._lock:
        for item in target.get("skills", []):
            if stage not in item["scope"]:
                continue
            value = design._asset(board.db, policy["job"], item)
            source = "skill_" + item["id"][:16]
            if reading.enabled:
                reading.sources[source] = value
            result[source] = dict(name=item["title"], usage=item["summary"], hint=value[:280 if reading.enabled else 1050])
        if target.get("card"):
            card = target["card"]
            decisions = history(board.store, run)
            for prior in decisions:
                if prior["visual"].get("adopted"):
                    job = json.loads(board.db.execute("SELECT payload FROM steward_jobs WHERE id=?",
                                                       (policy["job"],)).fetchone()[0])
                    card = design._card(job["design"], prior["visual"]["adopted"])
            result["selected"] = card["title"]
            if interface:
                html = design.ui_design.standalone(interface).encode()
                result["prototype"] = place_image(workdir, design.skills.sha(html), html, ".html")
                result["selected_revision"] = design.skills.sha(interface.encode())[:16]
            for scene, anchor in anchors(decisions).items():
                raw = design._bytes(board.db, policy["job"], anchor["sha"])
                result.setdefault("approved_views", {})[scene] = place_image(workdir, anchor["sha"], raw, suffix(anchor))
            result["decisions"] = [d["resolution"][:520] for d in decisions if task in d["affected"]
                                   or d["visual"]["outcome"] == "baseline"]
            guide += "\n对照界面稿与后续美术决定。新决定只覆盖指定范围。若只有风格分歧且没有新证据，请使用 decision_request 的 kind=visual 和 scene 说明，不要反复重做。"
            if card.get("image"):
                image = card["image"]
                data = design._bytes(board.db, policy["job"], image["sha"])
                result["art_direction"] = image["description"][:1200]
                result["visual_anchor"] = place_image(workdir, image["sha"], data)
            if card["id"] == target["card"]["id"]:
                if target.get("primary_use"):
                    result["primary_use"] = target["primary_use"]
                for item in target.get("companions", []):
                    ref = item["card"]
                    extra = dict(title=ref["title"], use=item["use"] or ref["summary"])
                    if ref.get("image"):
                        uid = ref["image"]["sha"]
                        extra["image"] = place_image(workdir, uid, design._bytes(board.db, policy["job"], uid))
                    result.setdefault("supporting_views", []).append(extra)
            if reviewing:
                guide += REVIEW
    return guide, result


def place_image(folder, uid, data, ext=".png"):
    name = ".se-local/design/" + uid + ext
    try:
        path = project_path(Path(folder), name, allow_cache=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(data)
        if path.stat().st_size == len(data) and design.skills.sha(path.read_bytes()) == uid:
            return name
    except (Blocked, OSError, ValueError):
        pass
    return "暂时无法核对原图，仅有文字说明，勿声称图像一致。"
