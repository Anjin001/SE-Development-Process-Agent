"""A verified candidate, its release ZIP and the user's selected entry must agree."""
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.request import urlopen
from zipfile import ZipFile

import test_outcome_flow as flow
from test_scoped_checks import configure
from se_agent.studio.project_preview import ProjectPreviews
from se_agent.outcome.protocol import file_sha256


@unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires a local browser")
class PackagedPreview(unittest.TestCase):
    def test_result_survives_publication_and_reopens_without_rebuilding(self):
        fixture = flow.RealFlow()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        previous = configure(fixture.cli)
        package = "release.zip"
        selected = "client/version.html"

        def work(task, folder, request):
            answer = previous(task, folder, request)
            if task == "T2":
                (folder / "pack.py").write_text(
                    'from zipfile import ZipFile\n'
                    'from value import value\n'
                    'with ZipFile("release.zip", "w") as archive:\n'
                    ' archive.writestr("index.html", "another entry")\n'
                    ' archive.writestr("client/version.html", '
                    '"<button onclick=\\"this.innerText=\\\'%s\\\'\\">show</button>" % value())\n', "utf8")
            if task == "T3":
                answer["checks"].extend([
                    dict(kind="test", argv=["python", "pack.py"], produces=[package]),
                    dict(kind="browser", package=package, file=selected, steps=[
                        dict(action="click", selector="button"),
                        dict(action="contains", selector="button", value="10000000000000001"),
                    ]),
                ])
            return answer

        fixture.cli.fail = work
        job = fixture.begin()
        final = fixture.wait(job, "completed", seconds=150)
        delivered = final["delivery"]
        count = final["resource_usage"]["calls"]
        preview = ProjectPreviews(fixture.home / "viewer", fixture.home / "isolated.sqlite3")
        self.addCleanup(preview.close)
        args = dict(job=job, release=delivered["release_id"])
        info = preview.handle(dict(args, op="inspect"))
        self.assertTrue(info["choices"], info.get("issue"))
        choice = info["choices"][0]
        self.assertEqual(choice["entry"], selected)
        self.assertTrue(choice["observed"]["archive"])
        self.assertEqual(choice["observed"]["commit"], delivered["git_commit"])
        with patch("se_agent.studio.preview_runtime.open_external") as show:
            response = preview.handle(dict(args, op="open", entry=choice["id"]))
            show.assert_called_once_with(response["url"])
            with urlopen(response["url"], timeout=5) as body:
                self.assertIn(b"10000000000000001", body.read())
            preview.handle(dict(args, op="stop", entry=choice["id"]))
        self.assertEqual(fixture.pipeline.public(job)["resource_usage"]["calls"], count)

        # Replacing any member breaks the archive binding, even when the entry is identical.
        root = Path(delivered["release_directory"])
        products = [root / name for name, path in delivered["products"].items() if path == package]
        self.assertTrue(products)
        self.assertEqual(file_sha256(products[0]), delivered["hashes"][products[0].name])
        with ZipFile(products[0], "a") as z:
            z.writestr("new-resource.txt", "changed")
        after = preview.handle(dict(args, op="inspect"))
        self.assertFalse(any(c.get("observed") for c in after["choices"]))
