"""Agent-authored browser scenarios executed against a disposable copy of the merged tree."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from http.client import HTTPConnection

from .windows_build_env import build_process_env

SCENARIO = "tests/browser.json"
GUIDE = """工作台在合并后的临时快照启动 python -m app.main，自动打开本机 Edge 首页。
请依据真实界面编写 tests/browser.json，格式为 JSON 数组，每步一个对象 {"action":"click","selector":"CSS"}。
可用 click、fill、check、uncheck、select（按 option value）、visible、contains、download、reload。
除 reload 外都要 selector，fill/select/contains 另需字符串 value。download 是直接点击下载按钮并等待文件。
实际填写、生成、验证预览内容、下载与历史回看等需求，检查真实页面变化。不要伪造执行结果。
浏览器由工作台执行，无需自己安装、启动或模拟。"""


def browser_tasks(tasks, goal):
    from .team_plan import _repair_outputs
    for task in tasks:
        phase = task["phase"]
        if phase == "planning":
            task["outputs"] = task["outputs"][:2]
            task["write_paths"] = [o["path"] for o in task["outputs"]]
            task["completion_condition"] = ("只写交互边界、模块间输入输出样例和验收目标，不限定实现。"
                                            "保留此前交付的功能。本轮要求：" + (goal or "") +
                                            "。并行工作包：" + "；".join(t["title"] for t in tasks if t["phase"]=="development"))
        if phase == "verification":
            _repair_outputs(task,[SCENARIO],{t["id"]:t for t in tasks})
            task["completion_condition"] += GUIDE
        if phase in ("integration","verification"):
            task["completion_condition"] += "。本轮验收：" + (goal or "")
    return tasks


def port_number():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        return sock.getsockname()[1]


def probe(root, output, progress):
    from playwright.sync_api import sync_playwright
    steps = json.loads((root / SCENARIO).read_text(encoding="utf-8-sig"))
    if not isinstance(steps,list) or not 2 <= len(steps) <= 80:
        raise ValueError("请按提示提供浏览器操作数组")
    output.mkdir(parents=True,exist_ok=True)
    port = port_number()
    origin = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="se-browser-") as folder, tempfile.TemporaryFile() as log:
        snapshot = Path(folder)/"app-snapshot"
        shutil.copytree(root,snapshot,ignore=shutil.ignore_patterns(".git",".se_agent_worktrees","node_modules","__pycache__",".venv"))
        server = subprocess.Popen([sys.executable,"-B","-m","app.main"],cwd=snapshot,
            env={**build_process_env(),"HOST":"127.0.0.1","PORT":str(port)},stdout=log,stderr=log)
        try:
            for _ in range(80):
                if server.poll() is not None:
                    log.seek(0)
                    raise RuntimeError("服务退出 "+log.read().decode(errors="replace")[-800:])
                client = HTTPConnection("127.0.0.1",port,timeout=1)
                try:
                    client.request("GET","/health")
                    if client.getresponse().status // 100 == 2:
                        break
                except OSError:
                    pass
                finally:
                    client.close()
                time.sleep(.15)
            else:
                raise RuntimeError("服务未就绪")
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel=os.getenv("SE_AGENT_BROWSER","msedge"),headless=True)
                try:
                    return interact(browser,origin,steps,output,progress)
                finally:
                    browser.close()
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


def interact(browser,origin,steps,output,progress):
    ctx = browser.new_context(accept_downloads=True,service_workers="block")
    ctx.route("**/*",lambda route: route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
    page=ctx.new_page()
    page.set_default_timeout(10000)
    errors, trace = [], []
    page.on("pageerror",lambda e:errors.append(str(e)))
    names={"click":"点击","fill":"填写","select":"选择","check":"勾选","uncheck":"取消勾选",
           "visible":"检查可见","contains":"核对内容","download":"下载","reload":"刷新"}
    page.goto(origin+"/")
    try:
        for i,step in enumerate(steps,1):
            action=step["action"]
            label=f"{i}. {names[action]} {step.get('selector','')} {step.get('value','')}"
            progress("浏览器实测 "+label)
            if action=="reload":
                page.reload()
            else:
                loc=page.locator(step["selector"])
                if action=="download":
                    with page.expect_download(timeout=20000) as event:
                        loc.click()
                    file=output/f"download-{i}.bin"
                    event.value.save_as(file)
                    if not file.stat().st_size:
                        raise ValueError("下载为空")
                    if event.value.suggested_filename.lower().endswith(".pdf"):
                        from pypdf import PdfReader
                        count=len(PdfReader(file).pages)
                        if not count:
                            raise ValueError("PDF 无页面")
                        file.replace(file.with_suffix(".pdf"))
                        label+=f" · PDF {count} 页"
                    page.screenshot(path=output/f"step-{i}.png",full_page=True)
                elif action=="contains":
                    from playwright.sync_api import expect
                    expect(loc).to_be_visible()
                    expect(loc).to_contain_text(step["value"])
                elif action=="visible":
                    loc.wait_for(state="visible")
                elif action in ("fill","select"):
                    (loc.fill if action=="fill" else loc.select_option)(step["value"])
                else:
                    getattr(loc,action)()
            trace.append(label)
            if errors:
                raise ValueError(errors[0])
        actions={step["action"] for step in steps}
        if not actions.intersection({"click","download"}) or not actions.intersection({"visible","contains"}):
            raise ValueError("缺少用户操作或可见结果检查")
        return "\n".join(trace)
    except Exception as exc:
        raise RuntimeError(f"浏览器第 {i} 步 {str(step)[:180]} 失败：{str(exc)[:600]}。实际界面："+page.locator("body").inner_text()[:400]) from exc
    finally:
        page.screenshot(path=output/"last.png",full_page=True)
        (output/"steps.json").write_text(json.dumps(trace,ensure_ascii=False),encoding="utf8")
        ctx.close()
