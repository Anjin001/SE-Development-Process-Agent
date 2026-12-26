"""Regressions for variable discussion routes and stable, job-scoped archived records."""

import json
import unittest

import test_design_studio as studio

from se_agent.contracts import InvalidReference
from se_agent.outcome.dialog import normalize
from se_agent.outcome import planning
from se_agent.outcome.protocol import review_approved
from se_agent.steward_pipeline import group_profiles, options
from se_agent.studio import portal, timeline


class Planning(unittest.TestCase):
    def test_identifiers_and_unique_titles_interoperate_without_guessing(self):
        tasks = [
            dict(id="foundation", title="数据导入"),
            dict(id="save", title="导出", depends_on=["数据导入", " foundation ", {"id": "foundation"}]),
        ]
        result = planning.normalize(dict(tasks=tasks), dict(items=[{"id": "R1"}]), {})
        self.assertEqual(result[1]["depends_on"], ["T1"])
        with self.assertRaises(ValueError):
            planning.normalize(dict(tasks=tasks + ["数据导入"]), dict(items=[]), {})
        tasks[0]["depends_on"] = "导出"
        with self.assertRaises(ValueError):
            planning.normalize(dict(tasks=tasks), dict(items=[]), {})

    def test_review_words_and_blocking_evidence(self):
        for reply in ["approved", "通过。", "可行", {"verdict": "PASS"}]:
            self.assertTrue(review_approved(reply, planning=True))
        for reply in [
            {"ok": True, "blocked": True},
            {"approved": True, "verdict": "reject"},
            {"ok": True, "question": "如何回滚？"},
            '{"blocked":true}\nOK',
            "不通过\nOK",
        ]:
            self.assertFalse(review_approved(reply, planning=True))
            self.assertFalse(review_approved(reply))
        self.assertFalse(review_approved("可行"))


class Groups(unittest.TestCase):
    def test_routes_can_follow_the_task_and_budget(self):
        settings = options({"group_count": 27, "prompts": ["按用户要求"] + [""] * 25 + ["核对部署"]})
        items = {"items": [{"id": "R1"}]}
        routes = group_profiles(items, settings, None)
        self.assertEqual([p["id"] for p in routes[-2:]], ["Z", "AA"])
        self.assertEqual(routes[-1]["prompt"], "核对部署")
        routes = group_profiles(items, settings, lambda *_: {"groups": [f"目的 {i}" for i in range(27)]})
        self.assertEqual(len(routes), 27)
        self.assertEqual(routes[0]["prompt"], "按用户要求")
        self.assertRaises(InvalidReference, options, dict(group_count=20, max_calls=8))

    def test_flexible_group_responses(self):
        def groups(raw):
            return normalize("steward_groups", {}, raw)["groups"]

        result = groups(json.dumps([{"title": "交付", "brief": "如何部署"}, "操作路径"]))
        self.assertEqual(
            result, [dict(focus="交付", prompt="如何部署"), dict(focus="操作路径", prompt="操作路径")]
        )
        self.assertEqual(len(groups({"groups": {"交付": "文档", "实现": "接口"}})), 2)
        self.assertEqual(len(groups({"groups": ["操作路径", "操作路径"]})), 2)
        self.assertEqual(groups({"groups": "使用者"})[1]["focus"], "独立复核")
        self.assertRaises(ValueError, groups, {"groups": []})


class Timeline(unittest.TestCase):
    setUp = studio.Studio.setUp
    close_server = studio.Studio.close_server
    wait = studio.Studio.wait
    wire = studio.Studio.wire

    def test_history_while_new_changes_arrive(self):
        _, job = studio.begin(self, mode="auto")
        self.wait(job, "gate")

        def read(kind, **more):
            return portal.read(self.server, dict(view="timeline", job=job, kind=kind, **more))

        for n in range(124):
            self.pipeline._message(job, "user", f"留言{n}")
            self.pipeline._event(job, f"记录{n}")
        for kind, label, name in (("messages", "留言", "text"), ("events", "记录", "title")):
            self.assertEqual(len(self.pipeline._read(job)[kind]), timeline.WINDOW[kind])
            first = read(kind)
            self.assertEqual(first["items"][0][name], label + "123")
            if kind == "messages":
                self.pipeline._message(job, "user", "新留言")
            else:
                self.pipeline._event(job, "新记录")
            page = first
            values = []
            while True:
                values += [it[name] for it in page["items"] if it[name].startswith(label)]
                if not page["before"]:
                    break
                page = read(kind, before=str(page["before"]))
            self.assertEqual(values, [label + str(n) for n in reversed(range(124))])
            self.assertEqual(read(kind)["items"][0][name], "新" + label)
            empty = timeline.page(
                self.pipeline.db.db, dict(id="another", messages=[], events=[]), dict(kind=kind)
            )
            self.assertEqual(empty["total"], 0)
        self.assertRaises(InvalidReference, read, "messages", before="-1")
        self.assertRaises(InvalidReference, read, "other")
