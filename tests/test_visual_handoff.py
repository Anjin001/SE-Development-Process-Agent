"""Signed image sets stay available in fresh checkouts without promoting design history."""
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest

from se_agent.studio import art_review, design, visual_brief, visual_handoff, visual_sets
from test_visual_chat import fixture_png


class ReferenceHandoff(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        db = sqlite3.connect(self.home / "workbench.sqlite3")
        self.addCleanup(db.close)
        self.store = SimpleNamespace(db=db, _lock=threading.RLock())
        self.board = SimpleNamespace(store=self.store, db=db)
        db.executescript("""
            CREATE TABLE studio_art (job, digest, content, PRIMARY KEY(job,digest));
            CREATE TABLE steward_jobs (id, payload);
            CREATE TABLE studio_decisions (run, state, body);
        """)
        art = dict(step="selected", binding="approved", owner="p", cards=[], preference="balanced", basis="展厅")
        self.job = dict(id="job", project_id="p", design=art, settings={}, run_id="run")
        self.art = art
        for n, title in enumerate(("草稿", "正面", "侧视", "俯视"), 1):
            sha = design._put(db, "job", fixture_png(n))
            art["cards"].append(dict(number=n, id="card"+str(n), title=title, summary=title,
                                     image=dict(sha=sha, description=title)))
        art["winner"] = "card2"
        art["cards"][1]["parent"] = "card1"
        art["picks"] = [dict(id="card1", use="草稿")]
        self.group = visual_sets.add(art, visual_sets.sketch(art, dict(
            title="陈列视角", views=[dict(number=4, title="俯看"), dict(number=3, title="柜台"),
                                     dict(number=4, title="入口")], refs=[1])))
        self.link = "design-references/exhibit/manifest.json"
        self.path = self.home / self.link
        self.path.parent.mkdir(parents=True)
        self.docs = {"product": f"交接清单见 {self.link}，旧版 #1 不沿用。", "technology": self.link}
        self.items = [dict(id=c["number"], role=c["title"], sha256=c["image"]["sha"], file="../outside")
                      for c in art["cards"][1:]]
        self.manifest()
        db.execute("INSERT INTO steward_jobs VALUES (?,?)", ("job",json.dumps(self.job)))

    def manifest(self, primary=2):
        self.path.write_text(json.dumps(dict(primary=primary, assets=self.items)), encoding="utf8")

    def context(self, visual, name="source", review=False, binding="approved"):
        checkout = self.home / name
        checkout.mkdir(exist_ok=True)
        guide, info = art_review.task_context(
            self.board, "run", "layout", checkout, review, SimpleNamespace(enabled=False),
            dict(job="job", visual=visual, documents=dict(binding=binding)), documents=self.docs)
        self.assertIn("看图", guide)
        data = json.loads((checkout / info["reference_index"]).read_text(encoding="utf8"))
        for asset in data["assets"]:
            if not asset["path"]:
                continue
            self.assertTrue(asset["path"].startswith(".se-local/design/"))
            raw = (checkout / asset["path"]).read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), asset["sha256"])
            self.assertEqual(raw, fixture_png(asset["number"]))
        return info, [item["number"] for item in data["assets"]]

    def test_primary_with_no_confirmed_supplements_does_not_promote_picks_or_newest_group(self):
        signed = design.snapshot(self.store, self.job, {"product": "看看 #1 和 #4 的区别"})
        self.assertEqual(self.context(signed)[1], [2])
        self.assertEqual(self.context(signed, "another", True)[1], [2])

    def test_confirmed_composition_keeps_roles_and_never_uses_group_drawing_sources(self):
        picks = visual_sets.supplement(self.art, self.group)
        self.assertEqual(design.selected(self.art), [dict(id="card2", use="")])
        self.art["adopted_set"] = picks
        signed = design.snapshot(self.store, self.job)
        info, ids = self.context(signed)
        self.assertEqual(ids, [2, 4, 3])
        self.assertIn("俯看", info["supporting_views"][0]["use"])
        self.assertIn("入口", info["supporting_views"][0]["use"])
        self.assertEqual(self.context(signed,"review",True)[1], ids)
        self.assertEqual(visual_sets.supplement(self.art,self.group), picks)

    def test_chat_can_propose_supplement_without_implicitly_accepting(self):
        reply = dict(action="adopt",group=1,keep_primary=True)
        _, _, refs, _ = visual_brief.interpret(None,self.job,None,self.art,{"readonly":False},reply,"")
        self.assertEqual([v["id"] for v in refs], ["card2", "card4", "card3"])
        self.assertNotIn("adopted_set", self.art)
        self.assertEqual(visual_brief.interpret(None,self.job,None,self.art,{"readonly":True},reply,"")[0],"reply")

    def test_links_are_deduplicated_frozen_before_dispatch_and_writable_only_in_checkout(self):
        signed = design.snapshot(self.store, self.job, self.docs)
        self.path.write_text("not json")
        for name in ("create", "repair", "review"):
            info, ids = self.context(signed, name, name=="review")
            self.assertEqual(ids,[2,3,4])
            self.assertEqual(info["ready_images"], 3)
            self.assertNotIn("reference_issues", info)
            self.assertNotIn("outside",json.dumps(info))
        self.assertEqual(self.path.read_text(), "not json")

    def test_legacy_snapshot_only_expands_for_same_revision_and_owner(self):
        legacy = dict(card=self.art["cards"][1])
        self.assertEqual(self.context(legacy)[1], [2,3,4])
        self.assertEqual(self.context(legacy,"stale",binding="earlier")[1], [2])
        self.art["owner"]="another"
        self.store.db.execute("UPDATE steward_jobs SET payload=?", (json.dumps(self.job),))
        self.assertEqual(self.context(legacy,"other")[1], [2])

    def test_new_art_decision_supersedes_original_group(self):
        signed = design.snapshot(self.store, self.job, self.docs)
        decision = dict(visual=dict(outcome="history",adopted="card1"),affected=[],resolution="改为草稿")
        self.store.db.execute("INSERT INTO studio_decisions VALUES ('run','decided',?)", (json.dumps(decision),))
        info, ids = self.context(signed)
        self.assertEqual((info["primary_number"], ids), (1, [1]))
        self.assertNotIn("supporting_views",info)

    def test_bad_hash_and_missing_or_cross_job_blob_do_not_claim_success(self):
        self.items[1]["sha256"] = self.items[0]["sha256"]
        self.manifest()
        signed = design.snapshot(self.store,self.job,self.docs)
        self.store.db.execute("UPDATE studio_art SET job='other' WHERE digest=?", (self.items[2]["sha256"],))
        info, ids = self.context(signed)
        self.assertEqual(ids, [2,4])
        self.assertEqual(info["ready_images"], 1)
        self.assertEqual(info["expected_images"], 3)
        self.assertNotIn("image",info["supporting_views"][0])
        self.assertIn("#3", str(info["reference_issues"]))
        self.assertIn("#4", str(info["reference_issues"]))

    def test_invalid_indexes_do_not_abort_primary_or_use_untrusted_paths(self):
        for value in ("[]", "{", '{"primary":2,"assets":[null]}', '{"primary":true}', 'x' * (1024*1024+1)):
            self.path.write_text(value, encoding="utf8")
            signed = design.snapshot(self.store, self.job, self.docs)
            info, ids = self.context(signed)
            self.assertEqual(ids, [2])
            self.assertTrue(info["reference_issues"])
        self.manifest(primary=4)
        self.assertEqual(self.context(design.snapshot(self.store,self.job,self.docs))[1], [2])
        self.manifest()
        for link in ["E:/"+self.link, "../"+self.link, "https://site/"+self.link,
                     "design-references/../"+self.link]:
            self.assertEqual(self.context(design.snapshot(self.store,self.job,{"product":link}))[1],[2])

    def test_tampered_cache_is_repaired_from_verified_bytes(self):
        signed = design.snapshot(self.store,self.job,self.docs)
        first, _ = self.context(signed)
        anchor = self.home / "source" / first["visual_anchor"]
        anchor.write_bytes(b"invalid")
        after, _ = self.context(signed)
        self.assertEqual(after["visual_anchor"], first["visual_anchor"])
        self.assertEqual(after["ready_images"], 3)
        self.assertEqual(anchor.name, "2.png")
        self.assertEqual(anchor.read_bytes(), fixture_png(2))
        self.store.db.execute("DELETE FROM studio_art WHERE digest=?", (self.items[0]["sha256"],))
        anchor.write_bytes(b"incomplete")
        unavailable, _ = self.context(signed)
        self.assertNotIn("visual_anchor", unavailable)
        self.assertIn("#2", str(unavailable["reference_issues"]))

    def test_saved_group_pointer_recovers_only_its_matching_cover_and_complete_roles(self):
        self.art.update(winner="card4",adopted_view_set=1)
        signed = design.snapshot(self.store,self.job)
        self.assertEqual(self.context(signed)[1], [4,3])
        self.art.update(winner="card2")
        info, ids = self.context(design.snapshot(self.store,self.job))
        self.assertEqual(ids,[2])
        self.assertIn("图组",str(info["reference_issues"]))

    def test_old_run_uses_signed_group_without_any_sidecar(self):
        self.art.update(winner="card4",revision=8,adopted_view_set=1)
        self.store.db.execute("UPDATE steward_jobs SET payload=?", (json.dumps(self.job),))
        self.docs={"interface":"展厅"}
        legacy=dict(card=self.art["cards"][3])
        self.assertEqual(self.context(legacy)[1],[4,3])
        policy=dict(job="job",visual=legacy,documents=dict(binding="approved",revisions=dict(interface=7)))
        images=visual_handoff.for_task(self.store,policy,legacy["card"],self.docs)["images"]
        self.assertEqual([im["number"] for im in images],[4])

    def test_digest_paths_refuse_hardlinks(self):
        data = fixture_png(1)
        digest = design.skills.sha(data)
        actual = self.home / "other.png"
        actual.write_bytes(data)
        link = self.home / ".se-local/design" / (digest + ".png")
        link.parent.mkdir(parents=True)
        link.hardlink_to(actual)
        self.assertIsNone(visual_handoff.cache(self.home, digest, ".png", lambda: data))
        self.assertEqual(actual.read_bytes(),data)
