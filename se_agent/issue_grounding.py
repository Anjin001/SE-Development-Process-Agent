"""Explicit OPEN-level decision evidence and conservative legacy replay."""
from collections import defaultdict
from copy import deepcopy
import re
import unicodedata

from .decision_readiness import unresolved_rule


def _key(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).strip()).rstrip("。.;；").casefold()


def local_options(specification, drafts):
    """Admit only exact draft claims explicitly linked to a single OPEN.

    REQ intersection is necessary, never sufficient. The same general text
    attached to multiple distinct questions or already used as a baseline is
    not proof of answering any of them.
    """
    claims = {(draft["id"], row["id"]):row for draft in drafts for row in draft["claims"]}
    keys = defaultdict(set)
    ids = defaultdict(set)
    known_choices = {_key(row["choice"]) for row in specification["decisions"]
                     if isinstance(row.get("choice"),str)
                     and row["id"] not in {i.get("decision_id") for i in specification["open_items"]}}
    valid = defaultdict(list)
    for issue in specification["open_items"]:
        for option in issue.get("options",[]):
            pair=(option.get("draft_id"),option.get("claim_id"))
            text=option.get("text")
            claim=claims.get(pair)
            if (not isinstance(text,str) or not text.strip() or not claim or claim["text"]!=text
                    or not set(issue["affected_requirement_ids"]).intersection(claim["requirement_ids"])
                    or unresolved_rule(text) or _key(text) in known_choices):
                continue
            id_=issue["id"]
            keys[_key(text)].add(id_)
            ids[pair].add(id_)
            valid[id_].append((option,pair))
    return {issue["id"]:[option for option,pair in valid[issue["id"]]
                         if len(keys[_key(option["text"])])==1 and len(ids[pair])==1]
            for issue in specification["open_items"]}


def eligible(option, topic_id, strict):
    """An estimate or a proposal from a person is not their confirmed answer."""
    return not (option.get("needs_human") or unresolved_rule(option["text"])) and (
        not strict or option.get("bound_open_id")==topic_id or option.get("human_confirmed") is True)


def read_issue_choices(result, pending, candidates):
    """Return only exact same-issue answers; abstentions and unsafe rows stay open.

    Legacy model choices still work only when they exactly match one of the
    explicit alternatives for the same issue. Never store model-supplied
    paraphrases as human answers or replace the original question.
    """
    rows = result.get("decisions") if isinstance(result,dict) else None
    known = {item["id"]:item for item in pending}
    if (not isinstance(rows,list) or len(rows)!=len(known)
            or any(not isinstance(row,dict) or not isinstance(row.get("id"),str) for row in rows)
            or {row["id"] for row in rows}!=known.keys()):
        return None
    taken={}
    for row in rows:
        id_=row["id"]
        state=row.get("status")
        if state=="needs_user":
            continue
        text,reason=row.get("choice"),row.get("reason")
        if (state not in (None,"resolved") or not isinstance(text,str) or not isinstance(reason,str)
                or not text.strip() or not reason.strip()):
            continue
        evidence=row.get("evidence")
        if state=="resolved" and (not isinstance(evidence,dict)
                                  or evidence.get("open_id")!=id_
                                  or not isinstance(evidence.get("claim_id"),str)):
            continue
        matches=[opt for opt in candidates.get(id_,[]) if text.strip()==opt["text"].strip()
                 and (state is None or opt["claim_id"]==evidence["claim_id"])]
        if not matches or unresolved_rule(text):
            continue
        taken[id_]=dict(choice=matches[0]["text"],reason=reason.strip()[:500])
    return taken


def legacy_unbound_rows(spec, topics=None):
    """Identify old model-only resolutions for a not-yet-approved draft.

    Actual human changes have priority: when an original topic receipt exists,
    a different current answer is not that old AI decision. No historical
    confirmed version is altered.
    """
    if not spec or spec.get("status")!="draft":
        return frozenset()
    receipts={t["id"]:t.get("resolved") for t in (topics or [])}
    choices={d["id"]:d for d in spec["decisions"]}
    result=set()
    for item in spec["open_items"]:
        d=choices.get(item.get("decision_id"))
        if not d or not item.get("resolution") or not d.get("scope","").startswith("讨论决定 · "):
            continue
        original=receipts.get(item["id"])
        if original and (original.get("human_confirmed") or original.get("text")!=d["choice"]
                         or original.get("bound_open_id")==item["id"]):
            continue
        # These are engine-generated provenance labels, not keywords in
        # arbitrary business choices. No explicit issue candidate existed.
        reason=d.get("reason","")
        auto=(reason.startswith("讨论轮数已到，主理人采用 ") or
              re.match(r"第 [0-9]+ 轮 · ",reason))
        if auto and not any(d["choice"].strip()==opt["text"].strip() for opt in item.get("options",[])):
            result.add(item["id"])
    return frozenset(result)


def reopen_payload(spec, reopened):
    issues=deepcopy(spec["open_items"])
    discard=set()
    for item in issues:
        if item["id"] in reopened:
            discard.add(item.pop("decision_id",None))
            item["resolution"]=None
    still_linked={i.get("decision_id") for i in issues}
    decisions=[deepcopy(d) for d in spec["decisions"] if d["id"] not in discard-still_linked]
    return dict(expected_version=spec["version"],markdown=spec["markdown"],decisions=decisions,
                open_items=issues,notes_markdown=spec.get("notes_markdown",""))
