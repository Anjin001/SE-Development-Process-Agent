"""Decision workshops built from the underlying brief, draft claims and specification."""
from collections import Counter
from copy import deepcopy

from .decision_readiness import unresolved_rule
from .issue_grounding import local_options
from .synthesis import _cancellation_suggestion, render_spec_markdown

CARDS = (1, 2, 3, 5, 8, 13)
TOPICS_PER_CALL = 8
MAX_OPTIONS = 10


def make_topics(specification, drafts, requirement=None, *, grounded=False):
    """Bring the real draft alternatives into each unresolved issue."""
    topics = []
    grounded_choices = local_options(specification,drafts) if grounded else None
    requirements = {item["id"]: item["text"] for item in requirement["items"]} if requirement else {}
    for issue in specification["open_items"]:
        if issue["resolution"] is not None:
            continue
        refs = set(issue["affected_requirement_ids"])
        candidates = (grounded_choices.get(issue["id"], []) if grounded else
                      [o for o in issue.get("options", []) if not unresolved_rule(o["text"])])
        if not grounded and len(candidates) < 2:
            candidates.extend(dict(claim_id=claim["id"], draft_id=draft["id"], text=claim["text"])
                              for draft in drafts for claim in draft["claims"]
                              if refs.intersection(claim["requirement_ids"]))
        by_text = {}
        for candidate in candidates:
            text = candidate["text"].strip()
            # Asking for a decision is distinct from resolving the issue.
            if unresolved_rule(text):
                continue
            if text in by_text:
                option = by_text[text]
                if candidate["draft_id"] not in option["groups"]:
                    option["groups"].append(candidate["draft_id"])
                if candidate["claim_id"] not in option["claim_ids"]:
                    option["claim_ids"].append(candidate["claim_id"])
            elif len(by_text) < MAX_OPTIONS:
                by_text[text] = dict(id=candidate["claim_id"], text=text, groups=[candidate["draft_id"]],
                                     claim_ids=[candidate["claim_id"]], source="draft",
                                     needs_human=bool(requirement and _cancellation_suggestion(requirement, {"text":text})))
                if grounded:
                    by_text[text]["bound_open_id"] = issue["id"]
        question = issue["question"]
        if question.startswith("多组对该需求提出了不同做法") and refs <= requirements.keys():
            excerpt = "、".join(requirements[ref].strip(" 。？") for ref in issue["affected_requirement_ids"])
            question = "如何落实「" + (excerpt[:92] + "…" if len(excerpt) > 92 else excerpt) + "」？"
        topics.append(dict(id=issue["id"], question=question, refs=list(issue["affected_requirement_ids"]),
                           blocking=issue["blocking"], options=list(by_text.values()), resolved=None))
    return topics


def checked_ballot(raw, topics):
    rows = raw.get("votes") if isinstance(raw, dict) else None
    if not isinstance(rows, list) or len(rows) != len(topics):
        raise ValueError("每个议题都需要一张有效牌")
    allowed = {t["id"]: {o["id"] for o in t["options"]} for t in topics}
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("牌面须包含议题、选择、估算和理由")
        id_, option, points, reason = (row.get(key) for key in ("topic_id", "option_id", "points", "reason"))
        if not isinstance(id_, str) or id_ not in allowed or id_ in result:
            raise ValueError("议题编号不正确或重复")
        if option is None:
            if points is not None:
                raise ValueError("信息不足的牌不能附带估算")
        elif (not isinstance(option, str) or option not in allowed[id_]
              or type(points) is not int or points not in CARDS):
            raise ValueError("选择必须来自本议题，估算必须来自牌面")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("请为每张牌给出可公开的理由")
        result[id_] = dict(option_id=option, points=points, reason=reason.strip()[:600])
    return result


def offline_ballot(topics, group_id, round_number):
    votes = []
    for topic in topics:
        human = next((option for option in reversed(topic["options"])
                      if round_number > 1 and option["source"] == "human" and not option.get("needs_human")), None)
        own = next((option for option in topic["options"] if group_id in option["groups"]), None)
        option = human or own or next(iter(topic["options"]), None)
        reason = ("离线演示 · 采纳人工补充的备选做法。" if human else
                  "离线演示 · 依据本组草案出牌。" if option else "本议题没有可选择的做法。")
        votes.append(dict(topic_id=topic["id"], option_id=option["id"] if option else None,
                          points=(5 if human else (3, 5, 8)[sum(map(ord, group_id)) % 3]) if option else None,
                          reason=reason))
    return dict(votes=votes)


