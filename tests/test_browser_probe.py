import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from importlib.util import find_spec
from se_agent.browser_probe import probe

@unittest.skipUnless(find_spec("playwright"), "requires Playwright and Edge")
class BrowserTests(unittest.TestCase):
    def test_real_interaction_and_failed_expectation(self):
        with TemporaryDirectory() as folder:
            base=Path(folder)
            root=base/"snapshot"
            (root/"app").mkdir(parents=True)
            (root/"tests").mkdir()
            (root/"app/main.py").write_text("""
from http.server import HTTPServer, SimpleHTTPRequestHandler
import os
class Handler(SimpleHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'''<button onclick="this.textContent='done'">go</button>''')
HTTPServer(('127.0.0.1',int(os.environ['PORT'])), Handler).serve_forever()
""",encoding="utf8")
            scenario=root/"tests/browser.json"
            steps=[dict(action="click",selector="button"),dict(action="contains",selector="button",value="done")]
            scenario.write_text(json.dumps(steps))
            self.assertIn("done",probe(root,base/"out",print))
            scenario.write_text(json.dumps({"module":"app.main","steps":steps}))
            self.assertIn("done",probe(root,base/"dynamic",print))
            scenario.write_text(json.dumps({"module":"../app.main","steps":steps}))
            with self.assertRaises(ValueError):
                probe(root,base/"escape",print)
            steps[1]["value"]="wrong"
            scenario.write_text(json.dumps(steps))
            with self.assertRaisesRegex(RuntimeError,"第 2 步"):
                probe(root,base/"bad",print)
            self.assertTrue((base/"bad/last.png").is_file())
