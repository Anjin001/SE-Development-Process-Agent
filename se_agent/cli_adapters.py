"""Non-interactive native clients. Use stdin for the full prompt, including on Windows."""

import json
import os

from .agent_client import AgentConfigurationError
from .codebuddy_runtime import CodeBuddy

# A model is never selected or purchased by discovery. Leave it to the signed-in CLI by default.
PROVIDERS = {
    "opencode": ("OpenCode", ("opencode",)),
    "trae": ("TRAE Code", ("traecli",)),
    "qwen": ("Qwen Code", ("qwen", "qwen-code")),
    "claude": ("Claude Code", ("claude",)),
    "gemini": ("Gemini CLI", ("gemini",)),
    "copilot": ("GitHub Copilot CLI", ("copilot",)),
}


def arguments(key, mode, model=""):
    """Never add global permission bypasses or send the user's prompt to a command shell."""
    if mode not in ("ask", "craft"):
        raise AgentConfigurationError("未知项目操作类型")
    write = mode == "craft"
    if key == "trae":
        args = [
            "exec",
            "--json",
            "--skip-git-repo-check",
            "--ephemeral",
            "--sandbox",
            "workspace-write" if write else "read-only",
            "--ask-for-approval",
            "never",
        ]
    elif key == "opencode":
        args = ["run", "--format", "json", "--agent", "build" if write else "plan"]
    elif key == "claude":
        args = [
            "--print",
            "--verbose",
            "--output-format",
            "stream-json",
            "--permission-mode",
            "acceptEdits" if write else "dontAsk",
            "--tools",
            "Read,Glob,Grep,Write,Edit" if write else "Read,Glob,Grep",
        ]
    elif key in ("qwen", "gemini"):
        approval = ("auto-edit" if key == "qwen" else "auto_edit") if write else "plan"
        args = [
            "--output-format",
            "stream-json",
            "--approval-mode",
            approval,
            "--prompt",
            "Process the piped request using its requested reply format.",
        ]
    elif key == "copilot":
        args = [
            "--output-format=json",
            "--no-ask-user",
            "--allow-tool=read",
            "--allow-tool=write" if write else "--deny-tool=write",
            "--deny-tool=shell",
        ]
    else:
        raise AgentConfigurationError("未知 CLI 适配器")
    if model:
        args.extend(["--model", model])
    if key == "trae":
        args.append("-")
    return args


