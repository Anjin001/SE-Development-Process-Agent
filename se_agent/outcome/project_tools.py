"""Per-invocation MCP adapter for CodeBuddy CN, backed by the project runner.

One stdio pipe and one host-selected working directory. There is no network listener
or user-installed MCP registration. Interactive checks never replace release evidence.
"""

from __future__ import annotations

import json
import os
import sys
import time
from contextlib import contextmanager
from contextvars import ContextVar
from importlib.util import find_spec
from pathlib import Path
from uuid import uuid4

if __name__ == "__main__":
    # -I excludes the candidate directory and PYTHONPATH. Use the host package
    # and, for a source installation, its separately installed browser adapter.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    if len(sys.argv) > 4 and sys.argv[4]:
        sys.path.append(sys.argv[4])

from se_agent.outcome import references, source_tools, sourcing, toolchain
from se_agent.outcome.diagnostics import diagnostic_excerpt
from se_agent.outcome.protocol import redact
from se_agent.outcome.replay import operation, remember
from se_agent.outcome.runner import DEFAULT_CHECK_TIMEOUT, run_check

_config = ContextVar("se_project_mcp", default=None)
_receipts = ContextVar("se_project_receipts", default=None)

HINT = """本次对话通过项目工具使用终端和浏览器。Bash 和 PowerShell 不在工具列表，无需反复尝试授权。
需要比较专业工具或更换路线时，可用 mcp__se_project__project_discover 按命令名查询，再用项目命令做真实验证。
调用 mcp__se_project__project_command，argv 数组一次传一条命令。工具直接执行参数，不解析 && 或管道，多步请分次调用或用项目脚本。
调用 mcp__se_project__project_browser，传 steps。
如需查找工具，请使用 ToolSearch，再用 DeferExecuteTool 执行。目录固定在你的项目分支。
仅处理当前项目。遇到工作台自身的异常，报告错误与已有实测，勿查找项目外的编排器、其他工作区或宿主数据。
若工具不可用，直接把需要的命令或场景交给工作台。工作台会在独立副本复验。
本次对话中工具成功返回 replay 时，可在 checks 中用 {"replay":"返回的编号"} 复用原命令或全部浏览器步骤，
也可补充 kind、expect 或 produces。终端命令默认 test。此编号只在本次回答有效，不能用它代替实际复验。"""

_ARGS = {
    "type": "array",
    "items": {"type": "string"},
    "description": "One executable and its arguments. No shell expansion. Use separate calls for multiple commands, and project-relative paths.",
}
_CWD = {"type": "string", "description": "Optional existing project subdirectory."}
_STEPS = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "description": "visible, contains, value, click, press, fill, select, check, uncheck, hidden, reload, download, upload, in_viewport or no_horizontal_scroll",
            },
            "selector": {"type": "string"},
            "value": {"type": "string"},
            "save_as": {"type": "string"},
            "files": {"type": "array", "items": {"type": "string"},
                      "description": "Upload only. Project sample paths relative to cwd, present before launch, under 50 MiB total."},
            "dialog": {"type": "string", "enum": ["accept", "dismiss"],
                       "description": "Optional expected web confirm dialog for this upload."},
        },
        "required": ["action"],
    },
    "description": "Playwright steps. Include a content, visibility, download or layout assertion.",
}

