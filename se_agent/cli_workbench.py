"""Local CLI runs, kept separate from existing workbench project repositories."""
import json
import os
from pathlib import Path
import re
from shutil import which
import sqlite3
import subprocess
import tempfile
from threading import RLock, Thread, Timer
from uuid import uuid4

from .cli_records import command_line


PLAN = {
    "type": "object", "additionalProperties": False,
    "properties": {"tasks": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "properties": {"title": {"type": "string"}, "goal": {"type": "string"},
                       "acceptance": {"type": "array", "items": {"type": "string"}}},
        "required": ["title", "goal", "acceptance"],
    }}},
    "required": ["tasks"],
}
CHECK = {
    "type": "object", "additionalProperties": False,
    "properties": {"passed": {"type": "boolean"}, "summary": {"type": "string"},
                   "verification_commands": {"type": "array", "items": {"type": "string"}}},
    "required": ["passed", "summary", "verification_commands"],
}
ACTIVE = {"planning", "developing", "integrating"}
CLI_TIMEOUT_SECONDS = 20 * 60
RUN_ID = re.compile(r"[a-f0-9]{32}")


def command_payload(command):
    """Codex may JSON-quote the shell script in its display command."""
    wrapper = re.search(r"\s(?:-Command|-lc)\s+(.+)\Z", command, re.IGNORECASE | re.DOTALL)
    if not wrapper:
        return command
    payload = wrapper[1]
    try:
        decoded = json.loads(payload, strict=False)
    except json.JSONDecodeError:
        return payload
    return decoded if isinstance(decoded, str) else payload


def codex_error_text(event):
    """Extract either the reconnect notice or the final structured transport error."""
    error = event.get("error")
    for value in (error.get("message") if isinstance(error, dict) else error, event.get("message")):
        if isinstance(value, str) and value.strip():
            return value
    return ""


def codex_cli():
    configured = os.environ.get("SE_AGENT_CODEX_EXECUTABLE")
    if configured:
        binary = Path(configured)
        return str(binary.resolve()) if binary.is_file() else None
    return which("codex.exe") or which("codex")


def codex_windows_flags():
    """Keep PowerShell in the project even when a parent directory is not listable.

    The legacy Windows shell may silently start at the drive root despite a
    correct process cwd. Let the CLI choose MXC when supported. This is a
    per-process backend preference, separate from the turn's read/write policy.
    """
    if os.name != "nt":
        return []
    backend = os.getenv("SE_AGENT_CODEX_WINDOWS_SANDBOX", "").strip().lower()
    if backend in {"elevated", "unelevated", "mxc"}:
        return ["-c", "windows.sandbox=" + json.dumps(backend)]
    if backend:
        return []  # 'inherit' and unknown settings keep the user's CLI config.
    return ["-c", "features.prefer_mxc=true"]


def codex_environment(executable, environ=None):
    """An independently installed CLI cannot use the parent app's private IPC.

    Use the selected installation's own runtime. Preserve user configuration,
    login, managed permission and network settings. Do not alter the parent.
    """
    env = dict(os.environ if environ is None else environ)
    env.pop("SE_AGENT_API_KEY", None)
    host = env.get("CODEX_APP_RUNTIME_CLI_PATH")
    if host and Path(host).resolve() != Path(executable).resolve():
        for key in (
            "CODEX_APP_RUNTIME_CLI_PATH", "CODEX_APP_TOOLS_PIPE_PATH", "CODEX_WINDOWS_REGISTERED_CORE",
            "CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY", "CODEX_INTERNAL_ORIGINATOR_OVERRIDE",
            "CODEX_MCP_PARENT_BINDING", "CODEX_MCP_PARENT_PID",
            "CODEX_SESSION_ID", "CODEX_THREAD_ID", "CODEX_TOOL_CALL_ID",
        ):
            env.pop(key, None)
    return env


