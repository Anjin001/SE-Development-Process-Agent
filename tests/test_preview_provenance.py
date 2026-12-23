import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from se_agent.contracts import InvalidState
from se_agent.outcome.protocol import file_sha256
from se_agent.studio import preview_sources as source, window_probe


class PreviewBinding(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        path = Path(d.name).resolve() / "releases" / "one"
        path.mkdir(parents=True)
        self.product = path / "r1.zip"
        with ZipFile(self.product, "w") as z:
            z.writestr("index.html", "unverified")
            z.writestr("a/b/page.html", "42")
        sha = file_sha256(self.product)
        self.record = dict(product="pkg/release.zip", entry="a/b/page.html", kind="page", sha256=sha,
                           entry_sha256=hashlib.sha256(b"42").hexdigest(), archive=True,
                           check_id="c1", commit="a" * 40)
        self.release = dict(release_id="one", release_directory=str(path),
                            git_commit="a" * 40, verification_attempt="attempt-1",
                            release_files=["r1.zip"], hashes={"r1.zip": sha},
                            products={"r1.zip": "pkg/release.zip"},
                            result_meta={"r1.zip": dict(kind="product", sha256=sha, launches=[self.record])})

    def test_deeper_measured_entry_precedes_inferred_entry_on_exact_release(self):
        items = source.candidates(self.release)
        self.assertEqual(["a/b/page.html", "index.html"], [i.file for i in items])
        self.assertEqual("c1", items[0].summary()["observed"]["check_id"])
        self.assertFalse(items[1].observed)
        with self.product.open("ab") as out:
            out.write(b"changed")
        with self.assertRaises(InvalidState):
            source.candidates(self.release)

    def test_no_claim_for_old_or_unmatched_hash_path_and_commit(self):
        for field in ("commit", "sha256", "entry_sha256", "product", "entry", "kind", "check_id"):
            with self.subTest(field=field):
                value = self.record.pop(field)
                items = source.candidates(self.release)
                self.assertTrue(items)
                self.assertFalse(any(i.observed for i in items))
                self.record[field] = value
        self.release["result_meta"] = {}
        self.assertEqual(["index.html"], [e.file for e in source.candidates(self.release)])

    def test_bundle_cannot_hide_separately_tested_archive(self):
        bundle = self.product.with_name("all.zip")
        with ZipFile(bundle, "w") as z:
            z.writestr("index.html", "unmeasured")
        self.release.update(product_archive="all.zip")
        self.release["hashes"]["all.zip"] = file_sha256(bundle)
        self.release["release_files"].append("all.zip")
        items = source.candidates(self.release)
        self.assertEqual("a/b/page.html", items[0].file)
        self.assertEqual("c1", items[0].observed["check_id"])
        self.assertTrue(any(i.package.origin == "bundle" and not i.observed for i in items))

    def test_window_observation_is_scoped_to_own_process_and_never_claims_content(self):
        process = Mock(pid=27)
        process.poll.return_value = None
        with patch.object(window_probe.os, "name", "nt"), patch.object(window_probe, "_visible_window") as observe:
            observe.side_effect = ["process", "visible", "responding", OSError()]
            for expected in ["process", "visible", "responding", "process"]:
                result = window_probe.status(process)
                self.assertEqual(expected, result["state"])
                self.assertNotIn("通过", result["message"])
                observe.assert_called_with(27)
            process.poll.return_value = 4
            self.assertEqual("exited", window_probe.status(process)["state"])
            self.assertEqual(4, observe.call_count)
