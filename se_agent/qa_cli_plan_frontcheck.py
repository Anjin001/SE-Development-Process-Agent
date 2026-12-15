"""Standalone QA-only diagnostic; cannot approve or change a plan."""
from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from . import linux_bwrap_contract as policy
from .project_profile import project_profile, profile_support_issue
from .contracts import InvalidState

HINT = (
    "本次使用隔离 QA 的单功能 Python CLI，规划一个业务模块及单测。"
    "模块 file_paths 精确写 app/features/<slug>.py 及 tests/test_feature_<slug>.py；"
    "两处 <slug> 相同，按实际业务命名，使用小写字母、数字、下划线，首位为字母。"
    "工作台另加入口、验收和文档，不要重复声明。"
    "如现有用户路径或交付范围不能在此能力下保持，就不拟合该计划。"
    "按确认版规格保留真实输入和输出；不得代选输入、扩充替代通道、修改任何门禁或声称测试已执行。"
)
STDIN_HANDOFF = (
    "确认的单行 stdin 入口已有固定集成契约：入口只把首行原文交给业务函数。"
    "模块的公开函数因此接收一个行字符串；在模块内解析字段、执行完整校验及结算。"
    "在工作包里写清返回值和可区分的错误，不要让入口另行拆整数或改变已确定的通道。"
    "正式进程的独立验收用例应保持输入写端开启，提交并刷新一行后在有界时间内检查退出码和输出，"
    "不等 EOF、不把这项预期写成已通过。"
)

def guidance(*, mode_enabled, profile, review=None):
    if mode_enabled is not True or profile != "cli":
        return None
    return HINT + ("\n" + STDIN_HANDOFF if review is not None and policy.input_channel(review) == "stdin" else "")

def diagnose(rows, review, *, mode_enabled, profile, generated=True):
    if guidance(mode_enabled=mode_enabled,profile=profile) is None:
        return {"state":"out_of_scope"}
    if not generated:
        return {"state":"paused","reasons":["missing_current_valid_model_plan"]}
    reasons=[]
    slug=policy.cli_slug(rows)
    channel=policy.input_channel(review)
    if slug is None:reasons.append("unsupported_isolated_cli_structure")
    if channel not in {"stdin","argv"}:reasons.append("current_confirmed_single_channel_unproven")
    if slug and channel in {"stdin","argv"}:
        for row,suffix in zip(rows,policy.suffixes(channel)):
            condition=row.get("completion_condition")
            if (not isinstance(condition,str) or condition.count(policy.POLICY)!=1
                or not condition.endswith(policy.POLICY+suffix)):
                reasons.append("missing_exact_isolation_suffix")
                break
    if reasons:return {"state":"paused","reasons":reasons}
    return {"state":"ready_for_independent_review_only","slug":slug,"channel":channel}


MESSAGES = {
    "unsupported_isolated_cli_structure": "计划文件、任务依赖或验收结构不在当前隔离能力范围内",
    "current_confirmed_single_channel_unproven": "当前确认方案未通过唯一输入方式核对；不会替你选择",
    "missing_exact_isolation_suffix": "计划的隔离验收约束缺失、不完整或已变更",
    "missing_current_valid_model_plan": "本轮没有可独立复核的有效规划，未采用通用备用计划",
}

def require_ready(rows, review, *, profile, generated=True):
    result = diagnose(rows, review, mode_enabled=policy.active(), profile=profile, generated=generated)
    if result["state"] == "paused":
        detail = "；".join(MESSAGES[r] for r in result["reasons"])
        raise InvalidState("隔离 CLI 计划已停止，未批准开工：" + detail + "。",
                           failure_code="QA_CLI_PLAN_NOT_READY", reasons=result["reasons"])


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()

@contextmanager
def snapshot(path):
    # Each response uses one real SQLite snapshot, even if a concurrent writer
    # commits after the first SELECT. No ORM helpers that generate a plan.
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True)) as db:
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        try:yield db
        finally:db.rollback()

