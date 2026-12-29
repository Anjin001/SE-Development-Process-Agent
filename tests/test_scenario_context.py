"""Runtime boundaries are observable, not permission gates or acceptance verdicts."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from se_agent.outcome import runtime_notes as notes
from se_agent.outcome.assertions import revise
from se_agent.outcome.protocol import digest
from se_agent.outcome.execution import check_tree, normalize_checks
from se_agent.outcome.project_tools import call
from se_agent.outcome.runner import run_check
from se_agent.studio.briefing import _check


SERVER = """
from http.server import HTTPServer,BaseHTTPRequestHandler
from pathlib import Path
import os
class Demo(BaseHTTPRequestHandler):
    def do_GET(self):
        record=Path("state.txt")
        if self.path == "/create":
            record.write_text("from-user")
        text=record.read_text() if record.exists() else "empty"
        self.send_response(200)
        self.send_header("Content-Type","text/html")
        self.end_headers()
        self.wfile.write(("<main>"+text+"</main>").encode())
HTTPServer(("127.0.0.1",int(os.environ["PORT"])),Demo).serve_forever()
"""


class ScenarioContext(unittest.TestCase):
    def test_port_only_binds_loopback_expectations_and_preserves_the_request(self):
        from se_agent.outcome.runner import _browser_port

        target = "http://127.0.0.1:{port}/post?token={port}"
        other = ["https://example.invalid:{port}/", "http://localhost:{port}0",
                 "http://127.0.0.1:{port}@example.invalid", "literal {port}"]
        spec = dict(steps=[dict(action=a, selector="#{port}", value=target)
                           for a in ("contains", "value", "fill", "press")],
                    expect=[target, "http://localhost:{port}", *other])
        before = json.dumps(spec)
        trace = {}
        actual = _browser_port(spec, 35247, trace)
        self.assertEqual(json.dumps(spec), before)
        self.assertEqual(actual["expect"], ["http://127.0.0.1:35247/post?token={port}",
                                            "http://localhost:35247", *other])
        self.assertEqual(trace["resolved_expect"], actual["expect"])
        self.assertEqual([s["value"] for s in actual["steps"]], [actual["expect"][0]] * 2 + [target] * 2)
        self.assertTrue(all(s["selector"] == "#{port}" for s in actual["steps"]))

    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST") == "1", "real browser opt-in")
    def test_dynamic_navigation_checks_actual_url_and_rejects_wrong_destination(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            root = base / "web"
            root.mkdir()
            (root / "index.html").write_text(
                "<main></main><input><script>document.querySelector('main').textContent=location.href;"
                "document.querySelector('input').value=location.href</script>", "utf8")
            target = "http://127.0.0.1:{port}/?view=home"
            spec = dict(kind="browser", path="/?view=home", expect_no_external=True, expect=target,
                        steps=[dict(action="contains", selector="main", value=target),
                               dict(action="value", selector="input", value=target)])
            ok = run_check(root, spec, base / "hit")
            self.assertEqual(ok["status"], "passed", ok["detail"])
            self.assertRegex(ok["browser"]["matched_text"][0], r"^http://127\.0\.0\.1:\d+/\?view=home$")
            bad = run_check(root, dict(spec, path="/?view=other"), base / "miss")
            self.assertEqual(bad["status"], "failed")
            self.assertIn("view=other", bad["detail"])
            self.assertNotIn("{port}", bad["detail"])

    def test_starting_from_a_commit_never_changes_the_scene_or_a_second_check(self):
        spec = dict(kind="browser", argv=["run"], path="/read", expect_no_external=True,
                    steps=[dict(action="contains", selector="main", value="empty")])
        other = dict(spec, path="/publish")
        prior = dict(spec=spec, tool="workbench", workspace_mode="isolated", status="failed",
                     check_id="trial", commit_sha="abc", shared_predecessors=2)
        change = dict(workspace="clean", reason="核对新安装后的初始值", check_id="trial")
        required = [other, spec, dict(spec, cwd=".")]
        fixed = revise(change, [spec], required, None, [prior])
        self.assertEqual(list(fixed.values()), [dict(spec, workspace="clean")] * 2)
        self.assertNotIn(digest(other), fixed)
        self.assertNotIn("workspace", spec)
        self.assertEqual(_check(prior)["shared_predecessors"], 2)
        noteset = notes.update([], "A", [], [prior])
        self.assertIn("初始数据", noteset[0]["hint"])
        clean_result = dict(prior, check_id="fresh", status="passed", workspace_mode="clean", spec=fixed[digest(spec)])
        noteset = notes.update(noteset, "A", [], [clean_result])
        self.assertEqual(noteset[0]["passed"][0]["check"], "fresh")
        self.assertIn("提交的新副本", noteset[0]["passed"][0]["command"])
        self.assertNotIn("empty", str(noteset))
        for wrong in (dict(change, reason=""), dict(change, check_id="different"),
                      dict(change, assertion={"step": 1}), dict(change, continue_from="earlier")):
            with self.assertRaises(ValueError):
                revise(wrong, [spec], required, None, [prior])
        for status in (dict(prior, status="passed"), dict(prior, workspace_mode="linked"),
                       dict(prior, tool="cli"), dict(prior, workspace_mode="shared")):
            with self.assertRaises(ValueError):
                revise(change, [spec], required, None, [status])

    def test_clean_scenarios_need_a_commit_and_cannot_publish_ephemeral_files(self):
        spec = dict(kind="test", argv=["run"], workspace="clean")
        self.assertEqual(normalize_checks(dict(checks=[spec])), [spec])
        for invalid in (dict(spec, produces=["report"]), dict(spec, kind="setup"), dict(spec, kind="inspect")):
            with self.assertRaises(ValueError):
                normalize_checks(dict(checks=[invalid]))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                with check_tree(Path(tmp), spec):
                    self.fail("The mutable copy is not a fallback for a missing commit")

    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST") == "1", "real browser opt-in")
    def test_clean_replay_preserves_shared_writes_and_checks_the_original_expected_value(self):
        import test_outcome_flow as flow

        f = flow.RealFlow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        write = dict(kind="browser", argv=["python", "site.py"], path="/create", workspace="shared",
                     steps=[dict(action="contains", selector="main", value="from-user")])
        read = dict(kind="browser", argv=write["argv"], path="/read", expect_no_external=True,
                    steps=[dict(action="contains", selector="main", value="empty")])
        verify = dict(kind="test", argv=["python", "retained.py"])
        actions = []

        def work(tid, folder, payload):
            if tid != "T4":
                return
            if payload["action"] == "implement":
                (folder / "site.py").write_text(SERVER, "utf8")
                (folder / "retained.py").write_text(
                    "from pathlib import Path\nassert Path('state.txt').read_text() == 'from-user'", "utf8")
                return dict(summary="分别验证老数据和首次运行", checks=[write, read, verify])
            if payload["action"] == "repair":
                actions.append(payload)
                return dict(summary="首次启动用原始文件，保留上一步的数据给后续检查",
                            test_change=dict(workspace="clean", reason="这项检查专门验证全新安装时初始列表为空"))

        f.cli.fail = work
        job = f.wait(f.begin(), "completed", seconds=180)
        self.assertEqual(len(actions), 1)
        self.assertIn("首次运行", str(actions[0]["recent"]))
        rows = f.store.board.journal(job["run_id"], "T4", limit=300)
        checks = [m["body"] for m in rows if m["kind"] == "check"]
        reads = [r for r in checks if r["spec"].get("path") == "/read"]
        self.assertEqual([(r["workspace_mode"], r["status"]) for r in reads],
                         [("isolated", "failed"), ("clean", "passed")])
        self.assertGreaterEqual(reads[0]["shared_predecessors"], 1)
        self.assertEqual(reads[1]["spec"], dict(read, workspace="clean"))
        self.assertEqual({job["delivery"]["git_commit"]}, {r["commit_sha"] for r in reads})
        self.assertTrue(any(c["spec"] == verify and c["status"] == "passed" for c in checks))
        revision, = [r["body"] for r in rows if r["kind"] == "test_change"]
        self.assertEqual(revision["previous"], [read])
        self.assertEqual(revision["replacement"], [dict(read, workspace="clean")])

    def test_only_the_recorded_pair_can_be_replayed_without_rewriting_assertions(self):
        first = dict(kind="browser", argv=["run"], path="/write", steps=[{"action": "visible", "selector": "p"}])
        second = dict(first, path="/read", expect_no_external=True)
        alias = dict(first, cwd=".")
        before = dict(spec=first, status="passed", workspace_mode="isolated", check_id="earlier",
                      batch=1, tool="workbench", commit_sha="revision")
        after = dict(before, spec=second, status="failed", check_id="second", workspace_previous="earlier")
        request = dict(continue_from="earlier", reason="同一用户在服务重启后应读到刚写入的值")
        ordinary = [first, alias, second]
        patches = revise(request, [second], ordinary, None, [before, after])
        self.assertEqual(len(patches), 3)
        self.assertEqual(patches[digest(first)], patches[digest(alias)])
        self.assertEqual(patches[digest(second)]["steps"], second["steps"])
        self.assertTrue(patches[digest(second)]["expect_no_external"])
        self.assertNotIn("workspace", first)
        for change, required, prior in (
                (dict(request, reason=""), ordinary, before),
                (dict(request, continue_from="stale"), ordinary, before),
                (dict(request, assertion={}), ordinary, before),
                (request, [second, first], before),
                (request, [second], before),
                (request, ordinary, dict(before, commit_sha="other")),
                (request, ordinary, dict(before, status="failed")),
                (request, ordinary, dict(before, batch=2))):
            with self.assertRaises(ValueError):
                revise(change, [second], required, None, [prior, after])

    def test_private_replay_does_not_share_writes_with_another_group_or_another_batch(self):
        from se_agent.outcome.regression import schedule, selection

        def item(key, path):
            return dict(kind="browser", argv=["serve"], workspace="linked:" + key * 16, path=path)

        scenes = [item("a", "/create"), item("b", "/create"), item("a", "/read"), item("b", "/read")]
        self.assertEqual(selection(scenes, [], [scenes[2]], allow_defer=True), scenes)
        from se_agent.outcome.execution import regression_checks

        self.assertEqual(regression_checks([scenes[2]], scenes), scenes)
        self.assertEqual(regression_checks([scenes[3], scenes[1]], scenes), scenes)
        folders = set()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "source.txt").write_text("fresh")
            for _ in range(2):
                with schedule(root, scenes, [scenes[2]], later={0, 1}) as order:
                    for i, path in order:
                        folders.add(path)
                        marker = path / "source.txt"
                        if i < 2:
                            self.assertEqual(marker.read_text(), "fresh")
                            marker.write_text(str(i))
                        else:
                            self.assertEqual(marker.read_text(), str(i - 2))
                self.assertEqual((root / "source.txt").read_text(), "fresh")
                self.assertTrue(all(not p.exists() for p in folders))
            self.assertEqual(len(folders), 4)

    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST") == "1", "real browser opt-in")
    def test_real_branch_relinks_two_checks_with_no_change_to_the_application(self):
        import test_outcome_flow as flow

        f = flow.RealFlow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        actions = []
        checks = [
            dict(kind="browser", argv=["python", "site.py"], path=path, expect_no_external=True,
                 steps=[dict(action="contains", selector="main", value="from-user")])
            for path in ("/create", "/read")
        ]
        checks.append(dict(kind="test", argv=["python", "clean.py"]))

        def work(tid, folder, payload):
            if tid != "T4":
                return
            if payload["action"] == "implement":
                (folder / "site.py").write_text(SERVER, "utf8")
                (folder / "clean.py").write_text("from pathlib import Path\nassert not Path('state.txt').exists()", "utf8")
                return dict(summary="验证跨重启读取", checks=checks)
            if payload["action"] == "repair":
                actions.append(payload)
                previous = next(c for c in payload["recent"][-1]["checks"] if c["kind"] == "browser")
                return dict(summary="保留新建记录，重启服务后读取",
                            test_change=dict(continue_from=previous["check_id"], reason="只有跨重启时保留同一份数据才能验证"))

        f.cli.fail = work
        job = f.wait(f.begin(), "completed", seconds=145)
        self.assertEqual(len(actions), 1)
        rows = f.store.board.journal(job["run_id"], "T4", limit=300)
        browser = [m["body"] for m in rows if m["kind"] == "check" and m["body"]["kind"] == "browser"]
        self.assertEqual(["passed", "failed", "passed", "passed"], [r["status"] for r in browser])
        self.assertEqual(["isolated", "isolated", "linked", "linked"], [r["workspace_mode"] for r in browser])
        self.assertEqual({job["delivery"]["git_commit"]}, {r["commit_sha"] for r in browser})
        self.assertEqual(browser[2]["spec"]["workspace"], browser[3]["spec"]["workspace"])
        revision, = [r["body"] for r in rows if r["kind"] == "test_change"]
        self.assertEqual(revision["previous"], checks[:2])
        self.assertEqual([{k: v for k, v in s.items() if k != "workspace"}
                          for s in revision["replacement"]], checks[:2])
        self.assertTrue(any(r["kind"] == "check" and r["body"]["spec"] == checks[2]
                            and r["body"]["status"] == "passed" for r in rows))

    def test_only_report_separate_runs_of_the_same_service_in_this_batch(self):
        first = dict(kind="browser", argv=["run", "sample"], steps=[dict(action="visible", selector="main")])
        later = dict(first, steps=[dict(action="contains", selector="main", value="private-label")])
        previous = dict(spec=first, status="passed", workspace_mode="isolated", check_id="first",
                        tool="workbench", commit_sha="revision", batch=1, kind="browser")
        problem = dict(previous, status="failed", spec=later, check_id="second", detail="actual failure")
        for others in ([], [dict(previous, workspace_mode="shared")],
                       [dict(previous, commit_sha="older")], [dict(previous, batch=2)],
                       [dict(previous, spec=dict(first, cwd="other"))],
                       [dict(previous, spec=dict(first, argv=["run", "other"]))]):
            notes.explain_isolation(problem, others)
            self.assertNotIn("workspace_note", problem)
        notes.explain_isolation(problem, [previous])
        self.assertEqual(problem["detail"], "actual failure")
        self.assertIn("独立副本", problem["workspace_note"])
        self.assertIn("shared", _check(problem)["workspace_note"])
        self.assertEqual(_check(problem)["workspace_mode"], "isolated")
        self.assertEqual(problem["workspace_previous"], "first")
        observed = notes.update([], "A", [], [previous, problem])
        self.assertNotIn("private-label", str(observed))
        self.assertFalse(observed[0]["passed"])
        same = dict(previous, workspace_mode="shared", spec=dict(later, workspace="shared"), check_id="linked")
        changed = dict(same, spec=dict(same["spec"], steps=[]))
        self.assertFalse(notes.update(observed, "A", [], [changed])[0]["passed"])
        self.assertFalse(notes.update(observed, "A", [], [dict(same, tool="cli")])[0]["passed"])
        resolved = notes.update(observed, "A", [], [same])
        self.assertIn("通过", notes.briefing(resolved)[0]["passed_examples"][0])
        self.assertEqual(resolved[0]["passed"][0]["check"], "linked")
        other_scene = dict(problem, check_id="elsewhere", spec=dict(problem["spec"], path="/other"))
        again = notes.update(resolved, "B", [], [other_scene])
        self.assertEqual([row["task"] for row in notes.briefing(again)], ["A", "B"])
        self.assertTrue(notes.briefing(again)[0]["passed_examples"])
        self.assertFalse(notes.briefing(again)[1]["passed_examples"])
        self.assertFalse(notes.update(resolved, "A", [], [dict(previous, spec=later)]))

    @unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST") == "1", "real browser opt-in")
    def test_local_writes_reappear_only_after_the_agent_chooses_the_linked_replay(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            base = Path(temp)
            project = base / "live"
            project.mkdir()
            (project / "site.py").write_text(SERVER, "utf8")
            prepared = base / "clean"
            shutil.copytree(project, prepared)
            logs = base / "proofs"
            logs.mkdir()
            recipes = []
            for path in ("/create", "/read"):
                params = dict(argv=["python", "site.py"], path=path,
                              steps=[dict(action="contains", selector="main", value="from-user")])
                answer = call(project, logs, 0, dict(name="project_browser", arguments=params))
                self.assertFalse(answer["isError"], answer)
                info = json.loads(answer["content"][0]["text"])
                self.assertIn("独立副本", info["replay_note"])
                recipes.append(dict(replay=info["replay"]))
            proofs = [json.loads(f.read_text("utf8")) for f in logs.glob("*.result")]

            def run(batch, specs):
                result = []
                for i, spec in enumerate(normalize_checks(dict(checks=specs), proofs)):
                    with check_tree(prepared, spec) as path:
                        check = run_check(path, spec, base / f"trial-{batch}-{i}", timeout=20)
                        check.update(workspace_mode="shared" if prepared == path else "isolated",
                                     batch=batch, tool="workbench", commit_sha="same")
                        notes.explain_isolation(check, result)
                        result.append(check)
                return result

            isolated = run(1, recipes)
            self.assertEqual(["passed", "failed"], [r["status"] for r in isolated])
            self.assertIn("独立副本", isolated[1]["workspace_note"])
            self.assertFalse((prepared / "state.txt").exists())
            linked = run(2, [dict(r, workspace="shared") for r in recipes])
            self.assertEqual(["passed", "passed"], [r["status"] for r in linked])
            self.assertEqual(linked[1]["spec"]["steps"], isolated[1]["spec"]["steps"])
            self.assertEqual((prepared / "state.txt").read_text(), "from-user")
            advice = notes.update(notes.update([], "A", proofs, isolated), "A", [], linked)
            self.assertEqual(advice[0]["passed"][0]["check"], linked[1]["check_id"])
