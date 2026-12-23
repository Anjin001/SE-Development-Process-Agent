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
FILE_SCENARIO = "tests/file-browser.json"
FILE_STEPS_MIN = 2
FILE_STEPS_MAX = 80
FILE_MAX_BYTES = 64 * 1024
FILE_EDGE_SCOPE = (
    "Edge 保留主要用户路径和关键可见断言；若要求刷新或重开持久化，必须核对原记录及其状态。"
    "在 tests/site.test.mjs 中补充重复输入组合、纯逻辑边界和存储故障注入，Node 结果不能代替真实 Edge 证据。"
    "若必须实测的用户路径无法在预算内覆盖，请报告缺口，不要删除必要断言或声称通过。"
)
FILE_GUIDE = f"""真实浏览器验收由工作台执行：先验收 node:test，再用本机 Edge 打开候选交付树的 index.html（file://、断网、无服务器），保存实际步骤与截图。
请写 {FILE_SCENARIO}：一个 {FILE_STEPS_MIN}–{FILE_STEPS_MAX} 步的 JSON 数组（含端点），文件不超过 {FILE_MAX_BYTES // 1024} KiB。每个用户操作和每个断言分别计一步，写完先核对总步数。
至少包含一次点击（含原生确认）和一次 visible 或 contains 可见结果断言。支持 click、fill、check、uncheck、select、visible、contains、hidden、reload、reopen、click_accept_dialog、click_dismiss_dialog；fill/select/contains 需字符串 value；reload、reopen 不填 selector。
reopen 实际退出并以同一临时浏览器资料和同一路径重新打开页面。
{FILE_EDGE_SCOPE}
只写场景和 Node 测试，不安装浏览器、不提交截图或浏览器配置，不把计划当已运行证据。"""
GUIDE = """工作台在合并后的临时快照启动 python -m app.main，自动打开本机 Edge 首页。
请依据真实界面编写 tests/browser.json，格式为 JSON 数组，每步一个对象 {"action":"click","selector":"CSS"}。
可用 click、fill、check、uncheck、select（按 option value）、visible、contains、download、reload。
除 reload 外都要 selector，fill/select/contains 另需字符串 value。download 是直接点击下载按钮并等待文件。
实际填写、生成、验证预览内容、下载与历史回看等需求，检查真实页面变化。不要伪造执行结果。
浏览器由工作台执行，无需自己安装、启动或模拟。"""


DYNAMIC_GUIDE = """独立验收时，工作台在临时副本启动服务，用 Edge 实跑 tests/browser.json。
格式为 {"module":"实际可导入的 Python 服务模块名（无 .py）","steps":[{"action":"visible","selector":"CSS"}]}。
服务按 python -m 模块启动，读取 PORT 环境变量并在本机回环地址提供首页。步骤共 2 至 80 个，
可用 click、fill、check、uncheck、select（按 option value）、visible、hidden、contains、reload。
除 reload 外都要 selector，fill/select/contains 还需 value 字符串，日期可填 {{tomorrow}}。
必须进行真实交互并核对结果，服务重启持久性另用正式入口的集成测试核对。不要生成运行记录冒充实测。"""


def admit_file_browser(tasks):
    """Attach an independent file:// check to the existing static verifier."""
    from .team_plan import _repair_outputs

    owners = [t for t in tasks if t["phase"] == "development" and "index.html" in t["write_paths"]]
    if len(owners) != 1:
        return None
    verifiers = [t for t in tasks if t["phase"] == "verification" and owners[0]["id"] in t["depends_on"]
                 and "tests/site.test.mjs" in t["write_paths"]]
    if len(verifiers) != 1:
        return None
    verifier = verifiers[0]
    _repair_outputs(verifier, [FILE_SCENARIO], {t["id"]:t for t in tasks})
    verifier["completion_condition"] += "\n" + FILE_GUIDE
    return verifier["id"]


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
    module, readiness = "app.main", "/health"
    if isinstance(steps,dict):
        module, readiness = steps.get("module"), "/"
        if not isinstance(module,str) or not all(s.isidentifier() for s in module.split(".")):
            raise ValueError("请声明可导入的 Python 服务模块")
        entry = root.joinpath(*module.split(".")).with_suffix(".py")
        if not entry.is_file() or entry.resolve()!=entry.absolute():
            raise ValueError("服务模块不在本次提交中")
        steps = steps.get("steps")
    if not isinstance(steps,list) or not 2 <= len(steps) <= 80:
        raise ValueError("请按提示提供浏览器操作数组")
    output.mkdir(parents=True,exist_ok=True)
    port = port_number()
    origin = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="se-browser-") as folder, tempfile.TemporaryFile() as log:
        snapshot = Path(folder)/"app-snapshot"
        shutil.copytree(root,snapshot,ignore=shutil.ignore_patterns(".git",".se_agent_worktrees","node_modules","__pycache__",".venv"))
        server = subprocess.Popen([sys.executable,"-B","-m",module],cwd=snapshot,
            env={**build_process_env(),"HOST":"127.0.0.1","PORT":str(port)},stdout=log,stderr=log)
        try:
            for _ in range(80):
                if server.poll() is not None:
                    log.seek(0)
                    raise RuntimeError("服务退出 "+log.read().decode(errors="replace")[-800:])
                client = HTTPConnection("127.0.0.1",port,timeout=1)
                try:
                    client.request("GET",readiness)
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


