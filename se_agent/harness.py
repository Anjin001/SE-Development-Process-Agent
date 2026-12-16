"""Tool-enabled agent runtime for development tasks.

The existing worker asks the model for one file body at a time.  That cannot
install dependencies, run a test, read the failure, or inspect the repository.
This module gives a task agent a small, explicit tool protocol over the real
workspace: list/read/write files, run shell commands (network and Docker are
intentionally available), and finish only after the declared outputs exist.

The protocol is deliberately plain JSON instead of provider-specific tool
calling.  It works with the OpenAI-compatible chat endpoint already used by
the workbench and is easy to observe in the UI.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable

from .providers import ProviderConnectionError, ProviderOutputError, ProviderTimeout
from .framework_agents import agentchat_available, run_agentchat


MAX_STEPS = 48
MAX_SECONDS = 2400
MAX_TOOL_OUTPUT = 12000
MAX_READ_BYTES = 24000


class HarnessError(RuntimeError):
    """The agent could not complete the task within its tool budget."""


@dataclass
class HarnessStep:
    number: int
    tool: str
    args: dict
    ok: bool
    observation: str


@dataclass
class HarnessResult:
    summary: str
    steps: list[HarnessStep] = field(default_factory=list)
    usage: dict = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0})

    @property
    def tool_calls(self):
        return len(self.steps)


SYSTEM_PROMPT = """你是一个拥有完整本地工具权限的软件开发 Agent。你要在当前工作区里真正把任务做完，而不是只描述做法。

每次只返回一个 JSON 对象，不要 Markdown、不要解释、不要代码围栏。

可用工具：
{"tool":"list","path":"."}
{"tool":"read","path":"src/a.js"}
{"tool":"write","path":"src/a.js","content":"完整文件内容"}  // 新文件或完整替换
{"tool":"write","path":"src/a.js","content":"...","replace":true}  // 明确覆盖已有文件
{"tool":"append","path":"docs/notes.md","content":"追加内容"}
{"tool":"run","command":"npm install","timeout":180}
{"tool":"http","url":"http://127.0.0.1:3000/api/health","method":"GET"}
{"tool":"done","summary":"完成了什么、运行了哪些命令、结果如何"}

规则：
1. 产物必须是真实可运行的代码或文档，不能写占位实现，不能伪造测试结果。
2. 写完代码后自己运行验收命令；失败就看日志、改代码、再跑，直到通过。
3. 可以运行 npm、pip、node、python、git、docker、curl 等命令，可以联网，可以使用 Docker。
4. 不要修改与当前任务无关的文件；不要执行破坏性系统命令。
5. 输出中列出的每个路径都必须在工作区里真实存在，done 之前先自查。
6. 一次只做一个动作；工具结果会作为下一条消息返回给你。
7. 单个 write/append 的 content 不超过 5000 字符；大文件先写骨架，再用 append 分块补齐，避免单次输出触顶。
8. write 只用于新文件或完整替换；已有文件需要补全时用 append，不要反复 write 短的半成品把已追加内容冲掉。确实要缩短/替换已有文件时传 replace=true。
9. 读取文件用 read 工具，不要用 node -e / cat 内联读取；命令输出超过 12000 字符会被截断，大文件只看需要的片段。
10. 不要写超长内联命令；单条 command 超过 2000 字符会被拒绝，请先把脚本写到 check.js 再 run。
"""


def _truncate(text, limit=MAX_TOOL_OUTPUT):
    text = text if isinstance(text, str) else str(text)
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n…（已截断，原长 {len(text)} 字符）"


def _dsml_value(name, kind, body):
    body = (body or "").strip()
    if kind == "false":
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            return body
    return (body.replace("&quot;", '"').replace("&lt;", "<")
            .replace("&gt;", ">").replace("&amp;", "&"))


def parse_action(text):
    """Extract one action from JSON or DeepSeek's native DSML tool-call text."""
    if not isinstance(text, str):
        raise HarnessError("模型没有返回动作。")
    value = text.strip()
    if value.startswith("```"):
        value = re.sub(r"^```[A-Za-z0-9_-]*\s*", "", value)
        value = re.sub(r"\s*```$", "", value).strip()

    decoder = json.JSONDecoder()
    for match in re.finditer(r"[\{\[]", value):
        try:
            action, _ = decoder.raw_decode(value[match.start():])
        except json.JSONDecodeError:
            continue
        if isinstance(action, list) and action:
            action = action[0]
        if isinstance(action, dict) and isinstance(action.get("tool"), str):
            return action

    if "DSML" in value:
        invoke = re.search(r'<｜｜DSML｜｜\s*invoke\s+name="([^"]+)"', value)
        if invoke:
            action = {"tool": invoke.group(1)}
            pattern = re.compile(
                r'<｜｜DSML｜｜\s*parameter\s+name="([^"]+)"(?:\s+string="(true|false)")?>(.*?)</｜｜DSML｜｜\s*parameter>',
                re.S)
            for name, kind, body in pattern.findall(value):
                action[name] = _dsml_value(name, kind, body)
            aliases = {"run_command": "run", "execute": "run", "shell": "run",
                       "write_file": "write", "read_file": "read", "list_dir": "list",
                       "finish": "done", "complete": "done"}
            action["tool"] = aliases.get(action["tool"], action["tool"])
            return action

    xml = re.search(r"<tool(?:\s+name=\"([^\"]+)\")?\s*>(.*?)</tool>", value, re.S)
    if xml:
        action = {"tool": (xml.group(1) or xml.group(2)).strip()}
        for name, body in re.findall(r'<parameter\s+name="([^"]+)"[^>]*>(.*?)</parameter>', value, re.S):
            action[name] = _dsml_value(name, "true", body)
        aliases = {"run_command": "run", "execute": "run", "shell": "run",
                   "write_file": "write", "read_file": "read", "list_dir": "list",
                   "finish": "done", "complete": "done"}
        action["tool"] = aliases.get(action["tool"], action["tool"])
        return action

    raise HarnessError("模型回复里没有可解析的 JSON、DSML 或 XML 动作：" + value[:300])