DISCOVER = {
    "name": "project_discover",
    "description": "按需查询命令名。project 和 PATH 可尝试使用，unselected 尚未选用，changed 已变化，unavailable 未找到。仅查询，不执行或安装。",
    "annotations": {"readOnlyHint": True, "openWorldHint": False},
    "inputSchema": {
        "type": "object",
        "properties": {"commands": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
        "required": ["commands"],
    },
}
OUTPUT = {
    "name": "project_output",
    "description": "Read a longer diagnostic by output_id from this call. No re-execution or file access.",
    "annotations": {"readOnlyHint": True, "openWorldHint": False},
    "inputSchema": {
        "type": "object",
        "properties": {
            "output_id": {"type": "string"},
            "start": {"type": "integer", "minimum": 0},
            "length": {"type": "integer", "minimum": 1},
            "query": {"type": "string"},
        },
        "required": ["output_id"],
    },
}

TOOLS = [
    {
        "name": "project_command",
        "description": "Run an immediate diagnostic, test or setup command in this project. Returns actual exit code and output. Do not start servers here.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "argv": _ARGS, "cwd": _CWD, "timeout_seconds": {"type": "integer"},
                "desktop": {"enum": ["isolated"], "type": "string",
                            "description": "Windows only. Map GUI windows on a private inactive test desktop."},
            },
            "required": ["argv"],
        },
    },
    {
        "name": "project_browser",
        "description": "Interact with the current local app using a clean browser. Defaults to static loopback server. Use file for an offline entry or argv for a server with {port} or PORT.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "steps": _STEPS,
                "viewport": {
                    "type": "object",
                    "description": "Optional CSS viewport and emulated pixel ratio. Does not change the display.",
                    "properties": {"width": {"type": "integer"}, "height": {"type": "integer"},
                                   "device_scale_factor": {"type": "number"}},
                    "required": ["width", "height"],
                },
                "expect_no_external": {
                    "type": "boolean",
                    "description": "Fail if the browser attempts an external request.",
                },
                "cwd": _CWD,
                "argv": _ARGS,
                "path": {"type": "string", "description": "Loopback URL path starting with /."},
                "file": {"type": "string", "description": "Project-relative offline page, e.g. index.html."},
            },
            "required": ["steps"],
        },
    },
]


@contextmanager
def collect_results():
    results = []
    token = _receipts.set(results)
    try:
        yield results
    finally:
        _receipts.reset(token)


@contextmanager
def session(root, folder, deadline=None, *, read_only=False, catalog=False, access=None):
    root = Path(root).resolve(strict=True)
    parent = Path(folder).resolve() / uuid4().hex
    parent.mkdir()
    config = parent / "tools.json"
    browser = find_spec("playwright")
    deps = str(Path(browser.origin).parent.parent) if browser and browser.origin else ""
    args = ["-I", "-B", "-u", str(Path(__file__).resolve()), str(root), str(parent), str(deadline or 0), deps]
    sources = references.current()
    scope = sourcing.current()
    access = access or {}
    if access and scope:
        history = sourcing.references(scope)
        if history:
            sources = dict(sources or {}, resource_history=history)
        (parent / "access.json").write_text(json.dumps(access), "utf8")
    bindings = parent / "bindings.json"
    if (not read_only or catalog) and toolchain.active():
        bindings.write_text(json.dumps(toolchain.active()), encoding="utf8")
    if sources:
        (parent / "references.json").write_text(json.dumps(sources, ensure_ascii=False), encoding="utf8")
    if read_only and not sources and not catalog and not access:
        raise ValueError("只读资料服务缺少源材料")
    if read_only and access.get("writer"):
        # Codex keeps its own terminal. Only resource writes in the authorized
        # branch are added here; never grant a shell to the planning session.
        args.append("author")
    elif read_only and catalog:
        args.append("catalog")
    elif sources or read_only:
        args.append("reference" if read_only else "craft")
    server = {"command": sys.executable, "args": args}
    if os.environ.get("SE_AGENT_BROWSER"):
        server["env"] = {"SE_AGENT_BROWSER": os.environ["SE_AGENT_BROWSER"]}
    config.write_text(json.dumps({"mcpServers": {"se_project": server}}), encoding="utf-8")
    token = _config.set((config, read_only, server))
    try:
        yield (lambda: scope.collect(parent)) if access and scope else None
    finally:
        _config.reset(token)
        if access and scope:
            scope.collect(parent)
            (parent / "access.json").unlink(missing_ok=True)
        try:
            bindings.unlink(missing_ok=True)
        except OSError:
            pass
        # Remove the pinned copy as soon as the process returns, even if the
        # enclosing scratch directory needs an additional Windows cleanup pass.
        if sources:
            try:
                (parent / "references.json").unlink(missing_ok=True)
            except OSError:
                pass
        if sources:
            # Separate read telemetry from executable check receipts.
            reads = []
            for path in parent.glob("*.lookup"):
                try:
                    reads.append(json.loads(path.read_text("utf8")))
                except (ValueError, OSError):
                    continue
            references.collect(sorted(reads, key=lambda x: x["at"]))
        receipts = _receipts.get()
        if receipts is not None:
            for proof in parent.glob("*.result"):
                try:
                    receipts.append(json.loads(proof.read_text("utf8")))
                except (ValueError, OSError):
                    pass