def git(repo, *args):
    result = subprocess.run(["git", "-C", str(repo), "-c", "core.longpaths=true", "-c", "core.hooksPath=" + os.devnull,
                             "-c", "user.name=SE-Agent", "-c", "user.email=se-agent@localhost", *args],
                            capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "Git 操作失败")
    return result.stdout if "-z" in args else result.stdout.strip()


class CliWorkbench:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.lock = RLock()
        self.alive = set()

    def _db(self):
        self.root.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.root / "runs.sqlite3", timeout=15)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, state TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events(
                seq INTEGER PRIMARY KEY, run TEXT NOT NULL, node TEXT NOT NULL,
                kind TEXT NOT NULL, text TEXT NOT NULL, time TEXT DEFAULT CURRENT_TIMESTAMP
            );
        """)
        return db

    def _query(self, sql, args=()):
        with self.lock:
            db = self._db()
            try:
                with db:
                    return db.execute(sql, args).fetchall()
            finally:
                db.close()

    def _save(self, run):
        self._query("INSERT OR REPLACE INTO runs VALUES (?, ?)", (run["id"], json.dumps(run)))

    def _event(self, run, node, kind, text):
        self._query("INSERT INTO events(run,node,kind,text) VALUES (?,?,?,?)",
                    (run["id"], node, kind, command_line(kind, str(text))))

    def _load(self, key):
        if not isinstance(key, str) or not RUN_ID.fullmatch(key):
            raise ValueError("运行编号无效")
        rows = self._query("SELECT state FROM runs WHERE id=?", (key,))
        if not rows:
            raise ValueError("没有找到这次运行")
        return json.loads(rows[0][0])

    def list_runs(self):
        return {"cli": {"codex": bool(codex_cli()),
                        "codebuddy": bool(which("codebuddy") or which("cbc")),
                        "claude": bool(which("claude"))},
                "runs": [json.loads(row[0]) for row in self._query(
                    "SELECT state FROM runs ORDER BY rowid DESC")]}

    def detail(self, key, after=0):
        # Snapshot persisted progress together with the in-process busy flag.
        # A completing recheck saves and clears the flag under the same lock.
        with self.lock:
            run = self._load(key)
            run["busy"] = key in self.alive
        rows = self._query("SELECT seq,node,kind,text,time FROM events WHERE run=? AND seq>? ORDER BY seq LIMIT 500",
                           (key, after))
        run["events"] = [
            dict(seq=seq, node=node, kind=kind, text=command_line(kind, text), time=stamp)
            for seq, node, kind, text, stamp in rows
        ]
        check = run.get("release_check")
        if check and check["status"] == "running" and not run["busy"]:
            check.update(status="failed", message="上次复验中断，可以重新运行。")
        run["manual_review_available"] = (run["status"] == "needs_attention"
                                          and run["phase"] == "integrating" and not run["busy"]
                                          and self._review_evidence(key) is not None)
        if run["status"] in ACTIVE and not run["busy"] and not run["waiting"]:
            run["notice"] = "上次执行已中断。可以从记录的阶段继续。"
        return run

    def create(self, goal, hold, parent_id=None):
        if not isinstance(goal, str) or not goal.strip() or len(goal) > 18000:
            raise ValueError("请输入有效的项目目标")
        if not codex_cli():
            raise ValueError("没有找到 Codex CLI")
        parent = self._load(parent_id) if parent_id is not None else None
        if parent and parent["status"] != "delivered":
            raise ValueError("请选择已交付的基线版本")
        key = uuid4().hex
        workspace = self.root / key
        repo = workspace / "product"
        workspace.mkdir(parents=True)
        if parent:
            versions = [{**entry, "run_id": entry.get("run_id", parent["id"])}
                        if entry.get("files") else entry for entry in parent["versions"]]
            baseline = versions[-1]
            source = Path(parent["workspace"]) / "product"
            self._checkout_version(source, repo, baseline["commit"])
            next_version = "v" + str(int(baseline["name"][1:]) + 1)
            original_goal = parent.get("original_goal", parent["goal"])
            message = f"已从 {baseline['name']} 的提交 {baseline['commit'][:8]} 建立独立工作区，开始规划 {next_version}。"
        else:
            repo.mkdir()
            git(repo, "init", "-b", "integration")
            git(repo, "commit", "--allow-empty", "-m", "Initialize project baseline")
            versions = [{"name": "起点", "commit": git(repo, "rev-parse", "HEAD")}]
            next_version = "v1"
            original_goal = goal.strip()
            message = "已创建独立项目仓库，主理人开始拆分目标。"
        run = dict(id=key, goal=goal.strip(), status="planning", phase="planning",
                   hold=hold, waiting=False, workspace=str(workspace), tasks=[], index=0,
                   revision=0, versions=versions, next_version=next_version,
                   parent_id=parent_id, original_goal=original_goal,
                   session={}, notes=[], error="")
        self._save(run)
        self._event(run, "plan", "status", message)
        self._start(key)
        return run

    def _checkout_version(self, source, repo, commit):
        repo.mkdir()
        git(repo, "init", "-b", "integration")
        with tempfile.TemporaryDirectory(dir=repo.parent) as snapshot:
            bundle = str(Path(snapshot) / "baseline.bundle")
            git(source, "bundle", "create", bundle, "refs/heads/integration")
            git(repo, "bundle", "unbundle", bundle)
            git(repo, "checkout", "-B", "integration", commit)

    def _recheck_release(self, key):
        run = self._load(key)
        version = run["versions"][-1]
        workspace = Path(run["workspace"])
        # A separate session keeps the original integration conversation intact.
        node = "release-check"
        try:
            with tempfile.TemporaryDirectory(prefix="release-check-", dir=workspace) as sandbox:
                repo = Path(sandbox) / "candidate"
                self._checkout_version(workspace / "product", repo, version["commit"])
                prompt = json.dumps({
                    "role": "交付版本自动复验",
                    "commit": version["commit"],
                    "goal": run["goal"],
                    "task": "只验证当前已交付提交。运行仓库全套单元测试，再实际运行用户入口并校验本轮交付行为。保持代码、测试和交付文件原样，生成的临时文件放在仓库内已忽略的临时目录。用结构化结果给出结论和实际通过的主验证命令。"
                }, ensure_ascii=False)
                self._check(run, node, repo, prompt, "从交付提交检出独立副本，正在运行完整 CLI 复验")
                if git(repo, "rev-parse", "HEAD") != version["commit"] or git(repo, "status", "--porcelain"):
                    raise RuntimeError("复验副本的提交或工作区发生变化，请复核后重试。")
            status, message = "passed", f"CLI 自动复验通过 {version['name']}（{version['commit'][:8]}）。"
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            status, message = "failed", str(exc)
        with self.lock:
            latest = self._load(key)
            latest["release_check"].update(status=status, message=message)
            self._event(latest, node, "status" if status == "passed" else "error", message)
            self._save(latest)
            self.alive.discard(key)

    def _start_release_check(self, run):
        key = run["id"]
        if run["status"] != "delivered" or key in self.alive:
            raise ValueError("交付版本可在当前运行停止后复验。")
        run["release_check"] = {"status": "running", "commit": run["versions"][-1]["commit"], "message": ""}
        run["session"].pop("release-check", None)
        self._save(run)
        self.alive.add(key)
        Thread(target=self._recheck_release, args=(key,), daemon=True).start()

    def pdf(self, key, name, commit=None):
        run = self._load(key)
        version = next((entry for entry in reversed(run["versions"])
                        if commit is None or entry["commit"] == commit), None)
        if version is None or name not in version.get("files", []):
            raise ValueError("该 PDF 不属于已交付版本")
        result = subprocess.run(
            ["git", "-C", str(Path(run["workspace"]) / "product"),
             "show", version["commit"] + ":" + name], capture_output=True, timeout=30,
        )
        if result.returncode or not result.stdout.startswith(b"%PDF-"):
            raise ValueError("无法读取已交付 PDF")
        return result.stdout

    def _review_evidence(self, key):
        """A stopped integration turn can still have completed tool checks."""
        rows = self._query(
            "SELECT seq,text FROM events WHERE run=? AND node='integration' AND kind='cli' "
            "ORDER BY seq DESC", (key,))
        proof = None
        for seq, raw in rows:
            event = json.loads(raw)
            if event.get("type") == "turn.started":
                break
            item = event.get("item", {})
            if event.get("type") == "item.completed" and item.get("type") == "command_execution":
                if item.get("exit_code") == 0 and (item.get("aggregated_output") or "").strip():
                    proof = proof or seq
        return proof

    def _release(self, run, product):
        commit = git(product, "rev-parse", "HEAD")
        version_name = run.get("next_version", "v1")
        files = [p for p in git(product, "ls-tree", "-r", "--name-only", "-z", commit).split("\0") if p]
        version = {"name": version_name, "commit": commit, "run_id": run["id"],
                   "parent_commit": run["versions"][-1]["commit"], "goal": run["goal"],
                   "files": [name for name in files if name.lower().endswith(".pdf")]}
        run.update(status="delivered", waiting=False, error="", versions=[*run["versions"], version])
        return version

    def action(self, key, action, text="", expected_node=None):
        with self.lock:
            run = self._load(key)
            if action == "recheck_release":
                self._start_release_check(run)
                return self.detail(key)
            if run["status"] == "delivered":
                raise ValueError("这轮已交付")
            busy = key in self.alive
            node = self._node(run)
            if expected_node is not None and expected_node != node:
                raise ValueError("节点刚切换，请确认当前节点后再操作。")
            if action == "note":
                if not isinstance(text, str) or not text.strip() or len(text) > 10000:
                    raise ValueError("请输入要补充的要求")
                run["notes"].append({"node": node, "text": text.strip()})
                run["revision"] += 1
                self._event(run, node, "human", text.strip())
                self._save(run)
                if not busy and not run["waiting"]:
                    self._start(key)
            elif action == "takeover":
                run["waiting"] = True
                self._save(run)
                self._event(run, node, "human", "已请求人工接管。当前 CLI 若正在工作，将完成本次调用后停在此节点。")
            elif action == "manual_release":
                proof = self._review_evidence(key)
                if busy or node != "integration" or run["status"] != "needs_attention" or proof is None:
                    raise ValueError("请等待集成节点停止，并核对已有实跑记录。")
                product = Path(run["workspace"]) / "product"
                if git(product, "status", "--porcelain"):
                    raise ValueError("合并工作区含未提交改动。请先交还主理人复验。")
                version = self._release(run, product)
                self._save(run)
                self._event(run, node, "human",
                            f"人工复核了本次实跑记录（见日志 #{proof}），确认交付 {version['name']}（{version['commit'][:8]}）。")
            elif action == "continue":
                if busy:
                    raise ValueError("当前 CLI 调用正在结束，请稍后继续")
                run["waiting"] = False
                run["revision"] += 1
                run["error"] = ""
                self._save(run)
                self._event(run, node, "human", "交还主理人，从当前节点继续验证。")
                self._start(key)
            else:
                raise ValueError("未知操作")
        return self.detail(key)

    def _node(self, run):
        if run["phase"] == "planning":
            return "plan"
        if run["phase"] == "integrating":
            return "integration"
        return f'task-{run["index"] + 1}'

    def _start(self, key):
        with self.lock:
            if key not in self.alive:
                self.alive.add(key)
                Thread(target=self._drive, args=(key,), daemon=True).start()

    def _cli(self, run, node, repo, prompt, schema, sandbox="workspace-write", label=""):
        executable = codex_cli()
        if not executable:
            raise RuntimeError("找不到 Codex CLI")
        self._event(run, node, "status", label)
        self._event(run, node, "prompt", prompt)
        with tempfile.TemporaryDirectory(dir=run["workspace"]) as tmp:
            output = Path(tmp) / "result.json"
            contract = Path(tmp) / "schema.json"
            contract.write_text(json.dumps(schema), encoding="utf-8")
            args = [executable, *codex_windows_flags()]
            effort = os.environ.get("SE_AGENT_CODEX_REASONING_EFFORT")
            if effort in {"low", "medium", "high"}:
                args.extend(["-c", "model_reasoning_effort=" + json.dumps(effort)])
            args.extend(["exec", "--json", "--sandbox", sandbox, "--output-schema", str(contract),
                         "--output-last-message", str(output)])
            prior = run["session"].get(node)
            if isinstance(prior, dict) and prior.get("executable") == executable:
                args.extend(["resume", prior["id"]])
            args.append("-")
            process_env = codex_environment(executable)
            process_env["PYTHONUNBUFFERED"] = "1"
            with subprocess.Popen(args, cwd=repo, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
                                  env=process_env) as process:
                def errors():
                    for line in process.stderr:
                        if line.strip():
                            self._event(run, node, "stderr", line.rstrip())

                drain = Thread(target=errors, daemon=True)
                drain.start()
                timer = Timer(CLI_TIMEOUT_SECONDS, process.kill)
                timer.daemon = True
                timer.start()
                try:
                    rc, evidence, failure = self._read_cli(run, node, executable, process, prompt)
                finally:
                    timer.cancel()
                    if process.poll() is None:
                        process.kill()
                    drain.join()
            if rc or not output.is_file():
                if failure:
                    raise RuntimeError(failure)
                raise RuntimeError(f"CLI 未完成本次调用（退出码 {rc}）。节点日志保留了详细信息。")
            reply = json.loads(output.read_text(encoding="utf-8-sig"))
            if not isinstance(reply, dict):
                raise ValueError("CLI 没有返回结构化结果")
            return reply, evidence

    def _read_cli(self, run, node, executable, process, prompt):
        process.stdin.write(prompt)
        process.stdin.close()
        evidence = []
        failure = ""
        for line in process.stdout:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                self._event(run, node, "stdout", line.rstrip())
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type", "")
            item = event["item"] if isinstance(event.get("item"), dict) else {}
            if kind == "turn.failed":
                message = codex_error_text(event)
                if isinstance(message, str) and "usage limit" in message.lower():
                    failure = "CLI 达到用量限制。当前节点与已完成的实跑记录已保留。"
            if kind == "thread.started" and event.get("thread_id"):
                with self.lock:
                    latest = self._load(run["id"])
                    latest["session"][node] = {"id": event["thread_id"], "executable": executable}
                    self._save(latest)
            if item.get("type") == "command_execution" and kind == "item.completed":
                evidence.append((item.get("command", ""), item.get("exit_code")))
            self._event(run, node, "cli", line.rstrip())
        return process.wait(), evidence, failure

    def _prompt(self, run, **fields):
        context = {"project_goal": run["goal"], **fields, "human_updates": run["notes"]}
        if run.get("parent_id"):
            context["iteration"] = {
                "base": run["versions"][-1], "target": run["next_version"],
                "original_goal": run["original_goal"],
                "instruction": "从当前已交付代码增量实现本轮要求，保留未要求变更的对外行为，并运行原有回归验证。",
            }
        return json.dumps(context, ensure_ascii=False, indent=2)

    def _check(self, run, node, repo, prompt, label):
        payload = json.loads(prompt)
        payload["verification_evidence"] = (
            "verification_commands 填写实际成功运行的测试或验收命令，每项单独列出，"
            "使用命令中的原始字面内容，无需带外层 shell 启动器。"
        )
        result, evidence = self._cli(run, node, repo, json.dumps(payload, ensure_ascii=False, indent=2),
                                     CHECK, label=label)
        self._event(run, node, "status", result["summary"])
        reported = [command.strip() for command in result["verification_commands"] if command.strip()]
        executed = [command_payload(command) for command, exit_code in evidence if exit_code == 0]
        if not result["passed"] or not reported or not all(
            any(command in actual for actual in executed) for command in reported
        ):
            raise RuntimeError("未取得通过的实跑验证，请查看命令、输出和节点结论。")

    def _task_repo(self, run, product, node):
        repo = Path(run["workspace"]) / node
        branch = "development/" + node
        if not repo.exists():
            if git(product, "branch", "--list", branch):
                git(product, "worktree", "add", str(repo), branch)
            else:
                git(product, "worktree", "add", "-b", branch, str(repo), "HEAD")
        return repo, branch

    def _commit(self, repo, message):
        if git(repo, "status", "--porcelain"):
            git(repo, "add", "-A")
            git(repo, "commit", "-m", message)
        return git(repo, "rev-parse", "HEAD")

    def _drive(self, key):
        restart = False
        run = None
        try:
            while True:
                run = self._load(key)
                node = self._node(run)
                if run["waiting"] or run["status"] == "delivered":
                    return
                product = Path(run["workspace"]) / "product"
                run["status"] = run["phase"]
                updates = {}
                with self.lock:
                    latest = self._load(key)
                    if latest["waiting"]:
                        return
                    latest.update(status=run["phase"], error="")
                    self._save(latest)
                if node == "plan":
                    prompt = self._prompt(run, role="项目主理人", task="阅读当前仓库，把本轮要交付的增量拆成少量可交接任务。简单增量可只派一个任务。只给目标和可观察验收条件，交给开发者决定实现。只读取仓库。")
                    answer, _ = self._cli(run, node, product, prompt, PLAN, sandbox="read-only", label="主理人正在制定可执行任务")
                    if not answer.get("tasks"):
                        raise RuntimeError("主理人没有返回可执行任务")
                    updates.update(tasks=answer["tasks"], phase="developing")
                elif node == "integration":
                    self._check(run, node, product, self._prompt(
                        run, role="集成验收", task="在合并后的 Git 工作区查找并实际运行项目自测。运行真实用户入口验收本轮目标，检查实际产物。如有问题，诊断并修复后重新运行。保留可交付样例到仓库，使用命令输出给出实跑证据。"),
                        "合并完成，正在运行集成复验")
                else:
                    task = run["tasks"][run["index"]]
                    repo, branch = self._task_repo(run, product, node)
                    self._check(run, node, repo, self._prompt(
                        run, role="分支开发", assignment=task,
                        task="检查当前仓库和人工修改，实现本任务并写或更新单元测试，实际运行测试。自己处理可修复的环境或测试问题。简述验证命令、结果和可交接内容。"),
                        f"开发分支 {branch} 正在实现并运行单元测试")
                with self.lock:
                    latest = self._load(key)
                    if latest["waiting"]:
                        self._event(run, node, "status", "CLI 已停在节点边界。可以在本次工作区进行人工操作。")
                        return
                    if latest["revision"] != run["revision"]:
                        self._event(run, node, "status", "发现新的人工要求，继续同一节点和会话。")
                        continue
                    if node == "integration":
                        self._commit(product, "Complete integration verification")
                        version = self._release(latest, product)
                        self._event(run, node, "status",
                                    f"集成复验通过，已交付 {version['name']}（{version['commit'][:8]}）。")
                    elif node != "plan":
                        commit = self._commit(repo, task["title"])
                        git(product, "merge", "--no-ff", "-m", "Integrate " + node, branch)
                        self._event(run, node, "status", f"分支自测通过，已合并提交 {commit[:8]}。")
                        following = run["index"] + 1
                        updates.update(index=following)
                        if following == len(run["tasks"]):
                            updates.update(phase="integrating", waiting=run["hold"], hold=False)
                            if run["hold"]:
                                self._event(run, "integration", "status", "已到达人工交接点，继续后开始合并复验。")
                    latest.update(updates)
                    self._save(latest)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            with self.lock:
                latest = self._load(key)
                latest.update(status="needs_attention", error=str(exc))
                restart = run is not None and latest["revision"] != run["revision"] and not latest["waiting"]
                self._event(latest, self._node(latest), "error", str(exc))
                self._save(latest)
        finally:
            with self.lock:
                self.alive.discard(key)
                if restart:
                    self._start(key)
