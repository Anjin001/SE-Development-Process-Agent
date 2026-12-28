"""Visual conversations run on the ordinary confirm worker and planning budget.

The worker checkpoints the brief before dispatch, and commits one receipt and
card per transaction. Choosing a reference never grants approval to develop.
"""

from __future__ import annotations

import base64
import json
import sqlite3
from uuid import uuid4

from ..agent_client import AgentError
from ..contracts import InvalidReference, InvalidState
from ..outcome.protocol import digest, dump
from . import art_images, before_run, design, documents, visual_brief as brief, visual_sets


def _picks(art, key="picks"):
    return brief.describe(art, art.get(key, []))


def overview(row, cli):
    art = row.get("design") or {}
    if not art or row["stage"] != "confirm":
        return None
    task = art.get("task") or {}
    batch = _find(art, task.get("batch")) if task.get("batch") else None
    cards = art.get("cards", [])
    return dict(
        token=design._token(row["id"], art),
        step=art["step"],
        view_sets=visual_sets.preview(art),
        view_plan=([v["title"] for v in art["view_plan"]["views"]] if art.get("view_plan") else []),
        pending_views=sum(1 for v in (art.get("view_plan") or {}).get("views", []) if not v.get("number")),
        samples=art.get("samples", []),
        interactive=art.get("interactive", False),
        drawing=(dict(number=batch["number"], title=batch["title"], count=batch["count"],
                      received=len(batch["cards"]), issued=bool(task.get("issued"))) if batch else None),
        reselect=bool(art.get("reselect")),
        visual=art.get("mode") in ("concept", "art"),
        native=art_images.supports(cli),
        service=design.skills.image_model(),
        task=task.get("id"),
        stop=row.get("visual_stop"),
        picks=_picks(art),
        adopted=brief.describe(art, design.selected(art)),
        previous=brief.describe(art, art.get("previous_set") or (
            [dict(id=art["previous_choice"])] if art.get("previous_choice") else [])),
        inherited_from=art.get("inherited_from"),
        proposed=_picks(art, "proposed"),
        proposed_view_set=art.get("proposed_view_set"),
        total=len(cards),
        images=sum(bool(c.get("image")) for c in cards),
        keep=art.get("keep", ""),
        remaining=batch["count"] - len(batch["cards"]) if batch else 0,
        recent=[
            dict(
                id=c["id"],
                number=c["number"],
                title=c["title"],
                image=bool(c.get("image")),
                batch=c.get("batch"),
            )
            for c in reversed(cards[-8:])
        ],
        incomplete=[b["number"] for b in art.get("batches", []) if b["state"] == "partial"],
    )


def _find(art, number):
    batch = next((b for b in art.get("batches", []) if b["number"] == number), None)
    if not batch:
        raise InvalidReference("这批稿件不存在，请重新选择。")
    return batch


def _engine(cli, body):
    if body.get("engine") == "service":
        name = design.skills.image_model()
        if not name or body.get("consent") is not True or body.get("model") != name:
            raise InvalidReference("请核对本批绘图服务和发送内容，确认后再使用。")
        return "service", name
    if art_images.supports(cli):
        return "cli", getattr(cli, "model_id", "")
    return "none", ""


def _skills(db, key, art, settings):
    if "preference" not in art or art["step"] == "choose":
        if "skills" not in settings:
            settings = dict(
                skills={
                    i: ["design", "plan"]
                    for i in art.get("recommended", [])
                    if i in design.skills.CATALOG
                }
            )
        design._choose(db, key, art, settings)


def _dialog(art, role, text):
    if text:
        art.setdefault("dialog", []).append(dict(role=role, text=text))


def _say(pipeline, row, art, text):
    _dialog(art, "steward", text)
    pipeline._message(row["id"], "steward", text)


