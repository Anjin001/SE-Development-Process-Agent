"""Optional review material stays pinned to this checkout and its actual checks."""

import base64
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import test_outcome_flow as flow
from se_agent.outcome.delivery import _result_meta
from se_agent.outcome.execution import normalize_checks
from se_agent.outcome.protocol import file_sha256
from se_agent.outcome.runner import run_check


PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class ReviewFiles(unittest.TestCase):
    def test_review_material_follows_the_actual_command_and_stays_isolated(self):
        from se_agent.outcome import materials
        from se_agent.outcome.protocol import Blocked

        with TemporaryDirectory() as td:
            repo = Path(td).resolve()
            archive = repo / "provided.zip"
            archive.write_bytes(b"original")
            info = {"sha256": file_sha256(archive), "bytes": archive.stat().st_size}
            materials.retain(repo, archive, info)
            target = repo / "review"
            target.mkdir()
            path = target / materials.INPUT
            materials.place_review(repo, target, info, [dict(spec=dict(argv=["sample"]))])
            self.assertFalse(path.exists())
            rows = [dict(spec=dict(argv=["inspect", materials.INPUT.replace("/", "\\")]))]
            materials.place_review(repo, target, info, rows)
            self.assertEqual(path.read_bytes(), b"original")
            path.write_bytes(b"modified")
            materials.place_review(repo, target, info, rows)
            self.assertEqual(path.read_bytes(), b"original")
            materials._location(repo, info).write_bytes(b"tampered")
            path.unlink()
            with self.assertRaises(Blocked):
                materials.place_review(repo, target, info, rows)
            self.assertFalse(path.exists())

    def test_more_views_of_one_inherited_run_do_not_add_another_command(self):
        from se_agent.outcome.execution import (
            combine_observations, complete_build_outputs, declare_shared, regression_checks,
        )
        check = dict(kind="test", argv=["exercise"], expect="done")
        requested = dict(check, screenshots=["new.png", "both.png"])
        old = dict(check, produces=["score.txt"], screenshots=["both.png", "prior.png"])
        proposed = complete_build_outputs([requested], [old])
        self.assertEqual(proposed[0]["produces"], ["score.txt"])
        req, history = combine_observations(proposed, [dict(old, workspace="shared")])
        req = declare_shared(req, history)
        self.assertEqual(regression_checks(req, history, preserve=True), [
            dict(old, workspace="shared", screenshots=["new.png", "both.png", "prior.png"])])
        self.assertEqual(old["screenshots"], ["both.png", "prior.png"])
        self.assertNotIn("produces", requested)
        for case in ([requested, check], [dict(requested, expect="other")],
                     [dict(requested, workspace="clean")], [dict(requested, network="offline")]):
            self.assertEqual(combine_observations(case, [check]), (case, [check]))

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.review = self.home / "readonly"
        self.tree = self.home / "source"
        self.tree.mkdir()
        self.review.mkdir()
        self.evidence = self.home / "evidence"
        self.folder = self.evidence / uuid4().hex

    def test_optional_images_are_collected_only_from_this_command(self):
        path = "records/界面.png"
        (self.tree / "old.png").write_bytes(PIXEL)
        (self.tree / "measure.py").write_text(
            "from pathlib import Path\n"
            "Path('records').mkdir()\n"
            f"Path({path!r}).write_bytes({PIXEL!r})\n"
            "Path('other.png').write_bytes(b'not a picture')\n"
            "print('start-of-log')\n"
            "print('x'*7000)\n"
            "print('ok')\n", "utf8",
        )
        spec = dict(kind="entry", argv=["python", "measure.py"], expect="ok",
                    screenshots=[path, "old.png", "unavailable.png", "other.png"])
        self.assertEqual(normalize_checks({"checks": [spec]}), [spec])
        record = run_check(self.tree, spec, self.folder)
        self.assertEqual(record["status"], "passed", record)
        self.assertEqual(record["screenshots"], [path])
        self.assertTrue(record["output_truncated"])
        self.assertNotIn("start-of-log", record["detail"])
        self.assertEqual(len(record["skipped_screenshots"]), 3)
        self.assertCountEqual([f["name"] for f in record["files"]], [path, "output.log"])
        self.assertEqual((self.folder / path).read_bytes(), PIXEL)
        f, = [f for f in record["files"] if f["name"] == path]
        self.assertEqual(_result_meta(record, f, 1)["kind"], "evidence")

    def test_review_explains_cache_omissions_without_importing_cached_images(self):
        from se_agent.outcome.review_files import stage

        cache = ".se-local/screens/不可公开.png"
        path = "qa/截图.png"
        (self.tree / "draw.py").write_text(
            "from pathlib import Path\n"
            f"for p in map(Path, [{cache!r}, {path!r}]):\n"
            "    p.parent.mkdir(exist_ok=True, parents=True)\n"
            f"    p.write_bytes({PIXEL!r})\n"
            "print('ok')\n", "utf8",
        )
        spec = dict(kind="entry", argv=["python", "draw.py"], expect="ok",
                    screenshots=[cache, path, "missing.png"])
        record = run_check(self.tree, spec, self.folder)
        self.assertEqual(record["status"], "passed", record)
        self.assertEqual(record["screenshots"], [path])
        self.assertNotIn(cache, [f["name"] for f in record["files"]])
        item = dict(record, tool="workbench", commit_sha="current", folder=self.folder.name)
        note = stage(self.home, self.review, "current", [item])
        self.assertIn("1 张实测图", note)
        self.assertIn("2 份附加材料", note)
        self.assertIn("1 张截图指向缓存", note)
        self.assertIn("项目普通目录", note)
        self.assertNotIn(cache, note)
        self.assertNotIn("缓存", stage(self.home, self.review, "other", [item]))

    def test_no_resubmission_needed_for_a_single_path_or_no_picture(self):
        cmd = dict(kind="entry", argv=["python", "check.py"])
        for value, extra in [("a.png", {"screenshots": ["a.png"]}), (None, {}), ([], {}),
                             (["a.png", "a.png"], {"screenshots": ["a.png"]})]:
            self.assertEqual(normalize_checks({"checks": [dict(cmd, screenshots=value)]}), [dict(cmd, **extra)])

    def test_workspace_escape_does_not_read_the_image_or_change_the_result(self):
        outside = self.home / "private.png"
        outside.write_bytes(PIXEL)
        spec = dict(kind="test", argv=["python", "-c", "print('ok')"], expect="NOT THERE",
                    screenshots=["../private.png", str(outside), ".env"])
        record = run_check(self.tree, spec, self.folder)
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["failure_stage"], "expectation")
        self.assertEqual([f["name"] for f in record["files"]], ["output.log"])
        self.assertFalse(record.get("screenshots"))
        self.assertEqual(outside.read_bytes(), PIXEL)

    def sample(self):
        self.folder.mkdir(parents=True)
        (self.folder / "e.png").write_bytes(PIXEL)
        (self.folder / "output.log").write_text("first" + "x" * 7050 + "last", "utf8")
        (self.folder / "sample.zip").write_bytes(b"irrelevant")
        return dict(check_id=uuid4().hex, tool="workbench", status="passed", exit_code=0, commit_sha="current",
                    folder=self.folder.name, output_truncated=True, browser=dict(screenshot="e.png"),
                    files=[dict(name=p.name, size=p.stat().st_size, sha256=file_sha256(p))
                           for p in self.folder.iterdir()])

    def test_only_current_review_sees_verified_images_and_long_console_output(self):
        from se_agent.outcome.review_files import stage

        row = self.sample()
        review = stage(self.home, self.review, "current", [row])
        self.assertNotIn("first", review)
        self.assertNotIn(PIXEL.hex(), review)
        self.assertIn("查看", review)
        root, = self.review.iterdir()
        self.assertIn(root.name, review)
        self.assertEqual([p.read_bytes() for p in root.glob("*.png")], [PIXEL])
        self.assertEqual([p.read_text("utf8") for p in root.glob("*.log")], ["first" + "x" * 7050 + "last"])
        self.assertFalse(list(root.glob("*.zip")))
        self.assertFalse(list(self.tree.iterdir()))

    def test_stale_other_commit_failed_and_corrupt_material_do_not_reach_the_prompt(self):
        from se_agent.outcome.review_files import stage

        row = self.sample()
        for update in (dict(commit_sha="earlier"), dict(status="failed"), dict(tool="caller"),
                       dict(folder="../source"), dict(folder=""), dict(folder=32), dict(exit_code=1)):
            self.assertFalse(stage(self.home, self.review, "current", [dict(row, **update)]))
        for f in self.folder.iterdir():
            f.write_bytes(b"a" * f.stat().st_size)
        self.assertNotIn("查看", stage(self.home, self.review, "current", [row]))
        self.assertEqual(list(self.review.rglob("*")), [])

    def test_skip_links_and_oversized_images(self):
        from se_agent.outcome.review_files import stage

        row = self.sample()
        shot = self.folder / "e.png"
        outside = self.home / "outside.png"
        outside.write_bytes(PIXEL)
        shot.unlink()
        os.link(outside, shot)
        row["files"] = [f for f in row["files"] if f["name"] == "e.png"]
        self.assertNotIn("查看", stage(self.home, self.review, "current", [row]))
        shot.unlink()
        shot.write_bytes(PIXEL)
        row["files"][0]["size"] = 1 << 34
        self.assertNotIn("查看", stage(self.home, self.review, "current", [row]))
        self.assertEqual(list(self.review.rglob("*")), [])

    def test_large_logs_cannot_crowd_out_screenshots(self):
        from unittest.mock import patch
        from se_agent.outcome import review_files

        row = self.sample()
        with patch.object(review_files, "staging_budget", return_value=len(PIXEL) + 1):
            guide = review_files.stage(self.home, self.review, "current", [row])
        self.assertIn("1 张实测图", guide)
        self.assertIn("1 份附加材料未能提供", guide)
        self.assertEqual([p.read_bytes() for p in self.review.rglob("*") if p.is_file()], [PIXEL])

    def test_first_views_have_priority_and_duplicate_receipts_keep_their_identity(self):
        from unittest.mock import patch
        from se_agent.outcome import review_files

        def receipt(files, order):
            folder = self.evidence / uuid4().hex
            folder.mkdir(parents=True)
            row = dict(tool="workbench", status="passed", exit_code=0, commit_sha="current",
                       folder=folder.name, screenshots=order, files=[])
            for name, content in files.items():
                path = folder / name
                path.write_bytes(content)
                row["files"].append(dict(name=name, size=len(content), sha256=file_sha256(path)))
            return row

        first = receipt({"b.png": PIXEL+b"2", "a.png": PIXEL+b"1"}, ["a.png", "b.png"])
        second = receipt({"c.png": PIXEL+b"1"}, ["c.png"])
        third = receipt({"d.png": PIXEL+b"3"}, ["d.png"])
        corrupt = receipt({"e.png": PIXEL+b"1"}, ["e.png"])
        (self.evidence / corrupt["folder"] / "e.png").write_bytes(PIXEL+b"4")
        with patch.object(review_files, "staging_budget", return_value=2*(len(PIXEL)+1)):
            note = review_files.stage(self.home, self.review, "current", [first, second, third, corrupt])
        root, = self.review.iterdir()
        self.assertEqual((root / "1-2.png").read_bytes(), PIXEL+b"1")
        self.assertEqual((root / "3-1.png").read_bytes(), PIXEL+b"3")
        self.assertEqual((root / "duplicates.txt").read_text("utf8"), "2-1.png = 1-2.png")
        self.assertIn("2 张实测图", note)
        self.assertIn("2 份附加材料未能提供", note)
        self.assertIn("1 份超过", note)
        self.assertIn("1 个重复截图", note)

    def test_last_recorded_view_can_exceed_the_first_commands_budget(self):
        from unittest.mock import patch
        from se_agent.outcome import review_files

        row = self.sample()
        row["files"] = [f for f in row["files"] if f["name"] == "e.png"]
        rows = [row]
        for extra in (b"1", b"2"):
            folder = self.evidence / uuid4().hex
            folder.mkdir()
            path = folder / "view.png"
            path.write_bytes(PIXEL + extra)
            rows.append(dict(row, folder=folder.name, screenshots=[path.name],
                             files=[dict(name=path.name, size=path.stat().st_size, sha256=file_sha256(path))]))
        report = {}
        with patch.object(review_files, "MAX_BYTES", len(PIXEL) + 1):
            note = review_files.stage(self.home, self.review, "current", rows, report=report)
        self.assertIn("3 张实测图", note)
        self.assertEqual(report["omitted"], 0)
        saved = self.review / report["folder"]
        items = json.loads((saved/"index.json").read_text("utf8"))
        self.assertEqual(items, report["files"])
        self.assertEqual((saved/items[-1]["path"]).read_bytes(), PIXEL + b"2")

    def test_tight_capture_budgets_keep_unique_frames_without_changing_the_commands(self):
        from copy import deepcopy
        from unittest.mock import patch
        from se_agent.outcome import review_files

        spec = dict(kind="test", argv=["python", "frame.py"], screenshots=["a.png", "b.png", "c.png"])
        short = dict(spec, screenshots=["a.png"])
        specs = [spec, short, dict(spec, cwd="another"), dict(short, argv=["other"])]
        original = deepcopy(specs)
        later = review_files.repeated_views(specs)
        self.assertEqual(later, {0: {"a.png"}})
        self.assertEqual(specs, original)
        received = set()
        with patch.object(review_files, "MAX_BYTES", len(PIXEL)*2):
            for i, request in enumerate(specs[:2]):
                folder = self.evidence / uuid4().hex
                folder.mkdir(parents=True)
                before = review_files.before(self.tree, request)
                for name in request["screenshots"]:
                    file = self.tree / name
                    file.write_bytes(PIXEL)
                    if before[name]:
                        ns = before[name][1] + 10_000_000_000
                        os.utime(file, ns=(ns, ns))
                item = dict(exit_code=0)
                review_files.collect(self.tree, folder, request, before, item, later=later.get(i, ()))
                self.assertLessEqual(sum(p.stat().st_size for p in folder.iterdir()), review_files.MAX_BYTES)
                received.update(item["screenshots"])
                if i == 0:
                    self.assertEqual(item["skipped_screenshots"], ["a.png"])
                    self.assertEqual(item["screenshots"], ["b.png", "c.png"])
        self.assertEqual(received, set(spec["screenshots"]))
        self.assertEqual(specs, original)

    def test_review_uses_a_disposable_copy_and_keeps_the_image_out_of_the_product(self):
        self._review_image(ask_again=False)

    def test_resume_a_missing_attachment_uses_original_receipts_and_a_new_verdict(self):
        import threading
        from unittest.mock import patch

        from se_agent.outcome import execution, review_files

        f = flow.RealFlow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        entered, proceed = threading.Event(), threading.Event()
        self.addCleanup(proceed.set)
        real_fail, run = execution.Attempt.fail, f.cli.run
        received = []

        def wait_for_operator(worker, *args, **kwargs):
            real_fail(worker, *args, **kwargs)
            if worker.tid == "T3" and kwargs.get("verify_next"):
                entered.set()
                proceed.wait(75)

        def write_frame(tid, folder, payload):
            if tid == "T3" and payload["action"] in ("implement", "repair"):
                (folder / "page.py").write_text("path='/booking'\n")
                (folder / "flow.py").write_text(
                    "import page,service\nassert service.routes.get(page.path)=='ok'\nprint('booked')\n"
                    f"if __name__=='__main__':open('travel.png','wb').write({PIXEL!r})\n"
                )
                return dict(summary="已记录关键画面", checks=[
                    dict(kind="test", argv=["python", "flow.py"], screenshots=["travel.png"]),
                ])

        def observe(prompt, workdir=None, mode="ask", progress=None):
            answer = run(prompt, workdir, mode, progress)
            if prompt.startswith("你独立审查") and json.loads(prompt.splitlines()[-1])["task"]["id"] == "T3":
                received.append((mode, [x.read_bytes() for x in Path(workdir).rglob("*.png")]))
                if len(received) == 1:
                    return json.dumps(dict(ok=False, verify_next="请打开 travel.png"), ensure_ascii=False)
            return answer

        f.cli.run, f.cli.fail = observe, write_frame
        with patch.object(execution.Attempt, "fail", wait_for_operator), \
                patch.object(review_files, "staging_budget", return_value=0):
            key = f.begin()
            f.wait_entered(key, entered)
            try:
                f.pipeline.chat(key, "暂停", "pause")
            finally:
                proceed.set()
            job = f.wait(key, "paused")
        f.pipeline.chat(key, "继续", "continue")
        f.wait(key, "completed", seconds=150)
        rows = f.store.board.journal(job["run_id"], "T3", limit=300)
        relay, = [r for r in rows if r["kind"] == "review_relay"]
        verified, = [r for r in rows if r["kind"] == "verified"]
        original = [r for r in rows if r["kind"] == "check"]
        self.assertEqual(received, [("ask", []), ("ask", [PIXEL])])
        self.assertTrue(original)
        self.assertEqual({c["attempt"] for c in original}, {relay["body"]["source"]})
        self.assertNotEqual(relay["body"]["source"], verified["attempt"])
        self.assertEqual(verified["body"]["commit"], relay["body"]["commit"])
        self.assertCountEqual(relay["body"]["receipts"], [c["body"]["check_id"] for c in original])
        saved = f.store.board.get(verified["attempt"])
        self.assertEqual(saved["check_plan"]["deferred"], 2)
        self.assertCountEqual([s["argv"][-1] for s in saved["regression_manifest"]],
                              ["check-page", "check-service", "flow.py"])

    def test_review_can_request_an_existing_frame_once_without_repeating_the_command(self):
        self._review_image(ask_again=True)

    def _review_image(self, *, ask_again):
        f = flow.RealFlow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        run = f.cli.run
        seen = []
        rechecked = []

        def exercise(prompt, workdir=None, mode="ask", progress=None):
            if prompt.startswith("你是独立复核员。上次只请求补证"):
                folder = Path(workdir)
                rechecked.append((folder, mode, "ui.png" in prompt,
                                  [x.read_bytes() for x in folder.rglob("*.png")]))
                return "OK"
            answer = run(prompt, workdir, mode, progress)
            if not workdir:
                return answer
            p = Path(workdir)
            if prompt.startswith("你独立审查"):
                if json.loads(prompt.splitlines()[-1])["task"]["id"] == "T4":
                    seen.append((p, prompt, mode, [x.read_bytes() for x in p.rglob("*.png")]))
                    if ask_again:
                        return json.dumps(dict(ok=False, verify_next="请核对 ui.png"), ensure_ascii=False)
            elif mode == "craft" and (p / "accept").exists():
                with (p / "accept").open("a") as stream:
                    stream.write(f"\nPath('ui.png').write_bytes({PIXEL!r})\n")
                reply = json.loads(answer)
                reply["checks"][0]["screenshots"] = ["ui.png"]
                return json.dumps(reply)
            return answer

        f.cli.run = exercise
        job = f.wait(f.begin(), "completed", seconds=150)
        (workspace, prompt, mode, images), = seen
        self.assertEqual(mode, "ask")
        self.assertIn("实测图", prompt)
        self.assertEqual(images, [PIXEL])
        self.assertEqual(rechecked, [(workspace, "ask", True, [PIXEL])] if ask_again else [])
        self.assertFalse(workspace.exists())
        self.assertFalse((f.cli.roots["T4"] / "ui.png").exists())
        journal = f.store.board.journal(job["run_id"], "T4", limit=300)
        self.assertEqual(sum(r["kind"] == "review_relay" for r in journal), int(ask_again))
        check, = [r["body"] for r in journal if r["kind"] == "check" and r["body"].get("screenshots")]
        self.assertIn("ui.png", check["screenshots"])
        self.assertEqual(check["spec"]["produces"], ["sample.txt"])
