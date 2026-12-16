"""Validate actionable review feedback against the evidence shown to the reviewer."""
from .agent_client import AgentError


class ReviewEvidenceError(AgentError):
    """The model returned a finding that could not be tied to the candidate."""


def review_candidate(agent, task, artifacts, checks, *, guidance=None, validation_boundary=None):
    context = dict(task=task, artifacts=artifacts, validation_checks=checks)
    if guidance and any(guidance.values()):
        context["project_guidance"] = guidance
    if validation_boundary:
        context["validation_boundary"] = validation_boundary
    paths = {}
    for artifact in artifacts:
        for file in artifact.get("files", []):
            paths[file["path"]] = file["excerpt"]
        if "content" in artifact:
            for path in artifact["paths"]:
                paths[path] = artifact["content"]
    context["feedback_format"] = (
        "只复核当前 task 的产物和完成条件。构建说明按所写命令、路径与验收步骤复核；"
        "实际构建或启动证据由承担实跑验收的任务提交，除非当前任务明确要求。"
        "无关的改进建议、非用户指定的技术偏好请随批准意见给出。批准时给出 approved=true 和 reason。退回时附 findings 数组。每项有 requirement_id、path、"
        "observed、expected。observed 逐字引用该文件可见的一小段内容，或引用同路径实测记录的 check_id。"
        "expected 说明该需求预期的可验证行为。摘录省略不构成缺陷证据。"
    )
    if validation_boundary:
        context["feedback_format"] += (
            " 本轮只审核当前节点应当交付的证据。validation_boundary 指明另有独立节点承担的执行验收；"
            "不得以当前节点缺少由那个节点承担的证据为由拒收。当前节点源码、范围或明确要求的证据有缺陷，仍应据实退回。"
            "不得据此提前声称独立验收已完成。"
        )
    check_ids = {(check["path"], check["check_id"]) for check in checks}
    for _ in range(2):
        result = agent("steward_review", context)
        if (isinstance(result, dict) and type(result.get("approved")) is bool
                and isinstance(result.get("reason"), str) and result["reason"].strip()):
            reason = result["reason"].strip()
            if result["approved"]:
                return "approve", reason[:650]
            notes = []
            findings = result.get("findings")
            for item in findings if isinstance(findings, list) else []:
                if not isinstance(item, dict):
                    break
                ref, path, observed, expected = (item.get(k) for k in ("requirement_id", "path", "observed", "expected"))
                if not all(isinstance(v, str) and v.strip() for v in (ref, path, observed, expected)):
                    break
                if ref not in task["requirement_ids"] or not (
                    observed in paths.get(path, "") or (path, observed) in check_ids
                ):
                    break
                notes.append(f"{ref} {path}，依据 {observed[:150]}，预期 {expected[:160]}")
            if notes and len(notes) == len(findings):
                return "reject", ("\n".join(notes) + "\n" + reason)[:1550]
        context = {**context, "previous_verdict":str(result)[:1600],
                   "valid_check_refs":[list(pair) for pair in sorted(check_ids)],
                   "eligible_files":list(paths)}
        context["validation_error"] = "上一次结论缺字段或依据无法在所列文件/检查中定位。请仅修正复核结论。observed 只填一段连续源码或对应 valid_check_refs 的第二项，不要在 observed 内加行号、说明或省略号。"
    raise ReviewEvidenceError(f"{task['id']} 的评审意见未能引用对应源码或实跑记录。候选和实跑记录已保留。")