class BrowserUnavailable(RuntimeError):
    """Playwright or the configured browser is not usable on this host."""


def file_steps(scenario):
    size = scenario.stat().st_size
    if size > FILE_MAX_BYTES:
        raise ValueError(f"{FILE_SCENARIO} 有 {size} 字节，上限 {FILE_MAX_BYTES // 1024} KiB；"
                         "未启动 Edge。" + FILE_EDGE_SCOPE)
    try:
        steps = json.loads(scenario.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"{FILE_SCENARIO} 必须是 UTF-8 JSON 数组；未启动 Edge。") from exc
    if not isinstance(steps, list):
        raise ValueError(f"{FILE_SCENARIO} 必须是 {FILE_STEPS_MIN}–{FILE_STEPS_MAX} 步的操作数组；未启动 Edge。")
    if not FILE_STEPS_MIN <= len(steps) <= FILE_STEPS_MAX:
        raise ValueError(f"{FILE_SCENARIO} 有 {len(steps)} 步，要求 {FILE_STEPS_MIN}–{FILE_STEPS_MAX} 步"
                         f"（最多 {FILE_STEPS_MAX} 步）；未启动 Edge、未执行任何浏览器步骤。"
                         + FILE_EDGE_SCOPE)
    simple = {"click", "check", "uncheck", "visible", "hidden", "click_accept_dialog", "click_dismiss_dialog"}
    valued = {"fill", "select", "contains"}
    for step in steps:
        if not isinstance(step, dict) or not isinstance(step.get("action"), str):
            raise ValueError("file:// 浏览器操作必须为带 action 的对象")
        action = step["action"]
        if action in {"reload", "reopen"} and set(step) == {"action"}:
            continue
        fields = {"action", "selector", "value"} if action in valued else {"action", "selector"}
        if (action not in simple | valued or set(step) != fields
                or not isinstance(step.get("selector"), str) or not 1 <= len(step["selector"].strip()) <= 500
                or (action in valued and (not isinstance(step.get("value"), str) or len(step["value"]) > 1000))):
            raise ValueError("file:// 浏览器操作、字段或类型不受支持")
    actions = {step["action"] for step in steps}
    if not actions.intersection({"click", "click_accept_dialog", "click_dismiss_dialog"}) or not actions.intersection({"visible", "contains"}):
        raise ValueError(f"{FILE_SCENARIO} 缺少点击操作或可见结果断言；未启动 Edge。")
    return steps


def probe_file(root, output, progress):
    """Exercise the single-file deliverable with a disposable Windows Edge profile."""
    scenario = root / FILE_SCENARIO
    if scenario.is_symlink() or not scenario.resolve().is_relative_to(root.resolve()):
        raise ValueError("file:// 验收场景必须在候选工作树内")
    steps = file_steps(scenario)
    entry = root / "index.html"
    if not entry.is_file() or entry.is_symlink() or entry.resolve().parent != root.resolve():
        raise ValueError("缺少真实单文件交付入口 index.html")
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as exc:
        raise BrowserUnavailable("未安装 Playwright，无法完成真实 file:// 浏览器验收。") from exc
    progress(f"离线场景预检通过：{len(steps)} 步（上限 {FILE_STEPS_MAX}）；准备启动独立本机 Edge。")
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="se-file-browser-", ignore_cleanup_errors=True) as folder, sync_playwright() as pw:
        qa = Path(folder)
        snapshot = qa / "index.html"
        shutil.copyfile(entry, snapshot)
        origin = snapshot.as_uri()
        blocked = []

        def route_request(route):
            if route.request.url == origin:
                route.continue_()
            else:
                blocked.append("阻止额外请求")
                route.abort()

        def start_context():
            try:
                ctx = pw.chromium.launch_persistent_context(
                    user_data_dir=qa / "profile", channel=os.getenv("SE_AGENT_BROWSER", "msedge"),
                    headless=True, offline=True, service_workers="block", accept_downloads=False,
                    chromium_sandbox=True)
                ctx.route("**/*", route_request)
                def block_socket(ws):
                    blocked.append("阻止额外 WebSocket 请求")
                    ws.close()
                ctx.route_web_socket("**/*", block_socket)
                return ctx
            except Error as exc:
                raise BrowserUnavailable("无法启动本机 Edge 做 file:// 浏览器验收：" + str(exc)[:450]) from exc

        return _interact(start_context, origin, steps, output, progress, blocked=blocked)