def _return(pipeline, row, art, text, *, error=False):
    pending = art.pop("task", {})
    if pending.get("batch"):
        batch = _find(art, pending["batch"])
        if batch["state"] == "drawing":
            batch["state"] = "partial"
            batch["notice"] = text
    art["notice"] = text if error else ""
    art["pending"] = []
    _dialog(art, "steward", text)
    design._wait(pipeline, row, art, "compare" if art.get("preference") else "choose", text)
    pipeline._update(row["id"], visual_stop=None)
    pipeline._event(
        row["id"], "视觉讨论 · 等你选稿" if not error else "视觉讨论 · 已保留进度", text[:420]
    )


def _current(pipeline, key, art):
    row = pipeline._read(key)
    current = (row.get("design") or {}).get("task") or {}
    return row if current.get("id") == art["task"]["id"] and design._valid(pipeline, row, art) else None


def _schedule(pipeline, row, art, task):
    art.update(task=task, step="drawing", pending=[], notice="")
    design._write(pipeline, row, art, status="running", gate=None, timeout=0, visual_stop=None)


def start(pipeline, key, message, settings, *, readonly=False, from_spec=False, confirmation=None, decision=None):
    if len(message) > 20000:
        raise InvalidReference("请把本次视觉反馈控制在 2 万字以内，图片可单独添加。")
    settings = settings if isinstance(settings, dict) else {}
    rid = design._clean(settings.get("request_id"), 180) or uuid4().hex
    fingerprint = (
        digest(message, settings, readonly, confirmation)
        if from_spec
        else digest(message, settings, readonly)
    )
    with pipeline.review_lock, pipeline.db.tx() as db:
        row = pipeline._read(key)
        art = row.get("design") or {}
        previous = art.get("requests", {}).get(rid)
        if previous:
            if previous != fingerprint:
                raise InvalidState("这条消息编号已用于另一项操作，请重新发送。")
            return pipeline.public(key)
        if from_spec:
            art = _from_spec(pipeline, row, confirmation)
        else:
            row, art, _ = design._current(pipeline, key, settings)
        if art["mode"] not in ("art", "concept"):
            raise InvalidState("请先在视觉与技能中开启视觉讨论。")
        engine, model = _engine(before_run.discussion_client(pipeline, row, active=True), settings)
        msg = design._clean(message, 20000)
        task = dict(
            id=uuid4().hex,
            node="confirm:visual-chat:" + uuid4().hex,
            message=msg,
            engine=engine,
            model=model,
            readonly=readonly,
            consent=engine == "service",
            suggest_views=settings.get("suggest_views") is True and not readonly,
        )
        # Let a short design follow-up refer to the immediately preceding Q&A.
        # An explicit view-plan request carries its own, user-reviewed source.
        if decision is not None:
            task["decision"] = decision
        elif from_spec and not task["suggest_views"]:
            from .spec_questions import discussion
            task["consult"] = discussion(row)
        if art["step"] == "choose" and not readonly and "skills" in settings:
            # Validate any opt-in import in the foreground, before the model gets the brief.
            _skills(db, key, art, settings)
        art.setdefault("requests", {})[rid] = fingerprint
        pipeline._message(key, "user", msg)
        _schedule(pipeline, row, art, task)
        pipeline._event(key, "主理人在核对你的视觉要求")
    pipeline._spawn(key)
    return pipeline.public(key)


