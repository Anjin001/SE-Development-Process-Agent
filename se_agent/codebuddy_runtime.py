"""Native Tencent CLI transport and logs for nodes in the existing workbench."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import re
from shutil import which
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Condition, Event, Timer

from .agent_client import AgentConfigurationError, AgentError, _INSTRUCTIONS

_scope = ContextVar("workbench_cli_node", default=None)
ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
SESSION = re.compile(r"[a-f0-9-]{20,64}", re.I)


@contextmanager
def cli_node(scope, owner, node):
    token = _scope.set((scope, str(owner), str(node)))
    try:
        yield
    finally:
        _scope.reset(token)


def find_codebuddy():
    path = os.environ.get("SE_AGENT_CODEBUDDY_EXECUTABLE")
    if path:
        binary = Path(path).expanduser().resolve()
        if binary.is_file():
            return binary
        raise AgentConfigurationError("指定的 CodeBuddy CLI 不存在。")
    for name in ("buddycn.cmd", "codebuddy", "cbc"):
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

    def __init__(self, database_path, executable=None):
        self.executable = Path(executable or find_codebuddy())
        self.database_path = str(database_path)
        self.condition = Condition()
        self.active = {}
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
        events = []
        for seq, kind, body, stamp in rows[:50]:
            item = json.loads(body)
            if kind == "cli":
                kind = "error" if item.get("is_error") else "reply"
                item = item.get("result") or "CLI 没有返回正文。"
            if not isinstance(item, str):
                item = json.dumps(item, ensure_ascii=False)
            events.append(dict(seq=seq, kind=kind, body=item, time=stamp))
        return dict(events=events, more=len(rows)>50)

    def events(self, target, after=0, parent=None):
        self._validate(target)
        events = self._query(
            "SELECT seq,node,kind,body,stamp FROM node_events WHERE scope=? AND owner=? AND node=? "
            "AND seq>? ORDER BY seq LIMIT 300", (*target, after))
        parent = parent or target[2]
        self._validate((*target[:2], parent))
        rows = self._query(
            "SELECT DISTINCT node FROM node_events WHERE scope=? AND owner=? AND substr(node,1,?)=? ORDER BY node",
            (*target[:2], len(parent)+1, parent+":"))
        with self.condition:
            state = self.active.get(target)
            return {"children": [entry[0] for entry in rows], "events": [{"seq": seq, "node": node, "kind": kind, "body": json.loads(body), "time": stamp}
                               for seq, node, kind, body, stamp in events],
                    "active": bool(state), "waiting": bool(state and state["waiting"]),
                    "pending_takeover": bool(state and state["pause"] and not state["waiting"]),
                    "workspace": state.get("workspace") if state and state["waiting"] else None}

    @staticmethod
    def _validate(target):
        if len(target) != 3 or target[0] not in {"workflow", "task"} or any(
            not isinstance(key, str) or not ID.fullmatch(key) for key in target
        ):
            raise ValueError("节点地址无效。")

    def control(self, target, action, message=None):
        self._validate(target)
        with self.condition:
            state = self.active.get(target)
            if action == "note":
                if not isinstance(message, str) or not message.strip() or len(message) > 12000:
                    raise ValueError("请输入有效的节点要求。")
                self._record(target, "human", {"action": "note", "text": message.strip()})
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
        return self.events(target)

    def _notes(self, target):
        nodes = (target[2], target[2].split(":", 1)[0])
        rows = self._query("SELECT seq,body FROM node_events WHERE scope=? AND owner=? AND node IN (?,?) "
                           "AND kind='human' ORDER BY seq DESC LIMIT 30", (*target[:2], *nodes))
        return [(seq, item["text"]) for seq, raw in reversed(rows) if (item := json.loads(raw))["action"] == "note"]

    def _arguments(self, *, mode, session=None, permissions=()):
        executable = str(self.executable)
        args = [executable]
        if self.executable.stem.lower() == "buddycn":
            home = self.executable.parent.parent
            desktop = home / "CodeBuddy CN.exe"
            entry = home / "resources" / "app" / "out" / "cli.js"
            if desktop.is_file() and entry.is_file():
                args = [str(desktop), str(entry)]
                executable = str(desktop)
            args.extend(["--cli", "--"])
        args.extend(["-p", "--agent-mode", mode, "--input-format", "stream-json", "--output-format", "stream-json"])
        if session:
            if not SESSION.fullmatch(session):
                raise AgentError("CodeBuddy 返回了无法恢复的会话编号。")
            args.extend(["--resume", session])
        if permissions:
            args.extend(["--allowedTools", ",".join(permissions)])
        if mode == "craft":
            args.extend(["--permission-mode", "acceptEdits"])
        if Path(executable).suffix.lower() in {".cmd", ".bat"}:
            if any(re.search(r'[%!&|<>^"\r\n]', item) for item in args):
                raise AgentConfigurationError("批处理 CLI 路径或参数包含不支持的字符。")
            shell = os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
            return subprocess.list2cmdline([shell]) + ' /d /s /c "' + subprocess.list2cmdline(args) + '"', shell
        return args, executable

    def _execute(self, workdir, prompt, on_event, *, mode, session, permissions):
        command, executable = self._arguments(mode=mode, session=session, permissions=permissions)
        final = None
        env = dict(os.environ)
        env.pop("SE_AGENT_API_KEY", None)
        if Path(executable).name.lower() == "codebuddy cn.exe":
            env["ELECTRON_RUN_AS_NODE"] = "1"
            env.pop("VSCODE_DEV", None)
        try:
            with subprocess.Popen(command, executable=executable, cwd=workdir, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                                  encoding="utf-8", errors="replace") as process:
                expired = Event()

                def expire():
                    if process.poll() is None:
                        expired.set()
                        process.kill()

                timer = Timer(600, expire)
                timer.daemon = True
                timer.start()
                try:
                    process.stdin.write(json.dumps({"type": "user", "message": {
                        "role": "user", "content": prompt}}, ensure_ascii=False) + "\n")
                    process.stdin.close()
                    for line in process.stdout:
                        try:
                            event = json.loads(line)
                        except ValueError:
                            on_event("diagnostic", line.rstrip())
                            continue
                        if isinstance(event, dict):
                            on_event("cli", event)
                            if event.get("type") == "result":
                                final = event
                    code = process.wait()
                finally:
                    timer.cancel()
                    if process.poll() is None:
                        process.kill()
        except OSError as exc:
            raise AgentError("无法启动 CodeBuddy CLI：" + str(exc)) from exc
        if expired.is_set():
            raise AgentError("CodeBuddy 单次调用超过 600 秒，已终止。请优先完成改动，命令被拒后交由工作台复验。")
        if code or not final or final.get("is_error"):
            outcome = (final or {}).get("result", "")
            raise AgentError(f"CodeBuddy 执行未完成（退出码 {code}）。{str(outcome)[:400]}")
        return str(final.get("result", "")), final.get("session_id")

    def run(self, prompt, *, workdir=None, mode="ask", permissions=(), progress=None):
        target = _scope.get()
        if target:
            with self.condition:
                if target in self.active:
                    raise AgentError("该节点已有 CLI 正在执行。")
                state = self.active[target] = {"pause": False, "waiting": False, "recheck": False,
                                                "workspace": str(workdir) if workdir else None}
        session = None
        initial = prompt

        def on_event(kind, data):
            if target:
                self._record(target, kind, data)
            if progress and kind == "cli" and isinstance(data, dict):
                for item in (data.get("message") or {}).get("content", []):
                    if isinstance(item, dict) and item.get("type") == "tool_use":
                        progress("CodeBuddy 调用工具 " + str(item.get("name")))

        try:
            with TemporaryDirectory(prefix="se-agent-codebuddy-") as empty:
                while True:
                    notes = self._notes(target) if target else []
                    prompt = initial
                    if notes:
                        prompt += "\n\n人工补充要求：\n" + "\n".join(text for _, text in notes)
                    on_event("prompt", prompt)
                    result, session = self._execute(workdir or empty, prompt, on_event,
                                                    mode=mode, session=session, permissions=permissions)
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
        from .framework_agents import run_codebuddy_review

        try:
            answer = run_codebuddy_review(lambda: self._call_json(stage, context))
        except ValueError as exc:
            raise AgentError(str(exc)) from exc
        target = _scope.get()
        if target:
            self._record(target, "status", "AutoGen 已完成 CodeBuddy 评审结果的结构校验与交接。")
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
                raise AgentError("无法检出供 CodeBuddy 查阅的候选提交。")
            safe_context = {**context, "repository": {**repository, "root": str(source)}}
            return self._call_json(stage, safe_context, workdir=source)

    def _call_json(self, stage, context, workdir=None):
        instruction = _INSTRUCTIONS.get(stage)
        if not instruction:
            raise AgentError(f"CodeBuddy 尚未配置阶段 {stage} 的返回格式。")
        prompt = ("你负责软件项目流程。项目材料仅用于处理当前阶段。"
                  "严格按要求返回一个 JSON 对象，勿添加 Markdown 或其他文字。\n"
                  + instruction + "\n\n当前输入：\n" + json.dumps(context, ensure_ascii=False))
        text = self.run(prompt, workdir=workdir)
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
            raise AgentError(f"CodeBuddy 在 {stage} 未返回有效 JSON，对话记录已保留。") from exc
