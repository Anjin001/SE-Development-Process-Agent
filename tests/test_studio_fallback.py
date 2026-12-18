"""Offline doubles prove when a real executor would, or would not, be selected."""

import unittest

import test_outcome_flow as flow

from se_agent.agent_client import AgentError
from se_agent.codebuddy_runtime import CodeBuddy
from se_agent.contracts import InvalidReference
from se_agent.outcome.executors import fallback_policy
from se_agent.outcome.protocol import category

OPTION = dict(provider="codex", authorized=True, model="gpt-6.2-sol")


class Deferred(unittest.TestCase):
    close_server = flow.RealFlow.close_server
    wait = flow.RealFlow.wait
    begin = flow.RealFlow.begin

    def setUp(self):
        flow.RealFlow.setUp(self)
        self.cli.execution_backend = "codebuddy"
        self.spare = flow.Team()
        self.spare.execution_backend = "codex"
        self.bound = []

        def choose(key):
            self.bound.append(key)
            return self.spare

        self.server.workspace.dispatch.runtime_factory = choose

    def test_non_credit_errors_never_qualify(self):
        for message in ("timeout", "429 rate_limit", "connection reset", "额度管理", "积分面板", "缺少依赖"):
            self.assertNotEqual("quota", category(message))
        for message in (
            "积分不足",
            "您的积分已耗尽",
            "out of credits",
            "quota exhausted",
            "insufficient credits",
        ):
            self.assertEqual("quota", category(message))
        for pin in (
            None,
            {},
            dict(OPTION, authorized=False),
            dict(OPTION, model="--default"),
            dict(OPTION, model=""),
        ):
            with self.assertRaises(InvalidReference):
                fallback_policy(pin)

    def test_no_eager_call(self):
        key = self.begin(quota_fallback=OPTION)
        self.wait(key, "completed")
        self.assertEqual([], self.bound)
        self.assertEqual([], self.spare.calls)

    def test_credit_exhaustion_at_integration_keeps_work(self):
        def fail(tid, p, payload):
            if tid == "T3" and payload["action"] == "implement":
                event = dict(is_error=True, subtype="error_during_execution",
                             result="已定位到问题，下一步修改保存逻辑。",
                             errors=["The current usage limit does not allow this request."])
                raise AgentError(CodeBuddy._failure_message(1, event))

        self.cli.fail = fail
        key = self.begin(quota_fallback=OPTION)
        done = self.wait(key, "completed")
        self.assertEqual(["codex"], self.bound)
        self.assertEqual(OPTION["model"], self.spare.model_id)
        self.assertEqual(("T3", "repair"), self.spare.events[0])
        self.assertNotIn(("T3", "implement"), self.spare.events)
        self.assertFalse(any(t in ("T1", "T2") for t, a in self.spare.events))
        info = self.store.board.info(done["run_id"])
        self.assertEqual("codex", info["provider"])
        self.assertIs(self.pipeline.agent(), self.cli)

    def test_explicit_resume_after_failed_spare_probe_rechecks_before_switch(self):
        from unittest.mock import patch
        from se_agent.outcome.executors import probe

        def fail(tid, path, payload):
            if tid == "T3" and payload["action"] == "implement":
                raise AgentError("CodeBuddy 积分已耗尽")

        self.cli.fail = fail
        with patch("se_agent.outcome.executors.probe", return_value=dict(
            ready=False, error="临时项目写入失败"
        )) as first:
            key = self.begin(quota_fallback=OPTION)
            failed = self.wait(key, "failed")
            self.assertIn("临时项目写入失败", failed["error"])
            self.assertEqual(first.call_count, 1)
            self.assertEqual("codebuddy", self.store.board.info(failed["run_id"])["provider"])
            self.assertFalse(self.spare.calls)
        with patch("se_agent.outcome.executors.probe", wraps=probe) as again:
            self.pipeline.chat(key, "已修复命令环境，继续当前任务", command="continue")
            done = self.wait(key, "completed")
            self.assertEqual(again.call_count, 1)
        self.assertEqual(failed["run_id"], done["run_id"])
        self.assertEqual(OPTION, self.store.board.info(done["run_id"])["switched_executor"])
        self.assertEqual(("T3", "repair"), self.spare.events[0])
        self.assertFalse(any(t in ("T1", "T2") for t, action in self.spare.events))

    def test_credit_exhaustion_before_run_selects_only_this_job(self):
        old = self.cli.run

        def fail(prompt, **kw):
            if "按可独立验证" in prompt:
                raise AgentError("本月积分不足")
            return old(prompt, **kw)

        self.cli.run = fail
        key = self.begin(quota_fallback=OPTION)
        done = self.wait(key, "completed")
        self.assertEqual(["codex"], self.bound)
        self.assertEqual(OPTION["model"], self.spare.model_id)
        self.assertEqual("codex", self.store.board.info(done["run_id"])["provider"])
        self.assertIn(("T1", "implement"), self.spare.events)
        self.assertIs(self.pipeline.agent(), self.cli)

    def test_restart_restores_only_a_switched_project(self):
        from se_agent.contracts import InvalidState
        from se_agent.outcome.executors import restore_bound

        row = dict(id="job", outcome_provider="codebuddy", settings={"quota_fallback": OPTION}, run_id="run")
        self.assertIsNone(restore_bound(self.pipeline, row))
        self.assertFalse(self.bound)
        row.update(switched_executor=OPTION, outcome_provider="codex")
        info = dict(job="job", provider="codex", switched_executor=OPTION)
        with self.assertRaises(InvalidState):
            restore_bound(self.pipeline, row, dict(info, job="unrelated"))
        self.assertFalse(self.bound)
        for _ in range(2):
            self.assertIs(restore_bound(self.pipeline, row, info), self.spare)
        self.assertEqual(["codex"], self.bound)
        self.assertIs(self.server.workspace.dispatch.project_runtimes["run"], self.spare)
        self.assertIs(self.pipeline.agent(), self.cli)
        self.assertEqual(self.spare.model_id, OPTION["model"])