def _read(db,job_id,expected):
    row=db.execute("SELECT payload FROM steward_jobs WHERE id=?",(job_id,)).fetchone()
    if not row:return {"state":"out_of_scope"}
    job=json.loads(row[0]);pid=job.get("project_id")
    valid_window=(job.get("stage"),job.get("status"),job.get("gate")) in (
        ("confirm","gate","spec"),("plan","failed",None),("plan","paused",None),("start","gate","plan"))
    if (job.get("id")!=job_id or not valid_window or not pid or job.get("run_id") or job.get("clarification_scope") not in (None,"ask_first")
            or job.get("settings",{}).get("mode")=="mock" or "plan" in job.get("accepted",[])
            or (job.get("confirmed_versions") or {}).get("plan")
            or db.execute("SELECT 1 FROM runs WHERE project_id=?",(pid,)).fetchone()):
        return {"state":"out_of_scope"}
    row=db.execute("SELECT payload FROM workspace_reviews WHERE id=?",(pid,)).fetchone()
    if not row:return {"state":"out_of_scope"}
    project=json.loads(row[0]); req=project["requirement"]
    if project["id"]!=pid or project_profile(req)!="cli" or profile_support_issue(req) or not project.get("versions"):
        return {"state":"out_of_scope"}
    spec=project["versions"][-1];sr={k:spec[k] for k in ("id","version")}
    stored=db.execute("SELECT * FROM plans WHERE project_id=? ORDER BY rowid DESC LIMIT 1",(pid,)).fetchone()
    disk_tasks=[] if stored is None else db.execute(
        "SELECT * FROM plan_tasks WHERE project_id=? AND plan_id=? AND plan_version=? ORDER BY position,id",
        (pid, stored["id"], stored["version"])).fetchall()
    plan_ref=None if stored is None else {"id":stored["id"],"version":stored["version"]}
    # The read receipt must expire for a gate move or replacement of the
    # reviewed reference even if the on-disk requirement/spec/plan are unchanged.
    job_review = {k:job.get(k) for k in ("stage","status","gate","reviewed_plan","plan_checkpoint",
        "restart","accepted","confirmed_versions","run_id")}
    job_review["summary"] = {k:(job.get("summary") or {}).get(k) for k in ("mode","plan_version")}
    ref={"job":job_id,"job_review_sha256":digest(job_review),"project":pid,"requirement":{"id":req["id"],"version":req["version"],"sha256":digest(req)},
         "spec":{**sr,"sha256":digest(spec)},
         "plan":None if stored is None else {**plan_ref,"sha256":digest([dict(stored),[dict(x) for x in disk_tasks]])}}
    if expected is not None and digest(ref)!=digest(expected):
        return {"state":"stale_reference"}
    def viewed(state,**kw):return {"state":state,"ref":ref,**kw}
    if (spec["status"]!="confirmed" or spec.get("requirement_ref")!={k:req[k] for k in ("id","version")}
            or any(x.get("blocking") and x.get("resolution") is None for x in spec["open_items"])):
        return viewed("pending_current_spec")
    if stored is None or (stored["spec_id"],stored["spec_version"])!=(sr["id"],sr["version"]):
        return viewed("no_current_materialized_plan")
    tasks=[]
    for item in disk_tasks:
        row=dict(item)
        for k in ("depends_on","open_item_ids","write_paths","outputs"):
            row[k]=json.loads(row[k])
        row["review_required"]=bool(row["review_required"])
        tasks.append(row)
    outcome=diagnose(tasks,{"specification":spec},mode_enabled=True,profile="cli")
    if outcome["state"]=="paused":
        return viewed("paused",reasons=outcome["reasons"])
    # A structurally valid fallback baseline or borrowed history is not a
    # ready workflow. Require same app-selected current plan in its plan gate.
    # This reports shape only, never actual approval or permission.
    if ((job["stage"],job["status"],job["gate"])!=("start","gate","plan")
        or job.get("reviewed_plan")!=plan_ref or (job.get("summary") or {}).get("mode")!="real"
        or (job.get("summary") or {}).get("plan_version")!=plan_ref["version"]
        or not stored["base_commit"] or job.get("plan_checkpoint")):
        return viewed("materialized_plan_not_bound_to_current_gate")
    return viewed("ready_for_independent_review_only",channel=outcome["channel"],slug=outcome["slug"])


def review_status(path, job_id, query):
    """Read one persistent snapshot; return only sanitized diagnostic state."""
    def error(code, reason):
        return code, {"state": reason}

    permitted = {"project", "spec", "version", "snapshot"}
    if (not isinstance(query, dict) or not {"project", "spec", "version"} <= set(query)
            or set(query) - permitted or any(len(v) != 1 for v in query.values())):
        return error(400, "invalid_scope")
    q = {k: v[0] for k, v in query.items()}
    if (not re.fullmatch(r"[a-f0-9]{32}", job_id)
            or not re.fullmatch(r"[a-f0-9]{32}", q["project"])
            or not re.fullmatch(r"SPEC-[a-f0-9]{8}", q["spec"])
            or not re.fullmatch(r"[1-9][0-9]{0,8}", q["version"])
            or ("snapshot" in q and not re.fullmatch(r"[a-f0-9]{64}", q["snapshot"]))):
        return error(400, "invalid_scope")
    with snapshot(path) as db:
        observed = _read(db, job_id, None)
    ref = observed.get("ref")
    if not ref:
        return error(404, "not_available")
    if (q["project"], q["spec"], int(q["version"])) != (
            ref["project"], ref["spec"]["id"], ref["spec"]["version"]):
        return error(409, "stale_scope")
    current = digest(ref)
    if "snapshot" in q and q["snapshot"] != current:
        return error(409, "stale_scope")
    result = {k: observed[k] for k in ("state", "channel", "reasons") if k in observed}
    result["snapshot"] = current
    return 200, result
