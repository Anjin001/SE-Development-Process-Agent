"""Project research, safe importing, created assets, hand-off, and cross-provider isolation."""

import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from email.message import Message
import hashlib
import io
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile


from se_agent.codex_runtime import Codex
from se_agent.contracts import InvalidReference
from se_agent.outcome import (
    project_tools,
    public_web as web,
    resource_files,
    source_tools,
    sourcing,
    task_models,
)
from se_agent.store import Store
from se_agent.steward_pipeline import options
from se_agent.studio import activity

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M/wHwAF/gL+XwqVAAAAAElFTkSuQmCC"
)
ORIGIN = "https://files.example.org/assets/"
SETTINGS = dict(
    light=dict(model="gpt-6-luna", effort="low"),
    deep=dict(model="gpt-6.3-astra", effort="max"),
    focus="生成矢量图和处理色彩转换",
)
TASK = dict(id="T1", title="从表格制作图表", completion_condition="图表可读取")


class Response(io.BytesIO):
    def __init__(self, data=b"content", *, status=200, location=None, length=None):
        super().__init__(data)
        self.status, self.length = status, length
        self.headers = Message()
        self.headers["Content-Type"] = "text/plain; charset=UTF-8"
        if location:
            self.headers["Location"] = location

    def getheader(self, key, default=None):
        return self.headers.get(key, default)


