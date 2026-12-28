"""Native Tencent CLI transport and logs for nodes in the existing workbench."""
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import re
from shutil import which
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Condition, Event, Lock, Thread
from time import monotonic
from uuid import uuid4

from .agent_client import AgentConfigurationError, AgentError, EvaluationFormatError, _INSTRUCTIONS
from .cli_records import command_record

_scope = ContextVar("workbench_cli_node", default=None)
_preview = ContextVar("codebuddy_preview", default=None)
_project = ContextVar("workbench_cli_project", default=None)
_call_deadline = ContextVar("workbench_cli_deadline", default=None)
ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
SESSION = re.compile(r"[a-f0-9-]{20,64}", re.I)
CLI_TIMEOUT_SECONDS = 600
CLI_QUIET_SECONDS = 90


def interrupted_reply(value):
    """The desktop CLI may mark an unfinished AskUserQuestion as success."""
    return isinstance(value, str) and value.strip().casefold() == "interrupted by user"


class RepeatedToolDenial(AgentError):
    """A non-interactive shell is unavailable. Continue via project tools."""


def message_blocks(event):
    """A provider can stream plain status text between structured tool events."""
    message = event.get("message") if isinstance(event, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    return content if isinstance(content, list) else []


class ShellAccess:
    def __init__(self):
        self.pending = {}
        self.denied = set()

    def observe(self, event):
        for entry in message_blocks(event):
            if not isinstance(entry, dict):
                continue
            if entry.get("type") == "tool_use" and entry.get("id"):
                self.pending[str(entry["id"])] = entry.get("name")
            if entry.get("type") != "tool_result":
                continue
            name = self.pending.pop(str(entry.get("tool_use_id")), None)
            if name not in ("Bash", "PowerShell"):
                continue
            # A normal program failure, including an OS path permission error,
            # must remain available to the model for diagnosis.
            if not entry.get("is_error"):
                self.denied.discard(name)
            elif str(entry.get("content", "")).strip().strip("`").strip().casefold() == "permission denied":
                if name in self.denied:
                    raise RepeatedToolDenial(
                        name + " 在当前无交互会话中不可用。之前的文件已保留，请直接使用项目工具，"
                        "或返回 checks 让工作台执行。不要在原终端重复请求。")
                self.denied.add(name)


class CodeBuddyRecoveryRequired(AgentError):
    """The call stopped without a result; keep candidates and wait for deliberate retry."""


def _stop_owned_cli(process, executable):
    if process.poll() is not None:
        return
    if os.name == "nt":
        tool = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
        try:
            # Only this still-live Popen PID, never all shells or Node processes.
            subprocess.run([str(tool), "/PID", str(process.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            pass
    if process.poll() is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass



@contextmanager
def _call_stopper(process, executable):
    """Stop only a CLI owned by this call; a late watchdog cannot hit a reused handle."""
    job = None
    if os.name == "nt":
        from .outcome.windows_child import K, cli_job

        job = cli_job(process)
    guard = Lock()
    released = False

    def stop():
        nonlocal released
        with guard:
            if released:
                return
            if job and K.TerminateJobObject(job, 1):
                released = True
                return
            _stop_owned_cli(process, executable)

    try:
        yield stop
    finally:
        with guard:
            released = True
            if job:
                K.CloseHandle(job)


@contextmanager
def _cli_scratch(report):
    """A late Windows directory handle must not mask the model result or interrupt reason."""
    folder = TemporaryDirectory(prefix="se-agent-codebuddy-")
    try:
        yield folder.name
    finally:
        try:
            folder.cleanup()
        except OSError:
            # The CLI may still be releasing its working directory. Only retry
            # cleaning this call's own TemporaryDirectory, never arbitrary files.
            def finish():
                for delay in (0.25, 1.0, 3.0):
                    Event().wait(delay)
                    try:
                        folder.cleanup()
                        return
                    except OSError:
                        continue
            Thread(target=finish, name="cli-scratch-cleanup", daemon=True).start()
            report("diagnostic", "Windows 正在释放本次调用的临时目录，稍后重试清理。")


def _cli_control_response(event):
    request_id = event.get("request_id")
    if not isinstance(request_id, str) or not ID.fullmatch(request_id):
        raise AgentError("CodeBuddy sent a permission/control request without a valid request ID.")
    request = event.get("request")
    response = dict(request_id=request_id)
    if isinstance(request, dict) and request.get("subtype") == "can_use_tool":
        token = request.get("tool_use_id")
        response.update(subtype="success", response={
            "allowed": False,
            "reason": "This workbench does not grant interactive tool permissions. "
                      "Use only the configured file tools. The workbench runs its validation commands.",
            "tool_use_id": token if isinstance(token, str) else "",
        })
    else:
        response.update(subtype="error", error="Unsupported CodeBuddy control request")
    return dict(type="control_response", response=response)


@contextmanager
def cli_node(scope, owner, node, *, project_id=None, remaining=None, steward_job=None):
    from .outcome import task_models

    token = _scope.set((scope, str(owner), str(node)))
    project_token = _project.set(project_id)
    limit = _call_deadline.set(monotonic() + max(0,remaining) if remaining is not None else _call_deadline.get())
    try:
        with task_models.steward(steward_job):
            yield
    finally:
        _call_deadline.reset(limit)
        _project.reset(project_token)
        _scope.reset(token)


def find_codebuddy():
    path = os.environ.get("SE_AGENT_CODEBUDDY_EXECUTABLE")
    if path:
        binary = Path(path).expanduser().resolve()
        if binary.is_file():
            return binary
        raise AgentConfigurationError("指定的 CodeBuddy CLI 不存在。")
    for name in ("codebuddy", "cbc", "buddycn.cmd"):
        found = which(name)
        if found:
            return Path(found).resolve()
    raise AgentConfigurationError("找不到 CodeBuddy，请设置 SE_AGENT_CODEBUDDY_EXECUTABLE。")


class CodeBuddy:
    """The workbench talks to the authenticated desktop CLI using JSONL."""
    model = "CodeBuddy CLI"
    execution_backend = "codebuddy"
    base_url = ""
    api_key = None
    supports_project_tools = True
    supports_repair_briefs = True
    supports_check_selection = True

    @property
    def supports_references(self):
        return self.execution_backend == "codex" or self.executable.stem.lower() == "buddycn"

    def __init__(self, database_path, executable=None):
        self.executable = Path(executable or find_codebuddy())
        self.database_path = str(database_path)
        self.condition = Condition()
        self.active = {}
        self._catalog = None
        self._query("CREATE TABLE IF NOT EXISTS cli_preferences(id INTEGER PRIMARY KEY, model TEXT, effort TEXT)")
        rows = self._query("SELECT model,effort FROM cli_preferences WHERE id=1")
        self.selection = rows[0] if rows else ("", "")
        self._query("""CREATE TABLE IF NOT EXISTS node_events(
            seq INTEGER PRIMARY KEY, scope TEXT NOT NULL, owner TEXT NOT NULL, node TEXT NOT NULL,
            kind TEXT NOT NULL, body TEXT NOT NULL, stamp TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        self._query("""CREATE INDEX IF NOT EXISTS node_events_lookup
            ON node_events(scope, owner, node, seq)""")

    def _query(self, sql, args=()):
        with self.condition:
            db = sqlite3.connect(self.database_path, timeout=15)
            try:
                with db:
                    return db.execute(sql, args).fetchall()
            finally:
                db.close()

    def _record(self, target, kind, value):
        from .outcome.protocol import redact
        value = redact(command_record(value) if kind == "cli" else value)
        self._query("INSERT INTO node_events(scope,owner,node,kind,body) VALUES (?,?,?,?,?)",
                    (*target, kind, json.dumps(value, ensure_ascii=False)))

    def conversation(self, target, after=0):
        """Page the handoffs, not individual streaming tokens or tool payloads."""
        self._validate(target)
        rows = self._query(
            "SELECT seq,kind,body,stamp FROM node_events WHERE scope=? AND owner=? AND node=? "
            "AND seq>? AND (kind IN ('prompt','human') OR "
            "(kind='cli' AND json_extract(body,'$.type')='result')) ORDER BY seq LIMIT 51",
            (*target, after))
        from .outcome.protocol import redact
        events = []
        for seq, kind, body, stamp in rows[:50]:
            item = redact(json.loads(body))
            if kind == "cli":
                kind = "error" if item.get("is_error") else "reply"
                item = item.get("result") or "CLI 没有返回正文。"
            if not isinstance(item, str):
                item = json.dumps(item, ensure_ascii=False)
            events.append(dict(seq=seq, kind=kind, body=item, time=stamp))
        return dict(events=events, more=len(rows)>50)

    def in_progress(self, target, project_id):
        """A process can still be draining after interruption was requested."""
        self._validate(target)
        with self.condition:
            state = self.active.get(target)
            return bool(project_id and state and state.get("project_id") == project_id)

    def writer_update(self, run, task, project_id, workspace):
        """Only the live writer for this project and checkout may supply a progress note."""
        with self.condition:
            state = self.active.get(("task", str(run), str(task)))
            if (project_id and state and state.get("project_id") == project_id
                    and state.get("workspace") == str(workspace) and not state["interrupted"].is_set()):
                return state.get("writer_update")

    def interruptible(self, target, project_id):
        self._validate(target)
        with self.condition:
            state = self.active.get(target)
            if not state or target[0] != "task" or not project_id or state.get("project_id") != project_id:
                return {}
            if state["interrupted"].is_set():
                return {"stop_pending": True}
            return {"stop_token":state["call_token"]} if state.get("stop_process") else {}

    def events(self, target, after=0, parent=None, *, project_id=None):
        from .outcome.protocol import redact
        self._validate(target)
        events = self._query(
            "SELECT seq,node,kind,body,stamp FROM node_events WHERE scope=? AND owner=? AND node=? "
            "AND seq>? ORDER BY seq LIMIT 300", (*target, after))
        parent = parent or target[2]
        self._validate((*target[:2], parent))
        rows = self._query(
            "SELECT DISTINCT node FROM node_events WHERE scope=? AND owner=? AND substr(node,1,?)=? ORDER BY node",
            (*target[:2], len(parent)+1, parent+":"))
        recovery = self._recovery_pending(target, project_id)
        with self.condition:
            state = self.active.get(target)
            scoped = bool(state and project_id and state.get("project_id") == project_id)
            stoppable = scoped and target[0] == "task" and state.get("stop_process") and not state["interrupted"].is_set()
            quiet = int(max(0, monotonic() - state["last_activity"])) if state else 0
            return {"stop_token": state["call_token"] if stoppable else None,
                    "stop_pending": scoped and state["interrupted"].is_set(),
                    "quiet_seconds": quiet,
                    "quiet_warning": bool(state and not state.get("waiting") and quiet >= CLI_QUIET_SECONDS),
                    "recovery_pending": recovery and not state,
                    "children": [entry[0] for entry in rows],
                    "events": [
                        dict(seq=seq, node=node, kind=kind, time=stamp,
                             body=redact(command_record(json.loads(body)) if kind == "cli" else json.loads(body)))
                        for seq, node, kind, body, stamp in events
                    ],
                    "active": bool(state), "waiting": bool(state and state["waiting"]),
                    "pending_takeover": bool(state and state["pause"] and not state["waiting"]),
                    "workspace": state.get("workspace") if state and state["waiting"] else None}

    @staticmethod
    def _validate(target):
        if len(target) != 3 or target[0] not in {"workflow", "task"} or any(
            not isinstance(key, str) or not ID.fullmatch(key) for key in target
        ):
            raise ValueError("节点地址无效。")

    def _recovery_pending(self, target, project_id):
        if target[0] != "task" or not isinstance(project_id, str) or not ID.fullmatch(project_id):
            return False
        rows = self._query(
            "SELECT json_extract(body,'$.status') FROM node_events WHERE scope=? AND owner=? AND node=? "
            "AND kind='recovery' AND json_extract(body,'$.project_id')=? ORDER BY seq DESC LIMIT 1",
            (*target, project_id))
        return bool(rows and rows[0][0] == "pending")

    def control(self, target, action, message=None, *, project_id=None, call_token=None):
        self._validate(target)
        stop = None
        with self.condition:
            state = self.active.get(target)
            if action == "note":
                if not isinstance(message, str) or not message.strip() or len(message) > 12000:
                    raise ValueError("请输入有效的节点要求。")
                if project_id and target[0] == "task" and not (
                        (state and state.get("project_id") == project_id) or
                        (not state and self._recovery_pending(target, project_id))):
                    raise ValueError("This task is not active or waiting for recovery in this project.")
                note = {"action": "note", "text": message.strip()}
                if project_id:
                    note["project_id"] = project_id
                self._record(target, "human", note)
            elif action == "stop_call":
                if (target[0] != "task" or not project_id or not state or state.get("project_id") != project_id
                        or not call_token or call_token != state.get("call_token") or not state.get("stop_process")
                        or state["interrupted"].is_set()):
                    raise ValueError("The active call changed or does not belong to this project. Refresh and try again.")
                stop = state["stop_process"]
                state["interrupted"].set()
                self._record(target, "human", {"action":"stop_call","text":"已请求停止本次 CLI 调用，不自动重试。","project_id":project_id})
            elif not state:
                raise ValueError("节点当前没有运行中的 CLI 调用。")
            elif action == "takeover":
                state["pause"] = True
                self._record(target, "human", {"action": "takeover", "text": "已申请接管，等待本次命令停稳。"})
            elif action == "continue" and state["waiting"]:
                state["pause"] = False
                state["recheck"] = True
                self._record(target, "human", {"action": "continue", "text": "已交还当前节点，继续复核。"})
                self.condition.notify_all()
            else:
                raise ValueError("当前节点还未停稳。")
        if stop:
            stop()
        return self.events(target, project_id=project_id)

    def _notes(self, target):
        nodes = (target[2], target[2].split(":", 1)[0])
        rows = self._query("SELECT seq,body FROM node_events WHERE scope=? AND owner=? AND node IN (?,?) "
                           "AND kind='human' ORDER BY seq DESC LIMIT 30", (*target[:2], *nodes))
        project_id = _project.get()
        return [(seq, item["text"]) for seq, raw in reversed(rows)
                if (item := json.loads(raw))["action"] == "note" and
                (not item.get("project_id") or item["project_id"] == project_id)]

    def catalog(self, refresh=False):
        from .codebuddy_models import discover
        if refresh or self._catalog is None:
            self._catalog = discover(self.executable)
        return self._catalog

    def configure(self, action, model, effort):
        if model or effort:
            match = next((m for m in self.catalog()["models"] if m["id"] == model), None)
            if not match or (effort and effort not in match["levels"]):
                raise AgentConfigurationError("该模型或思考深度不可用，请刷新模型列表。")
        if action == "test":
            token = _preview.set((model, effort))
            try:
                return {"ok": self("connection_probe", {}).get("ok") is True}
            finally:
                _preview.reset(token)
        if action != "save":
            raise AgentConfigurationError("未知的 CodeBuddy 设置操作。")
        with self.condition:
            self._query("INSERT OR REPLACE INTO cli_preferences VALUES(1,?,?)", (model, effort))
            self.selection = (model, effort)
        return dict(model=model, effort=effort)

    def _desktop_entry(self):
        home = self.executable.parent.parent
        desktop = home / "CodeBuddy CN.exe"
        entry = home / "resources" / "app" / "out" / "cli.js"
        prefix = [str(desktop), str(entry)] if desktop.is_file() and entry.is_file() else [str(self.executable)]
        return [*prefix, "--cli", "--"]

    @staticmethod
    def _environment(executable):
        env = dict(os.environ)
        env.pop("SE_AGENT_API_KEY", None)
        if Path(executable).name.lower() == "codebuddy cn.exe":
            env["ELECTRON_RUN_AS_NODE"] = "1"
            env.pop("VSCODE_DEV", None)
        return env

    def launcher_ready(self, timeout):
        """Probe only the selected CN launcher, with no prompt or project files."""
        if self.execution_backend != "codebuddy" or self.executable.stem.lower() != "buddycn":
            return False
        args = self._desktop_entry() + ["--help"]
        command, executable = self._command_line(args, args[0])
        try:
            result = subprocess.run(
                command, executable=executable, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, cwd=str(self.executable.resolve().parent),
                timeout=timeout, encoding="utf8", errors="replace",
                env=self._environment(executable), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        text = result.stdout.casefold()
        return (result.returncode == 0 and "codebuddy" in text and "--help" in text
                and "resident agent service needs a product file" not in text)

    def _arguments(self, *, mode, session=None, permissions=()):
        executable = str(self.executable)
        args = [executable]
        if self.executable.stem.lower() == "buddycn":
            args = self._desktop_entry()
            executable = args[0]
            # Print mode has no user at a terminal. The workbench relays
            # product questions through its own interruptible conversation.
            args.extend(["-p", "--agent-mode", mode, "--disallowedTools", "AskUserQuestion"])
            from .outcome.project_tools import flags
            args.extend(flags(mode=mode))
        else:
            args.extend(["-p", "--verbose"])
            model, effort = _preview.get() or self.selection
            if model:
                args.extend(["--model", model])
            if effort:
                args.extend(["--effort", effort])
            if mode == "ask":
                # Standalone CodeBuddy Code has no --agent-mode. Keep review read-only.
                args.extend(["--permission-mode", "default", "--tools", "Read,Glob,Grep",
                             "--disallowedTools", "Write,Edit,NotebookEdit,Bash,PowerShell,Agent"])
            elif mode == "craft":
                args.extend(["--tools", "Read,Glob,Grep,Write,Edit",
                             "--disallowedTools", "Bash,PowerShell,Agent,NotebookEdit"])
            else:
                raise AgentConfigurationError("未知的 CodeBuddy 运行模式。")
        args.extend(["--input-format", "stream-json", "--output-format", "stream-json"])
        if session:
            if not SESSION.fullmatch(session):
                raise AgentError("CodeBuddy 返回了无法恢复的会话编号。")
            args.extend(["--resume", session])
        if mode == "craft":
            args.extend(["--permission-mode", "acceptEdits"])
        # For the installed npm shim, own Node directly; killing cmd.exe alone
        # can leave its descendant alive and holding the stream open.
        shim = Path(self.executable)
        entry = shim.parent.parent / "@tencent-ai/codebuddy-code/bin/codebuddy"
        if shim.suffix.lower() == ".cmd" and shim.parent.name == ".bin" and entry.is_file():
            node = which("node")
            if not node:
                raise AgentConfigurationError("Node.js is required for the CodeBuddy npm CLI.")
            return [node, str(entry), *args[1:]], node
        return self._command_line(args, executable)

    @staticmethod
    def _command_line(args, executable):
        if Path(executable).suffix.lower() in {".cmd", ".bat"}:
            if any(re.search(r'[%!&|<>^"\r\n]', item) for item in args):
                raise AgentConfigurationError("批处理 CLI 路径或参数包含不支持的字符。")
            shell = os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
            return subprocess.list2cmdline([shell]) + ' /d /s /c "' + subprocess.list2cmdline(args) + '"', shell
        return args, executable

    def _events(self, stream):
        return stream

    def _send_prompt(self, stream, prompt):
        stream.write(json.dumps({"type":"user","message":{"role":"user","content":prompt}}, ensure_ascii=False)+"\n")
        # The CodeBuddy CN desktop launcher buffers all non-TTY input for
        # --print before it starts its agent. Standalone CodeBuddy instead
        # needs the pipe left open for control_request replies.
        if self.executable.stem.lower() == "buddycn":
            stream.close()
        else:
            stream.flush()

    def _execute(self, workdir, prompt, on_event, *, mode, session, permissions):
        command, executable = self._arguments(mode=mode, session=session, permissions=permissions)
        final = None
        target = _scope.get()
        in_flight = None
        seen_event = False
        launcher_failed = False
        env = self._environment(executable)
        from .outcome import toolchain
        if mode == "craft":
            env.update(toolchain.environment())
        try:
            with (
                subprocess.Popen(command, executable=executable, cwd=workdir, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                                 encoding="utf-8", errors="replace") as process,
                _call_stopper(process, executable) as stop_only_this_call,
            ):
                expired = Event()

                if target:
                    with self.condition:
                        in_flight = self.active.get(target)
                        if in_flight:
                            in_flight.update(stop_process=stop_only_this_call, call_token=uuid4().hex,
                                             last_activity=monotonic())

                # For a project-budgeted call, distinguish a silent process from
                # a long-running agent that is still returning tools or replies.
                newest = monotonic()
                deadline = _call_deadline.get()
                # A long document can stay completely silent while the CLI buffers
                # its first response. Still bound it by the remaining project budget.
                quiet = CLI_TIMEOUT_SECONDS
                if target and target[0] == "workflow" and target[2].startswith("confirm:"):
                    quiet *= 2
                from .outcome.resources import active_window
                window = active_window()
                if window:
                    # The shared clock follows a live budget adjustment and other active calls.
                    deadline = float("inf")
                elif deadline is None:
                    deadline = newest + quiet
                depleted = Event()
                done = Event()
                def expire():
                    while not done.is_set():
                        delay = min(deadline, newest + quiet) - monotonic()
                        if window:
                            available = window()
                            if available <= 0:
                                depleted.set()
                            delay = min(delay, available, 1.0)
                        if delay > 0:
                            done.wait(delay)
                            continue
                        # A launcher can exit before a child releases the output pipe.
                        if not done.is_set():
                            expired.set()
                            stop_only_this_call()
                        return

                Thread(target=expire, name="cli-watchdog", daemon=True).start()
                try:
                    self._send_prompt(process.stdin, prompt)
                    answered = set()
                    access = (ShellAccess() if target and target[0] == "task"
                              and mode == "craft" and self.execution_backend == "codebuddy" else None)
                    for line in self._events(process.stdout):
                        try:
                            event = json.loads(line)
                        except ValueError:
                            if not seen_event and "resident agent service needs a product file" in line.casefold():
                                launcher_failed = True
                            on_event("diagnostic", line.rstrip())
                            continue
                        if not isinstance(event, dict):
                            continue
                        kind = event.get("type")
                        if kind:
                            seen_event = True
                            newest = monotonic()
                        if kind == "control_request":
                            response = _cli_control_response(event)
                            request_id = response["response"]["request_id"]
                            if request_id in answered:
                                raise AgentError("CodeBuddy repeated a control request ID.")
                            if process.stdin.closed:
                                if final is None:
                                    on_event("cli", event)
                                    raise AgentError("CodeBuddy 桌面版单次调用无法交互授权。请使用工作台代执行项目命令。")
                                raise AgentError("CodeBuddy requested permission after the result.")
                            process.stdin.write(json.dumps(response) + "\n")
                            process.stdin.flush()
                            answered.add(request_id)
                            on_event("cli", event)
                            on_event("status", "CodeBuddy control request declined; no extra permission granted.")
                        else:
                            if kind == "result":
                                final = event
                                if in_flight:
                                    with self.condition:
                                        in_flight.update(stop_process=None,call_token=None)
                                if not process.stdin.closed:
                                    process.stdin.close()
                            on_event("cli", event)
                            if access:
                                access.observe(event)
                    code = process.wait()
                finally:
                    done.set()
                    if in_flight:
                        with self.condition:
                            in_flight.update(stop_process=None,call_token=None)
                    if process.poll() is None:
                        stop_only_this_call()
        except OSError as exc:
            if not (in_flight and in_flight["interrupted"].is_set()) and not (
                    "expired" in locals() and expired.is_set()):
                raise AgentError("无法启动或读取 " + self.model + "：" + str(exc)) from exc
        if in_flight and in_flight["interrupted"].is_set():
            raise CodeBuddyRecoveryRequired("已人工停止这个 CLI 调用。候选文件与记录保留，请补充要求后从当前节点重试。")
        if expired.is_set():
            if depleted.is_set() or (_call_deadline.get() is not None and monotonic() >= deadline):
                from .outcome.protocol import Blocked
                raise Blocked("budget", self.model + " 已用完本轮执行时间预算，保留现场。")
            raise CodeBuddyRecoveryRequired(self.model + " 调用超时，长时间没有收到新的执行结果，已保留现场。")
        if (not final and not seen_event and launcher_failed and self.execution_backend == "codebuddy"
                and self.executable.stem.lower() == "buddycn"):
            from .outcome.protocol import Blocked
            raise Blocked("service", "CodeBuddy CN 的本地服务缺少启动所需的产品文件，未返回模型结果。"
                          "The resident agent service needs a product file before it can start.")
        if code or not final or final.get("is_error"):
            raise AgentError(self._failure_message(code, final))
        if interrupted_reply(final.get("result")):
            raise CodeBuddyRecoveryRequired(
                "CodeBuddy 返回中断标记，本次没有可用结果。需要用户决定的问题请交给主理人对话。"
            )
        return str(final.get("result", "")), final.get("session_id")

    @staticmethod
    def _failure_message(code, final):
        event = final or {}
        errors = event.get("errors")
        # A failed stream can end with the agent's unfinished answer in result.
        # Keep that text in the event log, but classify the actual provider error.
        diagnostics = []
        for item in errors if isinstance(errors, list) else [errors]:
            message = item.get("message") if isinstance(item, dict) else item
            if isinstance(message, str) and message.strip():
                diagnostics.append(message.strip())
        detail = " ".join(diagnostics) or event.get("result") or ""
        if "authentication required" in str(detail).lower():
            return "CodeBuddy CLI 尚未登录，请在本机运行 codebuddy，输入 /login 完成授权后重试。"
        if not detail and not final:
            detail = "未收到 stream-json 的 result 事件，请检查 CLI 路径和参数兼容性。"
        return f"CodeBuddy 执行未完成（退出码 {code}）。{str(detail)[:400]}"

    def run(self, prompt, *, workdir=None, mode="ask", permissions=(), progress=None):
        target = _scope.get()
        project_id = _project.get()
        if target:
            with self.condition:
                if target in self.active:
                    raise AgentError("该节点已有 CLI 正在执行。")
                state = self.active[target] = {"pause": False, "waiting": False, "recheck": False,
                    "workspace":str(workdir) if workdir else None, "project_id":project_id, "last_activity":monotonic(),
                    "stop_process":None, "call_token":None, "interrupted":Event()}
        session = None
        initial = prompt
        pending_tools = {}
        collect_sources = None

        def on_event(kind, data):
            if target:
                note = None
                if mode == "craft" and kind == "cli" and isinstance(data, dict):
                    item = data.get("item") or {}
                    if (data.get("type") == "item.completed" and isinstance(item, dict)
                            and item.get("type") == "agent_message"):
                        note = item.get("text")
                    elif data.get("type") == "assistant":
                        note = " ".join(p["text"] for p in message_blocks(data) if isinstance(p, dict)
                                        and p.get("type") == "text" and isinstance(p.get("text"), str))
                with self.condition:
                    state["last_activity"] = monotonic()
                    if isinstance(note, str) and note.strip() and not note.lstrip().startswith(("{", "[", "```")):
                        from .outcome.protocol import redact

                        state["writer_update"] = redact(note.strip())
                self._record(target, kind, data)
            if collect_sources and kind == "cli" and isinstance(data, dict) and (
                data.get("type") in ("item.completed", "result") or
                any(isinstance(i, dict) and i.get("type") == "tool_result" for i in message_blocks(data))
            ):
                collect_sources()
            if progress and kind == "cli" and isinstance(data, dict):
                for item in message_blocks(data):
                    if not isinstance(item, dict):
                        continue
                    from .studio.activity import describe, completion
                    if item.get("type") == "tool_use":
                        title = describe(item)
                        pending_tools[str(item.get("id"))] = title
                        progress(title)
                    if item.get("type") == "tool_result":
                        request = pending_tools.pop(str(item.get("tool_use_id")), None)
                        progress(completion(item, request))

        try:
            if target and self._recovery_pending(target, project_id):
                self._record(target, "recovery", {"status":"retrying","project_id":project_id,"text":"人工作业恢复，保留之前的记录。"})
            with _cli_scratch(on_event) as empty, ExitStack() as stack:
                from .outcome import references, source_tools, sourcing, toolchain
                scope = sourcing.current() if self.supports_references else None
                project_tools = mode == "craft" and workdir and self.executable.stem.lower() == "buddycn"
                catalog = self.supports_references and (toolchain.researching() or
                                                        (mode == "craft" and bool(target) and target[0] == "task"))
                access = scope.access(mode == "craft" and bool(workdir), catalog=catalog) if scope else {}
                if project_tools or catalog or access or (references.current() and self.supports_references):
                    from .outcome.project_tools import HINT, session as tool_session
                    collect_sources = stack.enter_context(tool_session(
                        workdir or empty, empty, _call_deadline.get(), read_only=not project_tools,
                        catalog=catalog, access=access,
                    ))
                    # The authored dispatch already includes its technical envelope and was logged
                    # before entering the CLI. Keep tool permissions, never append a second brief.
                    if not references.authored():
                        if access:
                            initial += source_tools.guidance(access)
                        if project_tools and target and target[0] == "task":
                            initial += "\n\n" + HINT
                        elif catalog:
                            initial += ('\n可用 se_project 的 project_discover，传 commands 命令名数组，按需比较本机工具。'
                                        '只返回发现状态，不等于实测。')
                while True:
                    notes = self._notes(target) if target else []
                    prompt = initial
                    if notes:
                        prompt += "\n\n人工补充要求：\n" + "\n".join(text for _, text in notes)
                    on_event("prompt", prompt)
                    from .outcome.dialog import account_call
                    try:
                        with account_call():
                            result, session = self._execute(workdir or empty, prompt, on_event,
                                                            mode=mode, session=session, permissions=permissions)
                    except Exception as exc:
                        if target:
                            try:
                                self._record(target, "failure", {"message": str(exc) or type(exc).__name__})
                            except sqlite3.Error:
                                pass
                        raise
                    if not target:
                        return result
                    with self.condition:
                        if state["pause"]:
                            state["waiting"] = True
                            self.condition.notify_all()
                        while state["pause"]:
                            self.condition.wait()
                        state["waiting"] = False
                        again = state["recheck"] or self._notes(target) != notes
                        state["recheck"] = False
                        if not again:
                            return result
                        self._record(target, "status", "继续当前 CLI 会话，纳入人工补充和工作区变更。")
        except CodeBuddyRecoveryRequired as error:
            if target and target[0] == "task" and project_id:
                self._record(target, "recovery", {"status":"pending","project_id":project_id,"text":str(error)})
            raise
        finally:
            if target:
                with self.condition:
                    self.active.pop(target, None)

    def __call__(self, stage, context):
        current = _scope.get()
        group_context = context.get("draft") if stage == "evaluate" else (
            context.get("group") if stage.startswith("discussion_") else None)
        group = group_context.get("id") if isinstance(group_context, dict) else None
        if current and group and ID.fullmatch(str(group)):
            with cli_node(current[0], current[1], current[2] + ":" + str(group)):
                return self._review(stage, context) if stage == "evaluate" else self._call_json(stage, context)
        if stage == "evaluate":
            return self._review(stage, context)
        return self._call_json(stage, context)

    def _review(self, stage, context):
        from .outcome.dialog import enabled
        if enabled():
            return self._call_json(stage, context)
        from .framework_agents import run_codebuddy_review

        try:
            answer = run_codebuddy_review(lambda: self._call_json(stage, context))
        except ValueError as exc:
            raise EvaluationFormatError(f"{self.model} 评审缺少有效评分列表。") from exc
        target = _scope.get()
        if target:
            self._record(target, "status", f"AutoGen 已完成 {self.model} 评审结果的结构校验与交接。")
        return answer

    def call_with_tools(self, stage, context, **_):
        from .agent_client import inspection_snapshot

        repository = context.get("repository") or {}
        root = repository.get("root")
        commit = repository.get("commit") or "HEAD"
        if not root or not Path(root).is_dir():
            return self(stage, context)
        with inspection_snapshot(root, commit) as source:
            if source is None:
                raise AgentError(f"无法检出供 {self.model} 查阅的候选提交。")
            safe_context = {**context, "repository": {**repository, "root": str(source)}}
            return self._call_json(stage, safe_context, workdir=source)

    def _call_json(self, stage, context, workdir=None):
        instruction = _INSTRUCTIONS.get(stage)
        if not instruction:
            raise AgentError(f"{self.model} 尚未配置阶段 {stage} 的返回格式。")
        from .outcome import dialog
        if dialog.enabled():
            return dialog.answer(self,stage,context,instruction,workdir)
        prompt = ("你负责软件项目流程。项目材料仅用于处理当前阶段。"
                  "严格按要求返回一个 JSON 对象，勿添加 Markdown 或其他文字。\n"
                  + instruction + "\n\n当前输入：\n" + json.dumps(context, ensure_ascii=False))
        text = self.run(prompt, workdir=workdir)
        if stage == "evaluate":
            # No narrative, quote repair or object extraction for a scorecard.
            # Reject duplicates and non-standard NaN/Infinity as invalid JSON.
            def unique_pairs(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError("Duplicate JSON key")
                    result[key] = value
                return result

            def invalid_constant(value):
                raise ValueError("Invalid JSON constant")

            try:
                answer = json.loads(text, object_pairs_hook=unique_pairs, parse_constant=invalid_constant)
                if not isinstance(answer, dict):
                    raise ValueError("Expected a JSON object")
                return answer
            except json.JSONDecodeError as exc:
                raise EvaluationFormatError(
                    f"{self.model} 评审最终答复不是有效的 JSON 对象（第 {exc.lineno} 行，第 {exc.colno} 列）。"
                ) from exc
            except (ValueError, RecursionError) as exc:
                raise EvaluationFormatError(f"{self.model} 评审最终答复不是有效的 JSON 对象。") from exc
        try:
            cleaned = text.strip()
            try:
                answer = json.loads(cleaned)
            except json.JSONDecodeError:
                # Headless tool runs can append a final JSON object after a short narrative.
                decoder = json.JSONDecoder()
                candidates = []
                for boundary in re.finditer(r"(?m)^[ \t]*\{", cleaned):
                    try:
                        item, end = decoder.raw_decode(cleaned, boundary.end() - 1)
                    except json.JSONDecodeError:
                        continue
                    if cleaned[end:].strip() in ("", "```"):
                        candidates.append(item)
                if len(candidates) != 1:
                    raise ValueError("Expected one final JSON object")
                answer, = candidates
            if not isinstance(answer, dict):
                raise ValueError("Expected a JSON object")
            if stage == "challenge":
                question = answer["question"]
                if not isinstance(question, str) or not question.strip():
                    raise ValueError("Expected a question")
                return question
            return answer
        except (ValueError, IndexError, KeyError) as exc:
            raise AgentError(f"{self.model} 在 {stage} 未返回有效 JSON，对话记录已保留。") from exc
