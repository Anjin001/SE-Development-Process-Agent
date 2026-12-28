"""View sets are compositions over immutable job-local cards. A redraw never overwrites a card."""

from __future__ import annotations

from copy import deepcopy

from ..contracts import InvalidReference, InvalidState
from . import design, visual_brief as brief


def find(art, number):
    for group in art.get("view_sets", []):
        if str(group["number"]) == str(number):
            return group
    raise InvalidReference("未找到这套设计，请核对当前项目的图组编号。")


def sketch(art, value, picks=None):
    """Normalize only descriptive attributes. A model cannot dispatch or reference arbitrary files."""
    if not isinstance(value, dict) or not isinstance(value.get("views"), list) or not value["views"]:
        raise InvalidReference("请给出想看的视图和用途。可以先让主理人建议，再调整。")
    cards = {str(c["number"]): c for c in art.get("cards", []) if c.get("image")}
    views = []
    for i, entry in enumerate(value["views"], 1):
        item = entry if isinstance(entry, dict) else dict(prompt=entry)
        note = design._clean(item.get("prompt"), 2000)
        title = design._clean(item.get("title"), 100) or note[:40] or f"视图 {i}"
        v = dict(title=title, prompt=note)
        if item.get("number") and item.get("replace"):
            raise InvalidReference("同一个视图请选择保留或重画。")
        for key in ("number", "replace"):
            if item.get(key) is None or item[key] == "":
                continue
            card = cards.get(str(item[key]).strip().lstrip("#"))
            if not card:
                raise InvalidReference(f"「{title}」引用的原图不可用，请从本项目已有图片中选择。")
            v[key] = card["number"]
        views.append(v)
    # Only references explicitly attached to this draft can leave the project.
    refs = brief.resolve(art, value.get("refs", [])) if picks is None else picks
    result = dict(
        title=design._clean(value.get("title"), 100) or "新设计",
        views=views,
        brief=design._clean(value.get("brief"), 4200),
        keep=design._clean(value.get("keep", art.get("keep", "")), 1800),
        refs=[dict(number=x["number"], use=x["use"]) for x in brief.describe(art, refs)],
    )
    if value.get("based_on") is not None:
        result["based_on"] = find(art, value["based_on"])["number"]
    return result


def add(art, draft):
    groups = art.setdefault("view_sets", [])
    group = dict(deepcopy(draft), number=len(groups) + 1)
    groups.append(group)
    return group


def adoption(art, group):
    """The first view is the cover. Preserve every named use if a file fills several roles."""
    uses = {}
    for view in group["views"]:
        if not view.get("number"):
            raise InvalidState("这套设计还有未完成的视图，可续画或用已完成的图片另存一组。")
        role = view["title"]
        if view["prompt"] and view["prompt"] != role:
            role += " · " + view["prompt"]
        uses.setdefault(view["number"], []).append(role)
    return brief.resolve(art, [dict(number=n, use=" · ".join(roles)[:480]) for n, roles in uses.items()])


def supplement(art, group):
    """Propose a new composition without changing the cover or silently adopting drawing inputs."""
    current = design.selected(art)
    if not current:
        raise InvalidState("还没有已采用的主稿，可直接采用整组。")
    by_id = {p["id"]: p for p in current}
    for item in adoption(art, group):
        entry = by_id.setdefault(item["id"], dict(id=item["id"], use=""))
        usage = f"{group['title']} · {item['use']}"[:480]
        before = entry.get("use") or ""
        if usage not in before:
            entry["use"] = (before + "；" + usage if before else usage)[:480]
    return list(by_id.values())


def matching(art, applied):
    """Selection is explicit. Two proposals may share all their images and still differ."""
    number = art.get("adopted_view_set")
    if not number or not applied:
        return None
    group = next((g for g in art.get("view_sets", []) if g["number"] == number), None)
    if group and all(v.get("number") for v in group["views"]):
        try:
            if adoption(art, group) == applied:
                return group
        except InvalidReference:
            return None
    return None


def context(group):
    """Use the approved direction even when a separate interactive preview replaces the artwork page."""
    if not group:
        return ""
    return "\n".join(
        x
        for x in (
            f"已确认图组 {group['number']}《{group['title']}》",
            group.get("brief"),
            "统一特征 " + group["keep"] if group.get("keep") else "",
        )
        if x
    )


def summary(group):
    if not group:
        return None
    return dict(
        number=group["number"],
        title=group["title"],
        views=[dict(title=v["title"], number=v.get("number")) for v in group["views"]],
    )