def _content(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(_content(v) for v in value)
    if isinstance(value, dict):
        if value.get("type") in ("thinking", "reasoning", "reasoning_text", "tool_use", "tool_result"):
            return ""
        for key in ("text", "content", "message", "response", "answer", "result"):
            if value.get(key):
                return _content(value[key])
    return ""


def _usage(event):
    usage = event.get("usage") or event.get("stats") or {}
    if not isinstance(usage, dict):
        return {}
    if "input_tokens" in usage or "prompt_tokens" in usage:
        return usage
    if "input" in usage and "output" in usage:
        cache = usage.get("cache") if isinstance(usage.get("cache"), dict) else {}
        return dict(
            input_tokens=usage["input"],
            output_tokens=usage["output"],
            cache_read_input_tokens=cache.get("read", 0),
            cache_creation_input_tokens=cache.get("write", 0),
        )
    return {}


def _tool(part, result=False):
    tid = part.get("tool_id") or part.get("toolCallId") or part.get("callID") or part.get("id") or ""
    if result:
        return dict(
            type="tool_result",
            tool_use_id=tid,
            content=part.get("output") or part.get("result") or "",
            is_error=part.get("status") in ("failed", "error") or bool(part.get("isError")),
        )
    return dict(
        type="tool_use",
        id=tid,
        name=part.get("tool_name")
        or part.get("toolName")
        or part.get("tool")
        or part.get("name")
        or part.get("type"),
        input=part.get("parameters") or part.get("arguments") or part.get("input") or {},
    )


class Reader:
    """Fold provider events into one final response. Never treat a tool log as an answer."""

    def __init__(self, key):
        self.key = key
        self.text = ""
        self.error = ""
        self.usage = {}
        self.report = {}
        self.closed = False
        self.parts = []
        self.session = None

    def feed(self, event):
        tag = event.get("type") or event.get("event") or ""
        if not isinstance(tag, str):
            return []
        data = event["data"] if isinstance(event.get("data"), dict) else {}
        part = event["part"] if isinstance(event.get("part"), dict) else {}
        item = event["item"] if isinstance(event.get("item"), dict) else {}
        self.session = (
            event.get("session_id") or event.get("sessionID") or event.get("thread_id") or self.session
        )
        messages = []
        if (
            tag in ("turn.failed", "session.error", "error", "request.error")
            or event.get("is_error")
            or event.get("status") in ("error", "failed")
            or (tag == "result" and str(event.get("subtype", "")).startswith("error"))
        ):
            error = (
                event.get("error")
                or event.get("errors")
                or data.get("message")
                or event.get("result")
                or event.get("message")
            )
            self.error = (_content(error) or str(error or "CLI 未完成本次请求"))[:1200]
        elif tag == "result":
            final = _content(event.get("result")) or _content(event.get("response")) or _content(data)
            if final:
                self.text = final
            self.closed = True
            self.usage = _usage(event) or self.usage
            self.report = {
                k: event[k]
                for k in ("total_cost_usd", "cost_usd", "credits_used", "credits_consumed", "cost_credits")
                if event.get(k) is not None
            }
        elif tag in ("assistant", "user"):
            message = event.get("message") or {}
            content = message.get("content") if isinstance(message, dict) else None
            if tag == "assistant" and _content(content):
                self.text = _content(content)
            if isinstance(content, list):
                messages.extend(
                    v for v in content if isinstance(v, dict) and v.get("type") in ("tool_use", "tool_result")
                )
        elif tag in ("assistant.message", "message") and (
            tag == "assistant.message" or event.get("role") == "assistant"
        ):
            value = _content(data if data else event)
            self.text = (self.text + value) if event.get("delta") else value or self.text
        elif tag == "text":
            value = _content(part or event)
            if value:
                self.parts.append(value)
                self.text = "".join(self.parts)
        elif tag in ("step_start", "step.start"):
            self.parts.clear()
            self.text = ""
        elif tag in ("step_finish", "step.finish"):
            self.closed = part.get("reason", "stop") in ("stop", "end_turn", "completed")
            one = _usage(dict(usage=part.get("tokens") or {}))
            if one and all(isinstance(v, int) for v in one.values()):
                for k, v in one.items():
                    self.usage[k] = self.usage.get(k, 0) + v
        elif tag in ("tool_use", "tool_result", "tool.execution_start", "tool.execution_complete"):
            tool = part or data or event
            if "state" in tool and isinstance(tool["state"], dict):
                tool = dict(tool, **tool["state"])
            if tag not in ("tool_result", "tool.execution_complete"):
                messages.append(_tool(tool))
            if tag in ("tool_result", "tool.execution_complete") or tool.get("status") in (
                "completed",
                "error",
            ):
                messages.append(_tool(tool, True))
        elif tag in ("item.started", "item.completed"):
            if item.get("type") in ("agent_message", "message") and tag == "item.completed":
                self.text = _content(item) or self.text
            elif item.get("type") in ("command_execution", "file_change", "mcp_tool_call", "tool_call"):
                messages.append(_tool(item, tag == "item.completed"))
        elif tag in ("turn.completed", "session.idle", "session.shutdown", "done"):
            self.closed = True
            self.usage = _usage(event) or _usage(data) or self.usage
        if not messages:
            return [dict(type="progress", stage=tag)]
        return [dict(type="tool", message={"content": [v]}) for v in messages]

    def finish(self):
        # OpenCode and Copilot can finish at EOF, without a separate terminal result.
        ok = (
            bool(self.text.strip())
            and not self.error
            and (self.closed or self.key in ("copilot", "opencode"))
        )
        return dict(
            type="result",
            is_error=not ok,
            result=self.text if ok else self.error or "CLI 没有返回完整答复，请核对版本、登录和权限。",
            session_id=self.session,
            usage=self.usage,
            **self.report,
        )


class NativeCLI(CodeBuddy):
    """Reuse the same stop token, project budget, progress stream and recovery journal."""

    supports_project_tools = False

    def __init__(self, database_path, executable, key, model=""):
        self.execution_backend = key
        super().__init__(database_path, executable)
        self.model_id = model or os.environ.get("SE_AGENT_" + key.upper() + "_MODEL", "").strip()
        self.selection = (self.model_id, "")
        self.model = PROVIDERS[key][0] + (" · " + self.model_id if self.model_id else "")
        self.tool_status = "已绑定本机程序，需实测登录、分支读写和项目工具。"

    @property
    def supports_references(self):
        return False

    def catalog(self, refresh=False):
        return dict(
            models=[dict(id=self.model_id, name=self.model_id, levels=[])] if self.model_id else [],
            source=self.model + " 本机配置",
        )

    def configure(self, action, model, effort):
        if action == "test" and model == self.model_id and not effort:
            return dict(ok=self("connection_probe", {}).get("ok") is True)
        raise AgentConfigurationError("请在工作台的执行器设置中保存本机模型。")

    def _arguments(self, *, mode, session=None, permissions=()):
        model = self.model_id
        executable = str(self.executable)
        return self._command_line([executable, *arguments(self.execution_backend, mode, model)], executable)

    @staticmethod
    def _send_prompt(stream, prompt):
        stream.write(prompt + "\n")
        stream.close()

    def _events(self, stream):
        reader = Reader(self.execution_backend)
        diagnostics = []
        for line in stream:
            try:
                event = json.loads(line)
            except ValueError:
                if line.strip():
                    diagnostics.append(line.strip()[:400])
                    diagnostics = diagnostics[-3:]
                continue
            if isinstance(event, dict):
                for notice in reader.feed(event):
                    yield json.dumps(notice, ensure_ascii=False)
        if not reader.text and not reader.error and diagnostics:
            reader.error = " ".join(diagnostics)
        yield json.dumps(reader.finish(), ensure_ascii=False)

    def _failure_message(self, code, final):
        detail = str((final or {}).get("result") or "")[:850]
        return f"{self.model} 执行失败（退出码 {code}）。{detail}"