def available(sources, read_only=False, catalog=False, access=None):
    tools = ([DISCOVER] if catalog else []) if read_only else [*TOOLS, DISCOVER, OUTPUT]
    return tools + source_tools.menu(access or {}) + ([references.schema(sources)] if sources else [])


def codex_flags(tool_tokens=0):
    config = _config.get()
    if not config or not config[1]:
        return []
    server = config[2]
    # Keep the MCP page inside the receiving CLI's output window. The byte
    # estimate leaves headroom for the envelope. Other clients keep their own
    # limits and the original server configuration.
    args = server["args"]
    if tool_tokens > 0:
        args = [*args, str(3 * tool_tokens)]
    return [
        "-c",
        "mcp_servers.se_project.command=" + json.dumps(server["command"], ensure_ascii=False),
        "-c",
        "mcp_servers.se_project.args=" + json.dumps(args, ensure_ascii=False),
    ]


def flags(mode="craft"):
    current = _config.get()
    if not current:
        return []
    config, read_only, _ = current
    if mode != "craft" and not read_only:
        return []
    # Only these project tools receive preauthorization in print mode.
    args = ["--mcp-config", str(config), "--disallowedTools", "Bash", "--disallowedTools", "PowerShell"]
    access_file = config.parent / "access.json"
    access = json.loads(access_file.read_text("utf8")) if access_file.exists() else {}
    sources = references.current()
    if not sources and access and (config.parent / "references.json").is_file():
        sources = {"resource_history": ""}
    for tool in available(sources, read_only, current[2]["args"][-1] == "catalog", access):
        args.extend(["--allowedTools", "mcp__se_project__" + tool["name"]])
    return args


def call(root, parent, deadline, params, outputs=None):
    name = params["name"]
    description = next((tool for tool in TOOLS if tool["name"] == name), None)
    if not description:
        raise ValueError("未知的项目工具")
    args = params.get("arguments") or {}
    if "network" in args:
        raise ValueError('离线容器在提交副本中运行。请将带 "network":"offline" 的命令放到 checks，工作台会单独复测。')
    spec = {k: args[k] for k in description["inputSchema"]["properties"] if k in args}
    spec["kind"] = "browser" if name == "project_browser" else "inspect"
    request = spec.copy()
    if deadline:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("本次执行预算不足")
        spec["timeout_seconds"] = min(float(spec.get("timeout_seconds", DEFAULT_CHECK_TIMEOUT)), left, 3600)
    out = parent / uuid4().hex
    result = run_check(root, spec, out)
    reply = {k: result[k] for k in ("status", "exit_code", "detail", "hint", "downloads", "browser") if k in result}
    saved = remember(request, result)
    if saved:
        reply = {"replay": saved["replay"], **reply}
        if request.get("kind") == "browser" and request.get("argv"):
            reply["replay_note"] = (
                "工具在分支目录运行，正式复测默认每项使用独立副本。若下一项要读取本场景保存的数据，"
                '请将前后各项按顺序写成 {"replay":"' + saved["replay"] + '","workspace":"shared"}，'
                "每项使用各自编号。页面会话仍会重新打开。"
            )
    # Host-only ordering and identity. These observations are never test
    # receipts on a committed version and do not get echoed to the model.
    proof = {"name": name, "spec": result["spec"], **reply, **saved,
             "operation": operation(request), "check_id": result["check_id"],
             "started": result["started"], "finished": result["finished"]}
    out.with_suffix(".result").write_text(json.dumps(proof), encoding="utf8")
    detail = reply.get("detail") or ""
    if outputs is not None and len(detail) > 1600:
        # This is the runner's redacted diagnostic (at most 6000 characters).
        # Only the live stdio session holds it. Keep the exit code, hints and
        # replay untouched; never run a command again to page through output.
        outputs[out.name] = detail
        reply.update(output_id=out.name, output_chars=len(detail),
                     detail=diagnostic_excerpt(detail, 1450, cwd=result.get("cwd")) + "\n… 用 project_output 按 output_id 查阅 …")
    return {
        "isError": result["status"] != "passed",
        "content": [{"type": "text", "text": json.dumps(reply, ensure_ascii=False)}],
    }