def _from_spec(pipeline, row, confirmation):
    """Enter the gallery against the exact proposal the user was reading."""
    if (
        not documents.enabled(row)
        or row.get("gate") != "spec"
        or row["stage"] != "confirm"
        or row["status"] != "gate"
        or row.get("clarification_hold")
        or not confirmation
        or pipeline._confirmation_ref(row, "spec") != confirmation
    ):
        raise InvalidState("企划已更新，请回到当前版本再打开视觉讨论。")
    spec = pipeline.workspace.reviews.get(row["project_id"])["versions"][-1]
    bound = documents.binding(row, spec)
    art = row.get("design") or {}
    if art.get("owner", row["project_id"]) != row["project_id"]:
        art = {}
    if art.get("step") == "selected" and art.get("winner"):
        art["picks"] = design.selected(art)
    if art.get("binding") != bound:
        art = design.carry(art, bound, "auto", new_phase=not design._same_phase(pipeline.db, row, art))
        art.setdefault("directions", [])
        art.setdefault("results", [])
        art.setdefault("recommended", [])
        art.setdefault("remote", [])
        art.setdefault("preference", "balanced")
    # Preserve the signed proposal as input without injecting an entire HTML prototype.
    earlier = documents.select(pipeline.db, row["id"], bound, confirmation.get("documents"))
    prior = {}
    if "product" in earlier:
        prior["目标"] = earlier["product"]["content"][:700]
    if "interface" in earlier:
        existing = design.ui_design.parse(earlier["interface"]["content"])
        prior.update(界面说明=existing["notes"][:1500], 页面=list(existing["index"])[:30])
    # A visual exploration alone does not imply a requirement for an interactive page.
    interactive = bool(prior.get("页面")) or row["settings"].get("ui_preview") in ("concept", "on")
    art.update(
        prior_visual=prior,
        manual=True,
        mode=art.get("mode")
        if art.get("mode") in ("art", "concept")
        else ("concept" if interactive else "art"),
        step="compare",
        reselect=True,
        notice="",
    )
    return art


def _open(pipeline, key, body):
    with pipeline.review_lock, pipeline.db.tx():
        row = pipeline._read(key)
        art = _from_spec(pipeline, row, body.get("confirmation"))
        design._write(pipeline, row, art, gate="design")
        pipeline._event(key, "已进入设计讨论，保留当前企划。随时可返回确认。")
    return dict(updated=True)


def _resume(db, key, art, task, number=None):
    candidates = [b for b in art.get("batches", []) if b["state"] == "partial"]
    if number is None and len(candidates) != 1:
        raise InvalidReference("请指定要从哪一批续画，或在该批记录中点击续画。")
    batch = _find(art, number) if number is not None else candidates[0]
    if batch["state"] != "partial" or len(batch["cards"]) >= batch["count"]:
        raise InvalidReference("这批稿件已完成，不会重新绘制。")
    plan = json.loads(design._bytes(db, key, batch["plan"]))
    if plan["engine"] != task["engine"] or plan["model"] != task["model"]:
        raise InvalidReference("原批次使用的绘图通道或模型已变更。请切回原配置续画，或沿用参考另开一批。")
    batch.update(state="drawing", notice="")
    task.update(batch=batch["number"])
    art["picks"] = plan["refs"]
    art["keep"] = plan["keep"]


def _import(db, key, art, body):
    try:
        raw = base64.b64decode(body.get("data", ""), validate=True)
    except (TypeError, ValueError):
        raise InvalidReference("图片读取失败，原稿未改变。") from None
    size = art_images.validate(raw)
    sha = design._put(db, key, raw)
    card = next((c for c in art["cards"] if (c.get("image") or {}).get("sha") == sha), None)
    if not card:
        title = design._clean(body.get("title"), 54).replace("\n", " ") or "本地参考"
        note = design._clean(body.get("note"), 1500) or "本地导入的参考图"
        image = dict(sha=sha, description=note, model="本地导入", size=size)
        card = design._append(db, key, art, "# " + title + "\n\n" + note, None, note, "", image)
    picks = art.setdefault("picks", [])
    if not any(p["id"] == card["id"] for p in picks):
        picks.append(dict(id=card["id"], use=""))
    return card


def _batch(db, key, art, plan, task):
    batches = art.setdefault("batches", [])
    number = len(batches)+1
    visual_sets.link_sequence(art,plan)
    art.update(picks=plan["refs"], keep=plan["keep"])
    batches.append(dict(number=number, title=plan["title"], count=plan["count"], cards=[],
                        state="drawing", plan=design._put(db,key,dump(plan))))
    task["batch"] = number


