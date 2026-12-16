"""Products, proof attachments and old release records remain distinct."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import test_outcome_flow as flow

from se_agent.outcome import delivery


class Bundle(unittest.TestCase):
    def test_multiple_declared_products_keep_paths_and_binary_content(self):
        fixture = flow.RealFlow()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()

        def files(tid, root, payload):
            if tid != "T4":
                return
            (root / "deliver.py").write_text(
                "import flow\nfrom pathlib import Path\n"
                "p=Path('release');(p/'assets').mkdir(parents=True)\n"
                "(p/'启动.html').write_text('link to assets/item', encoding='utf8')\n"
                "(p/'assets/item').write_bytes(bytes(range(256)))\n",
                "utf8",
            )
            return dict(
                summary="验证入口后生成交付文件",
                checks=[
                    dict(
                        kind="entry",
                        argv=["python", "deliver.py"],
                        expect="booked",
                        produces=["release/启动.html", "release/assets/item"],
                    )
                ],
            )

        fixture.cli.fail = files
        job = fixture.wait(fixture.begin(), "completed")
        record = job["delivery"]
        folder = Path(record["release_directory"])
        name = record["product_archive"]
        service = fixture.server.workspace.delivery
        path = service.release_file(job["project_id"], record["release_id"], name)
        with ZipFile(path) as archive:
            self.assertEqual(set(archive.namelist()), {"启动.html", "assets/item"})
            self.assertEqual(archive.read("assets/item"), bytes(range(256)))
            self.assertEqual(archive.read("启动.html"), b"link to assets/item")
        self.assertEqual(len(record["result_meta"]), 2)
        legacy = {k: v for k, v in record.items() if k != "result_meta"}
        self.assertEqual(record["result_meta"], delivery.result_info(fixture.store, legacy))
        self.assertNotIn("result_meta", legacy)
        self.assertFalse(delivery.result_info(fixture.store, {**legacy, "run_id": "other"}))
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            for target in record["bundle_entries"]:
                (base / target).write_bytes((folder / target).read_bytes())
            delivery._zip_products(base, record["bundle_entries"])
            self.assertEqual((base / name).read_bytes(), path.read_bytes())

    def test_attachments_are_classified_by_how_they_were_produced(self):
        check = dict(spec=dict(produces=["screen.png", "assets/demo"]), downloads=["演示.csv"])
        labels = {"a": "screen.png", "b": "assets/demo", "c": "演示.csv", "d": "capture"}
        meta = {
            k: delivery._result_meta(check, dict(name=v, size=40, sha256=k), 1) for k, v in labels.items()
        }
        self.assertEqual(meta["a"]["kind"], "product")
        self.assertEqual(meta["c"]["kind"], "download")
        self.assertEqual(meta["d"]["kind"], "evidence")
        self.assertEqual(delivery._bundle_entries(labels, meta), {"a": "screen.png", "b": "assets/demo"})
        for name in ("Screen.png", "screen.png", "assets"):
            conflict = {**labels, "e": name}
            self.assertFalse(
                delivery._bundle_entries(conflict, {**meta, "e": dict(kind="product", sha256="z")})
            )
        self.assertFalse(delivery._bundle_entries({"a": labels["a"]}, meta))