class PublicResearch(unittest.TestCase):
    def test_no_local_links_tokens_or_files_even_on_redirect(self):
        for target in (
            "http://example.org",
            "file:///etc/hosts",
            "https://localhost/",
            "https://[::1]/",
            "https://127.0.0.1",
            "https://10.0.0.1",
            "https://192.168.1.7",
            "https://0.0.0.0/",
            "https://[::ffff:7f00:1]/",
            "https://[ff02::1]/",
            "https://test.local",
            "https://a:p@host.example",
            "https://a.test:9000",
            ORIGIN + "?sig=example",
            ORIGIN + "?access%5ftoken=example",
            ORIGIN + "x\nheader",
        ):
            with self.subTest(target=target), self.assertRaises(ValueError):
                web.public_url(target)
        with patch.object(web, "_Pinned") as transport:
            transport.return_value.getresponse.return_value = Response(
                status=302, location="https://127.0.0.1/"
            )
            with self.assertRaises(ValueError):
                web.fetch(ORIGIN)
            self.assertEqual(transport.call_count, 1)
            for query in ("C:\\Users\\name\\private", "token=abc", "example@example.org", "ghp_" + "a" * 20):
                with self.assertRaises(ValueError):
                    web.search(query, "tools")
            self.assertEqual(transport.call_count, 1)

    def test_dns_is_checked_before_connecting_and_pinned(self):
        public = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))
        internal = (*public[:4], ("172.16.1.5", 443))
        import time

        with (
            patch.object(socket, "getaddrinfo", return_value=[public, internal]) as resolve,
            patch.object(socket, "socket") as dial,
        ):
            connection = web._Pinned("public.example", time.monotonic() + 10)
            with self.assertRaises(ValueError):
                connection._dial(None, None, None)
            dial.assert_not_called()
            resolve.return_value = [public]
            connection._dial(None, None, None)
            dial.return_value.connect.assert_called_once_with(public[-1])
            self.assertEqual(resolve.call_count, 2)
            self.assertEqual(connection.host, "public.example")

    def test_fetch_checks_transport_size_encoding_and_budget(self):
        with patch.object(web, "_Pinned") as transport:
            mock = transport.return_value
            mock.getresponse.side_effect = [Response(status=301, location="/final"), Response(b"complete")]
            result = web.fetch(ORIGIN, limit=8)
            self.assertEqual(result.url, "https://files.example.org/final")
            self.assertEqual(result.data, b"complete")
            headers = mock.request.call_args.kwargs["headers"]
            self.assertFalse({"Authorization", "Cookie"} & set(headers))
            for bad in (
                Response(status=403),
                Response(b"large"),
                Response(b"x", length=9),
                Response(b"x", length=2),
                Response(b""),
                Response(status=302, location=ORIGIN),
            ):
                with self.subTest(status=bad.status), self.assertRaises(ValueError):
                    mock.getresponse.side_effect = [bad]
                    web.fetch(ORIGIN, limit=3)
        with self.assertRaises(TimeoutError):
            web.fetch(ORIGIN, deadline=1)

    def test_readable_page_skips_executables_and_bounds_output(self):
        page = web.Page(
            ORIGIN,
            "text/html",
            (
                "<title>文档</title><script>hidden</script><style>a{color:red}</style>"
                '<a href="../help">参考资料</a><a href="http://127.0.0.1/">站内</a>'
                + "术语 " * 1600
                + "图形说明"
            ).encode(),
        )
        part = web.read(page)
        self.assertNotIn("hidden", part["text"])
        self.assertEqual(part["next"], 2800)
        self.assertEqual(part["links"], [dict(title="参考资料", url="https://files.example.org/help")])
        self.assertEqual(web.read(page, find="图形")["text"][-4:], "图形说明")
        with self.assertRaises(ValueError):
            web.read(web.Page(ORIGIN, "image/png", PNG))

    def test_inline_markup_does_not_break_document_lookups(self):
        markup = "<p>See <span>lib.</span><b>read</b>(x)</p><div>中文<em>指令</em></div>"
        page = web.Page(ORIGIN, "text/html", markup.encode())
        self.assertEqual(web.read(page, find="lib.read")["text"], "See lib.read(x) 中文指令")

    def test_real_adapter_shapes_and_cache(self):
        sample = dict(
            title="测试资料",
            snippet="<b>介绍</b>",
            full_name="sample/tools",
            description="转换",
            spdx_id="MIT",
            html_url=ORIGIN,
            license={"spdx_id": "MIT"},
            content="网页说明",
            url=ORIGIN,
            imageinfo=[
                dict(
                    url=ORIGIN + "image.png",
                    descriptionurl=ORIGIN,
                    mime="image/png",
                    size=89,
                    extmetadata=dict(Artist=dict(value="<b>作者</b>"), LicenseShortName=dict(value="CC0")),
                )
            ],
        )
        data = dict(
            items=[sample],
            query=dict(search=[sample], pages=[sample]),
            results=[sample],
            message=dict(items=[dict(title=["Article"], URL=ORIGIN)]),
        )
        with patch.object(
            web, "fetch", return_value=web.Page(ORIGIN, "application/json", json.dumps(data).encode())
        ) as f:
            service = source_tools.Tools(dict(mode="read", search="https://find.example.org/search"))
            for source in ("tools", "media", "zh", "en", "papers", "web"):
                answer, _ = service.research(dict(query="公开检索", source=source), 0)
                self.assertTrue(answer["results"][0]["url"].startswith("https://"))
                if source == "media":
                    self.assertEqual(answer["results"][0]["credit"], "作者")
                    self.assertEqual(answer["results"][0]["license"], "CC0")
                service.research(dict(query="公开检索", source=source), 0)
            self.assertEqual(f.call_count, 6)


def rpc(name, **args):
    if name == "list":
        return dict(id=1, method="tools/list")
    return dict(id=2, method="tools/call", params=dict(name=name, arguments=args))


def exchange(commands, codex=False):
    server = project_tools._config.get()[2]
    args = json.loads(project_tools.codex_flags(2048)[-1].split("=", 1)[1]) if codex else server["args"]
    result = subprocess.run(
        [server["command"], *args],
        text=True,
        encoding="utf8",
        capture_output=True,
        input="".join(json.dumps(c) + "\n" for c in commands),
        timeout=45,
    )
    if result.returncode:
        raise AssertionError(result.stderr)
    return [json.loads(line)["result"] for line in result.stdout.splitlines()]