def interact(browser,origin,steps,output,progress):
    def start_context():
        ctx = browser.new_context(accept_downloads=True,service_workers="block")
        ctx.route("**/*",lambda route: route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
        return ctx
    return _interact(start_context, origin+"/", steps, output, progress)


def _interact(start_context, url, steps, output, progress, *, blocked=None):
    file_mode = blocked is not None
    ctx = None
    page = None
    i, step = 0, {}
    errors, trace = [], []
    names={"click":"点击","fill":"填写","select":"选择","check":"勾选","uncheck":"取消勾选",
           "visible":"检查可见","hidden":"检查不可见","contains":"核对内容","download":"下载","reload":"刷新"}
    if file_mode:
        names.update(hidden="检查不可见", reopen="真实重启浏览器",
                     click_accept_dialog="点击并接受原生确认", click_dismiss_dialog="点击并取消原生确认")

    def confirm_file_entry(p):
        if file_mode and (blocked or p.url.split("#", 1)[0] != url):
            raise ValueError((blocked or ["离开正式 file:// 入口"])[-1])

    def new_page():
        p = ctx.pages[0] if file_mode and ctx.pages else ctx.new_page()
        p.set_default_timeout(8000)
        p.on("pageerror",lambda e:errors.append(str(e)))
        if file_mode:
            p.on("download", lambda item: (blocked.append("不允许真实文件下载"), item.cancel()))
            p.on("popup", lambda popup: (blocked.append("不允许额外窗口"), popup.close()))
        p.goto(url,timeout=10000)
        confirm_file_entry(p)
        return p

    try:
        ctx = start_context()
        page = new_page()
        for i,step in enumerate(steps,1):
            if not file_mode and step.get("value")=="{{tomorrow}}":
                from datetime import date, timedelta
                step=dict(step,value=(date.today()+timedelta(days=1)).isoformat())
            action=step["action"]
            label=f"{i}. {names[action]} {step.get('selector','')} {step.get('value','')}"
            progress("浏览器实测 "+label)
            if action=="reload":
                page.reload(timeout=10000)
            elif action=="reopen":
                # Close the document while the persistent browser is still alive.
                # The next process must read its own profile, never a supplied
                # storage_state or data copied from the previous page.
                page.close()
                page = None
                ctx.close()
                ctx = None
                ctx = start_context()
                page = new_page()
            else:
                loc=page.locator(step["selector"])
                if action in ("click_accept_dialog", "click_dismiss_dialog"):
                    seen = []
                    def answer(dialog):
                        seen.append(dialog.type)
                        (dialog.accept if action == "click_accept_dialog" else dialog.dismiss)()
                    page.once("dialog", answer)
                    loc.click()
                    if seen != ["confirm"]:
                        raise ValueError("未观察到浏览器原生确认框")
                elif action=="download":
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
                elif action in ("visible","hidden"):
                    loc.wait_for(state=action)
                elif action in ("fill","select"):
                    (loc.fill if action=="fill" else loc.select_option)(step["value"])
                else:
                    getattr(loc,action)()
            confirm_file_entry(page)
            trace.append(label)
            if errors:
                raise ValueError(errors[0])
        confirm_file_entry(page)
        actions={step["action"] for step in steps}
        if not actions.intersection({"click","download","click_accept_dialog","click_dismiss_dialog"}) or not actions.intersection({"visible","contains"}):
            raise ValueError("缺少用户操作或可见结果检查")
        return ("真实本机浏览器 file://（断网）\n" if file_mode else "") + "\n".join(trace)
    except BrowserUnavailable:
        raise
    except Exception as exc:
        try:
            actual = page.locator("body").inner_text(timeout=1500)[:400] if page else ""
        except Exception:
            actual = ""
        raise RuntimeError(f"浏览器第 {i} 步 {str(step)[:180]} 失败：{str(exc)[:600]}。实际界面："+actual) from exc
    finally:
        try:
            if page is not None:
                page.screenshot(path=output/"last.png",full_page=True,timeout=5000)
        finally:
            try:
                (output/"steps.json").write_text(json.dumps(trace,ensure_ascii=False),encoding="utf8")
            finally:
                if ctx is not None:
                    ctx.close()
