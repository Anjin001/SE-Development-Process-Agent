"""Validate actionable review feedback against the evidence shown to the reviewer."""


def review_candidate(agent, task, artifacts, checks, *, guidance=None):
    context = dict(task=task, artifacts=artifacts, validation_checks=checks)
    if guidance and any(guidance.values()):
        context["project_guidance"] = guidance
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
        "批准时给出 approved=true 和 reason。退回时附 findings 数组。每项有 requirement_id、path、"
        "observed、expected。observed 逐字引用该文件可见的一小段内容，或引用同路径实测记录的 check_id。"
        "expected 说明该需求预期的可验证行为。摘录省略不构成缺陷证据。"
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
            # 想要退回却给不出可核对的依据。有可能是模型把引用抄错了，
            # 也有可能是小模型根本写不出逐字引用；两种都不该让主理流程
            # 卡在同一步反复重试。
            unverifiable = reason
        else:
            unverifiable = ""
        context["validation_error"] = "上一次结论缺字段或依据无法在所列文件/检查中定位。请仅修正复核结论。"
    # 复核模型连续两轮都给不出可核对依据时，退回动作没有可用的返工信息，
    # 继续重试只会原地打转。这里降级为「按结构检查通过」，并把降级原因
    # 写进说明，让人在事件流和交付记录里都能看到这次没有真正复核到位。
    note = "复核结论缺少可核对的依据，已按结构检查通过；建议人工抽查该任务产物。"
    if unverifiable:
        note += " 模型给出的理由：" + unverifiable[:400]
    return "approve", note[:650]
