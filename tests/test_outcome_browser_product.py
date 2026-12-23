"""Offline branch authors. The workbench runs the actual web server, browser and acceptance evidence."""

import csv
import io
import json
import os
import unittest
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

from se_agent.outcome.planning import PLAN_GUIDE

try:
    from . import test_outcome_flow as flow
except ImportError:
    import test_outcome_flow as flow

BRIEF = """制作本地设备预约页。选择设备和时段后提交，刷新可见预约。
相同设备与时段不能重复预约。可以导出一份只包含成功记录的 CSV，保留中文设备名和时段。"""

RECORDS = """import sqlite3
from contextlib import closing

def reserve(unit,slot,path):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('create table if not exists slots(unit text, slot text, primary key(unit,slot))')
        return bool(db.execute('insert or ignore into slots values (?,?)',(unit,slot)).rowcount)

def saved(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('create table if not exists slots(unit text, slot text, primary key(unit,slot))')
        return db.execute('select unit,slot from slots order by unit,slot').fetchall()
"""

PAGE = """<!doctype html><html lang="zh">
<meta charset="utf-8"><title>设备预约</title>
<h1>设备预约</h1>
<select id="device"><option>显微镜</option><option>分析仪</option></select>
<input id="slot"><button id="submit">预约</button>
<output id="feedback"></output><p id="current"></p>
<a href="/download">保存记录</a>
<script>
const q = s => document.querySelector(s);
async function refresh(){q('#current').innerText=await (await fetch('/records')).text()}
q('#submit').onclick=async()=>{
 const response=await fetch('/book',{method:'POST',body:JSON.stringify([q('#device').value,q('#slot').value])});
 q('#feedback').textContent=await response.text();
 await refresh();
};
refresh();
</script></html>"""

EXPORT = """import io, csv
from ledger import saved
def export(path):
    buf=io.StringIO()
    writer=csv.writer(buf)
    writer.writerow(['设备','时段'])
    writer.writerows(saved(path))
    return buf.getvalue()
"""

HTTP = """from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
import json,os
from ledger import reserve,saved
db='reservations.db'

class Handler(BaseHTTPRequestHandler):
    def reply(self,text,kind='text/plain'):
        raw=text.encode()
        self.send_response(200)
        self.send_header('Content-Type',kind+'; charset=utf-8')
        self.send_header('Content-Length',str(len(raw)))
        if kind=='text/csv':
            self.send_header('Content-Disposition','attachment; filename="results.csv"')
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path=='/':
            return self.reply(Path('screen.htm').read_text('utf8'),'text/html')
        if self.path=='/records':
            return self.reply(json.dumps(saved(db),ensure_ascii=False))
        if self.path=='/download':
            from export import export
            return self.reply(export(db),'text/csv')
        self.send_error(404)

    def do_POST(self):
        if self.path!='/book':
            return self.send_error(404)
        unit,slot=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.reply('已预约' if reserve(unit,slot,db) else '时段已被占用')
if __name__=='__main__':
    ThreadingHTTPServer(('127.0.0.1',int(os.environ['PORT'])),Handler).serve_forever()
"""

WEB = dict(
    kind="browser",
    argv=["python", "server.py"],
    steps=[
        dict(action="select", selector="#device", value="分析仪"),
        dict(action="fill", selector="#slot", value="09:15"),
        dict(action="click", selector="#submit"),
        dict(action="contains", selector="#feedback", value="已预约"),
        dict(action="click", selector="#submit"),
        dict(action="contains", selector="#feedback", value="时段已被占用"),
        dict(action="reload"),
        dict(action="contains", selector="#current", value="分析仪"),
        dict(action="contains", selector="#current", value="09:15"),
        dict(action="download", selector="a", save_as="预约记录.csv"),
    ],
)


