"""Visual discovery, selection and revision tests using offline CLI and isolated projects."""
import base64
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_studio_documents as docs
import test_interface_design as interfaces

from se_agent.contracts import InvalidReference, InvalidState
from se_agent.studio import art_review, design, design_skills, documents, portal

PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+sCJkAAAAASUVORK5CYII="


def begin(f, mode="concept", **kwargs):
    wire = docs.StudioFlow.studio_wire(f)
    old = wire._execute
    variations = iter(["山青", "云白", "暮色", "蓝调"])

    def run(workdir, prompt, on_event, **options):
        if prompt.startswith(design.DISCOVER):
            output = json.dumps(dict(skills=["interface"], query="layout", reason="需要对照两种窗口下的层级。"))
        elif prompt.startswith(design.DRAW):
            output = interfaces.SKETCH.replace("预约确认", next(variations))
        else:
            return old(workdir, prompt, on_event, **options)
        wire.prompts.append(prompt)
        on_event("cli", dict(type="result", result=output))
        return output, None

    wire._execute = run
    job = f.pipeline.start("用户预约设备并查看结果", dict(discussion_mode="poker", studio=True, engine="outcome",
                           delivery_directory=str(f.home / "delivery"), ui_preview=mode, **kwargs))["id"]
    return wire, job


def with_picture(f):
    """Real subprocess generates an image fixture that must follow the ordinary check/receipt path."""
    original = f.cli.run

    def run(prompt, workdir=None, **kwargs):
        reply = original(prompt, workdir=workdir, **kwargs)
        if workdir and isinstance(reply, str) and '"accept"' in reply:
            body = json.loads(reply)
            if body.get("checks") and isinstance(body["checks"][0], dict):
                check = body["checks"][0]
                if check["argv"] == ["python", "accept"]:
                    with (Path(workdir) / "accept").open("a") as script:
                        script.write("\nimport base64\nPath('screen.png').write_bytes(base64.b64decode(%r))" % PNG)
                    check["screenshots"] = ["screen.png"]
                    return json.dumps(body)
        return reply

    f.cli.run = run


