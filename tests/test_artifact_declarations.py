import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from se_agent.outcome import execution, runner
from se_agent.outcome.protocol import Blocked


class ArtifactDeclarationTest(unittest.TestCase):
    def test_cache_destination_is_repairable_before_first_command(self):
        for cache in (".se-local/build", "one/.cache", "node_modules/runtime"):
            with self.subTest(cache=cache):
                name = cache + "/工具.zip"
                check = dict(kind="test", argv=["python", "build.py", cache], produces=[name])
                request = json.dumps({"checks": [{"argv": ["node", "check.js"]}, check]})
                with self.assertRaisesRegex(runner.CommandDeclarationError, "produces.*缓存"):
                    execution.proposed_checks(request, [])
                linked = dict(kind="entry", package=name, argv=["./program"])
                with self.assertRaisesRegex(runner.CommandDeclarationError, "package.*缓存"):
                    execution.normalize_checks({"checks": [linked]})

    def test_unstarted_attempt_cannot_copy_cached_output_or_claim_success(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "project"
            root.mkdir()
            output = root / ".se-local/stale.zip"
            output.parent.mkdir()
            output.write_text("unrelated", encoding="utf8")
            target = Path(tmp) / "receipt"
            spec = dict(kind="test", argv=["python", "build.py"], produces=[".se-local/stale.zip"])
            with patch.object(runner, "_process") as launch:
                row = runner.run_check(root, spec, target)
            launch.assert_not_called()
            self.assertEqual((row["status"], row["execution"], row["failure_stage"]),
                             ("failed", "not_started", "declaration"))
            self.assertIsNone(row["exit_code"])
            self.assertIn("临时缓存", row["detail"])
            self.assertEqual([f["name"] for f in row["files"]], ["output.log"])
            self.assertFalse((target / ".se-local").exists())

    def test_input_cache_can_feed_a_real_build(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "project"
            root.mkdir()
            material = root / ".se-local/input.dat"
            material.parent.mkdir()
            material.write_text("source", encoding="utf8")
            (root / "build.py").write_text(
                "import sys\nfrom pathlib import Path\n"
                "out = Path(sys.argv[2])\nout.parent.mkdir()\n"
                "out.write_bytes(Path(sys.argv[1]).read_bytes()+b'-built')\n", "ascii")
            name = "results/out.bin"
            spec = dict(argv=["python", "build.py", ".se-local/input.dat", name], produces=[name])
            check, = execution.normalize_checks({"checks": [spec]})
            dest = Path(tmp) / "receipt"
            result = runner.run_check(root, check, dest)
            self.assertEqual(result["status"], "passed", result)
            self.assertEqual((dest / name).read_bytes(), b"source-built")

    def test_private_and_outside_paths_still_block(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "project"
            root.mkdir()
            for i, name in enumerate((".se-local/../x", "../x", ".cache/.env", ".git/config", "x.key")):
                spec = dict(kind="test", argv=["python", "build.py"], produces=[name])
                with self.subTest(path=name), self.assertRaises(Blocked):
                    runner.run_check(root, spec, Path(tmp) / str(i))