class ResourceFiles(unittest.TestCase):
    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.home = Path(base.name).resolve()
        self.root = self.home / "workspace"
        self.root.mkdir()
        self.store = Store()
        self.addCleanup(self.store.close)
        self.store.db.execute("CREATE TABLE IF NOT EXISTS steward_jobs(id TEXT PRIMARY KEY,payload TEXT)")
        self.job = dict(
            id="j1",
            stage="develop",
            status="running",
            project_id="p1",
            run_id="r1",
            settings=dict(research_mode="acquire"),
        )
        self.store.db.execute("INSERT INTO steward_jobs VALUES(?,?)", ("j1", json.dumps(self.job)))
        self.file = dict(
            path="illustrations/example.png",
            url=ORIGIN + "pic.png",
            source=ORIGIN,
            license="测试用已授权示例",
            credit="测试作者",
        )

    @contextmanager
    def service(self, *, write, codex, run="r1"):
        with sourcing.session(
            self.store,
            "j1",
            "implement" if write else "plan",
            task="T1" if write else "",
            run=run,
            write=write,
        ) as scope:
            with project_tools.session(
                self.root,
                self.home,
                read_only=codex or not write,
                catalog=True,
                access=scope.access(craft=write),
            ) as collect:
                yield collect

    def test_real_planning_and_authoring_servers_are_different(self):
        (self.root / "local.csv").write_text("x,y\n1,3\n")
        req = rpc("project_resource", path="local.csv", method="从输入计算")
        for codex in (False, True):
            with self.subTest(codex=codex), self.service(write=False, codex=codex):
                menu, denied, command = exchange(
                    [rpc("list"), req, rpc("project_command", argv=["python", "-V"])], codex
                )
                names = {t["name"] for t in menu["tools"]}
                self.assertIn("project_research", names)
                self.assertNotIn("project_resource", names)
                self.assertNotIn("project_command", names)
                self.assertTrue(denied["isError"] and command["isError"])
                self.assertIn("mcp__se_project__project_research", project_tools.flags("ask"))
            with self.service(write=True, codex=codex) as flush:
                menu, registered = exchange([rpc("list"), req], codex)
                self.assertFalse(registered["isError"], registered)
                self.assertIn("project_resource", {t["name"] for t in menu["tools"]})
                self.assertNotIn("image", json.loads(registered["content"][0]["text"]))
                flush()
                self.assertEqual(sourcing.records(self.store, "j1")[0]["path"], "local.csv")
        with self.service(write=False, codex=True):
            (reply,) = exchange([rpc("project_reference", source="resource_history")], True)
            self.assertIn("从输入计算", reply["content"][0]["text"])
        with self.service(write=True, codex=True, run="different"):
            (menu,) = exchange([rpc("list")], True)
            self.assertNotIn("project_resource", {t["name"] for t in menu["tools"]})
        self.assertEqual(sourcing.records(self.store, "other"), [])
        self.assertIsNone(sourcing.current())

    def test_local_tool_discovery_has_a_receipt_without_enabling_network_or_writes(self):
        self.store.db.execute(
            "UPDATE steward_jobs SET payload=? WHERE id='j1'", (json.dumps(dict(self.job, settings={})),)
        )
        with sourcing.session(self.store, "j1", "plan") as scope:
            access = scope.access(catalog=True)
            self.assertEqual(access, dict(mode="local", writer=False))
            with project_tools.session(self.root, self.home, read_only=True, catalog=True, access=access):
                menu, reply = exchange([rpc("list"), rpc("project_discover", commands=["git"])], True)
                names = {r["name"] for r in menu["tools"]}
                self.assertNotIn("project_research", names)
                self.assertNotIn("project_resource", names)
                self.assertFalse(reply["isError"])
        self.assertEqual(sourcing.listing(self.store, self.job, dict(kind="tool"))["counts"]["tool"], 1)

    def test_later_registration_keeps_attribution_only_for_the_same_bytes_and_lineage(self):
        parent = dict(self.job, id="j0")
        self.store.db.execute("INSERT INTO steward_jobs VALUES(?,?)", ("j0", json.dumps(parent)))
        self.store.db.execute(
            "UPDATE steward_jobs SET payload=? WHERE id='j1'",
            (json.dumps(dict(self.job, revision_base_run="first")),),
        )
        for job, item in [
            ("j0", dict(self.file, kind="file", sha256="a" * 64)),
            ("j1", dict(kind="file", path=self.file["path"], sha256="a" * 64, method="加入界面")),
            ("j1", dict(kind="file", path=self.file["path"], sha256="b" * 64)),
        ]:
            source_tools.record(self.home, item)
            sourcing.Scope(self.store, job, "implement", "T1", "r1", True).collect(self.home)
        with patch.object(type(self.store.board), "info", return_value=dict(job="j0")):
            latest, old = sourcing.records(self.store, "j1", limit=2)
            self.assertNotIn("license", latest)
            self.assertEqual(
                (old["license"], old["credit"], old["method"]), (self.file["license"], "测试作者", "加入界面")
            )
            self.store.db.execute(
                "UPDATE steward_jobs SET payload=? WHERE id='j0'",
                (json.dumps(dict(parent, project_id="foreign")),),
            )
            self.assertNotIn("license", sourcing.records(self.store, "j1")[1])

    def test_fetch_requires_permission_source_and_safe_name(self):
        with patch.object(web, "fetch", side_effect=AssertionError("offline")) as fetch:
            for args, mode in (
                (self.file, "local"),
                (self.file, "read"),
                (dict(self.file, license=""), "acquire"),
                (dict(self.file, path="old.exe"), "acquire"),
                (dict(self.file, path=".git/config"), "acquire"),
                (dict(self.file, path="../other.png"), "acquire"),
                (dict(self.file, path="data.py"), "acquire"),
            ):
                with self.subTest(args=args, mode=mode), self.assertRaises(ValueError):
                    resource_files.register(self.root, args, mode=mode)
            fetch.assert_not_called()
        for data in (b"MZnotimage", b"<html>not an image</html>", b"PK\x03\x04", b""):
            with patch.object(web, "fetch", return_value=web.Page(ORIGIN, "image/png", data)):
                with self.assertRaises(ValueError):
                    resource_files.register(self.root, self.file, mode="acquire")
        self.assertFalse((self.root / self.file["path"]).exists())

    def test_import_reuse_thumbnail_and_release_honesty(self):
        service = source_tools.Tools(dict(mode="acquire", writer=True))
        scope = sourcing.Scope(self.store, "j1", "implement", "T1", "r1", True)
        with patch.object(web, "fetch", return_value=web.Page(ORIGIN, "image/png", PNG)) as fetch:
            with self.assertRaises(ValueError):
                service.call("project_resource", dict(self.file, sha256="0" * 64), self.root, self.home, 0)
            self.assertFalse((self.root / self.file["path"]).exists())
            saved = service.call("project_resource", self.file, self.root, self.home, 0)
            self.assertNotIn("image", saved)
            self.assertEqual(saved["sha256"], hashlib.sha256(PNG).hexdigest())
            with self.assertRaises(ValueError):
                service.call("project_resource", self.file, self.root, self.home, 0)
            again = service.call(
                "project_resource", dict(self.file, sha256=saved["sha256"]), self.root, self.home, 0
            )
            self.assertTrue(again["reused"])
            self.assertEqual(fetch.call_count, 2)
        scope.collect(self.home)
        view = sourcing.listing(self.store, self.job, dict(kind="file"))
        self.assertEqual(view["counts"], {"issue": 2, "file": 2})
        seq = view["items"][0]["seq"]
        self.assertTrue(sourcing.preview(self.store, "j1", seq)["image"].startswith("data:image/png;base64,"))
        with self.assertRaises(InvalidReference):
            sourcing.preview(self.store, "other", seq)
        archive = self.home / "source.zip"
        for data, state in ((PNG, "match"), (PNG + b"other", "changed"), (None, "absent")):
            with zipfile.ZipFile(archive, "w") as zf:
                if data:
                    zf.writestr(self.file["path"], data)
            result = sourcing.release(self.store, "j1", archive, "abc")
            if state == "match":
                self.assertEqual(result["files"][0]["credit"], "测试作者")
                self.assertEqual(len(result["files"]), 1)
            else:
                self.assertFalse(result["files"])
                self.assertEqual(result["unmatched"][0]["status"], state)

    def test_local_production_runs_a_real_subprocess_without_public_access(self):
        (self.root / "make.py").write_text(
            "from pathlib import Path\nPath('out.csv').write_text('a,b\\n3,9')\n"
        )
        self.job["settings"]["research_mode"] = "local"
        self.store.db.execute("UPDATE steward_jobs SET payload=? WHERE id='j1'", (json.dumps(self.job),))
        with self.service(write=True, codex=False):
            menu, output, saved, denied = exchange(
                [
                    rpc("list"),
                    rpc("project_command", argv=["python", "make.py"]),
                    rpc("project_resource", path="out.csv", method="python make.py"),
                    rpc("project_research", url=ORIGIN),
                ]
            )
            self.assertNotIn("project_research", {t["name"] for t in menu["tools"]})
            self.assertFalse(output["isError"], output)
            self.assertFalse(saved["isError"], saved)
            self.assertTrue(denied["isError"])
        self.assertEqual((self.root / "out.csv").read_text(), "a,b\n3,9")
        self.assertEqual(sourcing.records(self.store, "j1")[0]["method"], "python make.py")

    def test_newest_first_and_earlier_page(self):
        for i in range(34):
            source_tools.record(self.home, dict(kind="read", url=ORIGIN + str(i), title="文档"))
        sourcing.Scope(self.store, "j1", "plan", "", "", False).collect(self.home)
        first = sourcing.listing(self.store, self.job, {})
        second = sourcing.listing(self.store, self.job, dict(before=first["items"][-1]["seq"]))
        self.assertTrue(first["more"])
        self.assertFalse(second["more"])
        self.assertEqual([r["seq"] for r in first["items"] + second["items"]], list(range(34, 0, -1)))
        self.assertNotIn("secret", str(first))

    def test_event_aliases_for_both_clients(self):
        for name in ("project_discover", "project_research", "project_resource"):
            direct = dict(name="mcp__se_project__" + name, input={"query": "a"})
            item = dict(
                name="mcp_tool_call", input=dict(server="se_project", tool=name, arguments=direct["input"])
            )
            self.assertEqual(activity.describe(direct), activity.describe(item))
            self.assertNotIn("使用项目工具", activity.describe(item))