class Studio(unittest.TestCase):
    setUp = docs.StudioFlow.setUp
    close_server = docs.StudioFlow.close_server
    wait = docs.StudioFlow.wait
    wire = docs.StudioFlow.wire

    def view(self):
        return portal.read(self.server, dict(view="design", job=self.key))

    def action(self, op, **kwargs):
        return portal.write(self.server, dict(action="design", job=self.key, op=op, token=self.view()["token"], **kwargs))

    def test_select_only_one_and_carry_to_branch_and_archive(self):
        wire, job = begin(self)
        self.key = job
        self.assertEqual(self.wait(job, "gate")["gate"], "design")
        self.assertFalse(documents.listing(self.pipeline, job)["documents"])
        token = self.view()["token"]
        self.assertEqual(self.view()["design"]["recommended"], ["interface"])
        with self.assertRaises(InvalidState):
            self.pipeline.chat(job, "同意", "continue")
        self.action("generate", skills=dict(interface=["design", "review"]), count=2)
        self.wait(job, "gate")
        a, b = self.view()["design"]["cards"]
        self.assertEqual(a["title"], "山青")
        self.assertEqual(b["title"], "云白")
        with self.assertRaises(InvalidState):
            design.command(self.pipeline, job, dict(op="adopt", card=a["id"], token=token))
        self.action("generate", parent=a["id"], note="改深色", locked="不改布局")
        self.wait(job, "gate")
        c = self.view()["design"]["cards"][-1]
        self.assertEqual(c["parent"], a["id"])
        self.assertIn("山青", next(p for p in wire.prompts if "改深色" in p))
        self.action("upload", parent=c["id"], note="深蓝标题区", data=PNG)
        d = self.view()["design"]["cards"][-1]
        self.action("adopt", card=d["id"])
        ready = self.wait(job, "gate")
        self.assertEqual(ready["gate"], "spec")
        self.assertEqual(len(ready["confirmation"]["documents"]), 3)
        self.assertIn("暮色", documents.listing(self.pipeline, job)["documents"]["interface"]["content"])
        self.assertTrue(any("selected_design" in p and "深蓝标题区" in p and "云白" not in p for p in wire.prompts))
        self.pipeline.chat(job, "确认", "continue", confirmation=ready["confirmation"])
        result = self.wait(job, "completed", seconds=160)
        release = Path(result["delivery"]["release_directory"])
        self.assertEqual((release / "concept-reference.png").read_bytes(), base64.b64decode(PNG))
        record = json.loads((release / "design-record.json").read_text("utf8"))
        self.assertEqual(record["selected"]["id"], d["id"])
        self.assertTrue(any("visual_anchor" in p and "暮色" in p and "云白" not in p for p in wire.prompts))
        self.assertTrue(any("skill_interface" in p and "独立审查" in p for p in wire.prompts))
        self.assertFalse(any("skill_interface" in p and "独立分支" in p and "独立审查" not in p for p in wire.prompts))
        self.assertEqual(len(wire.prompts), result["resource_usage"]["calls"])

    def test_final_aesthetic_approval_resumes_and_preserves_checks(self):
        wire, self.key = begin(self)
        self.wait(self.key, "gate")
        self.action("generate", preference="strict", count=1)
        self.wait(self.key, "gate")
        self.action("adopt", card=self.view()["design"]["cards"][0]["id"])
        ready = self.wait(self.key, "gate")
        self.pipeline.chat(self.key, "确认", "continue", confirmation=ready["confirmation"])
        job = self.wait(self.key, "paused", "completed", seconds=160)
        self.assertTrue(job.get("decision_wait"), job["status"])
        item, = portal.read(self.server, dict(view="decisions", job=self.key))
        self.assertTrue(item["visual"]["signature"])
        ctx = dict(action="decision_confirm", job=self.key, run=job["run_id"], task=item["task"],
                   uid=item["uid"], token=item["token"], text="现有留白已经合适", request_id="finish-art-01")
        with self.assertRaises(InvalidReference):
            portal.write(self.server, dict(ctx, request_id="invalid-art-01"))
        ctx.update(visual_action="accept")
        portal.write(self.server, ctx)
        portal.write(self.server, ctx)
        done = self.wait(self.key, "completed", "paused", seconds=160)
        self.assertEqual(done["status"], "completed", done.get("decisions_waiting"))
        recorded, = self.view()["history"]
        self.assertEqual(recorded["visual"]["outcome"], "accept")
        self.assertTrue(any("现有留白" in p for p in wire.prompts))
        self.assertTrue(all(t["state"] == "done" for t in self.store.snapshot(job["run_id"])["tasks"].values()))

    def test_new_choice_revises_both_documents_but_keeps_previous_versions(self):
        wire, self.key = begin(self, mode="art")
        self.wait(self.key, "gate")
        self.action("generate", count=2)
        self.wait(self.key, "gate")
        a, b = self.view()["design"]["cards"]
        with self.assertRaises(InvalidReference):
            self.action("render", parent=a["id"], note="构图")
        self.action("adopt", card=a["id"])
        ref = self.wait(self.key, "gate")["confirmation"]
        self.action("reselect", confirmation=ref)
        self.action("adopt", card=b["id"])
        latest = self.wait(self.key, "gate")["confirmation"]
        self.assertEqual(sum("previous_draft" in p and "云白" in p for p in wire.prompts), 2)
        self.assertTrue(all(latest["documents"][k] > v for k, v in ref["documents"].items()))
        self.assertEqual(len(documents.listing(self.pipeline, self.key)["history"]), 6)
        with self.assertRaises(InvalidState):
            self.action("reselect", confirmation=ref)

    def test_rejected_review_and_evidence_scoping(self):
        policy = dict(visual=dict(card=dict(id="one"), preference="balanced"))
        verdict = dict(ok=False, visual=dict(scene="焦点", difference="颜色偏暖", needs_user=True))

        def review():
            return art_review.question(self.store.board, "run", "T2", json.dumps(verdict), "commit", False,
                                       policy, tree="tree", approved=False)

        with patch.object(art_review, "shots", return_value=[dict(commit="commit", sha="A")]) as images:
            question = review()
            self.assertIn("仍须复验", question["question"])
            with patch.object(art_review, "history", return_value=[dict(visual=dict(question, outcome="accept"))]):
                self.assertIsNone(review())
                images.return_value = [dict(commit="commit", sha="B")]
                self.assertIsNotNone(review())
            verdict.pop("visual")
            self.assertIsNone(review())

    def test_offline_catalog_fallback_and_skip(self):
        with self.assertRaises(InvalidReference):
            design_skills.local("hello\0")
        with self.assertRaises(InvalidReference):
            design_skills.local("a" * 96001)
        with patch.object(design_skills, "search", side_effect=InvalidReference("离线")):
            _, self.key = begin(self, mode="skills", skill_network=True)
            self.wait(self.key, "gate")
            self.assertIn("暂时不可用", self.view()["design"]["notice"])
        self.action("skip")
        self.assertEqual(self.wait(self.key, "gate")["gate"], "spec")
        self.assertFalse(self.view()["design"]["chosen"])

    def test_github_snapshot_is_reviewed_and_project_scoped(self):
        _, self.key = begin(self, mode="skills")
        self.wait(self.key, "gate")
        raw = b"---\nname: my-skill\n---\nTask hints"
        sha = hashlib.sha1(b"blob %d\0" % len(raw)+raw).hexdigest()
        tree = dict(tree=[dict(path="SKILL.md", type="blob", mode="100644", sha=sha, size=len(raw))])
        with patch.object(design_skills, "fetch", side_effect=[tree, dict(content=base64.b64encode(raw).decode())]):
            item = self.action("preview", repo="owner/art", path="SKILL.md", blob=sha)
        self.assertEqual(item["content"], raw.decode())
        selected = {item["id"]: ["design"]}
        with self.assertRaises(InvalidReference):
            self.action("generate", skills=selected)
        self.action("generate", skills=selected, reviewed=list(selected))
        self.wait(self.key, "gate")
        self.assertEqual(self.view()["design"]["chosen"][0]["blob"], sha)
        self.action("rate", skill=item["id"], rating="有帮助")
        self.assertEqual(self.view()["notes"][item["sha"]]["feedback"], "有帮助")
        self.action("rate", skill=item["id"], rating="清除")
        self.assertFalse(self.view()["notes"])
        with self.assertRaises(InvalidState):
            design._bytes(self.store.db, "another-job", item["sha"])
