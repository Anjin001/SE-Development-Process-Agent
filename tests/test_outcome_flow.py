"""Integration fixtures. Actual SQLite, Git, Python and HTTP with an offline CLI double."""

import json
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from se_agent.codebuddy_runtime import CodeBuddy
from se_agent.workbench import make_server
from se_agent.worker import Worker


def task_request(prompt):
    """Identify a task by its wire payload, independently of the role's prose."""
    try:
        body = json.loads(prompt.rstrip().rpartition("\n")[2])
    except json.JSONDecodeError:
        return {}
    return body if isinstance(body, dict) and isinstance(body.get("task"), dict) else {}


class Team:
    execution_backend = "offline-fixture"
    model = "offline-fixture"

    def __init__(self):
        self.barrier = threading.Barrier(2, timeout=15)
        self.events = []
        self.roots = {}
        self.calls = []
        self.fail = None

    def __call__(self, stage, context):
        from se_agent.intake import _mock_agent
        from se_agent.synthesis import mock_agent

        if stage == "steward_groups":
            return {"groups": [{"focus": f, "prompt": f} for f in ("流程", "边界")]}
        if stage in ("evaluate", "synthesize"):
            return mock_agent(stage, context)
        if stage == "draft":
            self.events.append((context["group_id"], "draft"))
            self.latest = context["requirement"].get("user_decisions")
            return dict(
                title="预约体验",
                summary="用户可预约",
                claims=[
                    dict(
                        text="预约提交后锁定时段", requirement_ids=[context["requirement"]["items"][0]["id"]]
                    )
                ],
            )
        return _mock_agent(stage, context)

    def run(self, prompt, workdir=None, mode="ask", progress=None):
        p = Path(workdir) if workdir else None
        self.calls.append(prompt)
        if prompt.startswith("# 小组反问"):
            return (
                "OK"
                if json.loads(prompt.splitlines()[-1])["answers"]
                else dict(question="待审批时是否占用时段？", recommendation="先锁定", groups=["A"])
            )
        if "隔离能力检查" in prompt:
            text = (p / "input.txt").read_text()
            (p / "answer.txt").write_text(text)
            return text
        if "按可独立验证" in prompt:
            return "计划如下\n" + json.dumps(
                dict(tasks=[dict(title="预约页面"), dict(title="预约服务")], entry="通过预约页提交并查看记录")
            )
        if "独立可行性审查" in prompt:
            return "OK"
        if "当前节点受阻" in prompt:
            if getattr(self, "diagnosis", None):
                return self.diagnosis(prompt)
            return json.dumps(dict(blocked="需要检查 " + prompt[-360:]))
        payload = json.loads(prompt.splitlines()[-1])
        tid, action = payload["task"]["id"], payload["action"]
        self.events.append((tid, action))
        if action == "review":
            return "OK"
        self.roots[tid] = p
        if action == "merge":
            (p / "shared").write_text("both")
            return "合并完成"
        if self.fail:
            override = self.fail(tid, p, payload)
            if override is not None:
                return override
        if tid in ("T1", "T2"):
            if action == "implement":
                self.barrier.wait()
            (p / "shared").write_text(tid)
            (p / "__pycache__").mkdir(exist_ok=True)
            (p / "__pycache__" / "generated.pyc").write_bytes(b"x")
            if tid == "T1":
                (p / "page.py").write_text("path='/reserve'\n")
                (p / "check-page").write_text(
                    "import page\nassert page.path.startswith('/')\nprint('page ok')"
                )
                args = ["python", "check-page"]
            else:
                (p / "service.py").write_text("routes={'/booking': 'ok'}\n")
                (p / "check-service").write_text("import service\nassert 'ok' in service.routes.values()\n")
                args = ["python", "check-service"]
            return json.dumps(dict(summary="分支自测", checks=[args]))
        if tid == "T3":
            (p / "flow.py").write_text(
                "import page, service\nassert service.routes.get(page.path)=='ok', 'route mismatch'\nprint('booked')\n"
            )
            if action == "repair" and "route mismatch" in json.dumps(payload):
                (p / "page.py").write_text("path='/booking'\n")
                (p / "requirements.txt").write_text("# optional dependencies\n")
            return json.dumps(dict(summary="核对页面与服务的实际请求", checks=[["python", "flow.py"]]))
        (p / "accept").write_text(
            "import flow\nfrom pathlib import Path\nPath('sample.txt').write_text('booked')"
        )
        return json.dumps(
            dict(
                summary="完成预约流程",
                checks=[
                    dict(kind="entry", argv=["python", "accept"], expect="booked", produces=["sample.txt"])
                ],
            )
        )


class OfflineWire(CodeBuddy):
    """The production adapter and local logs, replacing only its external process."""

    def __init__(self, parent, team):
        super().__init__(parent / "offline.sqlite3", executable=parent / "no-executable")
        self.team = team
        self.prompts = []
        self.disputed = True

    def _execute(self, workdir, prompt, on_event, **kwargs):
        self.prompts.append(prompt)
        if prompt.startswith("你是当前讨论小组"):
            reply = "只查看本人管理的设备能减少误操作。"
        elif prompt.startswith("你是本项目主理人。请决定本批"):
            if kwargs["mode"] != "ask":
                raise AssertionError("补测选择必须只读")
            menu = json.loads(prompt.splitlines()[-1])["checks"]
            extras = [index for index, kind, *_ in menu if kind == "可选"]
            if not extras:
                raise AssertionError("没有额外检查时不应请求主理人决定")
            reply = json.dumps(dict(keep=extras, reason="本例同时改动预约页面和服务，复测两条入口。"))
        elif prompt.startswith("各组方案已汇总"):
            reply = "保护用户已填信息，管理员只查看该设备的预约。"
        elif prompt.startswith("请主理人归纳"):
            reply = '{"question":"管理员能否查看其他设备的预约？","recommendation":"只允许查看所管理设备。","options":["仅自己管理的设备","全部设备"]}'
        elif "互补的讨论路线" in prompt:
            reply = '{"groups":["预约操作","权限边界"]}'
        elif "独立建议和主要风险" in prompt:
            reply = "保留未提交草稿，防止用户丢失数据。"
        elif "组内建议" in prompt:
            reply = "管理员与普通用户的操作如何区分？"
        elif "简短的产品方案" in prompt:
            reply = "允许用户预约并查看自己已预约的设备。"
        elif prompt.startswith("# 小组反问"):
            reply = "OK"
        elif "这组方案对用户的价值" in prompt:
            reply = "流程简短，需要处理管理员管理范围。"
        elif "综合各组方案与独立评审" in prompt:
            reply = json.dumps(
                dict(
                    decisions=[dict(choice="允许预约并展示预约结果。")],
                    open_items=["设备管理员的可见范围是什么？"] if self.disputed else [],
                ),
                ensure_ascii=False,
            )
        else:
            reply = self.team.run(prompt, workdir=workdir, mode=kwargs["mode"])
        on_event("cli", dict(type="result", result=reply))
        return reply, None


