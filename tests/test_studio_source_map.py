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

    def test_review_ranges_are_only_navigation_hints_for_the_pinned_commit(self):
        name = "模块/a file.py"
        base = self.commit({name: "a\nb\nc\nd\ne\nf\n"})
        head = self.commit({name: "a\nb\n++ fake\nd\ne\nf\n", "fresh": "do not index content here"})
        (self.root / name).write_text("not the candidate\n")
        self.assertEqual({name: [[2, 4]]}, source_map.changed_lines(self.root, base, head))
        for old in (None, "HEAD", "--help", head, "0" * 40):
            self.assertEqual({}, source_map.changed_lines(self.root, old, head))
        with patch.object(source_map, "git", side_effect=OSError("not available")):
            self.assertEqual({}, source_map.changed_lines(self.root, base, head))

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

    def test_a_late_symbol_is_visible_with_its_path_and_line_in_the_prompt(self):
        declarations = ["def unrelated_function_%03d(): pass" % i for i in range(92)]
        declarations.extend(["def exportFrameSequence(): pass", "def 保存字幕(): pass"])
        commit = self.commit({"src/studio.py": "\n".join(declarations)})
        maps, _ = source_map.build(self.root, commit)
        for query, expected in [("exportFrameSequence", "exportFrameSequence@93"),
                                ("frame sequence", "exportFrameSequence@93"), ("保存字幕", "保存字幕@94")]:
            hints = source_map.matches(maps, query)
            self.assertTrue(hints, query)
            self.assertIn("src/studio.py", hints[0])
            self.assertIn(expected, hints[0])
            self.assertLessEqual(sum(map(len, hints)), 520)
        self.assertEqual([], source_map.matches(maps, "unindexedXYZ"))

    def test_resource_links_survive_a_busy_index_even_for_files_near_the_end(self):
        commit = self.commit({
            "a.py": "def play(): pass\ndef pause(): pass\n",
            "b.py": "play()\npause()\n", "media/铃.bin": b"\0sound",
            "z.py": 'banner = "media/铃.bin"\n'
        })
        with patch.object(source_map, "MAX_EDGES", 1):
            maps, info = source_map.build(self.root, commit)
        self.assertTrue(info["limited"])
        self.assertEqual(info["references"], 1)
        self.assertIn("z.py:1 → media/铃.bin", maps["dependency_map"])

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
