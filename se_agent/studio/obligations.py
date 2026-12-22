"""Evidence-preserving views of the signed-off product, not a second specification."""

from ..outcome.protocol import dump, redact


def _unique(items):
    found, repeated = {}, set()
    for row in items:
        key = row.get("id") if isinstance(row, dict) else None
        if isinstance(key, str) and key:
            if key in found:
                repeated.add(key)
            found[key] = row
    return {k: v for k, v in found.items() if k not in repeated}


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
