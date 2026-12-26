"""Desktop workflow over the real job, branch and release stack with an offline transport."""

import json
import unittest
from pathlib import Path

import test_outcome_flow as flow

from se_agent.contracts import InvalidState
from se_agent.studio import design, documents, revisions


class StudioFlow(unittest.TestCase):
    setUp = flow.RealFlow.setUp
    close_server = flow.RealFlow.close_server
    wait = flow.RealFlow.wait
    wire = flow.RealFlow.wire

    def studio_wire(self, *, interrupt=False):
        wire = self.wire()
        original = wire._execute

        def simulated(workdir, prompt, on_event, **kwargs):
            nonlocal interrupt
            if prompt.startswith(design.DISCOVER):
                reply = json.dumps({
                    "samples": [{"question": "同一时段只能预约一次吗", "sample": "两人提交相同申请",
                                 "check": "核对成功的预约数量"}],
                    "interactive": False,
                }, ensure_ascii=False)
            elif prompt.startswith(documents.OVERVIEW):
                if "正式立项企划书" in prompt:
                    reply = "# 产品企划书\n\n预约后可以查看结果。\n\n## 验收矩阵"
                else:
                    if interrupt:
                        interrupt = False
                        from se_agent.agent_client import AgentError

                        raise AgentError("执行器连接已断开")
                    reply = "# 实施规划\n\n开发与复验分开。"
            elif prompt.startswith(revisions.REVIEW):
                reply = "保留查看预约，检查取消他人预约会被拒绝。"
            elif prompt.startswith(revisions.DECIDE):
                reply = "可以取消本人未开始的预约，其他人的订单仍受保护。"
            elif "综合各组方案与独立评审" in prompt:
                reply = json.dumps(
                    dict(
                        decisions=[{"choice": "预约后可查看本人的预约"}],
                        open_items=[{"question": "小屏上的反馈位置，实施时验证", "blocking": False}],
                    ),
                    ensure_ascii=False,
                )
            else:
                return original(workdir, prompt, on_event, **kwargs)
            wire.prompts.append(prompt)
            on_event("cli", dict(type="result", result=reply))
            return reply, None

        wire._execute = simulated
        return wire

    def start(self):
        return self.pipeline.start(
            "用户预约设备并查看结果",
            dict(
                discussion_mode="poker",
                studio=True,
                engine="outcome",
                delivery_directory=str(self.home / "delivery"),
            ),
        )["id"]

    def test_twin_documents_follow_confirmation_through_release(self):
        wire = self.studio_wire()
        job = self.start()
        ready = self.wait(job, "gate")
        self.assertEqual("spec", ready["gate"])
        data = documents.listing(self.pipeline, job)
        self.assertFalse(data["specification"]["open_items"][0]["blocking"])
        self.assertIsNone(data["specification"]["open_items"][0]["resolution"])
        self.assertEqual({"product", "technology"}, set(data["documents"]))
        self.assertEqual(2, len([p for p in wire.prompts if "简短的产品方案" in p]))
        self.assertFalse(any("组内建议" in p for p in wire.prompts))
        self.assertEqual(len(wire.prompts), ready["resource_usage"]["calls"])
        first = ready["confirmation"]
        edit = dict(kind="technology", content="# 保留原型，先验证兼容性", confirmation=first)
        updated = documents.edit(self.pipeline, job, edit)
        self.assertNotEqual(first, updated)
        with self.assertRaises(InvalidState):
            documents.edit(self.pipeline, job, edit)
        with self.assertRaises(InvalidState):
            self.pipeline.chat(job, "确认方案", "continue", confirmation=first)
        self.pipeline.chat(job, "确认方案", "continue", confirmation=updated)
        result = self.wait(job, "completed")
        release = Path(result["delivery"]["release_directory"])
        self.assertEqual(edit["content"], (release / "implementation-plan.md").read_text("utf8").strip())
        self.assertIn("验收矩阵", (release / "product-brief.md").read_text("utf8"))
        self.assertTrue(any("先验证兼容性" in s and "独立分支" in s for s in wire.prompts))
        self.assertEqual(len(wire.prompts), result["resource_usage"]["calls"])
        old = documents.listing(self.pipeline, job, first["documents"]["technology"])
        self.assertIn("开发与复验分开", old["content"])
        with self.assertRaises(InvalidState):
            documents.edit(self.pipeline, job, {**edit, "confirmation": updated})

    def test_preconfirm_revision_sends_current_edited_companions_and_keeps_history(self):
        wire = self.studio_wire()
        job = self.start()
        first = self.wait(job, "gate")
        edited = "# 接入说明\n\n优先核对已有导入器，不破坏旧项目。"
        previous = documents.edit(self.pipeline, job, dict(
            kind="technology", content=edited, confirmation=first["confirmation"]
        ))
        start = len(wire.prompts)
        self.pipeline.chat(job, "增加取消本人预约的操作", "revise")
        second = self.wait(job, "gate")
        self.assertEqual(second["gate"], "spec")
        self.assertNotEqual(second["confirmation"], previous)
        changed = [json.loads(p.splitlines()[-1]) for p in wire.prompts[start:]
                   if p.startswith(documents.OVERVIEW)]
        self.assertEqual(len(changed), 2)
        for data in changed:
            self.assertEqual(data["prior_technical_plan"], edited)
            self.assertIn("验收矩阵", data["prior_product"])
            self.assertIn("取消本人", data["iteration"]["reason"])
            self.assertNotIn("handoff_id", data["iteration"])
        self.assertEqual(documents.listing(self.pipeline, job, previous["documents"]["technology"])["content"], edited)

    def test_revision_with_prose_updates_two_documents_and_preserves_release(self):
        from se_agent.outcome.iterations import begin

        wire = self.studio_wire()
        job = self.start()
        ready = self.wait(job, "gate")
        self.pipeline.chat(job, "确认方案", "continue", confirmation=ready["confirmation"])
        base = self.wait(job, "completed")
        release = base["delivery"]
        old = Path(release["release_directory"]) / "source.zip"
        snapshot = old.read_bytes()
        nxt = begin(
            self.pipeline,
            base["project_id"],
            base["run_id"],
            dict(release_id=release["release_id"], text="增加取消自己预约的操作", studio=True),
        )
        rev = self.wait(nxt["id"], "gate")
        self.assertEqual("spec", rev["gate"])
        self.assertEqual(release["git_commit"], rev["iteration_base"]["commit"])
        pair = documents.listing(self.pipeline, nxt["id"])
        self.assertEqual({"product", "technology"}, set(pair["documents"]))
        self.assertTrue(any("其他人的订单" in d["choice"] for d in pair["specification"]["decisions"]))
        self.assertTrue(any("预约后可查看" in d["choice"] for d in pair["specification"]["decisions"]))
        self.assertTrue(
            any(
                "prior_product" in p and "验收矩阵" in p and "prior_technical_plan" in p for p in wire.prompts
            )
        )
        self.assertEqual(snapshot, old.read_bytes())
        self.assertEqual("completed", self.pipeline.public(job)["status"])

    def test_long_document_switches_strategy_and_resumes_at_the_unfinished_topic(self):
        from se_agent.agent_client import AgentError
        from se_agent.codebuddy_runtime import CodeBuddyRecoveryRequired

        wire = self.studio_wire()
        original = wire._execute
        requests = []

        def segmented(workdir, prompt, on_event, **kwargs):
            if prompt.startswith("你是主理人。之前整篇生成"):
                requests.append("outline")
                return "1. 场景与目标\n2. 提交与回退", None
            if prompt.startswith(documents.OVERVIEW) and "正式立项企划书" in prompt:
                if "分段续写" not in prompt:
                    requests.append("original")
                    raise CodeBuddyRecoveryRequired("调用超时")
                current = json.loads(prompt.splitlines()[-1])
                n = current["part"]
                requests.append(n)
                self.assertEqual(2, len(current["outline"]))
                if n == 1:
                    return "# 预约平台\n\n## 目标\n\n确保无冲突。", None
                self.assertIn("确保无冲突", current["previous_end"])
                if requests.count(2) == 1:
                    raise AgentError("本机应用中断")
                return "## 提交\n\n冲突时回滚。", None
            return original(workdir, prompt, on_event, **kwargs)

        wire._execute = segmented
        key = self.start()
        self.wait(key, "failed")
        self.assertFalse(documents.listing(self.pipeline, key)["history"])
        self.assertEqual(len(self.pipeline._read(key)["document_progress"]["sections"]), 1)
        self.pipeline.chat(key, "从断点继续", "continue")
        status = self.wait(key, "gate")
        self.assertEqual(status["gate"], "spec")
        self.assertEqual(requests, ["original", "outline", 1, 2, 2])
        self.assertIsNone(self.pipeline._read(key).get("document_progress"))
        saved = documents.listing(self.pipeline, key)
        self.assertEqual(len(saved["history"]), 2)
        content = saved["documents"]["product"]["content"]
        self.assertEqual(content.count("确保无冲突"), 1)
        self.assertIn("冲突时回滚", content)

    def test_resume_keeps_the_completed_document(self):
        wire = self.studio_wire(interrupt=True)
        job = self.start()
        status = self.wait(job, "failed", "gate")
        if status["status"] == "failed":
            self.assertEqual(["product"], list(documents.listing(self.pipeline, job)["documents"]))
            self.pipeline.chat(job, "从断点继续", "continue")
            status = self.wait(job, "gate")
        self.assertEqual("spec", status["gate"])
        self.assertEqual(1, len([p for p in wire.prompts if "正式立项企划书" in p]))
        self.assertEqual(2, len(documents.listing(self.pipeline, job)["history"]))
