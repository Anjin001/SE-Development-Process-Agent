"""Independent project registries, real isolated subprocesses and a complete two-step workflow."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import test_studio_documents as docs
from se_agent.contracts import InvalidReference, InvalidState
from se_agent.outcome import planning, portal as runs, project_tools, runner, toolchain
from se_agent.studio import documents, portal


def portable(folder):
    exe = shutil.which("findstr.exe" if os.name == "nt" else "grep")
    return Path(shutil.copy2(exe, folder / ("wordscan_v1.5" + (".exe" if os.name == "nt" else ""))))


def project(f, binary, *, milestone="probe"):
    wire = docs.StudioFlow.studio_wire(f)
    old = wire._execute

    def generate(workdir, prompt, on_event, **kwargs):
        if prompt.startswith(documents.OVERVIEW) and "写独立的技术与实施规划" in prompt:
            survey = dict(tools=[dict(command="wordscan", purpose="检查预约回执"), "missing-example"],
                          probe="核对可用工具能否识别预约回执", slice="预约后得到回执")
            reply = "# 技术路线\n用 wordscan 读取回执。\n<!--se-tools " + json.dumps(survey, ensure_ascii=False) + " -->"
        elif prompt.startswith(planning.PLAN_GUIDE):
            reply = json.dumps(dict(tasks=[
                dict(id="risk", title="读取真实预约地址", milestone=milestone),
                dict(id="walk", title="走通预约流程", depends_on=["risk"], milestone="slice")],
                entry="提交预约并确认回执"))
        else:
            return old(workdir, prompt, on_event, **kwargs)
        wire.prompts.append(prompt)
        on_event("cli", dict(type="result", result=reply))
        return reply, None

    def build(tid, root, data):
        if tid == "T1":
            (root / "page.py").write_text("path='/booking'\n")
            return json.dumps(dict(summary="回执可被读取", checks=[
                dict(kind="test", argv=["wordscan", "booking", "page.py"], expect="booking")]))
        if tid == "T2":
            (root / "service.py").write_text("routes={'/booking':'ok'}\n")
            (root / "check-flow").write_text(
                "import page,service\nassert service.routes[page.path]=='ok'\nprint('confirmed')\n")
            return json.dumps(dict(summary="预约后返回确认", checks=[
                dict(kind="entry", argv=["python", "check-flow"], expect="confirmed")]))
    wire._execute = generate
    f.cli.fail = build
    with patch.object(toolchain, "installed", return_value=[str(binary)]):
        job = docs.StudioFlow.start(f)
        ready = f.wait(job, "gate")
    return job, wire, ready


class Tools(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.binary = portable(self.home)
        self.pinned = dict(wordscan=dict(path=str(self.binary), sha=toolchain.file_sha256(self.binary)))

    def test_metadata_never_executes_and_matches_only_relevant_names(self):
        records = [str(self.binary), str(self.home / "other.exe"), str(self.binary)]
        with patch("subprocess.Popen", side_effect=AssertionError("lookup must not run programs")):
            self.assertFalse(toolchain.discover("无关", registry=records))
            item, = toolchain.discover("选用 WordScan 做初筛", registry=records)
            self.assertEqual(item["command"], "wordscan")
            self.assertEqual(len(item["options"]), 1)
            self.assertNotIn(str(self.home), json.dumps(toolchain.brief(dict(programs=[item]))))
        for invalid in ("../run", "x --flag", "powershell.exe", "git", "cmd", "C:/x.exe", None):
            self.assertFalse(toolchain.key(invalid))
        self.assertEqual(toolchain.extract("正文 <!--se-tools {坏} -->"), ("正文", {}))

    def test_scope_recheck_and_version_change(self):
        root = self.home / "branch"
        root.mkdir()
        (root / "sample").write_text("visible\n")
        with toolchain.use(self.pinned):
            result = runner.run_check(root, dict(argv=["wordscan", "visible", "sample"], expect="visible"),
                                      self.home / "out")
            self.assertEqual(result["status"], "passed", result.get("detail"))
            self.assertEqual(result["project_tool"]["sha"], self.pinned["wordscan"]["sha"])
            self.assertEqual(runner.clean_env(root)["SE_TOOL_WORDSCAN"], str(self.binary))
            with toolchain.use({}):
                self.assertNotIn("SE_TOOL_WORDSCAN", runner.clean_env(root))
            self.binary.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                runner.command(root, ["wordscan"])
        self.assertFalse(toolchain.active())

    def test_live_discovery_is_scoped_and_cannot_select_or_run(self):
        lookup = dict(id=1, method="tools/call",
                      params=dict(name="project_discover", arguments=dict(commands=["wordscan", "missing-example"])))

        def read():
            reply = project_tools.respond(lookup, self.home, self.home, None)["result"]
            self.assertNotIn(self.binary.name, reply["content"][0]["text"])
            return [x["source"] for x in json.loads(reply["content"][0]["text"])]

        with patch.object(toolchain, "installed", return_value=[str(self.binary)]), \
                patch("subprocess.Popen", side_effect=AssertionError("不能运行应用")):
            self.assertEqual(read(), ["unselected", "unavailable"])
            self.assertTrue(project_tools.respond(lookup, self.home, self.home, None, read_only=True)["result"]["isError"])
            with toolchain.use(self.pinned):
                self.assertEqual(read(), ["project", "unavailable"])
                self.binary.write_bytes(b"modified")
                self.assertEqual(read(), ["changed", "unavailable"])
            self.assertFalse(toolchain.active())
            with self.assertRaises(ValueError):
                toolchain.lookup(["../admin"])

    def test_checking_standard_launchers_never_binds_or_launches_them(self):
        with patch("subprocess.Popen", side_effect=AssertionError("只查找，不启动")), \
                patch.object(toolchain, "installed", return_value=[]), \
                patch("shutil.which", return_value=str(self.binary)):
            found = toolchain.lookup(["python", "git.exe", "wordscan"])
            self.assertEqual([p["source"] for p in found], ["PATH"] * 3)
            self.assertNotIn(str(self.binary), str(found))
            self.assertFalse(toolchain.key("git"))
            self.assertFalse(toolchain.key("python"))
            self.assertFalse(toolchain.active())

    def test_mcp_worker_receives_the_same_binding(self):
        root = self.home / "project"
        root.mkdir()
        (root / "a.txt").write_text("booking\n")
        with toolchain.use(self.pinned), project_tools.session(root, self.home):
            config, _, server = project_tools._config.get()
            request = dict(jsonrpc="2.0", id=2, method="tools/call",
                           params=dict(name="project_command", arguments=dict(argv=["wordscan", "booking", "a.txt"])))
            reply = subprocess.run([server["command"], *server["args"]], input=json.dumps(request)+"\n",
                                   text=True, encoding="utf8", capture_output=True, timeout=35)
            self.assertEqual(reply.returncode, 0, reply.stderr)
            answer = json.loads(reply.stdout)["result"]
            self.assertFalse(answer.get("isError"), answer)
            self.assertEqual(json.loads(answer["content"][0]["text"])["exit_code"], 0)
        self.assertFalse((config.parent / "bindings.json").exists())

    def test_planner_can_compare_tools_without_permission_to_execute(self):
        root = self.home / "proposal"
        root.mkdir()
        with project_tools.session(root, self.home, read_only=True, catalog=True):
            flags = project_tools.flags("ask")
            self.assertIn("mcp__se_project__project_discover", flags)
            self.assertNotIn("mcp__se_project__project_command", flags)
            args = json.loads(project_tools.codex_flags(2048)[-1].split("=", 1)[1])
            requests = [dict(id=1, method="tools/list"),
                        dict(id=2, method="tools/call", params=dict(name="project_discover",
                                                                 arguments=dict(commands=["absent-example"]))),
                        dict(id=3, method="tools/call", params=dict(name="project_command",
                                                                 arguments=dict(argv=["python", "-V"])))]
            server = project_tools._config.get()[2]
            reply = subprocess.run([server["command"], *args], input="".join(json.dumps(v)+"\n" for v in requests),
                                   text=True, encoding="utf8", capture_output=True, timeout=30)
            self.assertEqual(reply.returncode, 0, reply.stderr)
            menu, query, denial = [json.loads(line)["result"] for line in reply.stdout.splitlines()]
            self.assertEqual([t["name"] for t in menu["tools"]], ["project_discover"])
            self.assertEqual(json.loads(query["content"][0]["text"])[0]["source"], "unavailable")
            self.assertTrue(denial["isError"])

    def test_milestones_follow_the_actual_work_and_leave_unmarked_tasks_free(self):
        tasks = [dict(id=f"T{i}", title=f"独立处理 {i}", depends_on=[], completion_condition="保存") for i in range(5)]
        units = [dict(milestone=m) for m in (
            "复核断点", {"label": " 监听\n与回放 ", "objective": "对照原始输入"}, {}, 123, None,
        )]
        policy = dict(workshop=toolchain.plan({}, dict(tasks=units), tasks))
        self.assertEqual(list(policy["workshop"]["milestones"]), ["T0", "T1"])
        self.assertIn("复核断点", toolchain.prompt(policy, tasks[0], False))
        self.assertIn("监听 与回放", toolchain.prompt(policy, tasks[1], True))
        self.assertIn("对照原始输入", toolchain.prompt(policy, tasks[1], False))
        self.assertIsNone(toolchain.stage(policy, dict(tasks[1], completion_condition="另存")))
        self.assertIsNone(toolchain.stage(policy, dict(tasks[1], depends_on=["T0"])))
        self.assertIsNotNone(toolchain.stage(policy, dict(tasks[1], attempts=[{}])))

    def test_checks_are_not_portable_to_another_tree_or_stale_task(self):
        task = dict(id="T1", title="实际导出")
        policy = dict(workshop=dict(milestones=dict(T1=dict(kind="probe", title=task["title"]))))
        record = dict(status="passed", exit_code=0, tool="workbench", check_id="1", commit_sha="abc", kind="inspect")
        self.assertIsNone(toolchain.receipt(policy, task, "abc", [record], ""))
        record["kind"] = "test"
        self.assertIsNone(toolchain.receipt(policy, task, "other", [record], ""))
        self.assertIsNone(toolchain.receipt(policy, dict(task, title="新任务"), "abc", [record], ""))
        self.assertTrue(toolchain.receipt(policy, task, "abc", [record], ""))


class EndToEnd(unittest.TestCase):
    setUp = docs.StudioFlow.setUp
    close_server = docs.StudioFlow.close_server
    wait = docs.StudioFlow.wait
    wire = docs.StudioFlow.wire

    def test_failed_probe_repairs_in_place_before_the_slice_starts(self):
        job, _, ready = project(self, portable(self.home))
        tool = documents.listing(self.pipeline, job)["workshop"]["programs"][0]
        choice = portal.write(self.server, dict(action="tool_choice", job=job, command="wordscan",
                                                confirmation=ready["confirmation"], id=tool["options"][0]["id"]))
        build, calls = self.cli.fail, []

        def fix(tid, root, data):
            if tid == "T1" and not calls:
                calls.append("incorrect")
                (root / "page.py").write_text("path='/typo'\n")
                return json.dumps(dict(summary="尝试读回预约地址", checks=[
                    dict(kind="test", argv=["wordscan", "booking", "page.py"], expect="booking")]))
            if tid == "T1":
                self.assertIn("typo", (root / "page.py").read_text())
                calls.append("fix")
            if tid == "T2":
                calls.append("slice")
                self.assertNotIn("尝试读回预约地址", str(data["early_results"]))
                self.assertIn("回执可被读取", str(data["early_results"]))
            return build(tid, root, data)

        self.cli.fail = fix
        self.pipeline.chat(job, "确认", "continue", confirmation=choice)
        done = self.wait(job, "completed", seconds=140)
        self.assertEqual(calls, ["incorrect", "fix", "slice"])
        journal = self.store.board.journal(done["run_id"], "T1", limit=150)
        self.assertTrue(any(v["kind"] == "check" and v["body"]["status"] == "failed" for v in journal))

    def test_approved_tool_to_probe_slice_and_release(self):
        binary = portable(self.home)
        job, wire, ready = project(self, binary)
        view = documents.listing(self.pipeline, job)
        self.assertNotIn("se-tools", view["documents"]["technology"]["content"])
        program = view["workshop"]["programs"][0]
        request = dict(action="tool_choice", job=job, command=program["command"], confirmation=ready["confirmation"])
        with self.assertRaises(InvalidReference):
            portal.write(self.server, dict(request, id="unknown"))
        updated = portal.write(self.server, dict(request, id=program["options"][0]["id"]))
        with self.assertRaises(InvalidState):
            self.pipeline.chat(job, "确认", "continue", confirmation=ready["confirmation"])
        self.pipeline.chat(job, "确认", "continue", confirmation=updated)
        done = self.wait(job, "completed", seconds=140)
        release = Path(done["delivery"]["release_directory"])
        archive = json.loads((release / "early-validation.json").read_text("utf8"))
        self.assertEqual([v["kind"] for v in archive["verified"]], ["probe", "slice"])
        self.assertEqual(archive["verified"][0]["checks"][0]["tool"]["command"], "wordscan")
        self.assertNotIn(str(binary), json.dumps(archive))
        self.assertTrue(any("early_results" in p and "回执可被读取" in p for p in wire.prompts))
        overview = runs.overview(self.pipeline, done["project_id"], done["run_id"], "owner")
        self.assertEqual(overview["workshop"]["verified"], archive["verified"])
        self.assertEqual(len(overview["nodes"]), 4)
        self.assertEqual(overview["nodes"][1]["depends_on"], ["T1"])
