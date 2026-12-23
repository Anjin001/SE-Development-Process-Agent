import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from se_agent.outcome import execution, project_tools, replay
from se_agent.outcome.runner import run_check


class LayoutTest(unittest.TestCase):
    def setUp(self):
        self.scene = dict(kind="browser", file="index.html",
                          viewport=dict(width=420, height=570, device_scale_factor=1.5),
                          steps=[dict(action="no_horizontal_scroll", selector="html"),
                                 dict(action="in_viewport", selector="button")])

    def test_dimensions_are_part_of_the_receipt(self):
        s = self.scene
        normalized, = execution.normalize_checks({"checks": [s]})
        self.assertEqual(normalized["viewport"], s["viewport"])
        wide = dict(s, viewport=dict(width=1100, height=800))
        self.assertNotEqual(replay.operation(s), replay.operation(wide))
        proof = dict(replay="sample", status="passed", request=s)
        recovered = replay.recover(dict(replay="sample"), [proof])
        self.assertEqual(recovered["viewport"], s["viewport"])
        with self.assertRaises(ValueError):
            replay.recover(dict(replay="sample", viewport=wide["viewport"]), [proof])
        for invalid in (None, 200, {}, dict(height=-5,width=42), dict(height=800, width=True),
                        dict(height=8000, width=8000), dict(height=720,width=960,device_scale_factor=float("nan"))):
            with self.subTest(viewport=invalid),self.assertRaises(ValueError):
                execution.normalize_checks({"checks": [dict(s,viewport=invalid)]})

    @unittest.skipUnless(os.environ.get("SE_AGENT_CLI_UI_TEST"), "requires a local browser")
    def test_project_tool_replay_and_horizontal_overflow(self):
        with TemporaryDirectory() as folder:
            base=Path(folder)
            root=base/"project"
            root.mkdir()
            (root/"index.html").write_text(
                "<style>body{margin:0}button{width:100px}</style><button>open</button>", "utf8")
            args = {k:v for k,v in self.scene.items() if k!="kind"}
            message=project_tools.call(root,base,None,dict(name="project_browser", arguments=args))
            result=json.loads(message["content"][0]["text"])
            self.assertEqual(result["status"],"passed",result)
            self.assertEqual(result["browser"]["viewport"],args["viewport"])
            self.assertEqual(result["browser"]["layout"][0]["client_width"],420)
            self.assertTrue(result["replay"])
            (root/"index.html").write_text(
                "<style>body{margin:0}button{width:500px}</style><button>open</button>", "utf8")
            item=run_check(root,self.scene,base/"too-wide",timeout=22)
            self.assertEqual(item["status"],"failed",item)
            self.assertEqual(item["browser"]["layout"][0]["scroll_width"],500)
            self.assertEqual(item["browser"]["steps_done"],0)
            larger=dict(self.scene,viewport=dict(width=700,height=570))
            again=run_check(root,larger,base/"fits",timeout=22)
            self.assertEqual(again["status"],"passed",again)