def respond(request, root, parent, deadline, sources=None, read_only=False, outputs=None, *,
            page_bytes=0, catalog=False, resources=None, author=False):
    if not isinstance(request, dict) or "id" not in request:
        return None
    response = {"jsonrpc": "2.0", "id": request["id"]}
    method = request.get("method")
    params = request.get("params") or {}
    if method == "initialize":
        result = {
            "protocolVersion": params.get("protocolVersion", "2024-11-05"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "se_project", "version": "1.0.0"},
        }
    elif method == "tools/list":
        access = dict(resources.access) if resources else {}
        if read_only and not author:
            access.pop("writer", None)
        result = {"tools": available(sources, read_only, catalog, access)}
    elif method == "tools/call":
        try:
            if sources and params.get("name") == "project_reference":
                args = params.get("arguments") or {}
                full = references.read(sources, args)
                data = references.page(full, page_bytes, skip=args.get("skip", 0))
                lookup = dict(
                    at=time.time(), mode=args.get("mode") or ("search" if "hits" in data else "read" if "source" in data else "index"),
                    source=data.get("source") or args.get("source"), start=data.get("start"), end=data.get("end"),
                    query=redact(args.get("query")),
                    found=bool(data["hits"]) if "hits" in data else data.get("found"),
                    hits=[dict(source=h["source"], start=h["start"]) for h in data.get("hits", [])],
                )
                if data is not full:
                    lookup.update(paged=True, next_start=data.get("next_start"), next_skip=data.get("next_skip"))
                try:
                    (parent / (uuid4().hex + ".lookup")).write_text(json.dumps(lookup), encoding="utf8")
                except OSError:
                    pass
                result = {
                    "isError": False,
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                }
            elif params.get("name") == "project_discover" and (catalog or not read_only):
                data = toolchain.lookup((params.get("arguments") or {}).get("commands"))
                if resources:
                    source_tools.record(parent, dict(kind="tool", programs=data))
                result = {"isError": False, "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]}
            elif resources and params.get("name") in resources.names:
                if read_only and not author and params["name"] == "project_resource":
                    raise ValueError("规划和评审不能写入或登记项目产物。")
                data = resources.call(params["name"], params.get("arguments") or {}, root, parent, deadline)
                result = {"isError": False, "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]}
            elif read_only:
                raise ValueError("只读会话仅提供本轮项目资料。")
            elif params.get("name") == "project_output":
                args = params.get("arguments") or {}
                key = args.get("output_id")
                if not isinstance(key, str) or not outputs or key not in outputs:
                    raise ValueError("找不到本次会话的输出编号。")
                query = {k: args[k] for k in ("start", "length", "query") if k in args}
                page = references.read(outputs, dict(query, source=key))
                result = {"isError": False, "content": [{"type": "text", "text": json.dumps(page, ensure_ascii=False)}]}
            else:
                result = call(root, parent, deadline, params, outputs)
        except Exception as exc:
            result = {"isError": True, "content": [{"type": "text", "text": redact(str(exc))[:2048]}]}
    elif method == "ping":
        result = {}
    else:
        return dict(response, error={"code": -32601, "message": "Unknown method"})
    return dict(response, result=result)


def main():
    root, parent = map(Path, sys.argv[1:3])
    deadline = float(sys.argv[3])
    mode = sys.argv[5] if len(sys.argv) > 5 else None
    page_bytes = int(sys.argv[6]) if len(sys.argv) > 6 else 0
    path = parent / "references.json"
    sources = json.loads(path.read_text(encoding="utf8")) if mode and path.is_file() else None
    bound = parent / "bindings.json"
    files = json.loads(bound.read_text("utf8")) if mode != "reference" and bound.is_file() else {}
    access = parent / "access.json"
    resources = source_tools.Tools(json.loads(access.read_text("utf8"))) if access.is_file() else None
    outputs = {}
    for raw in sys.stdin.buffer:
        try:
            with toolchain.use(files):
                message = respond(json.loads(raw), root, parent, deadline, sources,
                                  mode in ("reference", "catalog", "author"), outputs,
                                  page_bytes=page_bytes, catalog=mode in ("catalog", "author"),
                                  resources=resources, author=mode == "author")
        except (TypeError, ValueError, AttributeError):
            message = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid message"}}
        if message is not None:
            print(json.dumps(message), flush=True)


if __name__ == "__main__":
    main()
