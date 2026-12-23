"""No imported working tree, hook, local configuration or prior release verdict."""
from io import BytesIO
from pathlib import Path
import os
import subprocess
from tempfile import TemporaryDirectory
import unittest

from se_agent.contracts import InvalidState
from se_agent.studio.incoming import Incoming, LIMIT


def git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), "-c", "core.hooksPath=" + os.devnull, "-c", "user.name=fixture",
         "-c", "user.email=fixture@localhost", *args], check=True, capture_output=True, encoding="utf-8"
    ).stdout.strip()


def updated_bundle(home, repo, parent):
    other = home / "external"
    git(home, "clone", "--no-local", "--no-checkout", str(repo), str(other))
    git(other, "checkout", "--detach", parent)
    (other / "external.txt").write_text("an external change\n", "utf8")
    git(other, "add", "external.txt")
    git(other, "commit", "-m", "External edit")
    git(other, "branch", "unrelated")
    git(other, "tag", "candidate")
    bundle = home / "update.bundle"
    git(other, "bundle", "create", str(bundle), "HEAD", "--branches", "--tags")
    return bundle, git(other, "rev-parse", "HEAD")


class History(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.repo = self.home / "destination"
        self.repo.mkdir()
        git(self.repo, "init")
        git(self.repo, "commit", "--allow-empty", "-m", "First")
        self.parent = git(self.repo, "rev-parse", "HEAD")
        self.where = ("project", "run", "release", self.parent)
        self.incoming = Incoming()
        self.addCleanup(self.incoming.close)

    def preview(self):
        filename, tip = updated_bundle(self.home, self.repo, self.parent)
        with filename.open("rb") as data:
            info = self.incoming.preview("w", self.where, data, filename.stat().st_size)
        self.assertEqual((1, 1, tip), (info["commits"], info["files"], info["commit"]))
        return info

    def test_preview_is_read_only_and_import_preserves_uncommitted_work(self):
        local = self.repo / "external.txt"
        local.write_text("mine", "utf8")
        git(self.repo, "add", "external.txt")
        local.write_text("unsaved work", "utf8")
        refs = git(self.repo, "show-ref")
        info = self.preview()
        self.assertEqual(refs, git(self.repo, "show-ref"))
        for owner, binding in [("other", self.where), ("w", ("different", *self.where[1:])),
                               ("w", ("project", "different", *self.where[2:]))]:
            with self.assertRaises(InvalidState):
                self.incoming.accept(owner, binding, info["ticket"], self.repo)
        result = self.incoming.accept("w", self.where, info["ticket"], self.repo)
        self.assertNotIn("ticket", result)
        self.assertEqual(self.parent, git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual("mine", git(self.repo, "show", ":external.txt"))
        self.assertEqual("unsaved work", local.read_text("utf8"))
        self.assertEqual("an external change", git(self.repo, "show", result["commit"] + ":external.txt"))
        refs = git(self.repo, "show-ref")
        self.assertNotIn("unrelated", refs)
        self.assertNotIn("candidate", refs)
        self.assertIn("refs/heads/se-agent/incoming/" + result["commit"], refs)
        with self.assertRaises(InvalidState):
            self.incoming.accept("w", self.where, info["ticket"], self.repo)

    def test_missing_ancestry_stale_or_incomplete_bundle_never_changes_the_repo(self):
        bundle, tip = updated_bundle(self.home, self.repo, self.parent)
        git(self.repo, "commit", "--allow-empty", "-m", "different branch")
        different = git(self.repo, "rev-parse", "HEAD")
        before = git(self.repo, "show-ref")
        content = bundle.read_bytes()
        for ancestor, size in [(different, len(content)), (tip, len(content)), (self.parent, len(content) - 12),
                               (self.parent, len(content) + 20), (self.parent, LIMIT + 1)]:
            with self.subTest(baseline=ancestor, size=size), self.assertRaises(InvalidState):
                self.incoming.preview("w", (*self.where[:3], ancestor), BytesIO(content), size)
        self.assertEqual({}, self.incoming.pending)
        self.assertEqual(before, git(self.repo, "show-ref"))

    def test_material_is_bound_to_project_and_copied_only_to_selected_checks(self):
        from zipfile import ZipFile
        from se_agent.outcome import materials
        from se_agent.outcome.protocol import Blocked

        content = BytesIO()
        with ZipFile(content, "w") as kit:
            kit.writestr("reference.txt", "example")
        data = content.getvalue()
        with self.assertRaises(InvalidState):
            self.incoming.preview("w", self.where, BytesIO(b"bad"), 3, material=True)
        ticket = self.incoming.preview("w", self.where, BytesIO(data), len(data), material=True)
        with self.assertRaises(InvalidState):
            self.incoming.accept("x", self.where, ticket["ticket"], self.repo, material=True)
        info = self.incoming.accept("w", self.where, ticket["ticket"], self.repo, material=True)
        worker = self.home / "worker"
        worker.mkdir()
        materials.place(self.repo, worker, info)
        path = worker / materials.INPUT
        self.assertEqual(data, path.read_bytes())
        path.write_bytes(b"modified in local workspace")
        clean = self.home / "clean"
        clean.mkdir()
        materials.place(self.repo, clean, info, {"argv": ["python", "unrelated.py"]})
        self.assertFalse((clean / materials.INPUT).exists())
        use = {"argv": ["python", "check.py", "--input", materials.INPUT]}
        materials.place(self.repo, clean, info, use)
        self.assertEqual(data, (clean / materials.INPUT).read_bytes())
        materials.place(self.repo, worker, info, use)
        self.assertEqual(data, path.read_bytes())
        materials._location(self.repo, info).write_bytes(b"!" * len(data))
        path.unlink()
        with self.assertRaises(Blocked):
            materials.place(self.repo, worker, info, use)
        self.assertFalse(path.exists())
        self.assertFalse(any(p.is_file() for p in path.parent.iterdir()))
        with self.assertRaises(Blocked):
            materials.place(self.repo, worker, dict(info, sha256="../outside"), use)

    def test_close_revokes_preview_and_removes_isolated_copy(self):
        item = self.preview()
        path = Path(self.incoming.pending["w"][-1].name)
        self.incoming.close()
        self.assertFalse(path.exists())
        with self.assertRaises(InvalidState):
            self.incoming.accept("w", self.where, item["ticket"], self.repo)
