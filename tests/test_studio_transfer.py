"""Exercise milestones and checkpoint handoff on real commits with an offline discussion team."""

import json
import unittest

import test_outcome_flow as flow
from test_scoped_checks import configure

from se_agent.outcome.planning import normalize, render
from se_agent.studio import knowledge, lessons, transfer


class TeamProcess(unittest.TestCase):
    def setUp(self):
        self.f = f = flow.RealFlow()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.cli.supports_references = True

    def test_original_acceptance_is_preserved_and_optional_links_are_scoped(self):
        req = dict(items=[dict(id="A"), dict(id="B")])
        spec = dict(decisions=[dict(id="c"), dict(id="d")], open_items=[dict(id="later")])
        tasks = normalize(dict(tasks=[
            dict(id="service", title="提交", requirement_ids=["A", "unknown"], decision_ids="d",
                 open_item_ids=["later"]),
            dict(title="提前联调", phase="integration", depends_on=["service"]),
        ]), req, spec)
        self.assertEqual(tasks[0]["requirement_ids"], ["A"])
        self.assertEqual(tasks[0]["open_item_ids"], ["later"])
        self.assertEqual(tasks[0]["decision_ids"], ["d"])
        self.assertEqual(tasks[1]["role"], "integrate")
        self.assertEqual(tasks[-1]["phase"], "verification")
        self.assertEqual(tasks[-1]["requirement_ids"], ["A", "B"])
        self.assertIn("阶段联调", render(dict(tasks=tasks)))

    def test_two_real_branches_merge_early_and_the_next_user_story_builds_on_them(self):
        f = self.f
        original = f.cli.run
        def prompt(message, *args, **kw):
            if message.startswith("你是项目主理人。阅读已确认"):
                return json.dumps(dict(
                    agreements=["共享入口由联调分支验证"],
                    tasks=[
                        dict(id="ui", title="填写表单", brief="先验证表单能保留输入"), dict(id="api", title="创建预约"),
                        dict(id="both", role="integrate", title="提交一次预约", depends_on=["ui", "api"]),
                        dict(id="receipt", title="显示结果", depends_on=["both"]),
                    ],
                    entry="实际提交并查看编号"
                ))
            return original(message, *args, **kw)
        f.cli.run = prompt
        seen = {}
        def work(tid, root, data):
            if tid in ("T1", "T2"):
                return
            seen[tid] = data
            if tid == "T3":
                return
            if tid == "T4":
                self.assertTrue((root / "service.py").exists())
                self.assertEqual((root / "page.py").read_text().strip(), "path='/booking'")
                (root / "receipt.py").write_text("import flow\nprint('ticket 12345')\n")
            if tid == "T5":
                (root / "usage.md").write_text("Run the receipt")
            return dict(summary="核对预约结果", checks=[
                dict(kind="entry" if tid == "T6" else "test", argv=["python", "receipt.py"], expect="ticket 12345")
            ])
        f.cli.fail = work
        job = f.wait(f.begin(), "completed", seconds=170)
        first = next(r for r in f.store.board.journal(job["run_id"], "T1") if r["kind"] == "prompt")
        self.assertIn("先验证表单能保留输入", first["body"]["text"])
        self.assertEqual(first["body"]["selection"]["assignment"]["origin"], "planner")
        self.assertEqual(seen["T3"]["task"]["role"], "integrate")
        self.assertEqual(len(seen["T3"]["inputs"]), 2)
        self.assertEqual(seen["T4"]["inputs"][0]["task_id"], "T3")
        self.assertEqual(seen["T4"]["initial_agreements"], ["共享入口由联调分支验证"])
        self.assertEqual(seen["T6"]["task"]["phase"], "verification")
        self.assertTrue(seen["T6"]["full_regression"])
        self.assertEqual(f.store.snapshot(job["run_id"])["state"], "completed")

    def test_local_tool_evidence_only_flows_to_the_same_project_and_exact_input(self):
        from se_agent.outcome import project_tools, runtime_notes

        f = self.f
        original = configure(f.cli)
        received = {}
        def work(tid, folder, payload):
            received.setdefault(tid, []).append(payload)
            if tid == "T1" and payload.get("current_subtask") == "T1.1":
                project_tools._receipts.get().append(dict(
                    operation="probe", name="project_command", spec=dict(argv=["python","--probe"]),
                    check_id="local", status="failed", hint="本机运行环境限制", finished=1
                ))
            return original(tid, folder, payload)
        f.cli.fail = work
        job = f.wait(f.begin(), "completed")
        self.assertNotIn("recent_tools", received["T1"][0])
        self.assertEqual(received["T1"][1]["recent_tools"][0]["tried"], "python --probe")
        self.assertIn("本机运行环境限制", str(received["T2"][0]["recent_tools"]))
        rid = job["run_id"]
        ref = received["T2"][0]["inputs"][0]
        self.assertTrue(runtime_notes.inherit(f.store.board, rid, [ref], {}))
        self.assertFalse(runtime_notes.inherit(f.store.board, "different", [ref], {}))
        self.assertFalse(runtime_notes.inherit(f.store.board, rid, [dict(ref, commit_sha="other")], {}))
        self.assertFalse(runtime_notes.inherit(f.store.board, rid, [], {}))
        self.assertFalse(runtime_notes.inherit(f.store.board, rid, [], dict(tool_history=[dict(key="old")])))
        rows = transfer.listing(f.store, rid, "T1")["transfers"]
        self.assertTrue(any(row["tools"] for row in rows))

    def test_step_transfer_retains_commit_files_and_matching_retested_lesson(self):
        f = self.f
        work = configure(f.cli)
        seen = []
        def implementation(tid, root, payload):
            reply = work(tid, root, payload)
            if tid == "T1":
                seen.append(payload)
                if payload["action"] == "repair":
                    reply["lesson"] = dict(when="输出整数", symptom="展示值为零", action="直接调用精确计算函数")
            return reply
        f.cli.fail = implementation
        job = f.wait(f.begin(), "completed")
        rid = job["run_id"]
        second = seen[1]
        self.assertEqual(second["current_subtask"], "T1.2")
        self.assertEqual(second["handoff"]["completed"], ["T1.1"])
        self.assertIn("value.py", second["handoff"]["changed"])
        self.assertEqual(second["handoff"]["last_checks"]["status"], {"passed": 1})
        self.assertTrue(seen[2]["handoff"]["open_failures"])
        records = transfer.listing(f.store, rid, "T1")["transfers"]
        self.assertEqual(records[0]["event"], "verified")
        self.assertEqual([s["id"] for s in records[0]["completed"]], ["T1.1", "T1.2"])
        self.assertFalse(records[0]["open_failures"])
        self.assertEqual(len({s["commit"] for s in records[0]["completed"]}), 2)
        calls = knowledge.history(f.store, rid, "T1")["calls"]
        seq = next(item["seq"] for item in calls if item["action"] == "repair")
        sources, _, info = knowledge.archived(f.store, rid, seq, job["project_id"])
        self.assertIn("T1.1", sources["transfer"])
        self.assertEqual(info["transfer"], seen[2]["handoff"])
        learned = lessons.listing(f.store, job["project_id"])["lessons"]
        self.assertEqual(len(learned), 1)
        self.assertEqual(learned[0]["state"], "active")
        self.assertIn("直接调用", learned[0]["guidance"]["action"])
