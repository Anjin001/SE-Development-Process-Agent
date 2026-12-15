"""End-to-end routing checks for the local workbench's offline UI assets."""
from html.parser import HTMLParser
from threading import Thread
import unittest
from urllib.request import urlopen

from se_agent.workbench import make_server
from se_agent.workbench_preview import PROTOTYPES, WORKBENCH_SKIN


class Assets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = set()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        value = attrs.get("src") if tag == "script" else attrs.get("href") if tag == "link" else None
        if value:
            self.paths.add(value)


class WorkbenchSkinTest(unittest.TestCase):
    def test_classic_skin_loads_from_local_routes(self):
        with make_server(0, ":memory:") as app:
            thread = Thread(target=app.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{app.server_port}"
            try:
                pages = {}
                for route in ("/", "/classic"):
                    with urlopen(base + route, timeout=5) as response:
                        self.assertEqual(response.headers.get_content_type(), "text/html")
                        pages[route] = response.read()
                self.assertEqual(pages["/"], pages["/classic"])
                html = Assets()
                html.feed(pages["/"].decode("utf-8"))
                self.assertIn("/workbench-shell.css", html.paths)
                self.assertIn("/workbench-shell.js", html.paths)
                for path in html.paths & WORKBENCH_SKIN.keys():
                    with self.subTest(path=path), urlopen(base + path, timeout=5) as response:
                        self.assertEqual(response.headers.get_content_type(), WORKBENCH_SKIN[path])
                        self.assertEqual(response.read(), (PROTOTYPES / path.lstrip("/")).read_bytes())
                with urlopen(base + "/studio", timeout=5) as response:
                    self.assertEqual(response.headers.get_content_type(), "text/html")
                    self.assertNotEqual(response.read(), pages["/"])
            finally:
                app.shutdown()
                thread.join(5)
                app.workspace.dispatch.close()
                app.workspace.database.close()


if __name__ == "__main__":
    unittest.main()