def _views(pipeline, row, db, art, body):
    key = row["id"]
    operation = body["op"]
    art.pop("proposed", None)
    art.pop("proposed_view_set", None)
    if operation == "propose_views":
        group = visual_sets.find(art, body.get("group"))
        if body.get("keep_primary") is True:
            art["proposed"] = visual_sets.supplement(art, group)
        else:
            picks = visual_sets.adoption(art, group)
            art.update(picks=picks, proposed=picks, proposed_view_set=group["number"])
        design._write(pipeline,row,art)
        return dict(updated=True,proposed=group["number"])
    draft = visual_sets.sketch(art, body.get("draft"))
    if operation == "save_views":
        art["view_plan"] = draft
        design._write(pipeline,row,art)
        return dict(updated=True, saved=True)
    count = sum(1 for v in draft["views"] if not v.get("number"))
    if type(body.get("draws")) is not int or body["draws"] != count:
        raise InvalidReference("待画张数已改变，请核对后再开始。")
    group = visual_sets.add(art, draft)
    art.pop("view_plan",None)
    title = f"图组 {group['number']} · {group['title']}"
    if not count:
        design._write(pipeline,row,art)
        pipeline._event(key,"已保存"+title+"，复用原图，未请求出图。")
        return dict(updated=True,group=group["number"],draws=0)
    engine, model = _engine(before_run.discussion_client(pipeline,row,active=True),body)
    task = dict(id=uuid4().hex,engine=engine,model=model,message=title)
    remaining = max(0,row["settings"]["max_calls"] - row.get("planning_calls",0))
    plan = visual_sets.draw_plan(art, group, task, remaining)
    _skills(db,key,art,body)
    _batch(db,key,art,plan,task)
    _say(pipeline,row,art,f"{title} · 复用 {len(group['views'])-count} 张，只绘制 {count} 张。完成后等你选稿。")
    _schedule(pipeline,row,art,task)
    pipeline._event(key, "开始绘制"+title)
    return None


def command(pipeline, key, body):
    op = body["op"]
    if op == "open_visual":
        return _open(pipeline, key, body)
    if op == "stop_batch":
        with pipeline.review_lock, pipeline.db.tx():
            row = pipeline._read(key)
            task = (row.get("design") or {}).get("task") or {}
            if not task or task.get("id") != body.get("task") or row["status"] != "running":
                raise InvalidState("当前请求已结束，请刷新查看。")
            pipeline._update(key, visual_stop=task["id"])
            pipeline._event(key, "已收到暂停要求，保留正在返回的这张图。")
            return dict(updated=True)
    with pipeline.review_lock, pipeline.db.tx() as db:
        row, art, spec = design._current(pipeline, key, body)
        if art["mode"] not in ("concept", "art"):
            raise InvalidState("当前没有视觉讨论。")
        if op in ("save_views", "make_views", "propose_views"):
            saved = _views(pipeline,row,db,art,body)
            if saved:
                return saved
        elif op == "resume_batch":
            engine, model = _engine(before_run.discussion_client(pipeline, row, active=True), body)
            task = dict(id=uuid4().hex, engine=engine, model=model)
            _resume(db, key, art, task, body.get("batch"))
            _schedule(pipeline, row, art, task)
            pipeline._event(key, "从未完成的第一张续画，已完成的原图保持不变。")
        elif op == "adopt_set":
            before_run.require_binding(row, pipeline.agent())
            picks = brief.resolve(art, body.get("refs"))
            if not picks or picks != art.get("proposed"):
                raise InvalidState("待定稿件有变动，请先核对当前的选稿。")
            _skills(db, key, art, body)
            if design._finish(pipeline, row, spec, art, picks[0]["id"], picks, group=art.get("proposed_view_set")):
                return dict(updated=True, unchanged=True)
            pipeline._event(key, "已确定视觉基准，接下来只更新企划和技术规划。")
        else:
            art.pop("proposed", None)
            art.pop("proposed_view_set", None)
            result = {}
            if op == "reference":
                card = _import(db, key, art, body)
                result["card"] = card["number"]
            elif op in ("picks", "propose_set"):
                items = brief.resolve(art, body.get("refs"))
                if op == "propose_set":
                    if not items or {p["id"] for p in items} != {p["id"] for p in art.get("picks", [])}:
                        raise InvalidReference("请在当前参考中指定一张主稿，其他图将作为辅助参考。")
                    art["proposed"] = items
                art["picks"] = items
                if op == "picks" and "keep" in body:
                    art["keep"] = design._clean(body["keep"], 1800)
            else:
                raise InvalidReference("请重新选择操作。")
            design._write(pipeline, row, art)
            return dict(updated=True, token=design._token(key, art), picks=_picks(art), **result)
    pipeline._spawn(key)
    return dict(updated=True)


