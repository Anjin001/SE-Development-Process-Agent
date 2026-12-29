"""The steward can select existing historical checks, not write commands or issue a verdict."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from se_agent.outcome import assertions, closeout, evidence, instructions, regression
from se_agent.outcome.protocol import digest
import test_outcome_continuation as flow
import test_outcome_flow as integration


def test_cmd(name, **kwargs):
    return dict(kind="test", argv=["python", name], **kwargs)


test_cmd.__test__ = False


class Safety(unittest.TestCase):
    def setUp(self):
        self.w = SimpleNamespace(
            policy={"job":"J"}, run="R", stamp="v", tid="T", aid="A", inputs=[], current=None,
            cli=SimpleNamespace(supports_check_selection=True), previous=None, review_feedback=None,
            task=dict(title="检查提交", phase="development"), board=Mock(), guard=Mock(), record=Mock(),
        )
        self.w.board.entries.return_value = []
        self.w.board.get.return_value = {}
        self.requested = test_cmd("active.py")
        self.old = test_cmd("old.py", workspace="shared")
        self.choose = self.enterContext(patch.object(closeout, "_ask"))
        self.choose.return_value = dict(keep=[], reason="保留提交入口", prompt_seq=19)

    def scope(self, checks, *, sha="abcd", failed=(), pending=()):
        return closeout.choose(self.w, checks, [self.requested], failed,
                               [digest(assertions.normalized(c)) for c in pending],
                               [], None, sha, ["demo"], "检查改动")

    def test_requires_real_steward_capability(self):
        self.assertTrue(closeout.delegated(self.w))
        self.w.policy.clear()
        self.assertFalse(closeout.delegated(self.w))
        self.w.policy["job"] = "J"
        self.w.cli.supports_check_selection = False
        self.assertFalse(closeout.delegated(self.w))

    def test_no_new_call_if_only_mandatory(self):
        prep = dict(kind="setup", argv=["prepare"])
        failed = test_cmd("last.py", workspace="shared")
        pending = test_cmd("pending.py")
        all_items = [prep, failed, pending, self.requested]
        self.assertEqual(self.scope(all_items, failed=[failed], pending=[pending]), (all_items, None))
        self.choose.assert_not_called()

    def test_final_selection_explains_the_entry_without_choosing_for_the_steward(self):
        self.w.task["phase"] = "verification"
        self.w.policy["browser"] = True
        desktop = dict(kind="entry", argv=["open"])
        web = dict(kind="browser", path="/home")
        history = [self.old, desktop, web, self.requested]
        self.choose.return_value.update(keep=[2])
        planned, _ = self.scope(history)
        prompt = self.choose.call_args.args[1]
        self.assertIn("browser", prompt["entry_requirement"])
        self.assertEqual(planned, [desktop, self.requested])
        self.assertTrue(closeout.entry_hint(self.w.task, self.w.policy, planned))
        self.choose.return_value.update(keep=[3])
        planned, _ = self.scope(history)
        self.assertEqual(planned, [web, self.requested])
        self.assertFalse(closeout.entry_hint(self.w.task, self.w.policy, planned))
        self.scope(history, failed=[web])
        self.assertNotIn("entry_requirement", self.choose.call_args.args[1])

    def test_browser_only_handoff_and_tool_lookup_explain_the_same_limits(self):
        task = dict(phase="verification")
        policy = dict(browser=True)
        hint = closeout.entry_hint(task, policy)
        for text in (hint, instructions.TOOL_HELP, instructions.OBSERVATION_HELP,
                     instructions.WINDOWS_CHECKS):
            self.assertIn("browser 不支持 network 或 desktop", text)
            self.assertIn("expect_no_external", text)
            self.assertIn("不能证明断网", text)
        self.assertNotIn("expect_no_external", closeout.entry_hint(task, dict(browser=False)))
        self.assertEqual(closeout.entry_hint(task, policy, [{"kind":"browser"}]), "")
        self.assertEqual(closeout.entry_hint(dict(phase="development"), policy), "")

    def test_web_server_is_started_by_the_browser_check_not_a_separate_test(self):
        task = dict(phase="development")
        for references in (True, False):
            guide = instructions.work(task, repairing=True, references=references, browser=True)
            self.assertIn("browser 的 argv", guide)
            self.assertIn("test 不展开 {port}", guide)
            self.assertEqual(1, guide.count("test 不展开 {port}"))
        short = instructions.work(task, repairing=True, references=True, browser=False)
        self.assertNotIn("test 不展开 {port}", short)

    def test_only_final_batches_require_an_entry_and_the_receipt_policy_matches(self):
        rows = [{"kind": k, "commit_sha":"abcd", "exit_code":0, "status":"passed",
                 "check_id": k, "tool":"workbench"} for k in ("entry", "browser", "test")]
        for phase in ("development", "verification"):
            for browser in (False, True):
                for row in rows:
                    with self.subTest(phase=phase, browser=browser, kind=row["kind"]):
                        task, policy = dict(phase=phase), dict(browser=browser)
                        expected = phase == "verification" and (
                            row["kind"] == "test" or (browser and row["kind"] == "entry"))
                        self.assertEqual(bool(closeout.entry_hint(task, policy, [row])), expected)
                        self.assertEqual(bool(evidence.missing_proof(task, policy, [row], "abcd")), expected)
        self.scope([self.old, self.requested])
        self.assertNotIn("entry_requirement", self.choose.call_args.args[1])

    def test_shared_directory_does_not_force_all_preceding_tests(self):
        other = [test_cmd(f"step_{i}.py", workspace="shared") for i in range(35)]
        self.choose.return_value.update(keep=[3])
        selected, note = self.scope([*other, self.requested])
        self.assertEqual(selected, [other[2], self.requested])
        self.assertEqual((note["fixed"], note["omitted"], note["selected"]), (1, 34, [3]))
        rows = regression.rationale(selected, selected, [self.requested], [], [], dict(steward_selection=note))
        self.assertEqual(rows[0]["reason"], "主理人选择复测 · 原清单第 3 项")
        self.choose.assert_called_once()

    def test_compact_check_menu_preserves_arguments_and_previous_evidence(self):
        a, b = (test_cmd(name, workspace="shared") for name in ("a.py", "b.py"))
        log = dict(spec=dict(a, cwd="."), commit_sha="deadbeef", status="passed", tool="workbench")
        menu = closeout._menu([a,b], {2}, [log])
        self.assertEqual(menu["common"]["argv_prefix"], ["python"])
        self.assertEqual(menu["checks"][0], [1, "可选", "a.py", dict(last=["deadbeef", "passed"])])
        self.assertEqual(menu["checks"][1], [2, "必跑", "b.py"])
        self.assertEqual(a["argv"], ["python", "a.py"])

    def test_changed_decision_changes_execution_not_order(self):
        steps = [self.old, self.requested, test_cmd("extra.py")]
        self.choose.return_value.update(keep=[3, 1])
        self.assertEqual(self.scope(steps)[0], steps)
        self.choose.return_value.update(keep=[])
        self.assertEqual(self.scope(steps)[0], [self.requested])

    def test_previous_failure_setup_pending_and_named_outputs_always_stay(self):
        prep = dict(kind="setup", argv=["install"])
        failed = test_cmd("bad.py")
        pending = test_cmd("remaining.py")
        primary = test_cmd("compiler", produces=["app"])
        producer = test_cmd("app", produces=["active.py"])
        commands = [prep, self.old, primary, producer, self.requested, failed, pending]
        selected, note = self.scope(commands, failed=[failed], pending=[pending])
        self.assertEqual(selected, [prep, primary, producer, self.requested, failed, pending])
        self.assertEqual(note["omitted"], 1)

    def test_picking_linked_consumer_keeps_siblings(self):
        a = dict(kind="browser", path="one", workspace="linked:0123456789abcdef")
        b = dict(a, path="two")
        self.choose.return_value.update(keep=[3])
        selected, note = self.scope([a, self.old, b, self.requested])
        self.assertEqual(selected, [a, b, self.requested])
        self.assertEqual(note["dependencies"], [1])

    def test_focused_repair_excludes_stale_setup_and_unfinished_writer(self):
        old = dict(kind="setup", argv=["build-all"])
        restored = test_cmd("restore", produces=["dist/result.dat"], workspace="shared")
        stale = test_cmd("rebuild", produces=["dist/result.dat"])
        failed = test_cmd("open", package="dist/result.dat", workspace="shared")
        extra = test_cmd("other", produces=["path"])
        must = test_cmd("path")
        checks = [old, stale, extra, restored, failed, must, self.old]
        unrun = [digest(assertions.normalized(c)) for c in [old, stale, self.old]]
        focus = dict(select_history=True)
        selected, note = closeout.choose(self.w, checks, [restored, must], [failed], unrun, [], focus,
                                         "sha", [], "同一版本原件")
        self.assertEqual(selected, [extra, restored, failed, must])
        self.assertEqual(note["omitted"], 3)
        self.assertEqual(self.choose.call_args.args[1]["checks"][1][1], "旧批未执行")
        self.choose.return_value.update(keep=[1, 7])
        chosen, _ = closeout.choose(self.w, checks, [restored, must], [failed], unrun, [], focus, "sha", [], "")
        self.assertEqual(chosen, [old, extra, restored, failed, must, self.old])

    def test_producer_after_consumer_cannot_displace_prerequisite(self):
        first = test_cmd("prepare", produces=["active.py"])
        last = test_cmd("update", produces=["active.py"])
        self.assertEqual(closeout._dependencies([first, self.requested, last], {2, 3}, prefer_current=True),
                         {1, 2, 3})

    def test_bound_scope_reused_only_without_new_input(self):
        args = [self.old, self.requested]
        self.scope(args)
        self.w.board.get.return_value = self.w.record.call_args.kwargs
        self.scope(args)
        self.choose.assert_called_once()
        self.scope(args, sha="changed")
        self.assertEqual(self.choose.call_count, 2)
        self.w.board.entries.return_value = [{"request_id":"other"}]
        self.scope(args)
        self.assertEqual(self.choose.call_count, 3)

    def test_protocol_rejects_unknown_rows_commands_and_blank_reason(self):
        for item in ([-1], [0], [True], ["1"], [3], [{"cmd":"x"}], None, "yes"):
            with self.assertRaises(ValueError):
                closeout._answer(dict(keep=item, reason="why"), 2)
        with self.assertRaises(ValueError):
            closeout._answer(dict(keep=[1], reason=" "), 2)
        with self.assertRaises(ValueError):
            closeout._answer(dict(keep=[1], reason="ok", argv=["run"]), 2)
        self.assertEqual(closeout._answer('{"keep":"all","reason":"双向影响"}', 2), ([1,2],"双向影响"))


class Resume(unittest.TestCase):
    def test_missing_entry_is_corrected_before_running_new_or_scoped_batches(self):
        case = integration.RealFlow()
        self.addCleanup(case.doCleanups)
        case.setUp()
        cli = case.cli
        cli.supports_check_selection = True
        original = cli.run
        writes = []
        reviews = []

        def incomplete(tid, root, request):
            if tid != "T4":
                return
            writes.append(request["action"])
            if len(writes) in (1, 3):
                # First, no entry exists. After the first review, a usable
                # historical entry exists but the steward forgets to select it.
                return dict(summary="只列普通检查", checks=[test_cmd("unnecessary.py")])
            if len(writes) == 4:
                with (root / "accept").open("a") as file:
                    file.write("\nassert Path('sample.txt').read_text() == 'booked'\n")
                return dict(summary="补回入口并核对读回结果", checks=[
                    dict(kind="entry", argv=["python", "accept"], expect="booked", produces=["sample.txt"])])

        def respond(prompt, *args, **kwargs):
            if prompt.startswith("你是本项目主理人。请决定本批"):
                return json.dumps(dict(keep=[], reason="保留本次提交的检查"))
            request = integration.task_request(prompt)
            if request.get("task", {}).get("id") == "T4" and request["action"] == "review":
                reviews.append(request)
                if len(reviews) == 1:
                    return "不通过。请在用户入口补充读回核对。"
            return original(prompt, *args, **kwargs)

        cli.fail = incomplete
        with patch.object(cli, "run", respond):
            job = case.wait(case.begin(), "completed")
        rows = case.store.board.journal(job["run_id"], "T4", limit=100)
        reasons = [r["body"]["problem"] for r in rows if r["kind"] == "diagnosis"]
        self.assertTrue(any("历史清单中均无" in text for text in reasons))
        self.assertTrue(any("复测清单缺少" in text for text in reasons))
        self.assertEqual(len(reviews), 2)
        checks = [r["body"] for r in rows if r["kind"] == "check"]
        self.assertNotIn("unnecessary.py", str(checks))
        self.assertEqual([row["kind"] for row in checks if row["status"] == "passed"], ["entry", "entry"])

    def test_real_workbench_consults_once_for_history_and_reviews_after_resume(self):
        case = flow.ResumeCandidate()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.pause()
        store = case.f.store
        closeout.authorize(store, case.pid, case.run_id, case.key, request="只验预约", scope="验证提交和查询",
                           task_scopes={"T3":"预约页单独核对", "T4":"汇总页单独核对"})
        cli = case.f.cli
        cli.supports_check_selection = True
        cli.supports_references = True
        original = cli.run
        plans = []

        def respond(prompt, *args, **kwargs):
            if prompt.startswith("你是本项目主理人。请决定本批"):
                self.assertEqual(kwargs["mode"], "ask")
                data = json.loads(prompt.splitlines()[-1])
                plans.append((data["task"], data["commit"]))
                self.assertEqual("预约页单独核对" in prompt, data["task"] == "T3")
                self.assertEqual("汇总页单独核对" in prompt, data["task"] == "T4")
                self.assertTrue(any(row[1]=="可选" for row in data["checks"]))
                return json.dumps({"keep": [], "reason": "本次只影响预约入口，服务已在前序核对"})
            return original(prompt, *args, **kwargs)

        with patch.object(cli, "run", respond):
            case.resume()
        self.assertTrue(plans)
        self.assertIn("T3", {t for t,c in plans})
        self.assertEqual(len(plans),len(set(plans)))
        events = store.board.journal(case.run_id, "T3", limit=250)
        batches = [x["body"] for x in events if x["kind"]=="check_plan" and x["body"].get("steward_selection")]
        self.assertGreater(batches[-1]["archived"], 0)
        self.assertIn("主理人安排复测", batches[-1]["summary"])


@unittest.skipUnless(shutil.which("node"), "Node.js is required for the dialogue renderer")
class Dialogue(unittest.TestCase):
    def test_steward_decision_visible_when_resuming_without_a_second_repair(self):
        js = Path(__file__).resolve().parents[1] / "prototypes/studio/dialogue.js"
        harness = r"""
