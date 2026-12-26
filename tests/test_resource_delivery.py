"""Run the real planning, git, project tools, check and delivery services with an offline model."""

import json
import unittest
import hashlib
from pathlib import Path
from zipfile import ZipFile

import test_studio_documents as docs
from test_resource_workflow import exchange, rpc, SETTINGS
from se_agent.outcome import planning, portal as runs, sourcing, task_models
from se_agent.studio import design, portal


class Delivery(unittest.TestCase):
    setUp = docs.StudioFlow.setUp
    close_server = docs.StudioFlow.close_server
    wait = docs.StudioFlow.wait
    wire = docs.StudioFlow.wire

    def test_advice_reaches_only_development_and_handoff_follows_source_zip(self):
        cli = docs.StudioFlow.studio_wire(self)
        cli.execution_backend = "codex"
        normal = cli._execute
        calls = []
        handed = []
        guide = []
        briefs = {}

        def respond(workdir, prompt, on_event, **kwargs):
            # The offline agent only consumes the request. The CLI also appends help about tools.
            original = prompt.split("\n按需用 project_research")[0].split("\n可用 se_project")[0]
            if prompt.startswith(design.DISCOVER):
                reply = json.dumps(dict(samples=[dict(sample="输入边界"), dict(sample="逐项比对两份计算结果")]))
                on_event("cli", dict(type="result", result=reply))
                return reply, None
            if prompt.startswith(planning.PLAN_GUIDE):
                guide.append(prompt)
                reply = json.dumps(
                    dict(
                        tasks=[
                            dict(
                                id="a", title="按日期生成表格", model_tier="light", model_reason="一份小文件", sample_ids=["S9"]
                            ),
                            dict(
                                id="b",
                                title="对齐数据并计算图表",
                                depends_on=["a"],
                                model_tier="deep",
                                model_reason="数据转换及核对",
                                sample_ids=["S2"],
                                milestone=dict(label="跨文件对账", objective="复核两个文件的总额"),
                            ),
                        ],
                        entry="提交预约并确认结果",
                    )
                )
                on_event("cli", dict(type="result", result=reply))
                return reply, None
            if kwargs["mode"] == "craft" and sourcing.current():
                calls.append((sourcing.current().task, task_models.arguments().get("model")))
                briefs.setdefault(sourcing.current().task, []).append(prompt)
            elif task_models.arguments():
                raise AssertionError("review incorrectly inherited model")
            return normal(workdir, original, on_event, **kwargs)

        cli._execute = respond

        def build(tid, root, data):
            if tid == "T1":
                (root / "inputs.csv").write_bytes(b"slots\n7\n")
                (output,) = exchange(
                    [rpc("project_resource", path="inputs.csv", method="按用户选择导出")], codex=True
                )
                if output["isError"]:
                    raise AssertionError(str(output)[:200])
                (root / "page.py").write_text("path='/booking'\n")
                return json.dumps(
                    dict(summary="数据导出", checks=[dict(kind="test", argv=["python", "page.py"])])
                )
            if tid == "T2":
                (output,) = exchange([rpc("project_reference", source="resource_history")], codex=True)
                handed.append(output)
                (root / "service.py").write_text("routes={'/booking':'ok'}\n")
                (root / "check-flow").write_text(
                    "from pathlib import Path\nimport page,service\nassert service.routes[page.path]=='ok'\n"
                    "assert Path('inputs.csv').read_text().splitlines()[1]=='7'\nprint('confirmed')\n"
                )
                return json.dumps(
                    dict(
                        summary="核对结果",
                        checks=[dict(kind="entry", argv=["python", "check-flow"], expect="confirmed")],
                    )
                )

        self.cli.fail = build
        job = self.pipeline.start(
            "用户预约设备并查看结果",
            dict(
                discussion_mode="poker",
                studio=True,
                engine="outcome",
                delivery_directory=str(self.home / "delivery"),
                research_mode="read",
                ui_preview="adaptive",
            ),
        )["id"]
        first = self.wait(job, "gate")
        portal.write(self.server, dict(action="task_models", job=job, config=SETTINGS, previous=None))
        self.pipeline.chat(job, "确认", "continue", confirmation=first["confirmation"])
        done = self.wait(job, "completed", seconds=155)
        release = Path(done["delivery"]["release_directory"])
        self.assertIn("deep_focus", guide[0])
        self.assertIn("逐项比对两份计算结果", guide[0])
        self.assertNotIn("逐项比对两份计算结果", briefs["T1"][0])
        self.assertIn("逐项比对两份计算结果", briefs["T2"][0])
        self.assertNotIn("输入边界", briefs["T2"][0])
        self.assertIn(("T1", SETTINGS["light"]["model"]), calls)
        self.assertIn(("T2", SETTINGS["deep"]["model"]), calls)
        self.assertEqual(task_models.arguments(), {})
        self.assertIn("inputs.csv", str(handed))
        inventory = json.loads((release / "resources.json").read_text("utf8"))
        self.assertFalse(inventory["unmatched"])
        (item,) = inventory["files"]
        self.assertEqual(item["method"], "按用户选择导出")
        with ZipFile(release / "source.zip") as archive:
            self.assertEqual(item["sha256"], hashlib.sha256(archive.read("inputs.csv")).hexdigest())
        nodes = runs.overview(self.pipeline, done["project_id"], done["run_id"], "owner")["nodes"]
        self.assertEqual([n["model_call"]["tier"] for n in nodes[:2]], ["light", "deep"])
        self.assertEqual(nodes[1]["model_call"]["effort"], "max")
        self.assertEqual([v["id"] for v in nodes[1]["samples"]], ["S2"])
        self.assertFalse(any(n["samples"] for n in nodes if n["id"] != "T2"))
        self.assertEqual(nodes[1]["milestone"]["label"], "跨文件对账")
        self.assertIn("复核两个文件的总额", briefs["T2"][0])
        self.assertNotIn("复核两个文件的总额", briefs["T1"][0])
        archive = json.loads((release / "early-validation.json").read_text("utf8"))
        self.assertEqual([v["task"] for v in archive["verified"]], ["T2"])
        mark = archive["verified"][0]
        self.assertEqual(mark["label"], "跨文件对账")
        self.assertEqual(mark["commit"], nodes[1]["commit"])
        self.assertTrue(mark["checks"])
