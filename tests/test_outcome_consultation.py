"""The responses are scripted. Git, concurrent scheduling, execution and recovery are real."""

import ast
import json
import os
import threading
import unittest
from pathlib import Path

from se_agent.outcome import references
from se_agent.outcome.consultation import _facts
from se_agent.studio.briefing import _check

try:
    from . import test_outcome_flow as flow
except ImportError:
    import test_outcome_flow as flow


def coordinate(team, responder):
    ordinary = team.run

    def run(prompt, workdir=None, mode="ask", **kwargs):
        if prompt.startswith("# 节点协商"):
            return responder(json.loads(prompt.splitlines()[-1]), Path(workdir), mode)
        return ordinary(prompt, workdir=workdir, mode=mode, **kwargs)

    team.run = run


def route_question(team):
    asked = []
    attempts = []

    def responder(note, path, mode):
        asked.append((note, mode))
        routes = ast.literal_eval((path / "service.py").read_text().split("=", 1)[1])
        (path / "do-not-merge").write_text("This copy is disposable.")
        return "服务端接收 " + next(iter(routes))

    def handle(tid, folder, data):
        if tid != "T3":
            return None
        attempts.append(data)
        ask = {"target": "T2", "question": "服务端实际接收哪个路径？"}
        if len(attempts) == 1:
            (folder / "flow.py").write_text(
                "import page,service\nassert service.routes.get(page.path)=='ok','endpoint mismatch'\nprint('booked')\n"
            )
            return dict(summary="核对两端请求", checks=[["python", "flow.py"]], consult=ask)
        if len(attempts) == 2:
            return dict(consult=ask)
        answer = data["blackboard"]["consultations"][-1]["answer"]
        (folder / "page.py").write_text("path=" + repr(answer.split()[-1]) + "\n")
        return dict(summary="依据服务端实现修正预约请求", checks=[["python", "flow.py"]])

    team.fail = handle
    coordinate(team, responder)
    return asked, attempts


class ConsultationEvidence(unittest.TestCase):
    def test_requested_checks_and_environment_refusal_survive_compaction(self):
        item = dict(status="failed", kind="entry", command=["python", "test.py"], exit_code=None,
                    spec=dict(network="offline", desktop="isolated"), execution="not_started",
                    failure_stage="environment", detail="container unavailable")
        row = _check(_facts([item])[0])
        self.assertEqual(row["requested"], item["spec"])
        self.assertEqual(row["execution"], "not_started")
        self.assertEqual(row["failure_stage"], "environment")
        self.assertEqual(row["result"], "container unavailable")
        self.assertNotIn("network_evidence", row)
        proof = dict(mode="offline", isolation="windows-appcontainer", capabilities=0)
        done = dict(item, status="passed", execution="windows-isolated-desktop", network=proof,
                    exit_code=0, detail="entered", failure_stage=None)
        self.assertEqual(_check(_facts([done])[0])["network_evidence"], proof)


class ConsultationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = flow.RealFlow()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.team = self.fixture.cli
        self.board = self.fixture.store.board

    def test_steward_can_propose_a_fallback_without_touching_the_requesters_branch(self):
        seen = []
        self.team.supports_references = True

        def responder(note, folder, mode):
            seen.append((note["target"], mode))
            self.assertIn("tool_help", references.current())
            self.assertIn("inspect", references.current()["tool_help"])
            self.assertEqual(note["checks"][0]["execution"], "not_started")
            self.assertEqual(note["checks"][0]["failure_stage"], "declaration")
            (folder / "discard-me").write_text("only in the temporary snapshot")
            return "使用已有入口验证同一用户行为，保留测试。"

        def handle(tid, path, data):
            if tid != "T3":
                return None
            if not seen:
                (path / "page.py").write_text("path='/booking'\n")
                (path / "flow.py").write_text(
                    "import page, service\nassert service.routes.get(page.path)=='ok'\nprint('booked')\n"
                )
                command = [r"C:\toolchain\python.exe", "flow.py"] if os.name == "nt" else ["bash", "-c", "python flow.py"]
                return dict(checks=[command], consult="环境受限，哪种做法可以保留原验收？")
            self.assertIn("使用已有入口", str(data["recent"]))
            return dict(summary="核对真实预约流程", checks=[["python", "flow.py"]],
                        test_change="改用可移植的工具名，保留同一入口、数据与断言。")

        self.team.fail = handle
        coordinate(self.team, responder)
        job = self.fixture.wait(self.fixture.begin(), "completed")
        self.assertEqual([("steward", "ask")], seen)
        rows = self.board.journal(job["run_id"], "T3")
        prompt = next(r["body"]["prompt"] for r in rows if r["kind"] == "consult_request")
        self.assertIn("你是项目主理人", prompt)
        self.assertIn("用户要求", prompt)
        self.assertIn("不修改文件", prompt)
        self.assertNotIn("你是被咨询节点的协作 Agent", prompt)
        checks = [r["body"] for r in rows if r["kind"] == "check"]
        self.assertEqual(["failed", "passed"], [c["status"] for c in checks])
        self.assertEqual("not_started", checks[0]["execution"])
        self.assertEqual("declaration", checks[0]["failure_stage"])
        self.assertIn("booked", checks[1]["detail"])
        self.assertFalse(any((p / "discard-me").exists() for p in self.team.roots.values()))

    def test_evidence_drives_the_question_and_advice_never_replaces_validation(self):
        asked, attempts = route_question(self.team)
        job = self.fixture.wait(self.fixture.begin(), "completed")
        rid = job["run_id"]
        self.assertEqual(1, len(asked))
        note, mode = asked[0]
        self.assertEqual("ask", mode)
        self.assertEqual("T2", note["snapshot_owner"])
        for task in (note["requester"], attempts[0]["task"]):
            self.assertNotIn("write_paths", task)
            self.assertNotIn("outputs", task)
            self.assertIn("completion_condition", task)
        self.assertEqual("T3", note["source"])
        self.assertIn("endpoint mismatch", note["checks"][0]["result"])
        self.assertEqual("failed", note["checks"][0]["status"])
        self.assertEqual("passed", note["peer_checks"][0]["status"])
        self.assertEqual(3, len(attempts))
        self.assertIn("服务端接收 /booking", json.dumps(attempts[1]["recent"], ensure_ascii=False))
        tx = self.board.journal(rid, "T3")
        rx = self.board.journal(rid, "T2")
        first = next(r["body"] for r in tx if r["kind"] == "consultation")
        from se_agent.outcome.followup import links

        proposal = next(r["seq"] for r in tx if r["kind"] == "consultation")
        measured = links(self.board.db, rid, task="T3", origin="advice")
        self.assertGreater(measured["T3", str(proposal)]["passed"], 0)
        self.assertGreater(measured["T3", str(proposal)]["prompt"], proposal)
        peer = next(r["body"] for r in rx if r["kind"] == "peer_reply")
        self.assertEqual(first, peer)
        self.assertTrue(
            any(r["kind"] == "consult_request" and "服务端实际接收" in r["body"]["prompt"] for r in tx)
        )
        status = [
            r["body"]["status"] for r in tx if r["kind"] == "check" and r["body"]["command"][-1] == "flow.py"
        ]
        self.assertEqual(["failed", "passed"], status)
        self.assertFalse(any((p / "do-not-merge").exists() for p in self.team.roots.values()))
        self.assertIn("/booking", (self.team.roots["T4"] / "page.py").read_text())
        self.assertEqual(1, self.team.events.count(("T2", "implement")))
        self.assertEqual(1, len(self.fixture.store.snapshot(rid)["tasks"]["T3"]["attempts"]))
        self.assertTrue(
            any(e["type"] == "node.consultation" for e in self.fixture.store.events(rid, 0)["items"])
        )

    def test_two_busy_peers_can_consult_each_other_without_dispatch_or_write_access(self):
        meeting = threading.Barrier(2, timeout=20)
        self.addCleanup(meeting.abort)
        answers = []

        def work(tid, path, data):
            if tid not in ("T1", "T2"):
                return None
            target = "T1" if tid == "T2" else "T2"
            if data["action"] == "implement":
                (path / (tid + ".txt")).write_text(tid)
                return {"consult": {"target": target, "question": "如何验证预约结果？"}}
            self.assertTrue(data["recent"][-1]["consultations"][0]["answer"])

        def reply(note, folder, mode):
            self.assertEqual("ask", mode)
            self.assertEqual(note["source"], note["snapshot_owner"])
            self.assertEqual(note["source"], (folder / (note["source"] + ".txt")).read_text())
            answers.append(note["target"])
            meeting.wait()
            return "核对成功记录和重复提交结果。"

        self.team.fail = work
        coordinate(self.team, reply)
        job = self.fixture.wait(self.fixture.begin(), "completed")
        self.assertCountEqual(["T1", "T2"], answers)
        self.assertEqual(2, len(self.board.shared(job["run_id"])["consultations"]))
        for tid in ("T1", "T2"):
            rows = self.board.journal(job["run_id"], tid)
            self.assertTrue(any(r["kind"] == "peer_reply" for r in rows))
            self.assertTrue(any(r["kind"] == "consultation" for r in rows))

    def test_unknown_recipient_and_steward_advice_remain_local_to_the_run(self):
        seen = []

        def reply(note, folder, mode):
            seen.append(note)
            return {"answer": "优先核实服务端当前路径。"}

        def work(tid, path, data):
            if tid != "T3":
                return None
            if data["action"] == "implement":
                return {"consult": {"target": "unknown-project/T1", "question": "能否查看？"}}
            if not seen:
                return {"consult": "怎样核对当前提交？"}
            return None

        self.team.fail = work
        coordinate(self.team, reply)
        job = self.fixture.wait(self.fixture.begin(), "completed")
        self.assertEqual(["steward"], [q["target"] for q in seen])
        self.assertEqual("T3", seen[0]["snapshot_owner"])
        self.assertFalse(self.board.entries(job["run_id"]))
        self.assertTrue(
            any(
                r["kind"] == "diagnosis" and "本轮的其他节点" in r["body"]["problem"]
                for r in self.board.journal(job["run_id"], "T3")
            )
        )

    def test_missing_package_can_be_explored_and_installed_locally_before_rechecking(self):
        from zipfile import ZipFile

        steps = []
        ready, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        package = "booking_fixture_se_agent"
        wheel = package + "-1.0-py3-none-any.whl"
        info = package + "-1.0.dist-info/"
        verify = ["python", "flow.py"]

        def work(tid, root, payload):
            if tid == "T1":
                ready.set()
                release.wait(30)
            if tid != "T3":
                return None
            steps.append(payload)
            if len(steps) == 1:
                with ZipFile(root / wheel, "w") as archive:
                    archive.writestr(package + ".py", "def booked():return 'booked'\n")
                    archive.writestr(
                        info + "WHEEL",
                        "Wheel-Version: 1.0\nGenerator: local\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
                    )
                    archive.writestr(
                        info + "METADATA",
                        "Metadata-Version: 2.1\nName: booking-fixture-se-agent\nVersion: 1.0\n",
                    )
                    archive.writestr(
                        info + "RECORD",
                        package
                        + ".py,,\n"
                        + info
                        + "WHEEL,,\n"
                        + info
                        + "METADATA,,\n"
                        + info
                        + "RECORD,,\n",
                    )
                (root / "page.py").write_text("path='/booking'\n")
                (root / "flow.py").write_text(
                    f"from {package} import booked\n"
                    "import page,service\nassert service.routes.get(page.path)=='ok'\n"
                    "assert booked()=='booked'\nprint(booked())\n"
                )
                return {"checks": [verify]}
            if len(steps) == 2:
                self.assertIn("ModuleNotFoundError", str(payload["recent"]))
                return {
                    "checks": [
                        {
                            "kind": "inspect",
                            "argv": [
                                "python",
                                "-c",
                                "from pathlib import Path; print([p.name for p in Path('.').glob('*.whl')])",
                            ],
                        }
                    ]
                }
            self.assertEqual(3, len(steps))
            found = payload["recent"][-1]["diagnostics"][0]["detail"]
            self.assertIn(wheel, found)
            return {
                "checks": [
                    {
                        "kind": "setup",
                        "argv": ["python", "-m", "pip", "install", "--no-index", "--no-deps", wheel],
                    },
                    verify,
                ]
            }

        self.team.fail = work
        key = self.fixture.begin()
        self.fixture.wait_entered(key, ready)
        job = self.fixture.pipeline.public(key)
        try:
            self.board.operate(
                job["project_id"],
                job["run_id"],
                "T3",
                dict(request_id="local-only", owner="operator", intent="note", text="只使用本地安装包"),
            )
        finally:
            release.set()
        done = self.fixture.wait(key, "completed")
        rid = done["run_id"]
        self.assertEqual(3, len(steps))
        self.assertEqual(["只使用本地安装包"], steps[0]["instructions"])
        for later in steps[1:]:
            self.assertFalse(later["instructions"])
            self.assertEqual(["只使用本地安装包"], later["previous_instructions"])
        tx = self.board.journal(rid, "T3")
        checks = [(r["body"]["kind"], r["body"]["status"]) for r in tx if r["kind"] == "check"]
        self.assertEqual(
            [("test", "failed"), ("inspect", "passed"), ("setup", "passed"), ("test", "passed")], checks[:4]
        )
        self.assertEqual(1, len([r for r in tx if r["kind"] == "diagnosis"]))
        self.assertEqual(1, len([r for r in tx if r["kind"] == "verified"]))
        acceptance = [r["body"] for r in self.board.journal(rid, "T4") if r["kind"] == "check"]
        self.assertEqual("setup", acceptance[0]["kind"])
        self.assertTrue(all(c["status"] == "passed" for c in acceptance))
        self.assertTrue(all(not (p / ".se-local").exists() for p in self.team.roots.values()))
        self.assertEqual(["verified"], [e["state"] for e in self.board.entries(rid)])