def _labels(art, picks):
    return "、".join(
        "#" + str(x["number"]) + ("（" + x["use"] + "）" if x["use"] else "")
        for x in brief.describe(art, picks)
    )


def _decide(pipeline, row, cli, art, material):
    task = art["task"]
    key = row["id"]
    if row.get("visual_stop") == task["id"]:
        with pipeline.review_lock, pipeline.db.tx():
            current = _current(pipeline, key, art)
            if current:
                _dialog(art, "user", task["message"])
                _return(pipeline, current, art, "已停止，没有发出本次请求。")
        return
    from ..outcome import sourcing, toolchain

    with sourcing.session(pipeline.db, key, "visual"), toolchain.research(True):
        if "decision" in task:
            action, msg, picks, answer = brief.interpret(
                pipeline, row, cli, art, task, task.pop("decision"), material["goal"]
            )
        else:
            action, msg, picks, answer = brief.consult(pipeline, row, cli, art, material)
    with pipeline.review_lock, pipeline.db.tx() as db:
        row = _current(pipeline, key, art)
        if not row:
            return
        _dialog(art, "user", task["message"])
        if row.get("visual_stop") == task["id"]:
            _return(pipeline, row, art, "已停止，本次没有继续派发出图。")
            return
        if action == "reply":
            _return(pipeline, row, art, msg)
            return
        if action == "continue_plan" and not art.get("reselect"):
            _skills(db, key, art, {})
            design.adjust_approach(art, answer)
            spec = pipeline.workspace.reviews.get(row["project_id"])["versions"][-1]
            _say(pipeline, row, art, "保留现有稿件，继续准备企划与规划。等你确认后再开发。")
            design._finish(pipeline, row, spec, art, None)
            return
        if action in ("return_spec", "continue_plan"):
            if not art.get("reselect"):
                _return(pipeline, row, art, "还没有旧企划可以返回。可以继续讨论，或跳过本次选稿。")
                return
            spec = pipeline.workspace.reviews.get(row["project_id"])["versions"][-1]
            _say(pipeline, row, art, "已返回原企划确认。保留选稿和新增稿件，未重写方案。")
            design._finish(pipeline, row, spec, art, None)
            return
        if action == "assemble":
            draft = visual_sets.sketch(art, answer, picks)
            if any(not v.get("number") for v in draft["views"]):
                raise InvalidReference("合组需要已有图片。可以先拟视图计划，补齐缺图再采用。")
            group = visual_sets.add(art, draft)
            _return(pipeline, row, art, f"已用现有图片保存图组 {group['number']}《{group['title']}》，未绘制新图或更换主稿。")
            return
        views = answer.get("views")
        reuse = action == "draw" and isinstance(views, list) and (
            answer.get("based_on") is not None or
            any(isinstance(v, dict) and (v.get("number") or v.get("replace")) for v in views)
        )
        if action == "make_views" or reuse:
            draft = visual_sets.sketch(art, answer, picks) if reuse else art.get("view_plan")
            if not draft:
                raise InvalidReference("还没有可直接绘制的视图计划。请告诉我想要的内容，我可以先拟清单。")
            count = sum(1 for v in draft["views"] if not v.get("number"))
            if reuse and answer.get("count") is not None and str(answer["count"]).strip() != str(count):
                art["view_plan"] = draft
                _return(pipeline, row, art, f"按保留的原图计算，实际需要画 {count} 张。数量有差异，我已保存清单，请核对后再画。")
                return
            result = _views(pipeline, row, db, art, dict(
                op="make_views", draws=count, draft=draft, **{k: task[k] for k in ("engine", "model", "consent") if k in task}
            ))
            if result:
                _return(pipeline, row, art, f"已保存图组 {result['group']}，全部复用原图，没有新绘图。")
            return
        if action == "views":
            draft = visual_sets.sketch(art,answer,picks)
            art["view_plan"] = draft
            art.pop("proposed",None)
            art.pop("proposed_view_set", None)
            _return(pipeline,row,art,(msg+"\n" if msg else "")+
                    f"《{draft['title']}》建议 {len(draft['views'])} 个视图。可在视图计划中调整，尚未出图。")
            return
        if action == "adopt":
            if not picks:
                raise InvalidReference("请先告诉我希望用哪一份作为主稿。")
            group = None
            if answer.get("group") and "refs" not in answer and answer.get("keep_primary") is not True:
                group = visual_sets.find(art, answer["group"])["number"]
            elif picks == art.get("proposed"):
                group = art.get("proposed_view_set")
            # A new group or different uses need their own confirmation.
            if picks == art.get("proposed") and group == art.get("proposed_view_set"):
                _skills(db, key, art, {})
                unchanged = design.same_choice(art, picks[0]["id"], picks, group)
                _say(
                    pipeline,
                    row,
                    art,
                    "主辅稿和用途未变，直接返回原企划确认。" if unchanged else "已按你的确认，将 " + _labels(art, picks) + " 作为视觉基准。更新企划后等你确认。",
                )
                spec = pipeline.workspace.reviews.get(row["project_id"])["versions"][-1]
                design._finish(pipeline, row, spec, art, picks[0]["id"], picks, group=group)
                return
            art["proposed"] = picks
            art["proposed_view_set"] = group
            art["picks"] = picks
            _return(
                pipeline,
                row,
                art,
                "准备采用 "
                + _labels(art, picks)
                + "，第一份为主稿。回复「确认采用」后更新企划，仍不启动开发。",
            )
            return
        art.pop("proposed", None)
        art.pop("proposed_view_set", None)
        if action == "withdraw":
            _return(pipeline, row, art, "已撤回待采用的选稿，当前参考仍保留，可以继续讨论。")
            return
        if action == "select":
            art["picks"] = picks
            if "keep" in answer:
                art["keep"] = design._clean(answer["keep"], 1800)
            _return(
                pipeline,
                row,
                art,
                (msg + "\n" if msg else "")
                + ("本轮参考 " + _labels(art, picks) if picks else "已清空参考。")
                + " 仍可调整，尚未定稿。",
            )
            return
        if action == "resume":
            number = answer.get("batch")
            _resume(
                db,
                key,
                art,
                task,
                int(number) if str(number).isdigit() and len(str(number)) < 10 else None,
            )
        else:
            remaining = max(0, row["settings"]["max_calls"] - row.get("planning_calls", 0))
            plan = brief.plan(art, answer, task, picks, remaining)
            _skills(db, key, art, {})
            _batch(db, key, art, plan, task)
        batch = _find(art, task["batch"])
        _say(
            pipeline,
            row,
            art,
            (msg + "\n" if msg else "")
            + f"第 {batch['number']} 批 · {batch['title']}，本次待画 {batch['count'] - len(batch['cards'])} 张。"
            + ("参考 " + _labels(art, art["picks"]) if art.get("picks") else ""),
        )
        design._write(pipeline, row, art)


