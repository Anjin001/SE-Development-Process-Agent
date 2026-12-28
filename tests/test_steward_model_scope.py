import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from se_agent.cli_registry import Registry
from se_agent.codebuddy_runtime import cli_node
from se_agent.contracts import InvalidReference
from se_agent.outcome import task_models
from se_agent.outcome.executors import factory


class StewardModelScope(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        db = Path(root.name) / "workbench.sqlite3"
        binary = db.with_name("codex.exe")
        binary.touch()
        registry = Registry(db)
        registry.path.write_text(json.dumps({
            "codex": str(binary), "models": {"codex": "normal"}, "codex_effort": "medium",
            "steward_models": {"one": {"model": "lead", "effort": "max"}},
        }), encoding="utf-8")
        self.cli = factory(Registry(db), db, "codex")

    def selection(self, mode="ask"):
        args, _ = self.cli._arguments(mode=mode)
        self.assertEqual(args.count("--model"), 1)
        values = [arg for arg in args if arg.startswith("model_reasoning_effort=")]
        self.assertEqual(len(values), 1)
        return args[args.index("--model") + 1], values[0].split('"')[1]

    def test_independent_review_and_nested_agent_never_inherit_owner(self):
        with self.assertRaisesRegex(RuntimeError, "stop"):
            with cli_node("workflow", "one", "decisions:revision", steward_job="one"):
                self.assertEqual(self.selection(), ("lead", "max"))
                with cli_node("workflow", "one", "decisions:revision_review"):
                    self.assertEqual(self.selection(), ("normal", "medium"))
                self.assertEqual(self.selection(), ("lead", "max"))
                raise RuntimeError("stop")
        self.assertEqual(self.selection(), ("normal", "medium"))
        with cli_node("task", "other", "steward", steward_job="other"):
            self.assertEqual(self.selection(), ("normal", "medium"))

    def test_writer_uses_only_its_own_assignment(self):
        with task_models.steward("one"):
            self.assertEqual(self.selection("craft"), ("normal", "medium"))
            with task_models.dispatch(dict(tier="light", model="worker", effort="low")):
                self.assertEqual(self.selection("craft"), ("worker", "low"))
                self.assertEqual(self.selection(), ("lead", "max"))

    def test_parallel_calls_do_not_change_the_default_or_each_other(self):
        ready = Barrier(3)

        def request(job):
            with cli_node("task", "run", "item", steward_job=job):
                ready.wait(timeout=10)
                return self.selection()

        with ThreadPoolExecutor(max_workers=3) as pool:
            actual = list(pool.map(request, ["one", None, "other"]))
        self.assertEqual(actual, [("lead", "max"), ("normal", "medium"), ("normal", "medium")])
        self.assertEqual(self.cli.selection, ("normal", "medium"))

    def test_invalid_local_setting_only_blocks_its_own_steward(self):
        self.cli.steward_models["one"]["effort"] = "bad"
        with task_models.steward("one"), self.assertRaises(InvalidReference):
            self.selection()
        self.assertEqual(self.selection(), ("normal", "medium"))

    def test_evidence_available_in_both_drafting_paths_not_inlined(self):
        from se_agent.studio.long_form import _revision_reading

        notes = "background observation " * 300
        row = dict(spec_return=dict(kind="revision", discussion_context=notes))
        material = dict(iteration=dict(reason="revise"), decisions=[])
        for compact in (False, True):
            reader = _revision_reading(self.cli, row, "document", material, compact=compact)
            self.assertEqual(reader.sources["prior_discussion"], notes)
            self.assertNotIn(notes, str(reader.chapters(material)))
        clean = _revision_reading(self.cli, {}, "document", material)
        self.assertNotIn("prior_discussion", clean.sources)
