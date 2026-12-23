"""Choose relevant passages without rewriting commitments or treating clues as instructions."""
from __future__ import annotations

from .retrieval import scores, terms
from ..outcome.protocol import dump

DOCUMENTS = (("implementation_plan", "technology"), ("product_proposal", "product"),
             ("specification", "specification"))


def question(data):
    """The current action, including a concrete counterexample, outranks boilerplate."""
    task = data.get("task") or {}
    if not isinstance(task, dict):
        return ""
    fields = [task.get("title"), task.get("completion_condition"), data.get("current_subtask")]
    fields.extend(data.get(k) for k in ("instructions", "decision_context", "resolutions"))
    if isinstance(data.get("subtasks"), list):
        fields.extend(s for s in data["subtasks"] if isinstance(s, dict)
                      and s.get("id") and s.get("id") == data.get("current_subtask"))
    feedback = data.get("review_feedback")
    if isinstance(feedback, dict):
        fields.append(feedback.get("problem"))
    recent = data.get("recent")
    if isinstance(recent, list) and recent and isinstance(recent[-1], dict):
        fields.extend(recent[-1].get(k) for k in ("problem", "hint"))
    return " ".join(x if isinstance(x, str) else dump(x) for x in fields if x)


def select(data, sources):
    """Remove exact copies, then keep passages adding distinct clues to this particular question.

    Only preselected, individually addressable excerpts are eligible. Unclear
    scope, stale offsets, entire documents, and final acceptance stay as sent.
    The host persists the full originals and an audit of redirected passages.
    """
    task = data.get("task")
    if (not isinstance(task, dict) or task.get("phase") != "development"
            or data.get("action") not in ("implement", "repair", "review")):
        return data, []
    query = question(data)
    if not query:
        return data, []
    result = dict(data)
    notes = []
    keywords = terms(query)
    for field, name in DOCUMENTS:
        view, raw = data.get(field), sources.get(name)
        if not isinstance(view, dict) or view.get("reference") != name or not raw:
            continue
        pieces = view.get("excerpts")
        if not isinstance(pieces, list) or len(pieces) < 2:
            continue
        if not all(isinstance(p, dict) and isinstance(p.get("text"), str) and p["text"]
                   and type(p.get("start")) is int and p["start"] >= 0
                   and raw.startswith(p["text"], p["start"]) for p in pieces):
            continue
        weights = scores(query, [p["text"] for p in pieces], expand=False)
        ordered = sorted(range(len(pieces)), key=lambda i: -round(weights[i][0], 10))
        if not weights[ordered[0]][0]:
            continue
        chosen, seen, moved = [], set(), []
        for i in ordered:
            piece = pieces[i]
            shared = keywords.intersection(terms(piece["text"]))
            # Similar wording may qualify or contradict a previous statement.
            # Merge only literal copies. Keep all distinct matching passages.
            if shared and piece["text"] not in seen:
                seen.add(piece["text"])
                chosen.append(piece)
            else:
                moved.append(piece["start"])
        if not chosen or not (moved or view.get("index")):
            continue
        # Keep the author's sequence, including qualifications such as "except ...".
        chosen.sort(key=lambda p: p["start"])
        # No additional index containing unrelated headings is necessary. The
        # whole section index remains available via project_reference.
        shorter = {k: v for k, v in view.items() if k != "index"}
        shorter["excerpts"] = chosen
        if len(dump(shorter)) >= len(dump(view)):
            continue
        result[field] = shorter
        notes.append(dict(source=name, retained=[p["start"] for p in chosen],
                          lookup=sorted(moved), index_on_demand=bool(view.get("index")),
                          saved=len(dump(view)) - len(dump(shorter))))
    return result, notes


def availability(data, catalog, *, lookup):
    """Distinguish a retrievable document, a partial inline extract and an unavailable source."""
    result = {}
    for field, name in DOCUMENTS:
        text = catalog.get(name)
        if not text:
            continue
        sent = data.get(field)
        if name == "product" and not sent:
            sent = data.get("product_excerpt")
        if sent == text:
            result[name] = "inline"
        elif isinstance(sent, dict) and sent.get("excerpts"):
            result[name] = "excerpt_lookup" if lookup else "excerpt_only"
        else:
            result[name] = "lookup" if lookup else "unavailable"
    return result