const fs=require("fs"), vm=require("vm"), assert=require("assert/strict");
const esc=s=>String(s).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;");
const Studio={state:{}, actions:{}, esc, icon:()=>"", button:()=>"", ib:()=>"", num:String,
  date:String, label:String, markdown:s=>({html:esc(s)}), pretty:s=>typeof s==="string"?s:JSON.stringify(s)};
vm.runInNewContext(fs.readFileSync(process.argv[1],"utf8"), {Studio});
const event=(seq,kind,body)=>({seq,kind,body,node:"T",attempt:"T.2"});
const selection={fixed:1, omitted:3, selected:[3], dependencies:[], labels:["run <sample>"], reason:"需要启动验证"};
const steps=[
  event(5,"prompt",{action:"check_scope",text:"请安排补测"}),
  event(6,"reply",{action:"check_scope",text:JSON.stringify({keep:[3],reason:selection.reason})}),
  event(7,"check_plan",{planned:2,steward_selection:selection}),
  event(8,"check",{status:"passed"}),event(9,"check",{status:"passed"})
];
for (const prefix of [[],[event(2,"prompt",{action:"repair",text:"修复"}),event(3,"reply",{action:"repair",text:"已修"})]]){
  const html=Studio.dialogue([...prefix,...steps],"check",true);
  assert.equal(html.split("<b>2 / 2 通过</b>").length-1,1,html.slice(0,260));
  for (const phrase of ["主理人选择复测","主理人另选 1 项","历史留档 3 项","需要启动验证","run &lt;sample&gt;"])
    assert.ok(html.includes(phrase),phrase);
  assert.ok(!html.includes("run <sample>"));
}
"""
        out = subprocess.run([shutil.which("node"), "-e", harness, str(js)], capture_output=True,
                             encoding="utf8", timeout=15)
        self.assertEqual(out.returncode, 0, out.stderr)
