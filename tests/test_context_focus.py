import unittest

from se_agent.studio import focus, lessons


class PassageSafety(unittest.TestCase):
    def sample(self, texts):
        self.sources = {"product": "".join(texts)}
        self.packet = dict(task=dict(title="filter output", phase="development"), action="review",
                           confirmed=dict(goal="All matching rows, including further pages"),
                           checks=[dict(status="failed", detail="Observed different IDs")],
                           product_proposal=dict(reference="product", index="outline",
                                                 excerpts=[dict(start=len("".join(texts[:i])), text=t)
                                                           for i, t in enumerate(texts)]))

    def test_keep_distinct_qualifiers_and_source_offsets_even_when_they_share_keywords(self):
        self.sample(["filter visible", "filter hidden", "filter hidden", "billing"])
        packet, notes = focus.select(self.packet, self.sources)
        self.assertEqual([p["text"] for p in packet["product_proposal"]["excerpts"]],
                         ["filter visible", "filter hidden"])
        self.assertEqual(notes[0]["lookup"], [27, 40])
        self.assertEqual(packet["checks"], self.packet["checks"])
        self.assertEqual(packet["confirmed"], self.packet["confirmed"])
        self.assertEqual(len(self.packet["product_proposal"]["excerpts"]), 4)
        self.assertEqual(self.sources["product"][notes[0]["lookup"][-1]:], "billing")

    def test_missing_tools_ambiguous_offsets_and_final_acceptance_keep_full_context(self):
        self.sample(["filter visible", "filter hidden", "billing"])
        for mode in ("verification", "integration"):
            packet = dict(self.packet, task=dict(self.packet["task"], phase=mode))
            self.assertEqual(focus.select(packet, self.sources), (packet, []))
        for sources in ({}, {"product": "wrong"}, {"product": " " + self.sources["product"]}):
            self.assertEqual(focus.select(self.packet, sources), (self.packet, []))
        self.assertEqual(focus.availability(self.packet, self.sources, lookup=False), {"product": "excerpt_only"})
        self.assertEqual(focus.availability({}, self.sources, lookup=False), {"product": "unavailable"})
        self.assertEqual(focus.availability({}, self.sources, lookup=True), {"product": "lookup"})

    def test_most_recent_counterexample_and_new_direction_are_kept(self):
        self.sample(["filter output", "pagination", "export", "billing"])
        self.packet.update(review_feedback=dict(problem="pagination"), instructions=["export only"])
        packet, notes = focus.select(self.packet, self.sources)
        self.assertEqual(set(p["text"] for p in packet["product_proposal"]["excerpts"]),
                         {"filter output", "pagination", "export"})
        self.assertEqual(len(notes[0]["lookup"]), 1)

    def test_a_retest_retires_a_hint_only_after_actual_receipt_for_that_action(self):
        broken = dict(spec=dict(kind="test", argv=["test"]), status="failed", detail="problem")
        fixed = dict(broken, status="passed", check_id="measured", commit_sha="b", exit_code=0, tool="workbench")
        self.assertFalse(lessons.signals([broken, fixed]))
        for other in [dict(fixed, tool="worker"), dict(fixed, spec=dict(argv=["other"])), dict(fixed, exit_code=1)]:
            self.assertEqual(lessons.signals([broken, other]), lessons.signals([broken]))
        self.assertTrue(lessons.signals([broken, fixed, broken]))