class ModelAssignment(unittest.TestCase):
    def test_assignment_survives_sorting_and_never_shifts_to_integration(self):
        second = dict(TASK, id="T2", title="导入样本")
        integration = dict(TASK, id="T3", title="合并复验")
        proposal = dict(tasks=[dict(id="chart", model_tier="deep"), dict(id="import", model_tier="light")])
        picked = task_models.capture(proposal, [second, integration, TASK], SETTINGS)
        self.assertEqual({k: v["tier"] for k, v in picked.items()}, {"T1": "deep", "T2": "light"})
        self.assertNotIn("T3", task_models.capture(proposal, [second, integration], SETTINGS))

    def test_model_parameters_are_bound_to_one_invocation_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = Codex(Path(tmp) / "cli.sqlite3", executable=Path(tmp) / "offline")
            client.reasoning_effort = "medium"
            client.model_id = "standard"
            policy = dict(
                provider="codex",
                model_assignments=task_models.capture(
                    dict(tasks=[dict(model_tier="deep", model_reason="涉及色彩转换", model="other")]),
                    [TASK],
                    SETTINGS,
                ),
            )
            row = dict(run_id="r1", settings={"task_models": SETTINGS})
            deep = task_models.select(policy, row, TASK)
            self.assertEqual(deep["source"], "planner")
            self.assertEqual(deep["model"], "gpt-6.3-astra")
            self.assertEqual(task_models.select(policy, row, dict(TASK, title="新的内容"))["tier"], "normal")
            self.assertIsNone(
                task_models.select(dict(policy, switched_executor=dict(authorized=True)), row, TASK)
            )
            self.assertIsNone(task_models.select(dict(policy, provider="codebuddy"), row, TASK))
            custom = dict(T1=dict(run="r1", task=task_models._identity(TASK), tier="light"))
            light = task_models.select(policy, dict(row, task_choices=custom), TASK)
            self.assertEqual(light["source"], "operator")
            from threading import Barrier

            gate = Barrier(2)

            def flags(item):
                with task_models.dispatch(item):
                    gate.wait(timeout=10)
                    args = client._arguments(mode="craft")[0]
                    public = client._arguments(mode="ask")[0]
                    self.assertIn("standard", public)
                    self.assertIn('model_reasoning_effort="medium"', public)
                    return args

            with ThreadPoolExecutor(max_workers=2) as pool:
                a, b = list(pool.map(flags, [deep, light]))
            self.assertIn('model_reasoning_effort="max"', a)
            self.assertIn("gpt-6.3-astra", a)
            self.assertIn('model_reasoning_effort="low"', b)
            self.assertIn("gpt-6-luna", b)
            self.assertIn("standard", client._arguments(mode="craft")[0])
            self.assertEqual(task_models.arguments(), {})

    def test_individual_selection_without_automatic_routing_stays_on_one_task(self):
        policy = dict(provider="codex")
        profile = {"model": "gpt-6.3-astra", "effort": "persistent"}
        choice = dict(task=task_models._identity(TASK), run="r1", tier="custom", **profile)
        row = dict(run_id="r1", settings={}, task_choices={TASK["id"]: choice})
        picked = task_models.select(policy, row, TASK)
        self.assertEqual(picked["source"], "operator")
        self.assertEqual(picked["effort"], "persistent")
        for other in (dict(TASK, id="T2"), dict(TASK, title="另一项工作")):
            self.assertIsNone(task_models.select(policy, row, other))
        self.assertIsNone(task_models.select(policy, dict(row, run_id="r2"), TASK))
        self.assertIsNone(task_models.select(dict(provider="codebuddy"), row, TASK))
        self.assertEqual(task_models.capture(dict(tasks=[dict(model_tier="custom")]), [TASK], SETTINGS), {})
        with tempfile.TemporaryDirectory() as tmp:
            cli = Codex(Path(tmp) / "test.sqlite3", executable=Path(tmp) / "offline")
            cli.model_id = "ordinary"
            cli.reasoning_effort = "medium"
            with task_models.dispatch(picked):
                args = cli._arguments(mode="craft")[0]
                self.assertIn(profile["model"], args)
                self.assertIn('model_reasoning_effort="persistent"', args)
                self.assertIn('model_reasoning_effort="medium"', cli._arguments(mode="ask")[0])
            self.assertIn("ordinary", cli._arguments(mode="craft")[0])

    def test_settings_and_optional_hints_are_checked(self):
        self.assertIsNone(options({})["task_models"])
        self.assertEqual(options(dict(task_models=SETTINGS))["task_models"], SETTINGS)
        with self.assertRaises(InvalidReference):
            options(dict(research_mode="enabled"))
        for part in (dict(model="x --option", effort="low"), dict(model="x", effort="bad")):
            with self.assertRaises(InvalidReference):
                options(dict(task_models=dict(SETTINGS, light=part)))
        self.assertEqual(task_models.capture(dict(tasks=[{"model_tier": "premium"}]), [TASK], SETTINGS), {})
        self.assertEqual(task_models.capture(dict(tasks=[{"model_tier": "deep"}]), [TASK], None), {})
        with self.assertRaises(RuntimeError):
            with task_models.dispatch(dict(tier="deep", **SETTINGS["deep"])):
                raise RuntimeError("interrupted")
        self.assertFalse(task_models.arguments())
