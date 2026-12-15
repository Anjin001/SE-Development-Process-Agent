"""Hidden acceptance checks for G01. The agent never sees this file."""
from __future__ import annotations

import os
import re
from html.parser import HTMLParser
from pathlib import Path


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.text = []
        self.scripts = []
        self.links = []
        self._in_script = False
        self._script = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        if tag == "script":
            self._in_script = True
            self._script = []
            src = dict(attrs).get("src")
            if src:
                self.links.append(src)
        if tag == "link":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)

    def handle_endtag(self, tag):
        if tag == "script" and self._in_script:
            self.scripts.append("".join(self._script))
            self._in_script = False

    def handle_data(self, data):
        self.text.append(data)
        if self._in_script:
            self._script.append(data)


def root() -> Path:
    value = os.environ.get("CASE_WORKSPACE")
    if not value:
        raise SystemExit("CASE_WORKSPACE is required")
    return Path(value)


def main():
    page_file = root() / "index.html"
    assert page_file.is_file(), "index.html must exist at repository root"
    html = page_file.read_text(encoding="utf-8")
    page = Page()
    page.feed(html)

    assert re.search(r"Hello\s+Todo", html, re.I), "title text missing"
    assert any(tag == "input" for tag, _ in page.tags), "input missing"
    assert any(tag == "button" for tag, _ in page.tags), "button missing"
    assert any(tag in ("ul", "ol") for tag, _ in page.tags), "list missing"
    assert page.scripts, "inline script missing"
    assert "<style" in html.lower() or any(
        tag == "style" for tag, _ in page.tags
    ), "inline style missing"
    for link in page.links:
        assert not re.match(r"https?://", link), f"external asset not allowed: {link}"
    assert "app/" not in html and "web/" not in html, "single-file delivery violated"

    # Forbidden server-side artifacts.
    for path in ("app", "web", "server.py", "app/main.py"):
        assert not (root() / path).exists(), f"forbidden artifact: {path}"

    print("G01 hidden checks passed")


if __name__ == "__main__":
    main()