def _draw_one(pipeline, row, cli, art, material):
    key = row["id"]
    task = art["task"]
    batch = _find(art, task["batch"])
    i = len(batch["cards"]) + 1
    with pipeline.db._lock:
        plan = json.loads(design._bytes(pipeline.db.db, key, batch["plan"]))
    title, refs, raw, prompt = brief.frame(pipeline, row, art, batch, plan, material)
    with pipeline.review_lock, pipeline.db.tx():
        row = _current(pipeline, key, art)
        if not row or row["status"] != "running":
            return
        recovering = bool(task.get("issued"))
        if not recovering:
            if row.get("visual_stop") == task["id"]:
                _return(pipeline, row, art, f"已暂停这一批。保留完成的 {i - 1} 张，可以续画或换方向。")
                return
            if task["engine"] == "cli" and (
                not art_images.supports(cli) or getattr(cli, "model_id", "") != task["model"]
            ):
                raise InvalidReference("当前绘图执行器或模型已变更。请核对设置后再续画。")
            task.update(issued=True, node="confirm:visual-image:" + uuid4().hex)
            design._write(pipeline, row, art)
        pipeline._event(
            key,
            f"第 {batch['number']} 批 · {'核对' if recovering else '绘制'} {i}/{batch['count']} · {title}",
        )
    data, model, proof, description = art_images.paint(cli, row, task, prompt, raw, recovery=recovering)
    sha = design.skills.sha(data)
    if any((c.get("image") or {}).get("sha") == sha for c in art["cards"]):
        raise InvalidReference("这张图与已有原图完全相同，已停止重复收图。请调整本次方向。")
    with pipeline.review_lock, pipeline.db.tx() as db:
        row = _current(pipeline, key, art)
        if not row:
            return
        receipt = dict(
            proof,
            inputs=[design.skills.sha(p) for p in raw],
            prompt=prompt,
            request=plan["request"],
            engine=task["engine"],
            model=task["model"],
            sha=sha,
        )
        if task["engine"] == "cli":
            receipt["instruction"] = art_images.instruction(art_images.GUIDE, dict(画面要求=prompt))
        image = dict(
            sha=design._put(db, key, data),
            description=description or plan["brief"][:500],
            model=model,
            size=art_images.validate(data),
            usage=proof.get("usage"),
        )
        view = plan["views"][i - 1] if i <= len(plan["views"]) else {}
        note = view.get("prompt") or plan["brief"]
        card = design._append(
            db,
            key,
            art,
            "# " + title + "\n\n" + note,
            refs[0]["id"] if refs else None,
            plan["request"][:360],
            plan["keep"],
            image,
        )
        card.update(refs=refs, batch=batch["number"], slot=i, receipt=design._put(db, key, dump(receipt)))
        visual_sets.received(art,plan,card)
        batch["cards"].append(card["id"])
        task.pop("issued")
        if len(batch["cards"]) == batch["count"]:
            batch["state"] = "complete"
            ids = [str(design._card(art, x)["number"]) for x in batch["cards"]]
            _return(
                pipeline,
                row,
                art,
                f"第 {batch['number']} 批「{batch['title']}」已收齐 {i} 张，方案 #"
                + "、#".join(ids)
                + ("。已保存为一套设计，可以整组采用或单独改图。" if plan.get("view_set")
                   else "。可以说想保留哪几张的哪些部分，或让我先对比。尚未定稿。"),
            )
        elif row.get("visual_stop") == task["id"]:
            _return(
                pipeline,
                row,
                art,
                f"已停在第 {i}/{batch['count']} 张。可以调整方向，也可以从下一张继续。",
            )
        else:
            design._write(pipeline, row, art)


def advance(pipeline, row, cli, art, material):
    key = row["id"]
    try:
        if not art["task"].get("batch"):
            _decide(pipeline, row, cli, art, material)
        else:
            _draw_one(pipeline, row, cli, art, material)
    except (InvalidReference, InvalidState, AgentError, OSError, ValueError, sqlite3.Error) as exc:
        with pipeline.review_lock, pipeline.db.tx():
            current = _current(pipeline, key, art)
            if current:
                # Re-read after rollback; don't leak a partially updated pick into stored state.
                saved = current["design"]
                reason = design._clean(str(exc), 450)
                if saved.get("task", {}).get("message") and not saved["task"].get("batch"):
                    _dialog(saved, "user", saved["task"]["message"])
                if saved.get("task", {}).get("batch"):
                    b = _find(saved, saved["task"]["batch"])
                    reason += f"\n已保留 {len(b['cards'])}/{b['count']} 张。核对原因后，可续画缺少的部分或另开一批。"
                _return(pipeline, current, saved, reason, error=True)
    return False