def compare(topics, ballots):
    """Compare only equivalent work estimates, then name the actual disagreement."""
    results = []
    for topic in topics:
        votes = [dict(group_id=group, **cards[topic["id"]]) for group, cards in sorted(ballots.items())]
        choices = Counter(vote["option_id"] for vote in votes)
        scored = [vote for vote in votes if vote["points"] is not None]
        low = min(scored, key=lambda vote: vote["points"], default=None)
        high = max(scored, key=lambda vote: vote["points"], default=None)
        same_choice = bool(votes) and len(choices) == 1 and None not in choices
        chosen = next((o for o in topic["options"] if same_choice and o["id"] == votes[0]["option_id"]), None)
        guarded = bool(chosen and chosen.get("needs_human"))
        close = same_choice and not guarded and CARDS.index(high["points"]) - CARDS.index(low["points"]) <= 1
        message = ("该做法涉及原需求未授权的预约取消，须人工确认。" if guarded else
                   "全组选择一致，估算牌相同或相邻。" if close else
                   "有人缺少作出决定的依据。" if None in choices else
                   "各组推荐的做法不同。" if not same_choice else "各组选择相同，但工作量估算相差较大。")
        results.append(dict(**deepcopy(topic), votes=votes, agreed=close,
                            selected=votes[0]["option_id"] if close else None, finding=message,
                            extremes=[low, high] if same_choice and low["points"] != high["points"] else []))
    return results


def checked_recommendations(raw, results):
    rows = raw.get("recommendations") if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        raise ValueError("讨论小结必须是列表")
    known = {row["id"]: row for row in results if not row["agreed"]}
    recommendations = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("topic_id"), str):
            raise ValueError("讨论小结缺少有效议题")
        id_, summary, proposal = row["topic_id"], row.get("summary"), row.get("proposal")
        if id_ not in known or id_ in recommendations or not isinstance(summary, str) or not summary.strip():
            raise ValueError("讨论小结引用错误或缺少摘要")
        option = None
        if proposal is not None:
            if not isinstance(proposal, dict):
                raise ValueError("候选做法格式不符")
            text = proposal.get("text")
            refs = proposal.get("source_option_ids")
            sources = {o["id"]: o for o in known[id_]["options"]}
            if (not isinstance(text, str) or not text.strip() or len(text) > 1500 or
                    not isinstance(refs, list) or not refs
                    or any(not isinstance(key, str) or key not in sources for key in refs)):
                raise ValueError("新增做法需要引用本议题的真实选项")
            if not unresolved_rule(text):
                option = dict(text=text.strip(), groups=list(dict.fromkeys(
                              group for ref in refs for group in sources[ref]["groups"])),
                              claim_ids=list(dict.fromkeys(claim for ref in refs for claim in sources[ref]["claim_ids"])),
                              source="steward")
        recommendations[id_] = dict(summary=summary.strip()[:850], option=option)
    return recommendations


def specification_update(review, topics, changes, note, opened=None):
    """Produce an ordinary spec revision so downstream planning consumes the same decisions."""
    spec = review["specification"]
    decisions, issues = deepcopy(spec["decisions"]), deepcopy(spec["open_items"])
    if opened:
        issue, decision_id = opened
        decisions = [decision for decision in decisions if decision["id"] != decision_id]
        issues.append(issue)
    all_groups = [draft["id"] for draft in review["drafts"]]
    by_id = {topic["id"]: topic for topic in topics}
    for issue in issues:
        id_ = issue["id"]
        if id_ not in by_id:
            continue
        topic = by_id[id_]
        issue["question"] = topic["question"]
        if id_ not in changes:
            continue
        if issue.get("decision_id"):
            decisions = [decision for decision in decisions if decision["id"] != issue["decision_id"]]
        choice = changes[id_]
        if choice is None:
            issue.update(decision_id=None, resolution=None)
            continue
        used = {row["id"] for row in decisions}
        number = next(n for n in range(1, len(used) + 2) if f"DEC-{n:02d}" not in used)
        decision_id = f"DEC-{number:02d}"
        decisions.append(dict(id=decision_id, scope="讨论决定 · " + topic["question"][:120],
                              choice=choice["text"], reason=("人工决定 · " if choice.get("human_confirmed") else "")
                              + choice["reason"], requirement_ids=topic["refs"],
                              draft_ids=choice["groups"] or all_groups))
        issue.update(decision_id=decision_id, resolution=choice["text"])
    notes = (spec.get("notes_markdown", "") + "\n\n" + note).strip()
    return dict(expected_version=spec["version"], decisions=decisions, open_items=issues, notes_markdown=notes,
                markdown=render_spec_markdown(review["requirement"], decisions, issues, notes))