class RealFlow(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.cli = Team()
        self.server = make_server(0, self.home / "isolated.sqlite3", worker=Worker(native_cli=self.cli))
        self.server.agent = self.cli
        self.server.store.agent = {"agent": self.cli}
        self.pipeline = self.server.steward
        self.pipeline.output_root = self.home / "projects"
        self.store = self.server.workspace.database
        self.addCleanup(self.close_server)

    def close_server(self):
        self.cli.barrier.abort()
        self.server.workspace.dispatch.close()
        for key in list(self.pipeline.threads):
            self.pipeline._update(key, status="cancelled")
        end = time.monotonic() + 12
        while (self.pipeline.threads or self.server.workspace.dispatch.busy) and time.monotonic() < end:
            time.sleep(0.05)
        self.server.server_close()
        self.store.close()

    def wait(self, key, *statuses, seconds=95):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            job = self.pipeline.public(key)
            if job["status"] in statuses:
                return job
            if job["status"] in ("failed", "cancelled"):
                self.fail(str(job.get("error"))[:600] + " " + str(self.cli.events[-7:]))
            time.sleep(0.1)
        self.fail(str((job["stage"], job.get("error"), job.get("activity"), self.cli.events[-7:])))

    def begin(self, **kwargs):
        settings = dict(
            goal_only=True,
            mode="real",
            gates=["spec"],
            engine="outcome",
            parallel=2,
            delivery_directory=str(self.home / "delivery"),
        )
        settings.update(kwargs)
        job = self.pipeline.start("用户预约设备并查看结果", settings)
        job = self.wait(job["id"], "gate")
        self.assertEqual("spec", job["gate"])
        self.pipeline.chat(job["id"], "确认方案", "continue", confirmation=job["confirmation"])
        return job["id"]

    def wire(self):
        wire = OfflineWire(self.home, self.cli)
        self.server.codebuddy = self.server.agent = wire
        self.server.store.agent = {"agent": wire}
        self.server.workspace.dispatch.worker.native_cli = wire
        return wire

    def test_default_discussion_free_form_then_confirm_once_and_deliver(self):
        wire = self.wire()
        start = self.pipeline.start(
            "用户可预约设备并查看自己的预约，管理员管理预约。",
            dict(discussion_mode="poker", gates=["spec"], delivery_directory=str(self.home / "output")),
        )
        key = start["id"]
        first = self.wait(key, "gate")
        self.assertEqual(first["execution_policy"], "outcome-v1")
        self.assertEqual("boundary", first["gate"])
        self.assertEqual("deliberation", first["boundary"]["source"])
        self.assertEqual(2, len(first["deliberations"][0]["views"]))
        self.assertFalse(first["run_id"])
        message = dict(action="group_chat", group_id="A", text="为什么只管理自己的设备？", request_id="once")
        self.pipeline.discussions.command(key, message)
        reply = self.pipeline.discussions.command(key, message)
        self.assertEqual(1, len(reply["proposal_room"]["turns"]))
        self.assertIn("减少误操作", reply["proposal_room"]["turns"][0]["answer"])
        self.assertEqual(reply["gate"], "boundary")
        self.pipeline.chat(key, "仅自己管理的设备", "answer_boundary", confirmation=first["confirmation"])
        ready = self.wait(key, "gate")
        self.assertEqual("spec", ready["gate"])
        self.assertIn("仅自己管理的设备", ready["summary"]["markdown"])
        self.assertEqual(2, len(ready["proposal_room"]["drafts"]))
        self.assertEqual(2, len(ready["proposal_room"]["evaluations"]))
        self.assertEqual(2, len([q for q in wire.prompts if q.startswith("各组方案已汇总")]))
        self.assertEqual(1, len([q for q in wire.prompts if q.startswith("请主理人归纳")]))
        self.pipeline.chat(key, "确认方案", "continue", confirmation=ready["confirmation"])
        result = self.wait(key, "completed")
        self.assertTrue(result["delivery"]["release_id"])
        self.assertEqual(result["resource_usage"]["calls"], len(wire.prompts))
        self.assertTrue(any("仅自己管理的设备" in q and "独立分支" in q for q in wire.prompts))

    def test_steward_handoff_follows_the_failure_not_the_attempt_number(self):
        prior = self.cli.run
        self.cli.supports_references = self.cli.supports_repair_briefs = True
        notes, repairs, rejected = [], [], []

        def invoke(prompt, **options):
            request = task_request(prompt)
            if request.get("action") == "rebrief":
                self.assertEqual("ask", options["mode"])
                notes.append(request["incident"])
                return "查阅前后端路由" if "route mismatch" in request["incident"].get("observation", "") else "补查服务入口是否可达"
            if request.get("task", {}).get("id") == "T3":
                if request.get("action") == "repair":
                    repairs.append(prompt)
                    if rejected:
                        (Path(options["workdir"]) / "check-entry.py").write_text(
                            "import service\nassert service.routes['/booking'] == 'ok'\n")
                        return dict(summary="补测服务入口", checks=[["python", "check-entry.py"]])
                if request.get("action") == "review" and not rejected:
                    rejected.append(True)
                    return "请确认服务入口可达"
            return prior(prompt, **options)

        self.cli.run = invoke
        job = self.wait(self.begin(), "completed")
        self.assertEqual(len(repairs), 2)
        self.assertEqual(len(notes), 2)
        self.assertIn("route mismatch", notes[0]["observation"])
        self.assertIn("请确认服务入口可达", notes[1]["problem"])
        self.assertIn("查阅前后端路由", repairs[0])
        self.assertIn("补查服务入口是否可达", repairs[1])
        self.assertNotIn("查阅前后端路由", repairs[1])
        board = self.store.board
        calls = [r for r in board.journal(job["run_id"], "T3", limit=300) if r["kind"] == "prompt"]
        actions = [r["body"]["action"] for r in calls]
        self.assertEqual(actions[-6:], ["rebrief", "repair", "review"] * 2)
        from se_agent.studio.knowledge import archived
        for call in calls:
            if call["body"]["action"] != "repair":
                continue
            raw, _, entry = archived(self.store, job["run_id"], call["seq"], job["project_id"])
            handoff = entry["strategy"]["assignment"]["repair"]
            self.assertIn("repair_evidence", raw)
            self.assertEqual("steward", handoff["source"])
            self.assertIn(handoff["text"], entry["prompt"])
            self.assertIn(handoff["seq"], [c["seq"] for c in calls if c["body"]["action"] == "rebrief"])

    def test_failed_inherited_setup_is_a_receipt_not_a_pending_assertion(self):
        # A preparation succeeds on the first checkout. The product fix
        # invalidates that preparation, but the behavior still needs proof.
        setup = dict(kind="setup", argv=["python", "-c", "import page; assert page.path=='/reserve'"])
        test = dict(kind="test", argv=["python", "flow.py"], expect="booked")
        packets = []

        def implement(tid, root, packet):
            if tid != "T3":
                return
            packets.append(packet)
            if len(packets) == 1:
                (root / "flow.py").write_text(
                    "import page, service\nassert service.routes.get(page.path)=='ok'\nprint('booked')\n"
                )
                return dict(summary="验证预约服务", checks=[setup, test])
            if len(packets) == 2:
                (root / "page.py").write_text("path='/booking'\n")
            return dict(summary="已对齐页面路径，复测原预约行为", checks=[test])

        self.cli.fail = implement
        job = self.wait(self.begin(), "completed")
        self.assertEqual(len(packets), 3)
        remaining = [spec["argv"] for spec in packets[-1]["regression"]]
        self.assertNotIn(setup["argv"], remaining)
        self.assertIn(test["argv"], remaining)
        rows = self.store.board.journal(job["run_id"], "T3", limit=200)
        failures = [r["body"] for r in rows if r["kind"] == "diagnosis" and r["body"].get("failed_check")]
        failure = failures[-1]["problem"]
        self.assertIn("已移出当前清单", failure)
        self.assertNotIn("新增其他检查不会自动撤掉旧要求", failure)
        self.assertTrue(any(r["kind"] == "check" and r["body"]["command"] == test["argv"]
                            and r["body"]["status"] == "passed" for r in rows))

    def test_first_failed_check_can_trigger_live_coordination_and_continue_from_candidate(self):
        from se_agent.studio.knowledge import archived

        prior, referrals, routed = self.cli.run, [], []
        self.cli.supports_references = self.cli.supports_repair_briefs = True

        def invoke(prompt, **options):
            request = task_request(prompt)
            if request.get("action") == "rebrief":
                referrals.append(request)
                return dict(coordinate="分支间路径不一致，请接手对照实测协调")
            return prior(prompt, **options)

        def diagnose(prompt):
            packet = json.loads(prompt.splitlines()[-1])
            self.assertEqual(packet["proposal"]["origin"], "steward")
            self.assertIn("路径不一致", packet["proposal"]["reason"])
            return dict(strategy="保留已有页面与服务，在当前分支核对路由", target="T3", role="steward")

        def check(tid, path, packet):
            if tid == "T3" and packet["action"] == "repair":
                routed.append(packet["instructions"])
                self.assertEqual(packet["role"], "steward")
                self.assertTrue((path / "flow.py").is_file())
                self.assertIn("保留已有页面", packet["instructions"][0])

        self.cli.fail, self.cli.run, self.cli.diagnosis = check, invoke, diagnose
        job = self.wait(self.begin(), "completed")
        self.assertEqual((len(referrals), len(routed)), (1, 1))
        self.assertIn("route mismatch", referrals[0]["incident"]["observation"])
        run = job["run_id"]
        rows = self.store.board.journal(run, "T3", limit=300)
        self.assertEqual(sum(r["kind"] == "check" and r["body"]["status"] == "failed" for r in rows), 1)
        dispatch, = [r["body"] for r in rows if r["kind"] == "coordination"]
        self.assertEqual(dispatch["candidate"], referrals[0]["incident"]["commit"])
        self.assertEqual(dispatch["target"], "T3")
        self.assertTrue(any(r["kind"] == "restore" for r in rows))
        self.assertEqual(self.cli.events.count(("T3", "merge")), 1)
        for key in ("brief_seq", "diagnosis"):
            _, _, entry = archived(self.store, run, dispatch[key], job["project_id"])
            self.assertEqual(entry["coordination"], dispatch)
            self.assertEqual(entry["dispatch_state"], "verified")
            if key == "brief_seq":
                self.assertTrue(entry["advice"]["coordinate"])

    def test_a_new_operator_repair_supersedes_an_inflight_project_diagnosis(self):
        prior, updates = self.cli.run, []
        self.cli.supports_references = self.cli.supports_repair_briefs = True

        def invoke(prompt, **options):
            if task_request(prompt).get("action") == "rebrief":
                if not updates:
                    return dict(coordinate="核对分支冲突")
                return "按新证据保留页面"
            return prior(prompt, **options)

        def during_call(prompt):
            with self.store._lock:
                pid, rid = self.store.db.execute("SELECT project_id,id FROM runs WHERE state='active'").fetchone()
            updates.append(self.store.board.operate(pid, rid, "T3", dict(
                request_id="live-update", text="保留页面，用实际入口检查路由", intent="repair"
            )))
            return dict(strategy="过期的建议", repair="无须新增的节点", target="T3")

        self.cli.run, self.cli.diagnosis = invoke, during_call
        job = self.wait(self.begin(), "completed")
        run = job["run_id"]
        self.assertEqual(len(updates), 1)
        self.assertEqual(len(self.store.snapshot(run)["tasks"]), 4)
        operations = self.store.board.entries(run, "T3")
        self.assertEqual([(r["request_id"], r["state"]) for r in operations], [("live-update", "verified")])
        rows = self.store.board.journal(run, "T3", limit=300)
        self.assertFalse(any(r["kind"] == "coordination" for r in rows))

    def test_parallel_real_merge_repair_and_release(self):
        job = self.wait(self.begin(), "completed")
        history = job["operator_activity"]
        self.assertTrue(history["complete"])
        self.assertEqual(history["total"], 0)
        self.assertGreater(history["calls_at_first_measurement"], 0)
        self.assertLessEqual(history["calls_at_first_measurement"], job["resource_usage"]["calls"])
        self.assertGreaterEqual(history["attempts"], 4)
        run = self.server.workspace.run(job["project_id"], job["run_id"])
        self.assertEqual("completed", run["state"])
        self.assertEqual(4, len(set(self.cli.roots.values())))
        self.assertIn(("T3", "merge"), self.cli.events)
        self.assertIn(("T3", "repair"), self.cli.events)
        self.assertEqual(1, len(run["tasks"]["T1"]["attempts"]))
        self.assertEqual(1, len(run["tasks"]["T2"]["attempts"]))
        self.assertIn("requirements.txt", run["tasks"]["T3"]["artifacts"][0]["changed_paths"])
        self.assertTrue(Path(job["delivery"]["release_directory"], "source.zip").is_file())
        self.assertFalse(Path(job["target"]["repo"], "page.py").exists())
        self.assertTrue(
            any(
                e["kind"] == "check" and e["body"]["status"] == "failed"
                for e in self.store.board.journal(run["id"], "T3")
            )
        )

    def test_boundary_uses_only_an_explicit_conclusion(self):
        from se_agent.outcome.execution import accepted
        from se_agent.outcome.questions import boundary_reply

        for text in ("OK", "已经比对各组草稿。\n\nOK", "无实质分歧。\n**OK**"):
            self.assertFalse(boundary_reply(text))
            self.assertTrue(accepted(text))
        self.assertEqual(boundary_reply("维护后如何恢复？")["question"], "维护后如何恢复？")
        self.assertEqual(boundary_reply('{"question":"需审批吗？"}\nOK')["question"], "需审批吗？")
        for text in ("", "OK\n还有一个问题", "仍有未决的产品取舍", '{"ok":false}\nOK'):
            self.assertFalse(accepted(text))
            with self.assertRaises(ValueError):
                boundary_reply(text)

    def test_resume_excludes_only_interrupted_drafts_and_preserves_user_answers(self):
        from se_agent.outcome.questions import resume_drafts

        job = self.pipeline.start("用户预约设备并查看结果", dict(engine="outcome", discussion_mode="classic"))
        key = job["id"]
        first = self.wait(key, "gate")
        self.pipeline.chat(key, "占用时段", "answer_boundary", confirmation=first["confirmation"])
        self.wait(key, "gate")
        with self.pipeline.db.tx():
            row = self.pipeline._read(key)
            row.update(stage="race", status="running")
            row["drafts"]["A"]["summary"] = "Interrupted by user"
            row["drafts"]["B"]["summary"] = "用户选择占用时段。日志出现过 Interrupted by user。"
            self.pipeline._save(row)
            restored = resume_drafts(self.pipeline, row)
            self.assertEqual(list(restored["drafts"]), ["B"])
            self.assertEqual(restored["boundary_answers"][0]["answer"], "占用时段")
            self.assertEqual(restored["boundary_rounds"][-1]["A"]["summary"], "Interrupted by user")
            self.assertEqual(restored, resume_drafts(self.pipeline, restored))
            self.pipeline._update(key, status="paused")

    def test_boundary_revises_only_affected_group(self):
        from se_agent.contracts import InvalidState

        job = self.pipeline.start("用户预约设备并查看结果", dict(engine="outcome", discussion_mode="classic"))
        job = self.wait(job["id"], "gate")
        self.assertEqual(job["gate"], "boundary")
        self.assertIn("占用", job["boundary"]["question"])
        old = job["confirmation"]
        self.pipeline.chat(job["id"], "占用时段", "answer_boundary", confirmation=old)
        job = self.wait(job["id"], "gate")
        self.assertEqual("spec", job["gate"])
        self.assertEqual(self.cli.events.count(("A", "draft")), 2)
        self.assertEqual(self.cli.events.count(("B", "draft")), 1)
        self.assertEqual("占用时段", self.cli.latest[0]["answer"])
        with self.assertRaises(InvalidState):
            self.pipeline.chat(job["id"], "不要占用", "answer_boundary", confirmation=old)
        self.assertFalse(job["run_id"])

    def test_release_recovery_and_corrupt_download(self):
        from unittest.mock import patch

        from se_agent.contracts import InvalidState
        from se_agent.outcome import delivery

        with patch.object(delivery, "_publish_ref", side_effect=OSError("模拟归档后关机")):
            job = self.wait(self.begin(), "failed")
        self.assertEqual("delivery", job["stage"], job["error"])
        key, pid, rid = job["id"], job["project_id"], job["run_id"]
        self.pipeline.chat(key, "继续", "continue")
        final = self.wait(key, "completed")
        result = final["delivery"]
        self.assertEqual(final["run_id"], rid)
        service = self.server.workspace.delivery
        self.assertEqual(1, len(service.releases(pid)))
        files = result["products"]
        self.assertEqual(["sample.txt"], list(files.values()))
        name = next(iter(files))
        path = service.release_file(pid, result["release_id"], name)
        self.assertEqual(path.read_text(), "booked")
        project = self.server.workspace.delivery_project(pid, rid)
        self.assertEqual(service.export(project)["release_id"], result["release_id"])
        path.write_text("damaged")
        with self.assertRaises(InvalidState):
            service.release_file(pid, result["release_id"], name)
        with self.assertRaises(InvalidState):
            service.export(project)
        fixed = delivery.publish(service, project, self.store.board.info(rid), rebuild=True)
        self.assertNotEqual(fixed["release_id"], result["release_id"])
        self.assertEqual("damaged", path.read_text())
        self.assertEqual("booked", service.release_file(pid, fixed["release_id"], name).read_text())
        self.assertEqual(2, len(service.releases(pid)))

    def test_queued_instruction_does_not_cause_unbounded_context_retries(self):
        from se_agent.agent_client import AgentError

        ready, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        seen = []

        def interrupted(tid, root, payload):
            if tid == "T1":
                ready.set()
                release.wait(30)
            if tid == "T3":
                seen.append(payload)
                partial = root / "partial"
                if len(seen) == 1:
                    partial.write_text("kept")
                else:
                    self.assertEqual("kept", partial.read_text())
                # A regression must fail quickly rather than spending the test run's whole budget.
                if len(seen) > 2:
                    raise AgentError("insufficient_quota")
                raise AgentError("context_length exceeded")

        self.cli.fail = interrupted
        self.cli.diagnosis = lambda _: {"blocked": "上下文再次中断，需要确认执行器可用。"}
        key = self.begin()
        self.wait_entered(key, ready)
        job = self.pipeline.public(key)
        rid = job["run_id"]
        try:
            self.store.board.operate(
                job["project_id"],
                rid,
                "T3",
                dict(intent="note", request_id="follow", owner="tester", text="检查真实接口"),
            )
        finally:
            release.set()
        failed = self.wait(key, "failed")
        self.assertEqual(2, len(seen))
        self.assertEqual("context", failed["failure"]["category"])
        self.assertTrue(all(p["instructions"] == ["检查真实接口"] for p in seen))
        self.assertEqual("context", seen[-1]["recent"][-1]["resumed_after"])
        self.assertIn("partial", seen[-1]["recent"][-1]["restored"])
        self.assertEqual("queued", self.store.board.entries(rid, "T3")[0]["state"])
        self.cli.fail = None
        self.pipeline.chat(key, "恢复", "continue")
        done = self.wait(key, "completed")
        self.assertEqual(rid, done["run_id"])
        self.assertEqual("verified", self.store.board.entries(rid, "T3")[0]["state"])
        self.assertEqual("kept", (self.cli.roots["T3"] / "partial").read_text())

    def test_exhaustion_does_not_spend_again(self):
        from se_agent.agent_client import AgentError

        def fail(tid, p, payload):
            if tid == "T3" and payload["action"] == "implement":
                (p / "partial.py").write_text("message='saved'\n")
                raise AgentError("insufficient_quota")

        self.cli.fail = fail
        job = self.wait(self.begin(), "failed")
        self.assertEqual(self.cli.events.count(("T3", "implement")), 1, (job.get("error"), self.cli.events))
        self.assertEqual(job["failure"]["category"], "quota")
        self.assertIn("额度", job["failure"]["title"])
        self.assertIn("备用执行器", job["messages"][-1]["text"])
        self.assertIn("insufficient_quota", job["error"])
        self.assertEqual("paused", self.store.snapshot(job["run_id"])["dispatch"])
        self.cli.fail = None
        self.pipeline.chat(job["id"], "恢复", "continue")
        final = self.wait(job["id"], "completed")
        self.assertEqual(final["run_id"], job["run_id"])
        self.assertEqual("message='saved'\n", (self.cli.roots["T3"] / "partial.py").read_text())
        restored = [
            e["body"] for e in self.store.board.journal(job["run_id"], "T3") if e["kind"] == "restore"
        ]
        self.assertIn("partial.py", restored[0]["paths"])

    def http(self):
        from urllib.parse import urlencode
        from urllib.request import Request, urlopen

        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 4)
        self.addCleanup(self.server.shutdown)
        root = f"http://127.0.0.1:{self.server.server_port}"

        def request(query=None, body=None, owner="我", origin=root):
            data = None if body is None else json.dumps(body).encode()
            path = "/workspace/outcome" + ("?" + urlencode(query) if query else "")
            req = Request(
                root + path,
                data=data,
                headers={
                    "Content-Type": "application/json",
                    "Origin": origin,
                    "X-Window-Id": owner if owner.isascii() else "local",
                },
            )
            with urlopen(req, timeout=15) as resp:
                if resp.headers.get_content_type() == "application/octet-stream":
                    return resp.read()
                return json.load(resp)

        return request

    def wait_entered(self, key, signal):
        deadline = time.monotonic() + 60
        while not signal.wait(0.05):
            job = self.pipeline.public(key)
            if job["status"] != "running" or time.monotonic() > deadline:
                snapshot = self.store.snapshot(job["run_id"]) if job["run_id"] else {}
                self.fail(
                    str(
                        (
                            job["status"],
                            job["activity"],
                            job["error"],
                            self.cli.events,
                            [
                                a.get("error")
                                for t in snapshot.get("tasks", {}).values()
                                for a in t["attempts"]
                            ],
                        )
                    )[:2400]
                )

    def wait_held(self, rid, tid):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if (self.store.board.hold(rid, tid) or {}).get("state") == "held":
                return
            time.sleep(0.07)
        self.fail("接管没有停稳")

    def test_steward_inspects_live_copy_and_routes_only_explicit_requests(self):
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        seen = []

        def block(tid, p, payload):
            if tid == "T3":
                seen.append(payload)
                if payload["action"] == "implement":
                    (p / "current.py").write_text("in_progress=1")
                    entered.set()
                    release.wait(35)

        self.cli.fail = block
        key = self.begin()
        self.wait_entered(key, entered)
        job = self.pipeline.public(key)
        rid = job["run_id"]
        before = self.store.board.info(rid)["calls"]
        original = self.cli.run

        def ask(prompt, workdir=None, mode="ask", **kw):
            if not prompt.startswith("# 项目主理人"):
                return original(prompt, workdir=workdir, mode=mode, **kw)
            self.assertEqual(mode, "ask")
            payload = json.loads(prompt.splitlines()[-1])
            self.assertEqual("T3", payload["inspecting"])
            self.assertEqual("in_progress=1", (Path(workdir) / "current.py").read_text())
            self.assertEqual(2, len(payload["board"]["results"]))
            self.assertTrue(payload["goal"])
            (Path(workdir) / "current.py").write_text("must_not_change_checkout")
            decision = dict(target="T3", instruction="核对接口并修复冲突", role="steward")
            if payload["question_only"]:
                return json.dumps(dict(**decision, reply="仍在联调"))
            if "举个" in payload["message"]:
                return "例如 " + json.dumps(decision)
            if "过时" in payload["message"]:
                from se_agent.outcome.operations import dispatch

                dispatch(
                    self.pipeline,
                    job["project_id"],
                    rid,
                    "T3",
                    dict(intent="note", text="查阅最新日志", owner="different", request_id="other"),
                )
            return json.dumps(decision)

        self.cli.run = ask
        try:
            result = self.pipeline.chat(key, "合并分支时，预约相关的接口为什么没有对上？")
            self.assertEqual("仍在联调", result["messages"][-1]["text"])
            readonly = self.pipeline.chat(key, "让 T3 修复冲突", "ask")
            self.assertEqual("仍在联调", readonly["messages"][-1]["text"])
            self.pipeline.chat(key, "举个修改方式的例子")
            self.assertFalse(self.store.board.entries(rid, "T3"))
            result = self.pipeline.chat(key, "处理过时的接口")
            self.assertIn("未按过时", result["messages"][-1]["text"])
            self.assertEqual(1, len(self.store.board.entries(rid, "T3")))
            result = self.pipeline.chat(key, "你直接把预约页面和服务的接口冲突处理好")
            self.assertIn("回执", result["messages"][-1]["text"])
            self.assertEqual(2, len(self.store.board.entries(rid, "T3")))
            routed = self.store.board.entries(rid, "T3")
            self.assertTrue(routed[-1].get("from_dialogue"))
            self.assertNotIn("from_dialogue", routed[0])
            self.assertEqual("in_progress=1", (self.cli.roots["T3"] / "current.py").read_text())
            self.assertEqual(before + 5, self.store.board.info(rid)["calls"])
        finally:
            release.set()
        self.assertEqual(rid, self.wait(key, "completed")["run_id"])
        self.assertTrue(
            any("核对接口并修复冲突" in x.get("instructions", []) and x["role"] == "steward" for x in seen)
        )
        reviews = [json.loads(json.loads(r[0])["text"].splitlines()[-1]) for r in self.store.db.execute(
            "select body from outcome_journal where run=? and task='T3' and kind='prompt'", (rid,)
        ) if json.loads(r[0]).get("action") == "review"]
        self.assertIn("核对接口并修复冲突", [p.get("steward_context") for p in reviews])
        self.assertNotIn("你直接把预约页面", str(reviews))
        self.assertTrue(all(e["state"] == "verified" for e in self.store.board.entries(rid, "T3")))

    def test_safe_takeover_edit_handback_and_replay(self):
        from urllib.error import HTTPError

        req = self.http()
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def block(tid, p, payload):
            if tid == "T3" and payload["action"] == "implement":
                (p / "partial.py").write_text("name='first'\n")
                entered.set()
                release.wait(24)

        self.cli.fail = block
        key = self.begin()
        self.wait_entered(key, entered)
        job = self.pipeline.public(key)
        pid, rid = job["project_id"], job["run_id"]
        address = dict(project=pid, run=rid)
        node = dict(**address, task="T3")
        query = dict(**node, view="task")
        result = req(query)
        self.assertIn("partial.py", result["paths"])
        self.assertIn("T4", result["impact"]["affected"])
        self.assertIn("T2", result["spec"]["depends_on"])
        aid = result["attempt"]["id"]
        take = dict(**node, intent="takeover", owner="a", request_id="1", attempt_id=aid)
        try:
            with self.assertRaises(HTTPError) as bad:
                req(body=take, origin="https://not.local")
            self.assertEqual(bad.exception.code, 403)
            self.assertEqual(req(body=take)["state"], "requested")
            self.assertTrue(req(body=take)["duplicate"])
            with self.assertRaises(HTTPError):
                req(body=dict(take, request_id="2", owner="b"))
            with self.assertRaises(HTTPError):
                req(body=dict(take, request_id="3", intent="return"))
        finally:
            release.set()
        self.wait_held(rid, "T3")
        req2 = req(query, owner="a")
        self.assertTrue(req2["hold"]["mine"])
        self.assertNotIn("owner", req2["hold"])
        self.assertFalse(req(query, owner="b")["hold"]["mine"])
        with self.assertRaises(HTTPError):
            req(dict(query, project="fake"))
        file = dict(**node, view="file", path="partial.py")
        info = req(file)
        self.assertEqual((self.cli.roots["T3"] / "partial.py").read_bytes(), info["content"].encode("utf-8"))
        for invalid in ("../a", ".git/HEAD", ".env", "C:/test", "a/../b"):
            with self.subTest(invalid=invalid), self.assertRaises(HTTPError):
                req(dict(file, path=invalid))
        edit = dict(
            take,
            request_id="4",
            intent="write",
            expected=info["sha256"],
            path="partial.py",
            content="name='manual'\n",
        )
        with self.assertRaises(HTTPError):
            req(body=dict(edit, owner="b"))
        self.assertTrue(req(body=edit)["backup"])
        self.assertTrue(req(body=edit)["duplicate"])
        with self.assertRaises(HTTPError):
            req(body=dict(edit, request_id="5"))
        action = dict(
            take,
            intent="command",
            request_id="6",
            argv=["python", "-c", "import partial; print(partial.name)"],
        )
        command = req(body=action)
        self.assertEqual("manual", command["detail"])
        self.assertEqual(0, command["exit_code"])
        receipt = dict(take, intent="note", text="保留手工修订", request_id="7")
        self.assertEqual(req(body=receipt)["state"], "queued")
        self.assertTrue(req(body=receipt)["duplicate"])
        self.pipeline.chat(key, "暂停", "pause")
        self.wait(key, "paused")
        with self.assertRaises(HTTPError):
            req(body=dict(take, request_id="8", intent="return", owner="other"))
        self.assertTrue(req(body=dict(take, request_id="9", intent="return"))["paused"])
        self.assertTrue(req(body=dict(take, request_id="9", intent="return"))["duplicate"])
        checkpoint = dict(query, view="recovery", attempt=aid)
        with self.store._lock:
            changes = self.store.db.total_changes
            calls = self.store.board.info(rid)["calls"]
        view = req(checkpoint)
        self.assertTrue(view["available"], view)
        self.assertEqual("handback", view["points"][0]["kind"])
        self.assertFalse(view["changes"])
        with self.assertRaises(HTTPError):
            req(dict(checkpoint, task="T1"))
        with self.store._lock:
            self.assertEqual(changes, self.store.db.total_changes)
            self.assertEqual(calls, self.store.board.info(rid)["calls"])
        self.assertEqual("paused", self.pipeline.public(key)["status"])
        self.assertEqual("paused", self.store.snapshot(rid)["dispatch"])
        self.pipeline.chat(key, "继续", "continue")
        final = self.wait(key, "completed")
        self.assertEqual(rid, final["run_id"])
        self.assertEqual("name='manual'\n", (self.cli.roots["T4"] / "partial.py").read_text())
        ledger = final["operator_activity"]
        self.assertTrue(ledger["complete"])
        self.assertEqual(ledger["human_edits"], 1)
        for kind in ("takeover", "return", "command", "note", "pause", "resume"):
            self.assertEqual(ledger["kinds"][kind], 1)
        with self.store.tx() as db:
            db.execute("DELETE FROM outcome_interventions WHERE run=?", (rid,))
        missing = self.pipeline.public(key)["operator_activity"]
        self.assertFalse(missing["complete"])
        self.assertIsNone(missing["total"])
        summary = req(address)
        self.assertEqual(summary["state"], "completed")
        self.assertEqual(len(summary["releases"]), 1)
        self.assertEqual(
            "verified", next(a for a in summary["instructions"] if a["request_id"] == "7")["state"]
        )
        with self.assertRaises(HTTPError):
            req(body=dict(take, request_id="10"))
        logs = req(dict(query, task="T4"))["journal"]
        check = next(c for c in logs if c["kind"] == "check" and c["body"]["kind"] == "entry")
        self.assertEqual(
            req(dict(file, task="T4", view="download", seq=check["seq"], path="sample.txt")), b"booked"
        )
        with self.assertRaises(HTTPError):
            req(dict(file, view="download", seq=check["seq"], path="sample.txt"))

    def test_parallel_control_preserves_execution_policy_and_budget(self):
        from urllib.error import HTTPError

        job = self.wait(self.begin(max_calls=3), "failed")
        rid, pid = job["run_id"], job["project_id"]
        req = self.http()
        query = dict(project=pid, run=rid, view="overview")
        before = req(query)
        self.assertEqual(before["max_parallel"], 2)
        self.assertGreaterEqual(before["parallel_limit"], 3)
        version = before["plan_ref"]["version"]
        body = dict(project=pid, run=rid, intent="parallel", version=version, max_parallel=3)
        for n in (0, None, False, before["parallel_limit"]+1):
            with self.assertRaises(HTTPError):
                req(body=dict(body, max_parallel=n))
        policy = self.store.board.info(rid)
        response = req(body=body)
        self.assertEqual(response, dict(max_parallel=3, version=version+1))
        with self.assertRaises(HTTPError):
            req(body=dict(body, max_parallel=1))
        self.assertEqual(req(query)["max_parallel"], 3)
        self.assertEqual(self.store.board.info(rid), policy)
        self.assertEqual(self.pipeline.public(job["id"])["status"], "failed")
        settings = list(self.store.db.execute(
            "SELECT settings FROM outcome_plans WHERE project=? ORDER BY version", (pid,)))
        self.assertEqual(len(settings), 2)
        self.assertEqual(settings[0][0], settings[1][0])
        self.pipeline.chat(job["id"], "并发改为 2")
        self.assertEqual(req(query)["max_parallel"], 2)
        after = self.pipeline.public(job["id"])
        self.assertEqual(after["run_id"], rid)
        self.assertEqual(after["status"], "failed")
        self.assertEqual(self.store.board.info(rid), policy)

    def test_retry_plan_edit_is_transactional(self):
        from se_agent.contracts import InvalidState
        from se_agent.outcome.changes import amend
        from se_agent.outcome.operations import adjust_budget, dispatch

        job = self.wait(self.begin(max_calls=3), "failed")
        pid, rid = job["project_id"], job["run_id"]
        self.assertIsNotNone(rid)
        self.assertEqual(3, self.store.board.info(rid)["calls"])
        with self.assertRaises(InvalidState):
            self.pipeline.chat(job["id"], "resume", "continue")
        with self.assertRaises(ValueError):
            amend(self.store, rid, "T1", reason="循环校验", depends_on=["T1"])
        self.assertEqual(1, self.store.snapshot(rid)["plan_ref"]["version"])
        action = dict(
            intent="amend", text="缺少预约冲突复现", repair="补充预约冲突", request_id="add", version=1
        )
        change = dispatch(self.pipeline, pid, rid, "T4", action)
        self.assertEqual(change["impact"]["new_task"], "T5")
        self.assertTrue(dispatch(self.pipeline, pid, rid, "T4", action)["duplicate"])
        ref = self.store.snapshot(rid)["plan_ref"]
        self.assertEqual(ref["version"], 2)
        tasks = self.store.plan_tasks(pid, ref["id"], 2)
        graph = {t["id"]: t["depends_on"] for t in tasks}
        self.assertEqual(["T3"], graph["T4"])
        self.assertEqual(["T5"], graph["T3"])
        self.assertEqual(["T1", "T2"], graph["T5"])
        self.assertEqual(4, len(self.store.plan_tasks(pid, ref["id"], 1)))
        adjust_budget(self.pipeline, pid, rid, dict(max_calls=50))
        self.assertEqual(50, self.store.board.info(rid)["max_calls"])

    def test_native_conversation_uses_narrative_reviews_and_counts_requests(self):
        from se_agent.codebuddy_runtime import CodeBuddy

        class WireDouble(CodeBuddy):
            execution_backend = "offline-fixture"

            def _execute(self, workdir, prompt, on_event, **kwargs):
                if "互补的讨论路线" in prompt:
                    reply = '两个小组\n{"groups":["用户体验","预约冲突分析"]}'
                elif "独立建议和主要风险" in prompt:
                    reply = "保留未提交草稿，防止用户丢失数据。"
                elif "组内建议" in prompt:
                    reply = "重复提交会发生什么？"
                elif "简短的产品方案" in prompt:
                    reply = "给用户一个可反复查看的已预约列表。"
                elif "# 小组反问" in prompt:
                    reply = "OK"
                elif "这组方案对用户的价值" in prompt:
                    reply = "流程简短，需保留重复操作的检查。"
                elif "综合各组方案与独立评审" in prompt:
                    reply = '{"decisions":[{"choice":"可预约并查看完成的预约"}]}'
                else:
                    raise AssertionError(prompt[:140])
                on_event("cli", dict(type="result", result=reply))
                return reply, None

        wire = WireDouble(self.home / "offline.db", executable=self.home / "no-executable")
        self.server.agent = wire
        self.server.store.agent = {"agent": wire}
        self.server.workspace.dispatch.worker.native_cli = wire
        job = self.pipeline.start("用户可预约设备。", dict(engine="outcome", discussion_mode="classic"))
        record = self.wait(job["id"], "gate")
        self.assertEqual("spec", record["gate"])
        review = self.server.workspace.project(record["project_id"])["review"]
        self.assertEqual(2, len(review["evaluations"]))
        self.assertIn("流程简短", review["evaluations"][0]["assessment"])
        saved = wire._query("SELECT COUNT(*) FROM node_events WHERE kind='prompt'")
        self.assertEqual(saved[0][0], self.pipeline._read(job["id"])["planning_calls"])
        self.assertGreaterEqual(saved[0][0], 10)

    def test_iterate_selected_release_with_parent_regression(self):
        from zipfile import ZipFile

        req = self.http()
        v1 = self.wait(self.begin(), "completed")
        pid = v1["project_id"]
        first = v1["delivery"]
        original = Path(first["release_directory"]) / "source.zip"
        old = original.read_bytes()

        def add_file(tid, root, context):
            if tid == "T1":
                self.assertTrue((root / "flow.py").is_file())
                (root / "improvement.py").write_text("show_title=True\n")

        self.cli.fail = add_file
        for version in ("二", "三"):
            job = req(
                body=dict(
                    project=pid,
                    run=v1["run_id"],
                    intent="iterate",
                    release_id=first["release_id"],
                    text=version + "版增加显示预约标题",
                )
            )
            revision = self.wait(job["id"], "gate")
            self.assertEqual("spec", revision["gate"])
            self.assertEqual(first["git_commit"], revision["iteration_base"]["commit"])
            self.pipeline.chat(job["id"], "确认方案", "continue", confirmation=revision["confirmation"])
            done = self.wait(job["id"], "completed")
            self.assertNotEqual(v1["run_id"], done["run_id"])
            self.assertEqual(first["release_id"], done["delivery"]["parent_release"])
            self.assertIn("improvement.py", done["delivery"]["changed_paths"])
            self.assertEqual(old, original.read_bytes())
            with ZipFile(Path(done["delivery"]["release_directory"]) / "source.zip") as f:
                self.assertIn("improvement.py", f.namelist())
            self.assertTrue(
                any(
                    r["kind"] == "regression" and r["body"]["run"] == v1["run_id"]
                    for r in self.store.board.journal(done["run_id"], "T4")
                )
            )
        self.assertEqual(3, len(self.server.workspace.delivery.releases(pid)))

    def test_restore_crashed_process_reuses_partial_files_and_chat_receipts(self):
        import sqlite3

        from se_agent.agent_client import AgentError
        from se_agent.outcome.operations import chat_action

        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def failure(tid, path, context):
            if tid == "T3" and context["action"] == "implement":
                (path / "partial.txt").write_text("saved-at-crash")
                entered.set()
                release.wait(35)
                raise AgentError("insufficient_quota")

        self.cli.fail = failure
        key = self.begin()
        self.wait_entered(key, entered)
        dbfile = self.home / "restart.sqlite3"
        try:
            job = self.pipeline.public(key)
            rid = job["run_id"]
            self.assertIsNone(chat_action(self.pipeline, job, "T3 怎么了？", None))
            for _ in range(2):
                self.pipeline.chat(
                    key, "发给 T3 修复接口，保留现有实现", settings=dict(request_id="delivery-1")
                )
            self.assertEqual(len(self.store.board.pending(rid, "T3")), 1)
            with self.store._lock:
                db = sqlite3.connect(dbfile)
                try:
                    self.store.db.backup(db)
                finally:
                    db.close()
        finally:
            release.set()
        self.wait(key, "failed")
        self.close_server()
        self.cli = Team()
        self.server = make_server(0, dbfile, worker=Worker(native_cli=self.cli))
        self.pipeline = self.server.steward
        self.store = self.server.workspace.database
        done = self.wait(key, "completed")
        self.assertEqual(rid, done["run_id"])
        self.assertEqual("saved-at-crash", (self.cli.roots["T4"] / "partial.txt").read_text())
        self.assertEqual("verified", self.store.board.entries(rid, "T3")[0]["state"])
        self.assertNotIn(("T1", "implement"), self.cli.events)
        self.assertNotIn(("T2", "implement"), self.cli.events)
        self.assertIn(("T3", "repair"), self.cli.events)

    def test_user_pause_survives_restart(self):
        from unittest.mock import patch

        with patch.object(self.pipeline, "_spawn"):
            job = self.pipeline.start("查看预约", dict(mode="real", engine="outcome"))
            self.pipeline._update(job["id"], stage="plan", status="pausing")
        self.close_server()
        self.cli = Team()
        self.server = make_server(0, self.home / "isolated.sqlite3", worker=Worker(native_cli=self.cli))
        self.pipeline = self.server.steward
        self.store = self.server.workspace.database
        self.assertEqual("paused", self.pipeline.public(job["id"])["status"])
        self.assertFalse(self.cli.calls)
        self.assertFalse(self.pipeline.threads)

    def test_new_strategy_breaks_identical_failure_loop(self):
        def stale(tid, root, context):
            if tid != "T3":
                return
            if context["role"] != "steward":
                (root / "flow.py").write_text("assert False, 'unresolved input'\n")
                return dict(checks=[["python", "flow.py"]], summary="same failure")
            self.assertIn("分析上游两个路由", context["instructions"][0])
            (root / "flow.py").write_text(
                "import service,page\nassert service.routes.get(page.path)=='ok'\nprint('booked')\n"
            )
            (root / "page.py").write_text("path='/booking'\n")
            return dict(
                summary="修正真实请求和断言",
                test_change="从失败占位断言改为核对真实路由并验证返回值",
                checks=[["python", "flow.py"]],
            )

        def diagnose(prompt):
            record = json.loads(prompt.splitlines()[-1])
            previous = [item for item in record["history"] if item["kind"] == "check"]
            self.assertEqual(len(previous), 1)
            self.assertIn("unresolved input", previous[0]["result"])
            return dict(strategy="分析上游两个路由，改正实际请求", target="T3", role="steward")

        self.cli.diagnosis = diagnose
        self.cli.fail = stale
        job = self.wait(self.begin(), "completed")
        events = self.store.board.journal(job["run_id"], "T3")
        self.assertEqual(
            1, len([r for r in events if r["kind"] == "check" and r["body"]["status"] == "failed"])
        )
        revision = next(r["body"] for r in events if r["kind"] == "test_change")
        self.assertEqual(["flow.py"], revision["files"])
        self.assertEqual(["python", "flow.py"], revision["previous"][0]["argv"])
        self.assertEqual(2, len(self.store.snapshot(job["run_id"])["tasks"]["T3"]["attempts"]))
        self.assertEqual(1, self.cli.events.count(("T3", "merge")))
        rerun = {
            r["body"]["command"][-1]
            for r in events
            if r["kind"] == "check" and r["body"]["status"] == "passed"
        }
        self.assertEqual({"flow.py", "check-page", "check-service"}, rerun)

    def test_explicit_spare_is_scoped_and_probed(self):
        from se_agent.agent_client import AgentError
        from se_agent.contracts import InvalidReference
        from se_agent.outcome.executors import authorize

        spare = Team()
        spare.execution_backend = "spare"
        self.server.workspace.dispatch.runtime_factory = lambda key: spare
        stopped = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def fail(tid, path, context):
            if tid == "T3":
                stopped.set()
                release.wait(25)
                raise AgentError("out of credits")

        self.cli.fail = fail
        key = self.begin()
        self.wait_entered(key, stopped)
        job = self.pipeline.public(key)
        pid, rid = job["project_id"], job["run_id"]
        try:
            with self.assertRaises(InvalidReference):
                authorize(self.pipeline, pid, rid, dict(provider="spare"))
            self.assertFalse(spare.calls)
            report = authorize(self.pipeline, pid, rid, dict(provider="spare", authorized=True))
            self.assertTrue(report["environment"]["write"])
            self.assertEqual("offline-fixture", self.store.board.info(rid)["provider"])
        finally:
            release.set()
        done = self.wait(key, "completed")
        self.assertEqual(rid, done["run_id"])
        self.assertEqual("spare", self.store.board.info(rid)["provider"])
        self.assertIn(("T4", "implement"), spare.events)
        self.assertNotIn(("T4", "implement"), self.cli.events)
        self.assertIs(self.cli, self.server.workspace.dispatch.worker.native_cli)
        self.assertIs(self.cli, self.server.agent)

    def test_budget_and_confirmation_survive_planning_and_two_windows(self):
        from se_agent.contracts import InvalidState

        gate = self.pipeline.start(
            "用户预约设备并查看结果", dict(engine="outcome", discussion_mode="classic", gates=["spec"])
        )
        key = gate["id"]
        job = self.wait(key, "gate")
        self.assertEqual("boundary", self.pipeline.set_gates(key, [])["gate"])
        limits = dict(
            phase=job["phase"], run_id=None, max_calls=80, max_seconds=900, previous=job["resource_usage"]
        )
        updated = self.pipeline.set_budget(key, limits)
        self.assertEqual(80, updated["settings"]["max_calls"])
        self.assertEqual("boundary", updated["gate"])
        with self.assertRaises(InvalidState):
            self.pipeline.set_budget(key, dict(limits, max_calls=90))
        self.pipeline.chat(key, "先锁定", "answer_boundary", confirmation=job["confirmation"])
        job = self.wait(key, "gate")
        self.assertEqual("spec", self.pipeline.set_gates(key, ["plan"])["gate"])
        self.pipeline.chat(key, "确认", "continue", confirmation=job["confirmation"])
        job = self.wait(key, "gate")
        self.assertEqual("plan", job["gate"])
        spent = job["resource_usage"]["calls"]
        self.assertGreaterEqual(spent, 4)
        updated = self.pipeline.set_budget(key, dict(limits, max_calls=95, previous=job["resource_usage"]))
        self.assertEqual("plan", updated["gate"])
        self.pipeline.chat(key, "开工", "continue", confirmation=job["confirmation"])
        done = self.wait(key, "completed")
        policy = self.store.board.info(done["run_id"])
        self.assertEqual(spent, policy["planning_calls"])
        self.assertEqual(95, policy["max_calls"])
        self.assertEqual(len(self.cli.calls), policy["calls"])
        self.assertEqual(policy["calls"], done["resource_usage"]["calls"])

    def test_out_of_budget_before_run_can_be_extended(self):
        key = self.begin(max_calls=1)
        job = self.wait(key, "failed")
        self.assertIsNone(job["run_id"])
        self.assertEqual(job["resource_usage"]["calls"], 1)
        self.pipeline.set_budget(
            key, dict(max_calls=60, max_seconds=1200, previous=job["resource_usage"], phase=job["phase"])
        )
        self.pipeline.chat(key, "继续", "continue")
        done = self.wait(key, "completed")
        self.assertEqual(len(self.cli.calls), self.store.board.info(done["run_id"])["calls"])
        self.assertEqual(done["operator_activity"]["kinds"], {"budget": 1, "resume": 1})

    def test_takeover_during_unfinished_merge_preserves_the_manual_resolution(self):
        from se_agent.agent_client import AgentError
        from se_agent.outcome.operations import dispatch, file_hash, manual

        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        original = self.cli.run
        calls = []

        def blocked(prompt, workdir=None, mode="ask", **kw):
            if task_request(prompt).get("action") == "merge":
                calls.append(workdir)
                entered.set()
                release.wait(22)
                raise AgentError("模拟处理冲突时中断")
            return original(prompt, workdir=workdir, mode=mode, **kw)

        self.cli.run = blocked
        key = self.begin()
        self.wait_entered(key, entered)
        job = self.pipeline.public(key)
        pid, rid = job["project_id"], job["run_id"]
        args = self.pipeline, pid, rid, "T3"
        try:
            dispatch(*args, dict(intent="takeover", owner="a", request_id="conflict"))
        finally:
            release.set()
        self.wait_held(rid, "T3")
        attempt = self.store.snapshot(rid)["tasks"]["T3"]["attempts"][-1]["id"]
        before = self.store.board.get(attempt)
        self.assertTrue(before["checkout"])
        self.assertIn("shared", before["merging"]["files"])
        manual(
            *args,
            dict(
                intent="write",
                owner="a",
                request_id="file",
                attempt_id=attempt,
                expected=file_hash(Path(calls[0]) / "shared"),
                path="shared",
                content="manual resolution",
            ),
        )
        dispatch(
            *args, dict(intent="return", owner="a", request_id="resume", text="保留人工合并内容并做完整联调")
        )
        result = self.wait(key, "completed")
        self.assertEqual(rid, result["run_id"])
        self.assertEqual(1, len(calls))
        self.assertEqual("manual resolution", (self.cli.roots["T4"] / "shared").read_text())
        self.assertTrue(any(e["kind"] == "resolution" for e in self.store.board.journal(rid, "T3")))
        self.assertEqual((Path(calls[0]) / "shared").read_text(), "manual resolution")

    def test_failure_and_recovery_advice_commit_as_one_snapshot(self):
        from unittest.mock import patch

        from se_agent.outcome.protocol import Blocked
        from se_agent.outcome.recovery import stage_failure

        with patch.object(self.pipeline, "_spawn"):
            job = self.pipeline.start("用户预约设备并查看结果", dict(engine="outcome", gates=["spec"]))
        key = job["id"]
        row = self.pipeline._read(key)
        failure = Blocked("quota", "insufficient_quota")
        with patch.object(self.pipeline, "_message", side_effect=OSError("interrupted write")):
            with self.assertRaises(OSError):
                stage_failure(self.pipeline, row, failure)
        self.assertEqual(row, self.pipeline._read(key))
        stage_failure(self.pipeline, row, failure)
        visible = self.pipeline.public(key)
        self.assertEqual("failed", visible["status"])
        self.assertIn("额度", visible["messages"][-1]["text"])
        self.assertIn("保留进度", visible["events"][-1]["title"])
        self.pipeline._update(key, status="paused")
        stage_failure(self.pipeline, row, failure)
        self.assertEqual("paused", self.pipeline.public(key)["status"])
