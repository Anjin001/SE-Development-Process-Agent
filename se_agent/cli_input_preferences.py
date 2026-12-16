"""Scoped local preference; never model authority or a dispatch/QA input."""
import hashlib
import json
from .contracts import InvalidState
from .project_profile import project_profile, profile_support_issue

LABELS={"stdin":"启动后输入一行","argv":"在命令后填写参数","unknown":"还没确定"}

def read_binding(database,db,key):
    row=db.execute("SELECT payload FROM steward_jobs WHERE id=?",(key,)).fetchone()
    if not row: raise InvalidState("找不到当前主理任务。")
    j=json.loads(row["payload"])
    pid=j.get("project_id")
    if (j.get("status"),j.get("stage"),j.get("gate"))!=("gate","start","plan") or not pid or j.get("run_id") or j.get("clarification_scope") or (j.get("summary") or {}).get("mode")!="real":
        raise InvalidState("当前不是尚未开工的真实 CLI 方案。")
    if db.execute("SELECT 1 FROM runs WHERE project_id=?",(pid,)).fetchone():
        raise InvalidState("此入口只记录首轮开工前偏好。")
    rr=db.execute("SELECT payload FROM workspace_reviews WHERE id=?",(pid,)).fetchone()
    pr=db.execute("SELECT id,version FROM plans WHERE project_id=? ORDER BY rowid DESC LIMIT 1",(pid,)).fetchone()
    if not rr or not pr: raise InvalidState("当前方案或计划不存在。")
    project=json.loads(rr["payload"])
    req=project["requirement"]
    if project_profile(req)!="cli" or profile_support_issue(req):
        raise InvalidState("当前项目不是受支持的 CLI。")
    spec=project["versions"][-1]
    p=database.get_plan(pid,pr["id"],pr["version"])["plan"]
    sr={k:spec[k] for k in ("id","version")}
    if (spec["status"]!="confirmed" or p["spec_ref"]!=sr or
        spec.get("requirement_ref")!={k:req[k] for k in ("id","version")} or
        j["summary"].get("plan_version")!=p["version"] or
        not p.get("base_commit") or
        not {"app/cli.py","tests/test_cli.py"}.issubset({w for t in p["tasks"] for w in t["write_paths"]})):
        raise InvalidState("方案已更新或不具备当前 CLI 计划。")
    import re
    decisions=[d for d in spec["decisions"] if str(d.get("scope","")).startswith("主理决定") and re.search("回车|标准输入|启动|位置参数",d["scope"])]
    if len(decisions)!=1 or not isinstance(decisions[0].get("choice"),str) or not decisions[0]["choice"].strip():
        raise InvalidState("没有唯一可核对的输入决定。")
    d=decisions[0]
    ref=dict(project=pid,job=key,spec_id=sr["id"],spec_version=sr["version"],plan_id=p["id"],
             plan_version=p["version"],decision=d["id"],choice_sha256=hashlib.sha256(d["choice"].encode()).hexdigest())
    return ref,d["choice"]

def handle(database,key,payload=None):
    with database.tx() as db:
        ref,raw=read_binding(database,db,key)
        packed=json.dumps(ref,sort_keys=True,separators=(",",":"))
        if payload is None and not db.execute("SELECT 1 FROM sqlite_master WHERE name='cli_input_local_preferences' AND type='table'").fetchone():
            return {"ref":ref,"choice_text":raw,"local_preference":None,
                    "authenticated_consent":False,"authorizes_work":False,"qa_approval":False}
        db.execute("""CREATE TABLE IF NOT EXISTS cli_input_local_preferences
                   (job TEXT PRIMARY KEY, ref TEXT NOT NULL, choice TEXT NOT NULL)""")
        if payload is not None:
            if type(payload) is not dict or set(payload)!={"ref","choice"}:
                raise InvalidState("方案或决定已更新，请重新核对。")
            supplied=payload["ref"]
            if (type(supplied) is not dict or set(supplied)!=set(ref) or
                any(type(supplied[k]) is not type(v) or supplied[k]!=v for k,v in ref.items()) or
                type(payload["choice"]) is not str or payload["choice"] not in LABELS):
                raise InvalidState("方案或决定已更新，请重新核对。")
            db.execute("""INSERT INTO cli_input_local_preferences VALUES (?,?,?)
                       ON CONFLICT(job) DO UPDATE SET ref=excluded.ref,choice=excluded.choice""",
                       (key,packed,payload["choice"]))
        saved=db.execute("SELECT choice FROM cli_input_local_preferences WHERE job=? AND ref=?",(key,packed)).fetchone()
        return {"ref":ref,"choice_text":raw,"local_preference":saved["choice"] if saved else None,
                "authenticated_consent":False,"authorizes_work":False,"qa_approval":False}
