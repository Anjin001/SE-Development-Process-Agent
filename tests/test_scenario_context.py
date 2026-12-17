"""Runtime boundaries are observable, not permission gates or acceptance verdicts."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from se_agent.outcome import runtime_notes as notes
from se_agent.outcome.execution import check_tree, normalize_checks
from se_agent.outcome.project_tools import call
from se_agent.outcome.runner import run_check
from se_agent.studio.briefing import _check


class ScenarioContext(unittest.TestCase):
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
            (project / "site.py").write_text("""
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
""", "utf8")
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
