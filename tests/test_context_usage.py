"""Window measurements must belong to the displayed call, separate from billing."""

import json
import os
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from types import SimpleNamespace
from unittest.mock import patch

from se_agent.contracts import InvalidReference
from se_agent.studio import context_usage
from se_agent.studio.usage import UsageIndex


class DesktopContext(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        env = patch.dict(os.environ, CODEX_HOME=str(root))
        env.start()
        self.addCleanup(env.stop)
        self.store = SimpleNamespace(db=sqlite3.connect(":memory:"), _lock=RLock())
        self.addCleanup(self.store.db.close)
        self.store.db.executescript("""
            CREATE TABLE outcome_journal(run,task,seq,kind,body,created);
            CREATE TABLE studio_contexts(run,task,seq,project);
            INSERT INTO studio_contexts VALUES('r','T2',4,'P');
        """)
        self.prompt = "已确认方案\n逐项核实。"
        self.store.db.execute("INSERT INTO outcome_journal VALUES('r','T2',4,'prompt',?,1744977600)",
                              (json.dumps({"text": self.prompt}),))
        self.index = UsageIndex(dict(codex=root / "codex.sqlite3"))
        self.cli = sqlite3.connect(self.index.paths["codex"])
        self.addCleanup(self.cli.close)
        self.cli.execute("create table node_events(seq integer primary key,scope,owner,node,kind,body,stamp)")
        self.thread = "11111111-1111-1111-1111-111111111111"
        self.add(1, "prompt", self.prompt, node="T1")
        self.add(2, "prompt", self.prompt, owner="another")
        self.add(3, "prompt", self.prompt)
        self.add(4, "cli", dict(type="thread.started", thread_id=self.thread))
        self.add(5, "cli", dict(type="turn.completed", usage=dict(input_tokens=3010, cached_input_tokens=2190,
                                                                output_tokens=90, private_body="never show")))
        self.add(6, "cli", dict(type="result"))
        folder = root / "sessions" / "2025" / "04" / "18"
        folder.mkdir(parents=True)
        self.path = folder / ("rollout-2025-04-18T12-00-00-" + self.thread + ".jsonl")
        self.write("session_meta", id=self.thread, api_key="never show")
        self.write("response_item", role="user", content=[dict(type="input_text", text="OTHER")])
        self.count(999)
        self.write("response_item", role="user", content=[dict(type="input_text",
                                                              text=self.prompt.replace("\n", "\r\n"))])
        self.count(730)
        self.write("compacted", message="never show")
        self.count(810, window=2000)
        self.count(210)
        self.write("response_item", role="user", content=[dict(type="input_text", text="NEXT")])
        self.count(901)

    def add(self, seq, kind, value, *, owner="r", node="T2"):
        self.cli.execute("INSERT INTO node_events VALUES(?,'task',?,?,?,?,'2025-04-18 12:00:00')",
                         (seq, owner, node, kind, json.dumps(value)))
        self.cli.commit()

    def write(self, kind, **payload):
        with self.path.open("a", encoding="utf8") as stream:
            stream.write(json.dumps(dict(type=kind, payload=payload)) + "\n")

    def count(self, value, window=1000):
        self.write("event_msg", type="token_count", info=dict(model_context_window=window,
                   last_token_usage=dict(total_tokens=value), total_token_usage=dict(total_tokens=50000)))

    def report(self):
        return context_usage.inspect(self.store, self.index, "r", "P", 4)

    def test_reports_peak_ratio_of_this_turn_and_never_uses_cumulative_usage_as_occupancy(self):
        result = self.report()
        self.assertEqual(result["context"], dict(peak=dict(tokens=730, window=1000),
                         latest=dict(tokens=210, window=1000), compactions=1))
        self.assertEqual(result["cumulative"], dict(input_tokens=3010, cached_input_tokens=2190, output_tokens=90))
        for token in (self.thread, "never show", str(self.path), self.prompt):
            self.assertNotIn(token, json.dumps(result, ensure_ascii=False))

    def test_no_guess_on_duplicate_missing_or_mismatched_records(self):
        original = self.path.read_text(encoding="utf8")
        self.path.write_text(original.replace(self.thread, "other"), encoding="utf8")
        self.assertNotIn("context", self.report())
        self.path.write_text(original.replace("input_text", "not_an_input"), encoding="utf8")
        self.assertNotIn("context", self.report())
        self.path.write_text("malformed\n", encoding="utf8")
        self.assertNotIn("context", self.report())
        self.path.unlink()
        self.assertEqual(self.report()["cumulative"]["input_tokens"], 3010)
        self.add(7, "prompt", self.prompt)
        self.assertEqual(self.report(), {})

    def test_scope_is_verified_before_local_read_and_session_ids_are_not_paths(self):
        for fields in [("other", "P", 4), ("r", "Q", 4), ("r", "P", 3)]:
            with self.assertRaises(InvalidReference):
                context_usage.inspect(self.store, self.index, *fields)
        self.assertIsNone(context_usage._local_file("../sessions/*.jsonl", "2025-04-18 12:00:00"))
        self.store.db.execute("update outcome_journal set created=0")
        self.assertEqual(self.report(), {})
