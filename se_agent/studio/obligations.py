"""Evidence-preserving views of the signed-off product, not a second specification."""

import re

from ..outcome.protocol import digest, dump, redact
from ..synthesis import render_spec_markdown


def _unique(items):
    found, repeated = {}, set()
    for row in items:
        key = row.get("id") if isinstance(row, dict) else None
        if isinstance(key, str) and key:
            if key in found:
                repeated.add(key)
            found[key] = row
    return {k: v for k, v in found.items() if k not in repeated}


def planning_view(inputs, notes, sources):
    """Share literal copies in the planner's read view without editing the signed record."""
    if sources is None:
        return inputs
    decisions, answers = inputs.get("decisions"), inputs.get("answers")
    if not isinstance(decisions, list) or not isinstance(answers, list):
        return inputs
    view = dict(inputs)
    plan = inputs.get("plan")
    if isinstance(plan, str) and plan and isinstance(notes, str):
        try:
            rendered = render_spec_markdown({"markdown": inputs["requirement"]}, decisions, answers, notes)
        except (KeyError, AttributeError, TypeError):
            # A legacy specification may not have all the fields needed to rebuild it.
            rendered = None
        reference = dict(reference="specification", from_fields=["requirement", "decisions", "answers"])
        if notes:
            reference["notes"] = notes
        if rendered == plan and len(dump(reference)) < len(dump(plan)):
            sources["specification"] = redact(plan)
            view["plan"] = reference
    iteration = inputs.get("iteration")
    changes = iteration.get("changes") if isinstance(iteration, dict) else None
    if isinstance(changes, list) and changes:
        known = _unique(decisions)
        revised = []
        for change in changes:
            matches = [key for key, row in known.items() if row.get("choice") == change]
            if isinstance(change, str) and change and len(matches) == 1:
                change = dict(see_choice=matches[0])
            revised.append(change)
        compact = dict(iteration, changes=revised, reference="iteration")
        if len(dump(compact)) < len(dump(iteration)):
            sources["iteration"] = dump(redact(iteration))
            view["iteration"] = compact
    return view


def links(decisions, proposed=None):
    """Annotate related clauses, never let a planner retire a product commitment.

    Historical specifications may have no links. A literal reference is useful
    for navigating those, but is not evidence of replacement.
    """
    known = _unique(decisions or [])
    pairs = {}
    for update in proposed if isinstance(proposed, list) else []:
        if not isinstance(update, dict):
            continue
        a, b, scope = (update.get(k) for k in ("earlier", "later", "scope"))
        if (isinstance(a, str) and isinstance(b, str) and a != b and a in known and b in known
                and isinstance(scope, str) and scope.strip()):
            pairs[a, b] = dict(earlier=a, later=b, scope=redact(scope.strip()), source="planner")
    for b, row in known.items():
        for a in re.findall(r"(?<![0-9A-Za-z_-])DEC-\d+(?![0-9A-Za-z_-])", str(row.get("choice") or "")):
            if a in known and a != b:
                pairs.setdefault((a, b), dict(related=a, mentioned_by=b, source="cross_reference"))
    return list(pairs.values())


def history(current, prior):
    """Compute an auditable delta from the selected parent, never a sibling run."""
    before, after = (_unique(values or []) for values in (prior, current))
    return dict(
        added=[k for k in after if k not in before],
        revised=[dict(id=k, previous=before[k], current=after[k]) for k in after if k in before
                 and any(before[k].get(field) != after[k].get(field) for field in ("choice", "scope"))],
        retired=[before[k] for k in before if k not in after],
    )


def precedence(confirmed, changes, delta=None):
    """Give role-specific consumers the same reading order and keep the raw words."""
    if not isinstance(confirmed, dict):
        return {}
    view = {}
    if delta:
        revised = [r["id"] for r in delta.get("revised", [])]
        if revised:
            view["revised"] = revised
        if delta.get("added"):
            view["added"] = delta["added"]
    if changes:
        view["changes"] = [v for v in changes if v.get("source") == "planner"]
        mentions = {}
        for link in changes:
            if link.get("source") == "cross_reference":
                mentions.setdefault(link["mentioned_by"], []).append(link["related"])
        if mentions:
            view["read_together"] = mentions
    if confirmed.get("resolutions"):
        view["user_updates"] = [x["uid"] for x in confirmed["resolutions"] if isinstance(x, dict) and x.get("uid")]
    return {k: v for k, v in view.items() if v}


