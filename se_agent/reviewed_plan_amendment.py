"""Strict evidence for an explicit completion-only review of a normal saved plan."""
from hashlib import sha256
import json

from .contracts import InvalidReference, InvalidState


def ref(value):
    return {"id":value["id"], "version":value["version"]}


def parse(value):
    keys = {"project_id", "spec_ref", "source_plan", "draft_plan"}
    if not isinstance(value, dict) or set(value) != keys:
        raise InvalidReference("复核请求只接受项目、规格、已复核计划及新草稿的精确引用。")
    if not isinstance(value["project_id"], str) or not 0 < len(value["project_id"]) <= 80:
        raise InvalidReference("项目引用无效。")
    for key in ("spec_ref", "source_plan", "draft_plan"):
        item = value[key]
        if (not isinstance(item, dict) or set(item) != {"id", "version"}
                or not isinstance(item["id"], str) or not 0 < len(item["id"]) <= 80
                or type(item["version"]) is not int or item["version"] < 1):
            raise InvalidReference("复核引用必须给出精确编号和正整数版本。", field=key)
    if (value["source_plan"]["id"] != value["draft_plan"]["id"]
            or value["source_plan"]["version"] >= value["draft_plan"]["version"]):
        raise InvalidReference("只能复核同一计划的新保存草稿。")
    return value


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def completion_delta(before, after):
    a,b = before["tasks"],after["tasks"]
    excluded = {"version", "tasks"}
    if ({k:v for k,v in before.items() if k not in excluded} !=
        {k:v for k,v in after.items() if k not in excluded}) or len(a) != len(b):
        raise InvalidState("此入口只复核现有任务的完成条件，不改变计划范围、规格、基准或并发。")
    changes=[]
    for old,new in zip(a,b):
        if {k:v for k,v in old.items() if k!="completion_condition"} != {
                k:v for k,v in new.items() if k!="completion_condition"}:
            raise InvalidState("此入口不能更改任务、负责人、需求、依赖、路径或产物。")
        if old["completion_condition"] != new["completion_condition"]:
            value=new["completion_condition"]
            if not isinstance(value,str) or not value.strip() or len(value)>4000:
                raise InvalidReference("完成条件必须为 1–4000 字。",task_id=new["id"])
            changes.append(dict(task_id=new["id"],title=new["title"],
                                requirement_ids=new["requirement_ids"],decision_ids=new["decision_ids"],
                                before=old["completion_condition"],after=value))
    if not changes:
        raise InvalidState("没有保存需要复核的完成条件变更。")
    return changes


def has_reviewed_delta(result, delta, decisions):
    """Require a real, specific review for every edited task, not just a yes."""
    # Any non-null return instruction contradicts approval, even with valid row proofs.
    if not isinstance(result,dict) or result.get("approved") is not True or result.get("return_to") is not None:
        return False
    if not isinstance(result.get("reason"),str) or not result["reason"].strip():
        return False
    rows=result.get("amendment_checks")
    if not isinstance(rows,list) or len(rows)!=len(delta):
        return False
    expected={t["task_id"]:t for t in delta}
    confirmed={d["id"]:set(d["requirement_ids"]) for d in decisions}
    seen=set()
    for row in rows:
        if not isinstance(row,dict) or set(row)!={"task_id","consistent","reason","decision_ids"}:
            return False
        item=row["task_id"]
        if (not isinstance(item,str) or item not in expected or item in seen or row["consistent"] is not True
                or not isinstance(row["reason"],str) or not row["reason"].strip() or len(row["reason"])>1200):
            return False
        allowed=set(expected[item]["requirement_ids"])
        relevant={i for i,reqs in confirmed.items() if reqs & allowed}
        cited=row["decision_ids"]
        if (not isinstance(cited,list) or any(not isinstance(r,str) or r not in relevant for r in cited)
                or len(set(cited))!=len(cited) or (relevant and not cited)):
            return False
        seen.add(item)
    return True
