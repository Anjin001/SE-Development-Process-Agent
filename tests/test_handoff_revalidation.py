"""Dependency changes must trigger a real check even for indirect resource access."""

import unittest
from types import SimpleNamespace

import test_outcome_flow as flow
from se_agent.outcome import handoffs


class RecheckScope(unittest.TestCase):
    def test_does_not_overwrite_overlapping_resource_or_folder_changes(self):
        before = {"assets": "1", "unused": "2", "line": "3"}
        prior = {"assets": "2", "line": "4"}
        current = {"assets/key": "a", "line": "5", "unused": "x"}
        _, _, conflict = handoffs.overlay(before, prior, current)
        # The original file itself was modified downstream and replaced by a
        # directory upstream. Both sides of the collision belong in the review.
        self.assertEqual(["assets", "assets/key", "line", "unused"], conflict)
        restore, upstream, conflict = handoffs.overlay(before, prior, {**before, "theme": "2"})
        self.assertEqual(restore, ["assets", "line", "unused"])
        self.assertEqual(upstream, ["theme"])
        self.assertFalse(conflict)

    def test_scope_is_advisory_and_reports_a_dynamic_miss(self):
        rows = []
        first, other = [dict(kind="test", argv=["python", n], workspace="clean")
                        for n in ("direct", "indirect")]
        who = SimpleNamespace(log=lambda kind, row: rows.append(row))
        handoffs.assess(who, (None, dict(source="x", changed=["direct"])), [first, other], [
            dict(spec=first, status="passed", check_id="A"), dict(spec=other, status="failed", check_id="B")
        ])
        self.assertEqual(rows[0]["suggested"], 1)
        self.assertEqual(rows[0]["missed"], ["B"])
        self.assertEqual(rows[0]["executed"], 2)


class Revalidation(unittest.TestCase):
    def exercise(self, changed_format):
        f = flow.RealFlow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        checks = [["python", "flow.py"]]
        referred = []
        calls = []
        implementation = (
            "import page,service\nfrom pathlib import Path\n"
            "assert service.routes[page.path]=='ok'\n"
            "record=Path('records').read_text().split(',')\n"
            "assert record[0]=='7' and record[1]=='9', 'incompatible resource'\nprint('booked')\n"
        )

        def work(tid, root, req):
            if tid == "T1":
                if req["action"] == "implement":
                    f.cli.barrier.wait()
                    (root / "page.py").write_text("path='/booking'\n")
                    (root / "check-page").write_text("import page\nassert page.path.startswith('/')\n")
                    (root / "records").write_text("7,9")
                else:
                    if changed_format:
                        (root / "records").write_text("7|9")
                    else:
                        (root / "description").write_text("explanatory note")
                return dict(summary="提供筛选结果", checks=[["python", "check-page"]])
            if tid == "T3":
                calls.append(req["action"])
                if req["action"] == "implement":
                    (root / "flow.py").write_text(implementation)
                else:
                    self.assertTrue((root / "flow.py").exists())
                    (root / "flow.py").write_text(implementation.replace(".split(',')", ".replace('|',',').split(',')"))
                    return dict(summary="修复解析，保留相同的编号断言", checks=checks,
                                test_change="入口也包含自检，补充解析方式，原来要求的两个编号和不匹配断言保留。")
                return dict(summary="收取两个独立编号", checks=checks)
            if tid == "T4" and not referred:
                referred.append(True)
                return dict(repair=dict(target="T1", reason="上游提供新数据"))
        f.cli.fail = work
        f.cli.diagnosis = lambda _: dict(strategy="更新上游数据，复验下游使用方", target="T1")
        job = f.wait(f.begin(), "completed", seconds=200)
        rid = job["run_id"]
        tasks = f.store.snapshot(rid)["tasks"]
        self.assertEqual(len(tasks["T2"]["attempts"]), 1)
        self.assertEqual(len(tasks["T3"]["attempts"]), 2)
        rows = f.store.board.journal(rid, "T3", attempt=tasks["T3"]["attempts"][-1]["id"])
        self.assertIn("handoff_scope", [r["kind"] for r in rows], [r["kind"] for r in rows])
        self.assertEqual(calls, ["implement", "repair"] if changed_format else ["implement"])
        self.assertTrue(any(x["kind"] == "impact_comparison" for x in rows))
        statuses = [x["body"]["status"] for x in rows
                    if x["kind"] == "check" and "flow.py" in str(x["body"]["command"])]
        self.assertEqual(statuses, ["failed", "passed"] if changed_format else ["passed"])
        self.assertEqual(sum(x["kind"] == "verified" for x in rows), 1)
        self.assertIn("review", [x["body"].get("action") for x in rows if x["kind"] == "prompt"])

    def test_document_only_change_keeps_downstream_code_with_full_new_checks(self):
        self.exercise(False)

    def test_dynamic_resource_still_fails_before_targeted_repair(self):
        self.exercise(True)