def acceptance_commands(task):
    """Best-effort commands a task must run, derived from its planned tests."""
    from .candidate_checks import test_paths

    paths = []
    # Share the planner's exclusions without broadening supported commands.
    for path in test_paths(task.get("outputs", [])):
        name = PurePosixPath(path).name
        if path.startswith("tests/") and (
                path.endswith((".test.mjs", ".test.cjs", ".test.js"))
                or re.fullmatch(r"(test_.*|.*_test)\.py", name)):
            paths.append(path)
    commands = []
    for path in dict.fromkeys(paths):
        if path.endswith(".py"):
            commands.append(f"python -m unittest discover -s {PurePosixPath(path).parent} -p {PurePosixPath(path).name}")
        else:
            commands.append(f"node --test {path}")
    return commands


def fixture_paths(task):
    fixtures = []
    for output in task.get("outputs", []):
        path = output.get("path") or ""
        if any(part in {"fixtures", "testdata", "test_data"} for part in path.split("/")):
            fixtures.append(path)
    return fixtures


class AgentHarness:
    """A bounded tool loop over a real project workspace."""

    def __init__(self, workspace, provider, model, *, max_steps=MAX_STEPS,
                 max_seconds=MAX_SECONDS, timeout=180, on_event: Callable | None = None,
                 progress: Callable | None = None):
        self.workspace = Path(workspace).resolve()
        self.provider = provider
        self.model = model
        self.max_steps = max_steps
        self.max_seconds = max_seconds
        self.timeout = timeout
        self.on_event = on_event
        self.progress = progress
        self.steps: list[HarnessStep] = []
        self.usage = {"input_tokens": 0, "output_tokens": 0}

    # -- filesystem -----------------------------------------------------
    def _path(self, value):
        if not isinstance(value, str) or not value.strip():
            raise HarnessError("path 必须是非空字符串。")
        candidate = (self.workspace / value).resolve()
        if not candidate.is_relative_to(self.workspace):
            raise HarnessError(f"路径越出工作区：{value}")
        return candidate

    def _list(self, action):
        target = self._path(action.get("path") or ".")
        if not target.exists():
            raise HarnessError(f"路径不存在：{action.get('path')}")
        if target.is_file():
            return f"{target.relative_to(self.workspace)} ({target.stat().st_size} bytes)"
        rows = []
        for child in sorted(target.iterdir(), key=lambda item: item.name.lower()):
            suffix = "/" if child.is_dir() else ""
            rows.append(f"{child.name}{suffix}")
        return "\n".join(rows[:400]) or "（空目录）"

    def _read(self, action):
        target = self._path(action.get("path"))
        if not target.is_file():
            raise HarnessError(f"文件不存在：{action.get('path')}")
        data = target.read_bytes()
        text = data[:MAX_READ_BYTES].decode("utf-8", "replace")
        if len(data) > MAX_READ_BYTES:
            text += f"\n…（只读取前 {MAX_READ_BYTES} 字节，共 {len(data)} 字节）"
        return text

    def _write(self, action):
        target = self._path(action.get("path"))
        content = action.get("content")
        if not isinstance(content, str):
            raise HarnessError("write 需要字符串 content。")
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file() and not action.get("replace"):
            existing = target.read_text(encoding="utf-8", errors="replace")
            if len(content) < len(existing):
                raise HarnessError(
                    f"{target.relative_to(self.workspace)} 已存在且比本次 write 更长；"
                    "如果只是补全，请用 append；确实要替换请传 replace=true。")
        target.write_text(content, encoding="utf-8", newline="")
        return f"已写入 {target.relative_to(self.workspace)}（{len(content)} 字符）"

    def _append(self, action):
        target = self._path(action.get("path"))
        content = action.get("content")
        if not isinstance(content, str):
            raise HarnessError("append 需要字符串 content。")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8", newline="") as handle:
            handle.write(content)
        return f"已追加 {target.relative_to(self.workspace)}（{len(content)} 字符）"

    def _run(self, action):
        command = action.get("command")
        if not isinstance(command, str) or not command.strip():
            raise HarnessError("run 需要非空 command。")
        if len(command) > 2000:
            raise HarnessError("命令超过 2000 字符；请先写到临时脚本（如 check.js），再运行该脚本。")
        timeout = action.get("timeout", 180)
        try:
            timeout = max(1, min(int(timeout), 600))
        except (TypeError, ValueError):
            timeout = 180
        env = dict(os.environ)
        env.setdefault("CI", "1")
        env.setdefault("npm_config_yes", "true")
        try:
            result = subprocess.run(command, shell=True, cwd=str(self.workspace), env=env,
                                    capture_output=True, encoding="utf-8", errors="replace",
                                    timeout=timeout)
        except subprocess.TimeoutExpired:
            raise HarnessError(f"命令超过 {timeout} 秒未结束：{command}") from None
        output = (result.stdout or "") + ("\n" + result.stderr if result.stderr else "")
        observation = f"exit={result.returncode}\n{_truncate(output.strip() or '（无输出）')}"
        if result.returncode:
            raise HarnessError(observation)
        return observation

    def _http(self, action):
        url = action.get("url")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            raise HarnessError("http 需要 http(s) URL。")
        method = str(action.get("method") or "GET").upper()
        data = action.get("body")
        payload = None
        if data is not None:
            payload = (data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)).encode("utf-8")
        request = urllib.request.Request(url, data=payload, method=method,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                body = response.read(16000).decode("utf-8", "replace")
                return f"HTTP {response.status}\n{body}"
        except urllib.error.HTTPError as exc:
            body = exc.read(8000).decode("utf-8", "replace")
            return f"HTTP {exc.code}\n{body}"
        except Exception as exc:
            raise HarnessError(f"HTTP 请求失败：{exc}") from None

    def execute(self, action):
        tool = action["tool"]
        if tool == "list":
            return self._list(action)
        if tool == "read":
            return self._read(action)
        if tool == "write":
            return self._write(action)
        if tool == "append":
            return self._append(action)
        if tool == "run":
            return self._run(action)
        if tool == "http":
            return self._http(action)
        raise HarnessError(f"未知工具：{tool}")

    # -- prompt ---------------------------------------------------------
    def _missing_outputs(self, task):
        missing = []
        for output in task.get("outputs", []):
            path = output.get("path")
            if path and not (self.workspace / PurePosixPath(path)).is_file():
                missing.append(path)
        return missing

    def _context_text(self, task, context):
        lines = ["## 任务", f"ID: {task.get('id')} · {task.get('title')}",
                 f"阶段/角色: {task.get('phase')} / {task.get('role')}",
                 "写入范围: " + "、".join(task.get("write_paths") or [])]
        if os.name == "nt":
            lines += ["命令在 Windows cmd.exe 中执行。使用工作台的读取工具查看文件，"
                      "避免 Bash 专用管道、环境变量赋值或临时路径。"]
        if task.get("completion_condition"):
            lines += ["验收条件:", task["completion_condition"]]
        if context.get("git_workflow") and task.get("phase") == "development":
            lines += ["独立分支上验证本任务。可查看其他分支了解接口；需要模拟尚未合并的接口时，"
                      "在本任务测试中使用替身。其他分支的源码由集成节点合入。"]
        retry = context.get("retry_feedback")
        upstream_feedback = (context.get("upstream_rework") or {}).get("feedback")
        if retry or upstream_feedback:
            lines += ["## 当前修复要求",
                      *[_truncate(note, 6000) for note in (retry, upstream_feedback) if note]]
        if task.get("phase") == "documentation":
            lines += ["根据当前仓库和上游已通过的交付证据写说明。验收仅要求核对文件或命令时，"
                      "完成核对和文档后提交结果。正式构建或发布由工作台的相应阶段完成。"]
        if context.get("acceptance_evidence"):
            lines += ["## 工作台已记录的实测结果",
                      _truncate(json.dumps(context["acceptance_evidence"], ensure_ascii=False), 8000)]
        outputs = [o.get("path") for o in task.get("outputs", []) if o.get("path")]
        if outputs:
            lines += ["必须产出的文件:", *[f"- {path}" for path in outputs]]
        commands = acceptance_commands(task)
        if commands:
            lines += ["验收/测试命令（必须实际运行）:", *[f"- {command}" for command in commands]]
        fixtures = fixture_paths(task)
        lines += ["测试数据:", *(f"- {path}" for path in fixtures)] if fixtures else \
                 ["测试数据: 计划未单列文件；请使用代码内自带的样例或自己构造并说明。"]
        upstream = context.get("upstream_files") or {}
        if upstream:
            lines.append("## 上游已实现文件（只读摘要）")
            for path, content in list(upstream.items())[:12]:
                lines.append(f"### {path}\n{_truncate(content, 3500)}")
        spec = context.get("spec_context") or {}
        if spec:
            lines.append("## 已确认方案摘要\n" + _truncate(json.dumps(spec, ensure_ascii=False)[:6000], 6000))
        return "\n".join(lines)

    def _prompt(self, task, context, history):
        lines = [self._context_text(task, context)]
        if history:
            lines.append("## 已执行动作与观察")
            for entry in history[-10:]:
                action = entry["action"]
                args = {k: v for k, v in action.items() if k != "content"}
                lines.append(f"动作: {json.dumps(args, ensure_ascii=False)}")
                if action.get("tool") == "write":
                    lines.append(f"写入长度: {len(action.get('content') or '')} 字符")
                lines.append("观察: " + _truncate(entry["observation"], 5000))
        missing = self._missing_outputs(task)
        if missing:
            lines.append("## 产物状态\n还缺少：" + "、".join(missing))
        else:
            lines.append("## 产物状态\n所有声明的产物都已存在。满足验收条件后立即返回 done；"
                         "不要继续重复 write 同一个文件。")
        lines.append("## 下一步\n返回一个 JSON 动作。输出还没齐全时不要 done。")
        return "\n\n".join(lines)

    # -- main loop ------------------------------------------------------
    def run(self, task, context=None):
        context = context or {}
        if agentchat_available(self.provider):
            return self._run_agentchat(task, context)
        history = []
        started = time.monotonic()
        for number in range(1, self.max_steps + 1):
            if time.monotonic() - started > self.max_seconds:
                raise HarnessError(f"Agent 超过 {self.max_seconds} 秒仍未完成。")
            if self.progress:
                self.progress(f"Agent 第 {number} 步")
            result = None
            for connection_attempt in range(2):
                try:
                    try:
                        result = self.provider.complete(self.model, self._prompt(task, context, history),
                                                        system=SYSTEM_PROMPT, max_output_tokens=8192, timeout=self.timeout)
                    except TypeError:
                        result = self.provider.complete(self.model, self._prompt(task, context, history),
                                                        system=SYSTEM_PROMPT, max_output_tokens=8192)
                    break
                except (ProviderConnectionError, ProviderTimeout) as exc:
                    if connection_attempt == 1:
                        raise
                    time.sleep(2 * (connection_attempt + 1))
                except ProviderOutputError as exc:
                    history.append({"action": {"tool": "output_limit"},
                                    "observation": "本次输出达到上限或为空。请把 write/append 的 content 缩小到 5000 字符以内，分多次写。"})
                    self._record(number, "output_limit", {"tool": "output_limit"}, False, str(exc))
                    result = None
                    break
            if result is None:
                if history and history[-1]["action"].get("tool") == "output_limit":
                    continue
                raise HarnessError("模型调用失败")
            self.usage["input_tokens"] += result.input_tokens
            self.usage["output_tokens"] += result.output_tokens
            try:
                action = parse_action(result.text)
            except HarnessError as exc:
                observation = (str(exc) + " 请缩小本次命令/内容，改成写文件或分块 append；"
                               "单条命令不超过 2000 字符。")
                self._record(number, "parse_error", {"tool": "parse_error"}, False, observation)
                history.append({"action": {"tool": "parse_error"}, "observation": observation})
                continue
            tool = action["tool"]
            if tool == "done":
                missing = self._missing_outputs(task)
                if missing:
                    observation = ("done 被拒绝：以下产物还不存在，请继续写或运行命令生成：\n"
                                   + "\n".join(f"- {path}" for path in missing))
                    history.append({"action": action, "observation": observation})
                    self._record(number, tool, action, False, observation)
                    continue
                summary = str(action.get("summary") or "任务完成")
                self._record(number, tool, action, True, summary)
                return HarnessResult(summary=summary, steps=self.steps, usage=dict(self.usage))
            try:
                observation = self.execute(action)
                ok = True
            except HarnessError as exc:
                observation, ok = str(exc), False
            self._record(number, tool, action, ok, observation)
            history.append({"action": action, "observation": observation})
        raise HarnessError(f"Agent 在 {self.max_steps} 步内没有完成。")

    def workspace_action(self, action_json: str) -> str:
        """Run a workspace action in JSON using tool, path, content, command, or URL."""
        number = len(self.steps) + 1
        action = {"tool": "parse_error"}
        try:
            if number > self.max_steps:
                raise HarnessError("已经达到工具步骤上限，请总结当前结果。")
            action = parse_action(action_json)
            observation = self.execute(action)
            success = True
        except (HarnessError, OSError, ValueError) as error:
            observation, success = str(error), False
        self._record(number, action["tool"], action, success, observation)
        return observation

    def _run_agentchat(self, task, context):
        instructions = (
            "使用 workspace_action 工具完成当前 Git 工作区任务。工具接受一个 JSON 字符串，"
            '支持 {"tool":"list","path":"."}、read、write、append、run、http。'
            "write 使用 path、content，可用 replace=true 替换已有文件。run 使用 command、timeout。"
            "请实际写入所需产物，运行适用的测试，阅读退出状态，完成后直接给出简短总结。"
            "集成和发布由本次任务及工作台的后续节点管理。"
        )
        if self.progress:
            self.progress("AutoGen 正在执行任务工具循环")
        result = run_agentchat(
            self.provider, self.model, "workspace_worker", instructions,
            self._context_text(task, context), self.workspace_action, self.max_steps,
        )
        if missing := self._missing_outputs(task):
            raise HarnessError("AutoGen 未提交所需文件：" + "、".join(missing))
        for message in result.messages:
            if message.models_usage:
                self.usage["input_tokens"] += message.models_usage.prompt_tokens
                self.usage["output_tokens"] += message.models_usage.completion_tokens
        summary = result.messages[-1].content if result.messages else ""
        summary = summary if isinstance(summary, str) and summary.strip() else "工具循环结束，交由工作台校验"
        return HarnessResult(summary=summary, steps=self.steps, usage=dict(self.usage))

    def _record(self, number, tool, action, ok, observation):
        step = HarnessStep(number=number, tool=tool, args={k: v for k, v in action.items() if k != "content"},
                           ok=ok, observation=_truncate(observation, 4000))
        self.steps.append(step)
        if self.on_event:
            self.on_event(step)
