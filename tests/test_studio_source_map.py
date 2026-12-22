import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from se_agent.outcome import references
from se_agent.outcome.branches import git
from se_agent.outcome.protocol import dump
from se_agent.studio import source_map
from se_agent.studio.briefing import Reading


class SourceMap(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        git(self.root, "init", "-q")

    def commit(self, files):
        for name, data in files.items():
            p = self.root / name
            p.parent.mkdir(exist_ok=True, parents=True)
            p.write_bytes(data.encode() if isinstance(data, str) else data)
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "sample")
        return git(self.root, "rev-parse", "HEAD")

    def test_frozen_symbols_resources_and_links_are_searchable_without_exporting_bodies(self):
        initial = self.commit({
            "app/clock.py": "def move_playhead(frame):\n    return frame+1\n",
            "app/main.py": 'from clock import move_playhead\ns = "../media/鼓.bin"\nmove_playhead(3)\n',
            "app/Shell.cs": "public class Shell {\npublic void SaveFrame() {}\n}",
            "app/timeline.ts": 'export const jump = (n) => n;\nconst password="DO_NOT_STORE";',
            "media/鼓.bin": b"\0NOT_PUBLIC",
            ".env.dev": "def PrivateVar(): pass",
            "app/credentials.json": '{"secret":"PrivateValue"}',
            "app/node_modules/dep.js": "function IgnoreMe() {}"
        })
        second = self.commit({"app/clock.py": "def new_name(): pass\n"})
        (self.root / "app/main.py").write_text("class Uncommitted: pass", encoding="utf8")
        maps, facts = source_map.build(self.root, initial)
        self.assertEqual(facts["commit"], initial)
        self.assertEqual(facts["files"], 5)
        text = dump(maps)
        for word in ("move_playhead@1", "SaveFrame@2", "jump@1", "media/鼓.bin"):
            self.assertIn(word, text)
        self.assertIn("app/main.py:2 → media/鼓.bin", maps["dependency_map"])
        for word in ("Uncommitted", "Private", "IgnoreMe", ".env.dev", "credentials", "DO_NOT_STORE", "NOT_PUBLIC", "new_name"):
            self.assertNotIn(word, text)
        self.assertTrue(references.read(maps, dict(query="move_playhead"))["hits"])
        cache = {}
        for ref in [initial, initial, second]:
            r = Reading(SimpleNamespace(supports_references=True), "move_playhead").repository(self.root, ref, cache)
            self.assertEqual(set(cache), {ref})
            self.assertEqual(r.versions["code_map"], ref)
            self.assertEqual("new_name" in r.sources["code_map"], ref == second)
        r = Reading(SimpleNamespace(), "move_playhead").repository(self.root, initial)
        self.assertFalse(r.sources)
        self.assertTrue(r.code["hints"])
        with self.assertRaises(ValueError):
            source_map.build(self.root, "--all")

    def test_ambiguous_symbol_is_not_a_dependency_and_index_failure_is_not_a_gate(self):
        commit = self.commit({"one.py": "def ambiguous(): pass", "two.py": "def ambiguous(): pass",
                              "consumer.py": "ambiguous()"})
        maps, _ = source_map.build(self.root, commit)
        self.assertNotIn("dependency_map", maps)
        cli = SimpleNamespace(supports_references=True)
        with patch.object(source_map, "build", side_effect=OSError("busy")):
            call = Reading(cli).repository(self.root)
        self.assertTrue(call.code["unavailable"])
        text, _ = call.task_prompt("go", dict(action="implement", instructions=["保留目标"]), {}, {})
        self.assertIn("保留目标", text)