def preview(art):
    sets = art.get("view_sets") or []
    if not sets:
        return {}
    return dict(
        latest=summary(sets[-1]), adopted=summary(matching(art, design.selected(art))), total=len(sets)
    )


def visible(art):
    """Only the index belongs in routine prompts, not the drawing history or raw images."""
    return [summary(g) for g in art.get("view_sets", [])]


def draw_plan(art, group, task, remaining):
    missing = [view for view in group["views"] if not view.get("number")]
    refs = brief.resolve(art, group["refs"])
    prompt = group["brief"] or "按各视图的具体用途表现同一设计。"
    plan = brief.plan(
        art,
        dict(title=group["title"], views=missing, brief=prompt, sequence=True, keep=group["keep"]),
        task,
        refs,
        remaining,
    )
    plan["view_set"] = group["number"]
    return plan


def link_sequence(art, plan):
    """An explicitly requested sequence is one set. Independent alternatives remain separate."""
    if not plan.get("sequence") or plan.get("view_set"):
        return
    if plan["count"] == 1:
        return
    from ..limits import MAX_INPUT_BYTES

    if plan["count"] - len(plan["views"]) > MAX_INPUT_BYTES // len('{"title":"视图"}'.encode()):
        raise InvalidReference("未列明的视图过多，超过本次请求容量。请按用途拆开出图。")
    views = [dict(v) for v in plan["views"]]
    views.extend(dict(title=f"视图 {i + 1}") for i in range(len(views), plan["count"]))
    group = add(
        art,
        sketch(
            art, dict(title=plan["title"], views=views, brief=plan["brief"], keep=plan["keep"]), plan["refs"]
        ),
    )
    plan["view_set"] = group["number"]


def frame(art, plan):
    """For a partial retry the next unfilled slot is authoritative, not the last card added."""
    group = find(art, plan["view_set"])
    anchor = group["views"][0].get("number")
    pending = next((v for v in group["views"] if not v.get("number")), None)
    if not pending:
        raise InvalidState("本组已经齐全，没有待画视图。")
    refs = []
    if anchor:
        refs.append(dict(number=anchor, use="这套设计的主视图，保持同一设计的身份、结构和表现方式"))
    if pending.get("replace"):
        refs.append(dict(number=pending["replace"], use="当前要重画的原视图，按修改意见处理指定部分"))
    refs = brief.resolve(art, refs)
    known = {x["id"] for x in refs}
    refs.extend(x for x in plan["refs"] if x["id"] not in known)
    return pending, refs


def received(art, plan, card):
    if plan.get("view_set"):
        view, _ = frame(art, plan)
        view["number"] = card["number"]
        if view.get("replace"):
            view["replaced"] = view.pop("replace")


def restore(art, source, mapping):
    """Re-link memberships by verified source ordinals, never apply a selection or a request."""
    if not source:
        return {}
    if not isinstance(source, list):
        raise InvalidReference("图组索引格式不正确。")

    def translated(n):
        if type(n) is not int or n not in mapping:
            raise InvalidReference("图组引用了索引以外的稿件，未恢复。")
        return mapping[n]

    groups = {}
    for raw in source:
        if not isinstance(raw, dict) or not isinstance(raw.get("views"), list):
            raise InvalidReference("请核对原图组中的视图列表。")
        clean = dict(
            title=raw.get("title"), brief=raw.get("brief"), keep=raw.get("keep", ""), views=[], refs=[]
        )
        for item in raw["views"]:
            if not isinstance(item, dict):
                raise InvalidReference("图组缺少对应的视图。")
            view = dict(title=item.get("title"), prompt=item.get("prompt"))
            for key in ("number", "replace"):
                if key in item:
                    view[key] = translated(item[key])
            clean["views"].append(view)
        for ref in raw.get("refs") or []:
            if not isinstance(ref, dict):
                raise InvalidReference("请核对图组参考。")
            clean["refs"].append(dict(number=translated(ref.get("number")), use=ref.get("use")))
        if raw.get("based_on") and type(raw["based_on"]) is int and raw["based_on"] in groups:
            clean["based_on"] = groups[raw["based_on"]]
        valid = sketch(art, clean)
        for view, raw_view in zip(valid["views"], raw["views"]):
            if "replaced" in raw_view:
                view["replaced"] = translated(raw_view["replaced"])
        found = next(
            (g for g in art.get("view_sets", []) if {k: v for k, v in g.items() if k != "number"} == valid),
            None,
        )
        groups[len(groups) + 1] = (found or add(art, valid))["number"]
    return groups
