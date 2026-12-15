"""Run Start.cmd from a fresh ZIP extraction and a separate, empty Windows profile."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
from http.client import HTTPConnection
import json
import os
from pathlib import Path, PurePosixPath
from queue import Queue
import re
import socket
import subprocess
import tempfile
from threading import Thread
from time import monotonic, sleep
from zipfile import ZipFile

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build import NAME, RUNTIME_SHA, sha


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def extract(archive, scratch):
    checksum = archive.with_suffix(".sha256").read_text("ascii").split()[0]
    require(sha(archive.read_bytes()) == checksum, "ZIP 校验码不符")
    with ZipFile(archive) as source:
        names = source.namelist()
        require(len(set(names)) == len(names), "重复归档路径")
        for name in names:
            path = PurePosixPath(name)
            require(path.parts and path.parts[0] == NAME and ".." not in path.parts
                    and not re.search(r"[\\:]|\.git/|\.env|\.sqlite|\.db($|-)|\.config$|__pycache__", name, re.I),
                    f"归档中存在意外文件：{name}")
        source.extractall(scratch)
    package = scratch / NAME
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    require(manifest["runtime"]["sha256"] == RUNTIME_SHA, "运行时指纹不符")
    expected = {f"{NAME}/{name}" for name in manifest["sha256"]}
    require(set(names) == expected | {f"{NAME}/manifest.json"}, "清单与归档不符")
    return package, manifest, checksum


def environment(scratch):
    env = {key: os.environ[key] for key in ("SystemRoot", "COMSPEC", "WINDIR", "PATHEXT")
           if key in os.environ}
    env.update(
        PATH=str(Path(env["SystemRoot"]) / "System32"),
        USERPROFILE=str(scratch), APPDATA=str(scratch / "Roaming"),
        LOCALAPPDATA=str(scratch / "本机 数据"), TEMP=str(scratch), TMP=str(scratch),
        SE_AGENT_BASE_URL="invalid-should-be-ignored", SE_AGENT_MODEL="invalid-should-be-ignored",
        SE_AGENT_REPO=str(scratch / "invalid-repository"), SE_AGENT_API_KEY="dummy-smoke-test",
    )
    return env


def process_options(package, env):
    return dict(cwd=package, env=env, text=True, encoding="utf-8", errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW, stderr=subprocess.STDOUT, stdout=subprocess.PIPE)


def command(env, *args):
    return [env["COMSPEC"], "/d", "/c", "Start.cmd", "--no-browser", *args]


def run_once(package, env, *args):
    result = subprocess.run(
        command(env, *args), input="q\n", timeout=25, **process_options(package, env)
    )
    require(result.returncode == 0, f"启动器退出 {result.returncode}：{result.stdout}")
    return result.stdout


@contextmanager
def launched(package, env, preferred):
    lines, messages = [], Queue()
    proc = subprocess.Popen(command(env, "--port", str(preferred)), stdin=subprocess.PIPE,
                            **process_options(package, env))

    def read_output():
        for line in proc.stdout:
            lines.append(line)
            messages.put(line)
        messages.put("")

    reader = Thread(target=read_output, daemon=True)
    reader.start()
    try:
        deadline = monotonic() + 25
        while True:
            line = messages.get(timeout=max(0.01, deadline - monotonic()))
            require(line, "未能启动工作台：" + "".join(lines))
            match = re.search(r"http://127\.0\.0\.1:(\d+)/", line)
            if match:
                break
        yield int(match.group(1))
    finally:
        if proc.poll() is None:
            proc.stdin.write("q\n")
            proc.stdin.flush()
            proc.stdin.close()
        proc.wait(timeout=20)
        reader.join(timeout=2)
        require(proc.returncode == 0 and "工作台已停止" in "".join(lines), "工作台未正常退出")


def request(port, route, payload=None, raw=False):
    conn = HTTPConnection("127.0.0.1", port, timeout=12)
    try:
        if payload is None:
            conn.request("GET", route)
        else:
            conn.request("POST", route, json.dumps(payload).encode("utf-8"), {
                "Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"
            })
        response = conn.getresponse()
        data = response.read()
        require(response.status in (200, 201, 202) and data, f"HTTP {response.status}：{route}")
        return data if raw else json.loads(data)
    finally:
        conn.close()


def routes(package, port):
    app = package / "app"
    assets = {"/": "se-development-process-agent-ui.html", "/classic": "se-development-process-agent-ui.html",
              "/studio": "studio.html", "/intake": "intake-race.html", "/review": "review-synthesis.html",
              "/legacy-preview": "workbench.html"}
    prototypes = app / "prototypes"
    for path in prototypes.rglob("*"):
        if path.suffix in (".js", ".css"):
            name = path.relative_to(prototypes).as_posix()
            assets["/" + name] = name
    for route, name in assets.items():
        require(request(port, route, raw=True) == (prototypes / name).read_bytes(), f"静态文件不一致：{route}")
    for path, name in (("runtime", "整合运行说明.md"), ("contract", "接口契约-v2.md")):
        require(request(port, "/workspace/docs/" + path)["markdown"] ==
                (app / "docs" / name).read_text("utf-8"), f"说明页不一致：{path}")
    return sorted(assets)


def offline_flow(port, prompt, expect_blocked=False):
    """One submit, then GET only. No model calls, confirmations or synthetic success."""
    start = monotonic()
    job = request(port, "/workspace/steward", {"markdown": prompt, "settings": {"mode": "mock"}})
    while job["status"] == "running" and monotonic() - start < 60:
        sleep(0.20)
        job = request(port, "/workspace/steward/" + job["id"])
    if expect_blocked:
        require(job["status"] == "failed" and not job.get("delivery")
                and (job.get("failure") or {}).get("failure_code") == "DELIVERY_TARGET_MISSING",
                "未绑定交付目录的 EXE 不应被当作成功交付")
    else:
        require(job["status"] == "completed", f"离线模拟未完成：{job['status']} {job.get('error')}")
    pid = job["project_id"]
    project = request(port, "/workspace/projects/" + pid)
    require(not project["target"]["repo"], "模拟不应绑定仓库")
    run = project["run"]
    states = {key: task["state"] for key, task in run["tasks"].items()}
    require(run["state"] == "completed" and states and set(states.values()) == {"done"},
            "离线模拟任务没有全部完成")
    summary = dict(mode="mock", generates_source=False, prompt=prompt, status=job["status"],
                   tasks=states, seconds=round(monotonic() - start, 2))
    if expect_blocked:
        summary.update(test="negative: requested EXE without delivery target must not ship",
                       failure_code=job["failure"]["failure_code"], reason=job["error"])
    return pid, summary


def sample_inputs(package):
    script = (package / "app/prototypes/workbench-content.js").read_text(encoding="utf-8")
    prompts = dict(re.findall(r"\['(HTML 网页|Windows EXE(?: · 真实构建)?|命令行工具)',\s*'([^']+)'\]", script))
    require(len(prompts) == 3, "请核对主理人内置示例")
    for name, prompt in prompts.items():
        yield name, prompt.replace("\\n", "\n")


def smoke(archive, scratch):
    package, manifest, checksum = extract(archive, scratch)
    env = environment(scratch)
    db = Path(env["LOCALAPPDATA"]) / "SEDPA-Workbench" / "workbench.sqlite3"
    require(not db.exists(), "测试数据目录非空")
    require("runtime/python.exe" in run_once(package, env, "--check"), "子进程路径不正确")
    require(not db.exists(), "自检不应创建数据库")
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen(1)
        preferred = occupied.getsockname()[1]
        with launched(package, env, preferred) as first:
            require(first != preferred, "没有避开占用端口")
            require(db.is_file(), "数据库未创建在独立目录中")
            config = request(first, "/workspace/config")
            require(config["projects"] == [] and config["discussion_mode"] == "mock"
                    and not config["key_set"] and not config["real_available"], "初次启动未隔离")
            require(f"127.0.0.1:{first}/" in run_once(package, env, "--port", "0"), "重复启动未复用端口")
            assets = routes(package, first)
            request(first, "/preview/examples/conflict")
            sample = request(first, "/preview/examples/cly")
            project = request(first, "/preview/projects", sample)["id"]
            require(request(first, "/workspace/projects/" + project)["review"]["id"] == project,
                    "无法读取新建项目")
            flow_project, flow = offline_flow(first, "做一个待办清单 HTML 网页，支持新增、完成和按状态筛选。")
            expected = {project, flow_project}
            outcomes = {}
            for name, prompt in sample_inputs(package):
                sample_id, outcomes[name] = offline_flow(first, prompt, expect_blocked=name.startswith("Windows EXE"))
                expected.add(sample_id)
    with launched(package, env, 0) as second:
        projects = request(second, "/workspace/config")["projects"]
        require({item["id"] for item in projects} == expected, "重启后未恢复项目")
        latest = request(second, "/workspace/projects/" + flow_project)["run"]
        require(latest["state"] == "completed", "重启后离线流程状态丢失")
        require(request(second, "/workspace/projects/" + project)["review"]["requirement"]
                == sample["requirement"], "重启后项目数据不一致")
    files = {path.relative_to(package).as_posix(): sha(path.read_bytes())
             for path in package.rglob("*") if path.is_file() and path.name != "manifest.json"}
    require(files == manifest["sha256"], "运行时修改了便携包内容")
    return dict(
        status="passed", checked_at_utc=datetime.now(timezone.utc).isoformat(), archive=archive.name,
        sha256=checksum, size=archive.stat().st_size, preview=manifest["preview"], files=len(files)+1,
        runtime_sha256=RUNTIME_SHA, static_routes=assets, offline_workflow=flow,
        template_http_checks=outcomes,
        checks=["ZIP & manifest", "Chinese path with spaces", "cmd child Python without system PATH",
                "loopback bind with occupied port", "duplicate launch", "clean isolated database",
                "ignored inherited model/repository variables", "runtime and contract pages",
                "two bundled examples", "create and read project", "one-submit unattended offline workflow",
                "HTML and CLI templates in mock mode", "missing EXE delivery is blocked", "graceful shutdown",
                "launch again and restore project", "unchanged portable files"]
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    archive = args.archive.resolve(strict=True)
    report = archive.with_suffix(".smoke.json")
    parent = archive.parent
    if parent.name.casefold() != "_build" and parent.parent.name.casefold() != "_build":
        parent = parent / "_build"
        parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="解压 验收-", dir=parent) as folder:
        scratch = Path(folder).resolve()
        require(scratch.parent == parent.resolve(), "验收临时目录越界")
        result = smoke(archive, scratch)
    data = json.dumps(result, indent=2, ensure_ascii=False)
    report.write_text(data + "\n", encoding="utf-8")
    print(data)


if __name__ == "__main__":
    main()
