from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from desktop import build, verify_distribution


class DesktopDistribution(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.out = self.root / "SE-Agent"
        self.archive = self.root / "portable.zip"
        self.out.mkdir()
        for name in ["app/版本.txt", "PreviewIndex/library.json", "runtime/Lib/__pycache__/a.pyc",
                     "runtime/python311.dll", "SE-Agent.exe"]:
            p = self.out / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(name, "utf8")

    def test_zip_and_installer_share_the_exact_payload(self):
        files = build.payload(self.out)
        build.archive(self.out, self.archive, files)
        found = verify_distribution.verify_archive(self.out, self.archive)
        self.assertEqual(set(found), {"app/版本.txt", "runtime/python311.dll", "SE-Agent.exe"})
        sources = list(build.install_sources(self.out, files))
        self.assertEqual(len(sources), 3)
        self.assertNotIn("PreviewIndex", "".join(sources))
        self.assertIn('DestDir: "{app}\\app"', "".join(sources))
        (self.out / "app/版本.txt").write_text("different", "utf8")
        with self.assertRaisesRegex(ValueError, "does not match"):
            verify_distribution.verify_archive(self.out, self.archive)

    def test_unexpected_entry_and_profile_are_not_published(self):
        with ZipFile(self.archive, "w") as z:
            z.writestr("SE-Agent/app/版本.txt", "app/版本.txt".encode("utf8"))
            z.writestr("SE-Agent/user.db", "local")
            z.writestr("SE-Agent/runtime/python311.dll", "runtime/python311.dll")
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            verify_distribution.verify_archive(self.out, self.archive)
        with self.assertRaises(FileExistsError):
            build.check_output(self.out, self.archive)
        with self.assertRaises(ValueError):
            build.check_output(self.out, self.out / "installer.exe")
        (self.out / "app/workbench.sqlite3").touch()
        with self.assertRaisesRegex(ValueError, "local data"):
            build.payload(self.out)