@unittest.skipUnless(os.getenv("SE_AGENT_CLI_UI_TEST"), "requires Playwright and a local browser")
class BrowserProduct(unittest.TestCase):
    def test_http_sqlite_and_chinese_download_survive_merge_and_packaging(self):
        fixture = flow.RealFlow()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        team, pipeline = fixture.cli, fixture.pipeline
        original = team.run
        reviewed = []

        def run(prompt, workdir=None, mode="ask", **kwargs):
            if prompt.startswith(PLAN_GUIDE):
                return dict(
                    tasks=[
                        dict(id="store", title="保存预约并阻止重复提交"),
                        dict(id="ui", title="预约表单和反馈"),
                        dict(id="api", title="接收预约并提供当前记录", depends_on=["store"]),
                        dict(id="export", title="导出预约记录", depends_on=["store"]),
                    ],
                    browser=True,
                    entry="从浏览器预约、刷新、核对拒绝重复和中文导出",
                )
            # Route the fixture by the work request. A prose edit to the guide
            # must never silently swap this web app for RealFlow's sample.
            try:
                payload = json.loads(prompt.splitlines()[-1])
            except ValueError:
                payload = None
            if not isinstance(payload, dict) or payload.get("action") not in ("implement", "repair", "review"):
                return original(prompt, workdir=workdir, mode=mode, **kwargs)
            tid = payload["task"]["id"]
            folder = Path(workdir)
            if payload["action"] == "review":
                reviewed.append(payload)
                return "OK"
            team.roots[tid] = folder
            if tid in ("T1", "T2"):
                team.barrier.wait()

            def output(name, src):
                (folder / name).write_text(src, encoding="utf-8")

            def verify(name, src, summary):
                output(name, src)
                return dict(summary=summary, checks=[["python", name]])

            if tid == "T1":
                output("ledger.py", RECORDS)
                return verify(
                    "store_check",
                    "from ledger import reserve,saved\np='check.db'\n"
                    "assert reserve('A','10',p)\nassert not reserve('A','10',p)\nassert saved(p)==[('A','10')]\n",
                    "同一设备与时段只写入一次",
                )
            if tid == "T2":
                output("screen.htm", PAGE)
                return verify(
                    "page_check",
                    "from pathlib import Path\ns=Path('screen.htm').read_text('utf8')\n"
                    "assert all(i in s for i in ['显微镜','分析仪','/book','/download','/records'])\n",
                    "可输入时段并查看结果",
                )
            if tid == "T3":
                output("server.py", HTTP)
                return verify(
                    "api_check", "import server\nassert hasattr(server.Handler,'do_POST')\n", "接受预约与查询"
                )
            if tid == "T4":
                output("export.py", EXPORT)
                # A deliberately wrong assertion counted a header as an extra reservation.
                first = payload["action"] == "implement"
                response = verify(
                    "csv_check",
                    "from export import export\nfrom ledger import reserve\n"
                    "assert reserve('A','9','csv.db')\nlines=export('csv.db').splitlines()\n"
                    + (
                        "assert len(lines)==1, 'unexpected header'\n"
                        if first
                        else "assert lines==['设备,时段','A,9']\n"
                    ),
                    "按设备及时段导出中文 CSV",
                )
                # Omit the explanation on the first edit. The same candidate
                # should be retained and sent back for an explanation.
                if not first and "test_change" in json.dumps(payload["recent"]):
                    response["test_change"] = (
                        "CSV 的第一行是列名。分别核对列名和唯一的成功记录，不能把标题行当作重复预约。"
                    )
                return response
            if tid == "T5":
                return verify(
                    "joint_check",
                    "from pathlib import Path\nimport server,export\nassert Path('screen.htm').exists()\n"
                    "assert server.reserve('仪器','10','merged.db')\nassert '仪器,10' in export.export('merged.db')\n",
                    "联调服务和数据导出",
                )
            return dict(summary="从网页提交、拒绝重复、刷新并下载", checks=[WEB])

        team.run = run
        job = pipeline.start(
            BRIEF,
            dict(
                engine="outcome",
                goal_only=True,
                gates=["spec"],
                parallel=3,
                delivery_directory=str(fixture.home / "release"),
            ),
        )
        key = job["id"]
        gate = fixture.wait(key, "gate")
        self.assertEqual("spec", gate["gate"])
        pipeline.chat(key, "确认方案", "continue", confirmation=gate["confirmation"])
        result = fixture.wait(key, "completed", seconds=145)
        self.assertEqual(6, len(set(team.roots.values())))
        self.assertEqual(6, len(reviewed))
        self.assertIn("列名", next(r["changed_tests"] for r in reviewed if r["task"]["id"] == "T4"))
        records = fixture.store.board.journal(result["run_id"], "T4")
        self.assertTrue(
            any(r["kind"] == "diagnosis" and "test_change" in r["body"]["problem"] for r in records)
        )
        edit = next(r["body"] for r in records if r["kind"] == "test_change")
        self.assertEqual(["csv_check"], edit["files"])
        self.assertTrue(edit["previous"])
        self.assertTrue(edit["replacement"])
        self.assertTrue(any(r["kind"] == "check" and r["body"]["status"] == "failed" for r in records))
        data = result["delivery"]
        dest = Path(data["release_directory"])
        products = {v: dest / k for k, v in data["products"].items()}
        self.assertGreater(products["screen.png"].stat().st_size, 1000)
        rows = list(csv.reader(io.StringIO(products["预约记录.csv"].read_text("utf-8"))))
        self.assertEqual([["设备", "时段"], ["分析仪", "09:15"]], rows)
        fixture.http()
        url = (
            f"http://127.0.0.1:{fixture.server.server_port}/workspace/projects/{result['project_id']}"
            f"/releases/{data['release_id']}/files/{products['预约记录.csv'].name}"
        )
        with urlopen(url, timeout=7) as download:
            self.assertEqual("预约记录.csv", download.headers.get_filename())
            self.assertEqual(products["预约记录.csv"].read_bytes(), download.read())
        with ZipFile(dest / "source.zip") as archive:
            self.assertTrue(
                {"server.py", "screen.htm", "ledger.py", "export.py"}.issubset(archive.namelist())
            )
            self.assertFalse(any(name.endswith(".db") for name in archive.namelist()))