def concise(confirmed, sources):
    """Remove rationale only when lookup is available. Reference literal duplicates only."""
    if not isinstance(confirmed, dict) or not isinstance(confirmed.get("decisions"), list):
        return confirmed, {}
    decisions = confirmed["decisions"]
    answers = confirmed.get("answers")
    known = _unique(decisions)
    if not known:
        return confirmed, {}
    result = dict(confirmed)
    copies = []
    if isinstance(answers, list):
        items = []
        for row in answers:
            key = row.get("decision_id") if isinstance(row, dict) else None
            target = known.get(key) if isinstance(key, str) else None
            if (target and row.get("resolution") and row.get("question")
                    and row["resolution"] == target.get("choice") and row["question"] == target.get("scope")):
                compact = {k: v for k, v in row.items() if k not in ("question", "resolution")}
                compact["see"] = key
                copies.append(row.get("id") or key)
                row = compact
            items.append(row)
        if copies:
            result["answers"] = items
    rationale = []
    if sources is not None:
        items = []
        for item in decisions:
            if (isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"] in known
                    and item.get("choice") and (item.get("reason") or item.get("draft_ids"))):
                rationale.append(item["id"])
                item = {k: v for k, v in item.items() if k not in ("reason", "draft_ids")}
            items.append(item)
        if rationale:
            result["decisions"] = items
            result["reference"] = "agreements"
    if not copies and not rationale:
        return confirmed, {}
    if copies:
        result["see_note"] = "see 指向同文决定中的 scope 和 choice。"
    saved = len(dump(confirmed)) - len(dump(result))
    if saved <= 0:
        return confirmed, {}
    if rationale and "agreements" not in sources:
        sources["agreements"] = dump(redact(confirmed))
    return result, dict(exact_copies=copies, reasons_on_demand=rationale, saved_chars=saved)


def distribute(original, view, allocation, context, sources, *, extra=()):
    """Use a steward's reading list only when the exact original can be fetched.

    This is a view, independent of the task's trace links. Requiring an exact
    source match also makes older clients, drafts and stale plans fail open.
    """
    if not allocation or not isinstance(original, dict) or not sources:
        return view, {}
    rows = original.get("decisions")
    raw = sources.get("agreements", "")
    if (not rows or digest(redact(rows)) != allocation.get("revision") or
            dump(redact(rows)) not in raw or original.get("resolutions")):
        return view, {}
    known = _unique(rows)
    assigned, shared = allocation["assigned"], allocation["shared"]
    if (not assigned or len(known) != len(rows)
            or any(not isinstance(k, str) or k not in known for k in [*shared, *assigned, *extra])):
        return view, {}
    keep = set(shared) | set(assigned) | set(extra)
    keep.update(context.get("added", ()))
    keep.update(context.get("revised", ()))
    for item in context.get("changes", ()):
        keep.update([item["earlier"], item["later"]])
    for key, referenced in context.get("read_together", {}).items():
        keep.update([key, *referenced])
    # A deduplicated answer must always point at a visible choice.
    for answer in view.get("answers") or ():
        if isinstance(answer, dict) and isinstance(answer.get("see"), str):
            keep.add(answer["see"])
    inline, index = [], []
    for row in view["decisions"]:
        key = row["id"]
        if key in keep or not row.get("scope") or not row.get("choice"):
            inline.append(row)
        else:
            start = raw.find(dump(redact(known[key])))
            if start < 0:
                return view, {}
            index.append(dict(id=key, scope=row["scope"], start=start))
    if not index:
        return view, {}
    candidate = dict(view, decisions=inline, reference="agreements", other_decisions=index,
                     lookup="其他分支决定仍有效。涉及对应范围时用 project_reference 查 agreements 的 start 处原文。")
    saving = len(dump(view)) - len(dump(candidate))
    if saving <= 0:
        return view, {}
    return candidate, dict(assigned=assigned, shared=shared, added=list(extra),
                           inline=[r["id"] for r in inline], on_demand=index, saved_chars=saving)
