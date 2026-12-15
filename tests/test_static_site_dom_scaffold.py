"""Execute the exact test scaffold that the static-site worker offers a model."""
from shutil import which
import subprocess
import unittest

from se_agent.worker import _STATIC_SITE_DOM_SCAFFOLD, build_prompt


class StaticSiteDOMScaffoldTest(unittest.TestCase):
    def test_prompt_ships_fixture_for_static_html_tests_only(self):
        def prompt(path, condition):
            return build_prompt({}, {
                "id": "T2", "title": "Verify", "outputs": [{"id": "file", "path": path}],
                "completion_condition": condition,
            }, {"stage": "generation"})
        for page in ("index.html", "web/index.html"):
            rendered = prompt("tests/site.test.mjs", f"验证 {page}")
            self.assertIn(_STATIC_SITE_DOM_SCAFFOLD, rendered)
            self.assertIn("new URL('../" + page, rendered)
        self.assertNotIn("function createTestDOM()", prompt("index.html", "file://"))
        self.assertNotIn("function createTestDOM()", prompt("tests/test_cli.py", "index.html"))

    @unittest.skipUnless(which("node"), "Node.js is not available")
    def test_fixture_runs_clicked_page_code_and_keeps_cases_isolated(self):
        js = """const assert = require('node:assert/strict');
const {runInNewContext} = require('node:vm');
""" + _STATIC_SITE_DOM_SCAFFOLD + """
const app = `document.addEventListener('DOMContentLoaded', () => {
  const input = document.querySelector('#number');
  const result = document.getElementById('result');
  document.getElementById('run').addEventListener('click', () => {
    result.textContent = input.value === '' ? 'enter a number' : String(Number(input.value) * 2);
  });
});`;
const a = createTestDOM();
const b = createTestDOM();
assert.equal(a.document.querySelector('#number'), a.document.getElementById('number'));
assert.notEqual(a.document.getElementById('number'), b.document.getElementById('number'));
runInNewContext(app, a);
a.document.dispatchEvent(new Event('DOMContentLoaded'));
const button = a.document.getElementById('run');
button.click();
assert.equal(a.document.getElementById('result').textContent, 'enter a number');
a.document.getElementById('number').value = '-4';
button.click();
assert.equal(a.document.getElementById('result').textContent, '-8');
assert.equal(b.document.getElementById('result').textContent, '');
let clicks = 0;
button.onclick = () => { clicks += 1; };
button.click();
assert.equal(clicks, 1);
"""
        run = subprocess.run([which("node"), "-e", js], capture_output=True, text=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    @unittest.skipUnless(which("node"), "Node.js is not available")
    def test_emitted_class_list_tracks_classes_and_only_click_updates_output(self):
        rendered = build_prompt({}, {
            "id": "T2", "title": "Verify", "outputs": [{"id": "file", "path": "tests/site.test.mjs"}],
            "completion_condition": "Verify index.html",
        }, {"stage": "generation"})
        fixture = rendered.split("// BEGIN minimal DOM fixture\n", 1)[1].split("// END minimal DOM fixture", 1)[0]
        js = """const assert = require('node:assert/strict');
const {runInNewContext} = require('node:vm');
""" + fixture + """
const context = createTestDOM();
const button = context.document.getElementById('activate');
const output = context.document.getElementById('result');
const classes = output.classList;
assert.ok(classes);
assert.equal(output.classList, classes);
output.className = 'card idle';
assert.equal(classes.contains('idle'), true);
assert.throws(() => classes.add('not-added', 'not one token'), {name: 'InvalidCharacterError'});
assert.equal(output.className, 'card idle');
runInNewContext(`document.getElementById('activate').addEventListener('click', () => {
  const output = document.getElementById('result');
  output.classList.remove('idle', 'absent');
  output.classList.add('ready', 'ready');
  output.textContent = 'active';
});`, context);
button.dispatchEvent(new Event('change'));
assert.equal(output.textContent, '');
assert.equal(output.className, 'card idle');
button.click();
assert.equal(output.textContent, 'active');
assert.equal(output.className, 'card ready');
assert.equal(classes.contains('idle'), false);
assert.equal(classes.contains('ready'), true);
assert.equal(createTestDOM().document.getElementById('result').className, '');
"""
        run = subprocess.run([which("node"), "-e", js], capture_output=True, text=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
