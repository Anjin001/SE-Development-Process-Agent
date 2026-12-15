"""Pure guard for choosing fresh plan input. No mutation, authority or dispatch."""
from se_agent import linux_bwrap_contract as contract

DENIED={"propose_replan":False,"allow_start":False,"reuse_approval":False}

def evaluate(job, returned, current, *, qa_enabled, classifier, conflicts_resolved):
    if qa_enabled is not True or conflicts_resolved is not True:
        return dict(DENIED)
    if (job.get("stage")!="plan" or job.get("status") not in ("running","paused")
        or job.get("run_id") or job.get("runs") or job.get("releases")
        or "plan" not in job.get("settings",{}).get("gates",[])
        or "plan" in job.get("accepted",[]) or (job.get("confirmed_versions") or {}).get("plan")
        or job.get("reviewed_plan") or job.get("plan_checkpoint")):
        return dict(DENIED)
    spec=current.get("specification") or {}
    old_ref=returned.get("spec_ref") or {}
    expected=job.get("confirmed_spec_ref")
    if (not job.get("project_id") or current.get("id")!=job["project_id"]
        or returned.get("project_id")!=job["project_id"]
        or spec.get("status")!="confirmed" or old_ref.get("id")!=spec.get("id")
        or not isinstance(spec.get("id"),str) or not spec["id"]
        or type(spec.get("version")) is not int or type(old_ref.get("version")) is not int
        or old_ref["version"]<1 or old_ref["version"]>=spec["version"]
        or expected!={"id":spec["id"],"version":spec["version"]}):
        return dict(DENIED)
    if any(o.get("blocking") and o.get("resolution") is None for o in spec.get("open_items",[])):
        return dict(DENIED)
    rows=returned.get("tasks")
    if not contract.cli_slug(rows):
        return dict(DENIED)
    want=contract.suffixes(None)
    conditions=[t.get("completion_condition") for t in rows]
    if not all(isinstance(s,str) and s.count(contract.POLICY)==1
              and s.endswith(contract.POLICY+suffix) for s,suffix in zip(conditions,want)):
        return dict(DENIED)
    # Require the exact generated blank T2/T3, not an old authored prefix that
    # may contain conflict or work not safe to discard without explicit review.
    if any(conditions[i]!=contract.POLICY+contract.UNFROZEN for i in (1,2)):
        return dict(DENIED)
    new_channel=classifier(current)
    if new_channel not in ("stdin","argv"):
        return dict(DENIED)
    return {"propose_replan":True,"plan_input":"regenerate_from_current_spec",
            "current_spec_ref":dict(expected),"channel":new_channel,
            "allow_start":False,"reuse_approval":False,
            "requires_fresh_plan_review":True,"requires_independent_and_sandbox_gates":True}


def eligible(job, project, source, authorization, *, runs, releases, agent_ready, old_confirmed):
    """Read-only binding of locally pinned human evidence and the captured return."""
    from hashlib import sha256

    feedback = job.get("spec_return") or {}
    returned = job.get("returned_plan") or {}
    decision = (project.get("review") or {}).get("specification") or {}
    confirm = {"id":decision.get("id"), "version":decision.get("version")}
    owner = job.get("project_id")
    answer = feedback.get("user_choice")
    handoff = feedback.get("handoff_id")
    if (not isinstance(authorization, str) or not authorization or not isinstance(answer,str)
        or not answer.strip() or not isinstance(handoff,str) or not isinstance(owner,str)
        or not isinstance(source, dict) or agent_ready is not True or old_confirmed is not True):
        return dict(DENIED)
    tags=authorization.split(":")
    if len(tags)!=4 or tags[:3]!=[owner,handoff,sha256(answer.encode("utf-8")).hexdigest()] or tags[3] not in ("argv","stdin"):
        return dict(DENIED)
    delivered_reply=any(m.get("role")=="user" and m.get("text")==answer
                        and type(m.get("time")) in (int,float)
                        and type(feedback.get("created_at")) in (int,float)
                        and m["time"] > feedback["created_at"] for m in job.get("messages",[]))
    changes=feedback.get("changes")
    declared_choices={f"{d['id']}：{d['choice']}" for d in decision.get("decisions",[])
                      if isinstance(d,dict) and isinstance(d.get("id"),str) and isinstance(d.get("choice"),str)
                      and contract.exclusive_compound_channel(d["choice"])==tags[3]}
    if (not delivered_reply or not isinstance(changes,list) or len(changes)!=1 or changes[0] not in declared_choices):
        return dict(DENIED)
    source_ref={"id":source.get("id"),"version":source.get("version")}
    old_spec=source.get("spec_ref") or {}
    latest=(project.get("planning") or {}).get("plan") or {}
    if ((project.get("id") or (project.get("review") or {}).get("id")) != owner
        or source.get("project_id")!=owner or feedback.get("source_plan")!=source_ref
        or feedback.get("spec_id")!=confirm["id"] or feedback.get("source_version")!=old_spec.get("version")
        or returned.get("spec_version")!=old_spec.get("version")
        or feedback.get("confirmed_version")!=confirm["version"] or feedback.get("revised_version")!=confirm["version"]
        or feedback.get("pending") is not False or feedback.get("question") or feedback.get("result_plan")
        or feedback.get("source_run") or feedback.get("kind")
        or job.get("revision_base_run") or job.get("revision_base_commit") or job.get("delivery")
        or job.get("gate") or job.get("clarification_hold")
        or latest.get("spec_ref")!=old_spec
        or {"id":latest.get("id"),"version":latest.get("version")}!=source_ref):
        return dict(DENIED)
    rows=returned.get("tasks")
    if not isinstance(rows,list) or not all(isinstance(t,dict) for t in rows):
        return dict(DENIED)
    summary=[{k:t[k] for k in ("id","title","completion_condition") if k in t} for t in rows]
    if feedback.get("tasks")!=summary:
        return dict(DENIED)
    return evaluate({**job,"runs":runs,"releases":releases,"confirmed_spec_ref":confirm},
                    {**returned,"project_id":owner,"spec_ref":old_spec},
                    {"id":owner,"specification":decision}, qa_enabled=True,
                    classifier=contract.input_channel, conflicts_resolved=contract.input_channel({"specification":decision})==tags[3])
