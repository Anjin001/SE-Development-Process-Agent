import json
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from se_agent.browser_probe import (BrowserUnavailable, FILE_GUIDE, FILE_SCENARIO, FILE_STEPS_MAX,
                                    FILE_STEPS_MIN, admit_file_browser, file_steps, probe_file)
from se_agent.intake import build_snapshot
from se_agent.team_plan import team_tasks


class FileBrowserPlanTest(unittest.TestCase):
    def test_plan_verifier_owns_both_executable_checks(self):
        req = build_snapshot("# 借出\n- 单文件静态网页 index.html，离线打开。","REQ",1)
        tasks = team_tasks({"requirement":req,"specification":{"open_items":[],"decisions":[]}}, [])
        self.assertEqual(admit_file_browser(tasks), "T2")
        self.assertEqual(tasks[0]["write_paths"], ["index.html"])
        self.assertEqual(tasks[1]["write_paths"], ["tests/site.test.mjs", FILE_SCENARIO])
        self.assertEqual([o["path"] for o in tasks[1]["outputs"]], tasks[1]["write_paths"])
        self.assertEqual(tasks[1]["depends_on"], ["T1"])
        self.assertEqual(tasks[2]["depends_on"], ["T2"])
        self.assertIn("由工作台执行", tasks[1]["completion_condition"])
        self.assertIn(FILE_GUIDE, tasks[1]["completion_condition"])
        self.assertIn(f"{FILE_STEPS_MIN}–{FILE_STEPS_MAX} 步", FILE_GUIDE)
        self.assertIn("Node 结果不能代替真实 Edge 证据", FILE_GUIDE)
        self.assertIn("node:vm 的行为证据不是实际浏览器证据", tasks[1]["completion_condition"])

    def test_no_file_scenario_for_server_or_multipart_website(self):
        for goal in ("网页，通过 HTTP 服务查看设备列表。", "纯静态网页，分离 HTML 和 CSS。"):
            req = build_snapshot("# 页面\n- "+goal,"REQ",1)
            tasks = team_tasks({"requirement":req,"specification":{"open_items":[],"decisions":[]}}, [])
            self.assertIsNone(admit_file_browser(tasks))

    def test_inclusive_step_budget_and_explicit_preflight_failure(self):
        click = {"action":"click", "selector":"button"}
        assertion = {"action":"visible", "selector":"output"}
        with TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertEqual((FILE_STEPS_MIN, FILE_STEPS_MAX), (2, 80))
            scenario = root / FILE_SCENARIO
            scenario.parent.mkdir()
            for count in (2, 80, 1, 81, 139):
                steps = [click] + [assertion] * (count - 1)
                with self.subTest(count=count):
                    scenario.write_text(json.dumps(steps), encoding="utf-8")
                    if count in (2, 80):
                        self.assertEqual(file_steps(scenario), steps)
                    else:
                        progress = []
                        with self.assertRaisesRegex(ValueError, f"有 {count} 步.*最多 80 步.*未启动 Edge.*不能代替"):
                            probe_file(root, root / "evidence", progress.append)
                        self.assertEqual(progress, [])
                        self.assertFalse((root / "evidence").exists())

    def test_scripts_without_click_or_visible_check_are_rejected_before_edge(self):
        for steps in (
            [{"action":"reload"}, {"action":"visible", "selector":"#result"}],
            [{"action":"click", "selector":"button"}, {"action":"hidden", "selector":"#result"}],
        ):
            with self.subTest(steps=steps), TemporaryDirectory() as folder:
                root = Path(folder)
                scenario = root / FILE_SCENARIO
                scenario.parent.mkdir()
                scenario.write_text(json.dumps(steps), encoding="utf-8")
                progress = []
                with self.assertRaisesRegex(ValueError, "缺少点击操作或可见结果断言；未启动 Edge"):
                    probe_file(root, root / "evidence", progress.append)
                self.assertEqual(progress, [])
                self.assertFalse((root / "evidence").exists())

    def test_reject_unknown_or_executable_operations_and_invalid_fields(self):
        malformed = [
            {"action":"evaluate","value":"alert(1)"}, {"action":"download","selector":"a"},
            {"action":"goto","value":"https://example.invalid/"}, {"action":"visible","selector":None},
            {"action":"fill","selector":"input","value":42}, {"action":"reload","url":"file:///other"},
            {"action":"contains","selector":"#status","value":"x","code":"exec"}, [], None,
        ]
        with TemporaryDirectory() as folder:
            scenario = Path(folder) / "manifest.json"
            for item in malformed:
                with self.subTest(item=item):
                    scenario.write_text(json.dumps([{"action":"click","selector":"button"},item]), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        file_steps(scenario)


@unittest.skipUnless(find_spec("playwright"), "requires Playwright and installed Edge")
class RealFileBrowserTest(unittest.TestCase):
    def test_interaction_refresh_and_native_reopen_in_same_profile(self):
        from playwright.sync_api import BrowserType

        # Observe actual launch/close order, not a storage namespace as a proxy
        # for the browser lifetime. Both contexts still use the real browser.
        launch = BrowserType.launch_persistent_context
        lifecycle = []

        def observed_launch(browser, *args, **kwargs):
            profile = Path(kwargs["user_data_dir"]).resolve()
            context = launch(browser, *args, **kwargs)
            lifecycle.append(("start", profile))
            context.on("close", lambda *_: lifecycle.append(("closed", profile)))
            return context

        with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            root = Path(folder)
            (root/"tests").mkdir()
            (root/"index.html").write_text("""<!doctype html><meta charset='utf-8'>
              <input id='loan'><button id='save'>Save</button><output id='record'></output>
              <script>
                const field = document.querySelector('#loan'), record = document.querySelector('#record');
                // Check the navigation and the actual history entry. Chromium
                // can give file: pages a new sessionStorage area on reload.
                const nav = performance.getEntriesByType('navigation')[0].type;
                const session = nav === 'reload' && history.state === 'saved'
                    ? 'same tab' : nav === 'navigate' && history.state === null ? 'new tab' : 'unexpected';
                document.querySelector('#save').onclick = () => {
                  history.replaceState('saved', '');
                  localStorage.setItem('loan', field.value); record.textContent = field.value;
                };
                record.textContent = (localStorage.getItem('loan') || 'empty') + ' / ' + session;
              </script>""", encoding="utf-8")
            steps = [
                {"action":"fill","selector":"#loan","value":"original loan"},
                {"action":"click","selector":"#save"},
                {"action":"contains","selector":"#record","value":"original loan"},
                {"action":"reload"},
                {"action":"contains","selector":"#record","value":"original loan / same tab"},
                {"action":"reopen"},
                {"action":"contains","selector":"#record","value":"original loan / new tab"},
            ]
            (root/FILE_SCENARIO).write_text(json.dumps(steps), encoding="utf-8")
            actual = []
            evidence = root/"verified"
            with patch.object(BrowserType, "launch_persistent_context", observed_launch):
                result = probe_file(root, evidence, actual.append)
            self.assertEqual([state for state, _ in lifecycle], ["start", "closed", "start", "closed"])
            self.assertEqual(len({profile for _, profile in lifecycle}), 1)
            self.assertIn("file://", result)
            self.assertIn("真实重启浏览器", result)
            self.assertEqual(len(json.loads((evidence/"steps.json").read_text(encoding="utf-8"))), 7)
            self.assertEqual((evidence/"last.png").read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
            steps[-1]["value"] = "NONEXISTENT-LOAN"
            (root/FILE_SCENARIO).write_text(json.dumps(steps), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "第 7 步"):
                probe_file(root, root/"failed", actual.append)
            self.assertTrue((root/"failed"/"last.png").is_file())

    def test_network_request_blocks_acceptance(self):
        with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            root = Path(folder)
            (root/"tests").mkdir()
            (root/"index.html").write_text("""<!doctype html><img src='http://127.0.0.1:1/blocked'>
                <button onclick="this.textContent='clicked'">go</button>""", encoding="utf-8")
            steps = [{"action":"click","selector":"button"},{"action":"contains","selector":"button","value":"clicked"}]
            (root/FILE_SCENARIO).write_text(json.dumps(steps), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "额外请求"):
                probe_file(root, root/"blocked", lambda _:None)

    def test_missing_scenario_and_blocked_browser_cannot_pass(self):
        from se_agent.worker import OutputContentError, ValidationEnvironmentError, Worker, evidence
        with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            root = Path(folder)
            (root/"tests").mkdir()
            (root/"index.html").write_text("<!doctype html><button>test</button>", encoding="utf-8")
            with self.assertRaises(FileNotFoundError):
                probe_file(root, root/"missing", lambda _:None)
            steps = [{"action":"click","selector":"button"},{"action":"visible","selector":"button"}]
            (root/FILE_SCENARIO).write_text(json.dumps(steps), encoding="utf-8")
            with patch.dict("os.environ", {"SE_AGENT_BROWSER":"se-agent-nonexistent-channel"}):
                with self.assertRaises(BrowserUnavailable):
                    probe_file(root, root/"unavailable", lambda _:None)
            for status, error in (("failed", OutputContentError), ("blocked", ValidationEnvironmentError)):
                checks = []
                record = evidence("browser", FILE_SCENARIO, status, "negative fixture")
                with self.assertRaises(error):
                    Worker._record_check(record, checks)
                self.assertEqual(checks, [record])
