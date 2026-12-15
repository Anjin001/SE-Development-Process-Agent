import json
import tempfile
from pathlib import Path
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import patch

from se_agent.cli_workbench import CliWorkbench, git


class CliWorkflowTest(TestCase):
    def test_human_handoff_keeps_branch_history_and_delivers_after_retest(self):
        plan = {"tasks": [{"title": "Implement", "goal": "Generate output", "acceptance": ["Can open"]}]}
        checkpoints = {"plan": Event(), "task-1": Event(), "integration": Event()}
        prompts = {}

        def cli(run, node, repo, prompt, schema, **options):
            prompts[node] = prompt
            if node == "task-1":
                (repo / "implementation.py").write_text("print(42)\n", encoding="utf-8")
            elif node == "integration":
                self.assertTrue((repo / "implementation.py").is_file())
                sample = b"%PDF-test-v2" if run.get("parent_id") else b"%PDF-test-fixture"
                (repo / "sample.pdf").write_bytes(sample)
            if node in checkpoints:
                checkpoints[node].set()
            return (plan if node == "plan" else {"passed": True, "summary": "Fixture passed",
                                                  "verification_commands": ["fixture-test"]}), [("fixture-test", 0)]

        with tempfile.TemporaryDirectory() as root:
            service = CliWorkbench(root)
            with patch("se_agent.cli_workbench.codex_cli", return_value="test-cli"), patch.object(service, "_cli", side_effect=cli):
                run = service.create("Product goal", hold=True)
                key = run["id"]
                self.assertTrue(checkpoints["task-1"].wait(10))
                self.wait_state(service, key, lambda state: state["waiting"] and not state["busy"])
                service.action(key, "note", "Review this criterion", "integration")
                self.assertFalse(checkpoints["integration"].is_set())
                with self.assertRaises(ValueError):
                    service.action(key, "continue", expected_node="task-1")
                service.action(key, "continue", expected_node="integration")
                state = self.wait_state(service, key, lambda item: item["status"] == "delivered" and not item["busy"])
                self.assertIn("Review this criterion", prompts["integration"])
                self.assertEqual([version["name"] for version in state["versions"]], ["起点", "v1"])
                product = Path(state["workspace"]) / "product"
                self.assertIn("Merge", git(product, "log", "--merges", "--format=Merge %s"))
                self.assertEqual(service.pdf(key, "sample.pdf"), b"%PDF-test-fixture")
                with self.assertRaises(ValueError):
                    service.pdf(key, "../sample.pdf")

                baseline = state["versions"][-1]["commit"]
                iteration = service.create("Add an answer key", hold=False, parent_id=key)
                iteration_id = iteration["id"]
                updated = self.wait_state(service, iteration_id,
                                          lambda item: item["status"] == "delivered" and not item["busy"])
                self.assertEqual([entry["name"] for entry in updated["versions"]], ["起点", "v1", "v2"])
                self.assertEqual(updated["versions"][-1]["parent_commit"], baseline)
                next_repo = Path(updated["workspace"]) / "product"
                git(next_repo, "merge-base", "--is-ancestor", baseline, "HEAD")
                self.assertEqual(git(product, "rev-parse", "HEAD"), baseline)
                self.assertIn("Add an answer key", prompts["plan"])
                self.assertIn(baseline, prompts["plan"])
                self.assertEqual(service.pdf(iteration_id, "sample.pdf", baseline), b"%PDF-test-fixture")
                self.assertEqual(service.pdf(iteration_id, "sample.pdf"), b"%PDF-test-v2")
                service.action(iteration_id, "recheck_release")
                verified = self.wait_state(service, iteration_id, lambda item: not item["busy"])
                self.assertEqual(verified["release_check"]["status"], "passed", verified["release_check"]["message"])
                self.assertEqual(verified["release_check"]["commit"], updated["versions"][-1]["commit"])
                self.assertEqual(verified["versions"], updated["versions"])
                self.assertEqual(git(next_repo, "status", "--porcelain"), "")


    def test_detail_snapshots_database_and_busy_flag_together(self):
        with tempfile.TemporaryDirectory() as root:
            service = CliWorkbench(root)
            key = "1" * 32
            service._save({"id": key, "status": "delivered", "phase": "integrating",
                           "waiting": False, "release_check": {"status": "running"}})
            service.alive.add(key)
            real_load = service._load
            lock_available = []

            def concurrent_update():
                acquired = service.lock.acquire(blocking=False)
                lock_available.append(acquired)
                if acquired:
                    service.lock.release()

            def load_then_probe(run_id):
                state = real_load(run_id)
                competing = Thread(target=concurrent_update)
                competing.start()
                competing.join(2)
                self.assertFalse(competing.is_alive())
                return state

            with patch.object(service, "_load", side_effect=load_then_probe):
                state = service.detail(key)
            self.assertEqual(lock_available, [False])
            self.assertTrue(state["busy"])
            self.assertEqual(state["release_check"]["status"], "running")

    def test_a_successful_unrelated_command_does_not_count_as_test_evidence(self):
        with tempfile.TemporaryDirectory() as root:
            service = CliWorkbench(root)
            verdict = {"passed": True, "summary": "Claimed success", "verification_commands": ["pytest"]}
            with patch.object(service, "_cli", return_value=(verdict, [("git status", 0), ("pytest", 1)])):
                with self.assertRaises(RuntimeError):
                    service._check({"id": "test"}, "integration", root, "{}", "Verify")

    def test_cli_display_quoting_preserves_verification_evidence(self):
        command = """python -c 'print("checked")'"""
        display = 'pwsh.exe -Command ' + json.dumps(command + '\ngit status').replace(r'\n', '\n')
        with tempfile.TemporaryDirectory() as root:
            service = CliWorkbench(root)
            verdict = {"passed": True, "summary": "Passed", "verification_commands": [command]}
            with patch.object(service, "_cli", return_value=(verdict, [(display, 0)])):
                service._check({"id": "test"}, "integration", root, "{}", "Verify")

    def test_manual_release_requires_stopped_integration_evidence_and_clean_candidate(self):
        with tempfile.TemporaryDirectory() as root:
            service = CliWorkbench(root)
            with patch("se_agent.cli_workbench.codex_cli", return_value="test-cli"), patch.object(service, "_start"):
                run = service.create("Fixture", hold=False)
            key = run["id"]
            run.update(status="needs_attention", phase="integrating")
            service._save(run)
            with self.assertRaises(ValueError):
                service.action(key, "manual_release", expected_node="integration")
            repo = Path(run["workspace"]) / "product"
            proof = {"type": "item.completed", "item": {
                "type": "command_execution", "exit_code": 0, "aggregated_output": "12 tests passed",
            }}
            service._event(run, "integration", "cli", json.dumps({"type": "turn.started"}))
            service._event(run, "integration", "cli", json.dumps(proof))
            file = repo / "sample.pdf"
            file.write_bytes(b"%PDF-verified-fixture")
            with self.assertRaises(ValueError):
                service.action(key, "manual_release", expected_node="integration")
            git(repo, "add", "sample.pdf")
            git(repo, "commit", "-m", "Fixture merged")
            result = service.action(key, "manual_release", expected_node="integration")
            self.assertEqual(result["status"], "delivered")
            self.assertTrue(any(event["kind"] == "human" for event in result["events"]))
            self.assertEqual(service.pdf(key, "sample.pdf"), b"%PDF-verified-fixture")

    def wait_state(self, service, key, condition):
        pause = Event()
        for _ in range(150):
            state = service.detail(key)
            if condition(state):
                return state
            pause.wait(0.05)
        self.fail(f"Run did not reach the expected state: {state['status']} {state['error']}")
