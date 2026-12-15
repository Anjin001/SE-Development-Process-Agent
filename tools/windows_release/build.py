r"""Build the offline Windows x64 directory and ZIP; no pip or Git needed.

From the source root with Python >= 3.10:
    python tools/windows_release/build.py --output E:\rjgc\SEDPA-Windows
    python tools/windows_release/smoke.py E:\rjgc\SEDPA-Windows\SEDPA-Windows-x64.zip

Pass --runtime path/to/python-3.13.17-embed-amd64.zip to build offline.
Choose a new output directory for each build; existing deliverables are never replaced.
"""
import argparse
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

TOOLS = Path(__file__).resolve().parent
SOURCE = TOOLS.parents[1]
NAME = "SEDPA-Windows-x64"
RUNTIME = "python-3.13.17-embed-amd64.zip"
URL = "https://www.python.org/ftp/python/3.13.17/" + RUNTIME
RUNTIME_SHA = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"
MODEL_TEMPLATE_SHA = "1641b94f50944ba297c840661e2416f6e61f128aa0e1f41478bf13c65deb40c8"

# Keep private/experimental modules, saved settings, databases and test output out
# of the ZIP. Review new modules explicitly instead of copying a checkout tree.
MODULES = """
__init__ agent_client api_contract api_v2 api_v2_http arbitration artifact_review
browser_probe candidate_checks cli_workbench codebuddy_runtime contracts
discussion_workflow domain_memory env_file execution_context framework_agents
gitcheck harness intake intake_preview limits local_model_settings memory memory_demo
memory_migration memory_server model_router orchestrator plan_rules planner
planner_preview planning_poker project_profile providers request_metrics revalidation
runner runtime_memory schedule server steward_pipeline store synthesis synthesis_preview
team_plan windows_build windows_build_env workbench workbench_preview worker
workflow_graph workspace workspace_experience worktree
""".split()
ASSETS = """
cli-workbench.css cli-workbench.js discussion-link.js discussion.css intake-race.html
planner-link.js project-conversations.js review-synthesis.html
se-development-process-agent-ui.html steward-link.js studio.css studio.html
studio.js workbench.html workflow-cli-node.js workspace-link.js
vendor/TAILWIND-LICENSE vendor/tailwindcss-3.4.17.js
""".split()
ADDITIONS = """
workbench-shell.css workbench-shell.js workbench-content.css workbench-content.js
""".split()
REQUIRED = [
    "se_agent/model_config.json", "se_agent/schema.sql",
    "docs/整合运行说明.md", "docs/接口契约-v2.md",
    "examples/review-synthesis/cly-handoff.json", "examples/review-synthesis/conflict.json",
    *("se_agent/" + module + ".py" for module in MODULES),
    *("prototypes/" + name for name in ASSETS),
]
SECRET = re.compile(
    rb"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----|(?:sk-|gh[pousr]_|github_pat_)[a-zA-Z0-9_-]{30,}"
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def runtime_files(path):
    if path:
        payload = path.read_bytes()
    else:
        with urlopen(URL, timeout=60) as response:
            payload = response.read(16 * 1024 * 1024)
    if sha(payload) != RUNTIME_SHA:
        raise ValueError("Python 运行时与官网 SHA-256 不符，已停止打包。")
    with ZipFile(BytesIO(payload)) as runtime:
        for entry in runtime.infolist():
            if entry.is_dir() or Path(entry.filename).name != entry.filename:
                raise ValueError("意外的运行时目录结构。")
            # The stock _pth disables cwd imports for "python -m app.cli".
            # Keep the original for attribution, but select -I -S for the server
            # and skip user site paths for project subprocesses instead.
            name = entry.filename
            if name == "python313._pth":
                name += ".original"
            yield "runtime/" + name, runtime.read(entry)


def checked_source(relative):
    path = SOURCE / relative
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"文件缺失或不是普通源码文件：{relative}")
    data = path.read_bytes()
    if SECRET.search(data):
        raise ValueError(f"检测到疑似密钥，拒绝打包：{relative}")
    if relative == "se_agent/model_config.json":
        if sha(data.replace(b"\r\n", b"\n")) != MODEL_TEMPLATE_SHA:
            raise ValueError("模型模板不是已核对的公开默认值，请检查后重新构建。")
    return data


def build(output, runtime, *, preview=False):
    target = output / NAME
    archive = output / (NAME + ".zip")
    checksum = output / (NAME + ".sha256")
    for item in (target, archive, checksum):
        if item.exists():
            raise FileExistsError(f"不会覆盖已有交付：{item}")
    files = dict(runtime_files(runtime))
    paths = REQUIRED + ["prototypes/" + name for name in ADDITIONS
                        if not preview or (SOURCE / "prototypes" / name).is_file()]
    for relative in paths:
        files["app/" + relative] = checked_source(relative)
    files["app/launch.py"] = checked_source("tools/windows_release/launch.py")
    evidence_tools = (("tools/offline_evidence/verify_offline_evidence.py", "验收工具/verify_offline_evidence.py"),
                      ("tools/offline_evidence/README.zh-CN.md", "验收工具/离线验收核对说明.md"))
    if not preview or any((SOURCE / source).exists() for source,_ in evidence_tools):
        for source,dest in evidence_tools:
            files[dest] = checked_source(source)
    for source, dest in (("README.md", "使用说明.txt"), ("Start.cmd", "Start.cmd")):
        raw = checked_source("tools/windows_release/" + source)
        data = raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        files[dest] = (b"\xef\xbb\xbf" if dest.endswith(".txt") else b"") + data
    files["迭代更新记录.md"] = checked_source("docs/迭代更新记录.md")
    manifest = {
        "name": NAME, "preview": preview,
        "runtime": {"url": URL, "sha256": RUNTIME_SHA,
                    "layout": "python313._pth saved as python313._pth.original"},
        "sha256": {name: sha(data) for name, data in files.items()},
    }
    files["manifest.json"] = json.dumps(
        manifest, sort_keys=True, ensure_ascii=False, indent=2
    ).encode("utf-8")
    target.mkdir(parents=True, exist_ok=False)
    with ZipFile(archive, "x") as package:
        for name in sorted(files):
            dest = target / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as stream:
                stream.write(files[name])
            info = ZipInfo(f"{NAME}/{name}", date_time=(2026, 10, 21, 0, 0, 0))
            package.writestr(info, files[name], compress_type=ZIP_DEFLATED, compresslevel=6)
    digest = sha(archive.read_bytes())
    with checksum.open("x", encoding="ascii") as stream:
        stream.write(f"{digest}  {archive.name}\n")
    print(json.dumps(dict(archive=str(archive), files=len(files), size=archive.stat().st_size,
                          sha256=digest, preview=preview), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="封装 Windows x64 便携版")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--runtime", type=Path, help="使用已下载的官方嵌入包")
    parser.add_argument("--preview", action="store_true", help="允许界面开发期间预验收")
    options = parser.parse_args()
    build(options.output.resolve(), options.runtime, preview=options.preview)
