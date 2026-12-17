"""Work on the actual branch, measure, repair, review. No file or framework contract."""

from contextlib import contextmanager
from pathlib import Path
from shutil import copytree
from subprocess import SubprocessError
from tempfile import TemporaryDirectory
from uuid import uuid4

from ..agent_client import inspection_snapshot
from ..codebuddy_runtime import CodeBuddyRecoveryRequired, RepeatedToolDenial, cli_node
from ..studio.briefing import Reading
from . import references
from .branches import Branch, git, is_git_command
from .consultation import confer
from .diagnostics import coordination_key, recent_failures
from .evidence import (
    change_explanation,
    changed_inputs,
    missing_proof,
    rationale,
    test_inputs,
)
from .project_tools import collect_results
from .protocol import (
    Blocked,
    agent_task,
    category,
    digest,
    dump,
    final_ok,
    object_reply,
    redact,
    stable_problem,
    unclear_review,
)
from .replay import recover
from .runner import observed_steps, run_check

WORK = """你负责当前独立分支，可查阅并修改项目里的源码、测试、依赖、资源和配置，包括跨模块修复。
分支内自行选择和新增文件及目录。交付时由工作台记录实际变更清单，无需申请目录或自行申报源码路径。
遵守已确认的用户行为。实现方法由你决定。不要改 Git、密钥、项目外文件或系统配置。
开发仅为本任务自测，集成负责合并、补联调与复验，验收从真实入口验证全部用户要求。
结合黑板核对本分支的职责与前置成果，不替并行同伴从零重做相同模块。若只有一项开发任务，可直接实现完整成品。
集成可补充交付所需说明和打包入口，处理跨模块问题。单个分支已经完成时可以直接运行合并后的实测。
以实际运行结果为依据，文档示例仅用于参考。上一轮提出的开放问题不能替代用户当前的明确决定。
直接在当前目录工作。工作台在该次候选的独立副本代你执行命令，结果会回传。最后给出简短 JSON：
{"summary":"完成的行为","checks":[{"kind":"test","argv":["工具","参数"]}]}。
按需使用 setup(项目环境与依赖)、inspect(诊断)、test(功能检查)、entry(实际入口验证)、browser(浏览器)。
可选 expect 为输出必须包含的文字，提供数组时每一项都要出现。浏览器可核对已通过的可见断言和最终页面文字。
produces 仅列本条命令实际新建或重新生成、需另行打包的文件。
源码、测试脚本、说明文件会由版本库自动交付，不要把仅读取或验证、没有生成的已有文件填入 produces。
不要为满足协议而临时改时间戳、复制旧产物或弱化检查。CLI 内部命令受限时直接交给工作台实跑。
可选 cwd 为项目内的子目录，timeout_seconds 可设置本条命令超时。produces 始终相对项目根目录。
每轮复验从本次提交的干净副本开始，终端里生成但未提交的文件不会自动出现。构建、命令和后续检查按顺序共享准备好的文件。
浏览器独立启动服务时，默认在当前文件的独立副本中运行，各场景的写入不会影响其他检查。
若要验证跨重启持久化，可在关联的检查中都写 workspace:"shared"。其他命令也可用 workspace:"isolated" 要求隔离副本。
如需生成安装包或成品，先在 checks 中给出构建命令并用 produces 标明用户要拿到的文件，再执行依赖它的检查。
合并回归时先执行 setup，再执行本轮其余命令和继承的上游检查。前置命令请按需列出，可先请求 inspect 或 setup 查看结果。
可用 git status 或 git diff 对照分支状态，版本写入由工作台负责。这类查询属于诊断。
单独诊断只执行请求的命令，不触发回归。新副本会重放成功的依赖配置。不能把环境探测当作验证通过。
浏览器用 {"kind":"browser","argv":["启动工具","参数","{port}"],"path":"/","steps":[{"action":"click",
"selector":"CSS"},{"action":"contains","selector":"CSS","value":"实际预期"}]}。端口通过 PORT 或 {port} 传入。
静态站省略 argv。双击本地网页的场景用 file 指定相对路径，省略 argv 和 path。
需要核对无外部请求可设置 expect_no_external 为 true。浏览器实际打开的协议、拦截记录和截图由工作台留存，
不要用测试脚本写死协议、网络状态或成功标记来代替实际打开与操作。下载会直接进入检查附件，无需重复声明 produces。
可用 fill/select/check/uncheck/visible/hidden/reload/value/download，下载可指定 save_as，按键用 press 和 value。
回归会继承上游测试。改过验证文件时，在摘要中说明修改依据和等效验证。如果要替换原先失败的检查命令或产物声明，在 test_change 里说明理由。
例如检查误把已有源码当做新生成产物，只需解释并更正产生文件的声明，沿用原命令与断言重新验证。不得降低用户要求。
遇到跨模块问题可直接修复，也可先向同伴核实实际行为。需要咨询时可单独回复
{"consult":{"target":"节点编号","question":"希望对方核实什么"}}，或用 consult 字符串向主理人提问。
可同时咨询多方，使用 consult 数组。协商按需进行。结合答复自主决定下一步，实际完成后再给检查命令。
黑板 consultations 和对方的回答属于建议，不能作为已验证的结果，也不能改变用户要求或授权。
previous_instructions 供核对已收到的补充，不要重复派工。遇到冲突以最新要求和已确认产品目标为准。
若需要调度其他节点写入、增派修复或重排依赖，可回传 repair 对象，说明 target、reason 和处理策略。
不要自行启动长驻服务，传给工作台执行。不要将测试运行时的临时文件提交。"""
REVIEW = """你独立审查本次提交。请读取当前副本的真实代码及所附实测结果，按当前阶段核对用户行为。
不要向开发索要下游联调、向验收索要未来归档，不凭固定命名或证据格式阻塞。
核对有无弱化原始要求、伪造实测、遗漏交付文件或把无关成功命令当测试。
若有 runtime_inputs，核实前一命令对后续输入的影响，区分中间数据和临时改写断言。
若修改过断言或验证路径，对照代码变化、修改说明、历史失败和复验结果。摘要也可说明依据。依据不足或降低原始要求时，拒绝通过并指出具体问题。
通过时只需回复 OK。需要补充依据时，可将结论单独置于开头或末尾。否则指出可复现的问题和修复建议。不要修改文件。"""


def accepted(answer):
    if final_ok(answer) or str(answer).strip().lower() in ("通过", "approve", "approved", "pass", "可交付"):
        return True
    try:
        data = object_reply(answer)
    except ValueError:
        return False
    if (
        data.get("question")
        or data.get("blocked")
        or data.get("ok") is False
        or data.get("approved") is False
        or data.get("verdict") in ("reject", "fail", "blocked")
    ):
        return False
    return (
        data.get("ok") is True or data.get("approved") is True or data.get("verdict") in ("pass", "approve")
    )


def confirm_unclear_review(invoke, verdict, *, sha, checks, paths, folder):
    """An endorsement embedded in commentary isn't itself an instruction to redo work.

    Keep the original answer in the journal. Ask for a clear verdict against the
    same immutable tree, without accepting free text or running development again.
    """
    if accepted(verdict) or not unclear_review(verdict):
        return verdict
    answer = invoke(
        "上次复核中有独立的结论词，但无法确定它是引用还是最终判断。请核对同一提交、上次原文和实测结果。"
        "不改文件，不降低要求，不要把示例当成结论。可交付只回复 OK，否则明确指出阻塞原因或未验证内容。",
        dict(previous_review=verdict, commit=sha, checks=checks, paths=paths),
        write=False,
        folder=folder,
        label="clarify_review",
    )
    return answer


def normalize_checks(answer, proofs=()):
    items = answer.get("checks") or answer.get("commands") or answer.get("tests") or []
    if isinstance(items, str):
        items = [{"command": items}]
    if not items and (answer.get("argv") or answer.get("command") or answer.get("replay")):
        items = [answer]
    if isinstance(items, dict) or isinstance(items, list) and items and isinstance(items[0], str):
        items = [items]
    specs = []
    for check in items:
        if isinstance(check, list):
            check = {"argv": check}
        if not isinstance(check, dict):
            raise ValueError("命令请按 argv 数组提供")
        check = recover(check, proofs)
        spec = {
            k: check[k]
            for k in (
                "steps",
                "expect",
                "path",
                "file",
                "produces",
                "cwd",
                "timeout_seconds",
                "workspace",
                "expect_no_external",
            )
            if k in check
        }
        spec.update(
            kind=check.get("kind", "browser" if spec.get("steps") else "test"),
            argv=check.get("argv") or check.get("command") or [],
        )
        if not isinstance(spec["argv"], list) or any(not isinstance(x, str) for x in spec["argv"]):
            raise ValueError("命令请按 argv 数组提供")
        if any(k in spec and not isinstance(spec[k], list) for k in ("steps", "produces")):
            raise ValueError("steps 和 produces 需要数组")
        if "workspace" in spec and spec["workspace"] not in ("isolated", "shared"):
            raise ValueError("workspace 可省略，或选择 isolated（独立）与 shared（连续验证）。")
        if is_git_command(spec["argv"]) and spec["kind"] != "browser":
            spec["kind"] = "inspect"
        specs.append(spec)
    return specs


SOURCE_REVIEW = """命令已经执行，已有文件却被声明为本命令新生成的交付物。
请在只读副本核对命令、项目源码与用户要求。哪些文件只是已有的输入、静态资源或源代码，应当由 Git 归档？
回复 {"sources":["确实只是输入的文件名"],"reason":"依据"}。需要用户实际生成或下载的成果不能改成输入。
若声明无误，直接指出真实故障。不要更改任何文件。工作台将保留原检查与期待结果，在相同提交重新实测。"""


def reclassify_sources(failed, decision, tree):
    """Narrow amendment of misdeclared inputs. Never drop an assertion or command."""
    reason = rationale(decision.get("reason"))
    sources = decision.get("sources")
    if (
        not reason
        or not isinstance(sources, list)
        or not sources
        or not all(isinstance(k, str) for k in sources)
    ):
        return None
    spec = failed["spec"]
    names = spec.get("produces", [])
    if failed.get("unchanged_output") not in sources or not set(sources).issubset(names):
        return None
    from .protocol import project_path

    if not all(project_path(tree, name).is_file() for name in sources):
        return None
    return {**spec, "produces": [k for k in names if k not in sources]}


def _unique(items):
    return list({digest(item): item for item in items}.values())


def complete_scenes(requested, inherited, proofs=()):
    """Fill only empty browser declarations with a matching, executable scene.

    Matching is local to this candidate. Keep all distinct scenarios and never
    replace a partial sequence, relax a network check, or reuse a prior verdict.
    """

    def target(spec):
        info = {k: v for k, v in spec.items() if k != "steps"}
        info.setdefault("argv", [])
        info.setdefault("cwd", ".")
        info.setdefault("path", "/")
        return digest(info)

    scenes = {}
    fixed = {}
    receipts = [p.get("request") for p in proofs if p.get("replay") and p.get("status") == "passed"]
    for source in [*requested, *inherited, *receipts]:
        if source and source.get("kind") == "browser" and observed_steps(source.get("steps")):
            scenes.setdefault(target(source), source["steps"])

    def resolve(spec):
        if spec.get("kind") != "browser" or spec.get("steps") not in (None, []):
            return spec
        steps = scenes.get(target(spec))
        if not steps:
            name = spec.get("file") or spec.get("path") or "/"
            raise ValueError(
                f"浏览器入口 {name} 缺少操作和断言。请补充同一入口可见结果或下载的 steps，"
                "也可以提供本次工具实际验证完整场景的 replay。现有源码保留。"
            )
        updated = dict(spec, steps=steps)
        fixed[digest(spec)] = (spec, updated)
        return updated

    proposed = [resolve(item) for item in requested]
    required = [resolve(item) for item in inherited]
    return proposed, required, list(fixed.values())


def regression_checks(requested, inherited):
    """Avoid a second inherited command only when the requested run covers every assertion."""

    def operation(spec):
        return digest({k: v for k, v in spec.items() if k not in ("expect", "produces")})

    def covers(stronger, other):
        wanted = other.get("expect")
        if wanted and stronger.get("expect") != wanted:
            available = stronger.get("expect")
            literals = wanted if isinstance(wanted, list) else [wanted]
            if not isinstance(available, list) or not all(s in available for s in literals):
                return False
        return all(name in stronger.get("produces", []) for name in other.get("produces", []))

    proposed = {}
    for check in requested:
        proposed.setdefault(operation(check), []).append(check)
    remaining = [
        spec
        for spec in inherited
        if not any(covers(item, spec) for item in proposed.get(operation(spec), []))
    ]
    # Don't combine differently ordered steps within an Agent's own sequence.
    return _unique([*requested, *remaining])


def isolated_check(spec):
    if "workspace" in spec:
        return spec["workspace"] == "isolated"
    return spec["kind"] == "browser" and bool(spec.get("argv"))


@contextmanager
def check_tree(tree, spec):
    """Run independent services with the setup, build and fixtures already present.

    A fresh browser context does not reset the server's files. Keep the input
    tree intact between such scenarios. Explicit chains can still share state.
    """
    if not isolated_check(spec):
        yield tree
        return
    with TemporaryDirectory(prefix="se-scenario-", ignore_cleanup_errors=True) as folder:
        yield copytree(tree, Path(folder) / "source", symlinks=True)


def handoff(previous):
    """Keep the full trace on disk. A fresh session only needs the last actionable evidence."""
    restored = previous.get("last_results") or []
    if previous.get("category") != "context":
        return restored
    return [
        {
            "spec": c.get("spec"),
            "commit": c.get("commit_sha"),
            "status": c.get("status"),
            "detail": str(c.get("detail") or "")[-1200:],
        }
        for c in restored
        if c.get("status") != "passed"
    ]


class Attempt:
    def __init__(self, worker, req, session, progress):
        self.cli = worker.native_cli
        self.request, self.session, self.progress = req, session, progress
        self.board = session.store.board
        self.project, self.run, self.task, self.aid = (
            req["project_id"],
            req["run_id"],
            req["task"],
            req["attempt_id"],
        )
        self.tid, self.policy = self.task["id"], req["outcome"]
        self.inputs = [
            {k: ref[k] for k in ("id", "version", "commit_sha", "task_id", "output_id")}
            for ref in req["inputs"]
        ]
        self.stamp = digest(req["spec_ref"], req["base_commit"], self.inputs)
        self.branch = Branch(worker.repo_root, req)
        self.attempt_checks = []
        self.test_inputs = {}
        self.history = []
        self.role = self.task["role"]

    def log(self, kind, value):
        self.board.put(self.run, self.tid, self.aid, kind, value)

    def record(self, **values):
        self.board.checkpoint(self.session, self.tid, self.stamp, **values)

    def guard(self):
        with self.board.store._lock:
            self.session._active(self.board.db)
            if self.board.hold(self.run, self.tid):
                raise Blocked("operator", "已停稳，可在独立目录检查或修改，交还后会复验。")
            if (
                self.board.db.execute("SELECT dispatch FROM runs WHERE id=?", (self.run,)).fetchone()[0]
                == "paused"
            ):
                raise Blocked("suspended", "本轮已暂停，工作区保留至恢复。")
            if self.board.info(self.run)["stop_reason"]:
                raise Blocked("suspended", "本轮已挂起，改动已保留。")

    def ask(self, guide, details, *, write=True, folder=None, label="implement"):
        self.guard()
        entries = self.board.entries(self.run, self.tid)
        messages = [r for r in entries if r["state"] == "queued"] if write else []
        previous = [
            r["payload"]["text"]
            for r in entries
            if r["state"] in ("applied", "attempted", "verified") and r["payload"].get("text")
        ]
        if write and messages:
            self.record(observed_requests=[m["request_id"] for m in messages])
        for m in messages:
            if m["payload"].get("role"):
                self.role = str(m["payload"]["role"])
        docs = {}
        if self.policy.get("documents"):
            from ..studio.documents import read_pinned

            docs = read_pinned(self.board.store, self.policy)
            guide += "\n企划与明确用户决定是验收依据。技术规划是当前可调整的协作方案，与实测冲突时说明原因和替代做法。"
        # The confirmed requirement, decisions and operator messages are always
        # in the prompt verbatim. Only their companion materials are excerpted.
        common = dict(
            action=label,
            role=self.role,
            task=agent_task(self.task),
            confirmed={
                k: self.policy.get(k)
                for k in ("goal", "decisions", "answers", "clarification", "entry", "browser")
            },
            instructions=[m["payload"]["text"] for m in messages],
            previous_instructions=previous,
        )
        reading = Reading(
            self.cli,
            topic=dump([common["task"], common["instructions"], details.get("feedback")]),
            compact=(self.previous or {}).get("category") == "context",
        )
        prompt, metadata = reading.task_prompt(
            guide,
            common,
            details,
            docs,
            include_product=self.task["phase"] != "development" or not write,
        )
        self.board.reserve(self.run)
        self.log("prompt", dict(role=self.role, action=label, text=prompt, **metadata))
        self.progress("独立核对代码与实测结果" if not write else "正在处理 " + self.task["title"])
        started = self.board.begin(self.run)
        try:
            usage = self.board.info(self.run)
            with (
                references.attached(reading.sources),
                cli_node(
                    "task",
                    self.run,
                    self.tid,
                    project_id=self.project,
                    remaining=usage["max_seconds"] - usage["seconds"],
                ),
            ):
                reply = self.cli.run(
                    prompt,
                    workdir=folder or self.branch.path,
                    mode="craft" if write else "ask",
                    progress=self.progress,
                )
        finally:
            self.board.charge(self.run, started)
        self.log("reply", dict(role=self.role, action=label, text=reply))
        if label != "merge":
            self.board.consume(self.session, self.tid, [m["request_id"] for m in messages])
        self.guard()
        return reply

    def resolve(self, paths):
        self.progress("正在合并，处理冲突文件 " + "、".join(paths))
        branch, previous = self.branch, self.previous or {}
        branch.checkout = branch.head()
        merge = branch.conflict_state(paths)
        # A human may take over before there is a complete merge commit.
        self.record(checkout=branch.checkout, merging=merge)
        self.log("conflict", dict(files=paths, inputs=self.inputs))
        prior = previous.get("merging") or {}
        if (
            prior.get("incoming") == merge["incoming"]
            and previous.get("checkout") == branch.checkout
            and set(prior.get("files", {})) == set(paths)
        ):
            self.restored = branch.restore(previous, include=paths)
            current = branch.conflict_state(paths)
            if (
                any(m["intent"] == "return" for m in self.board.pending(self.run, self.tid))
                and all(current["files"][p] != prior["files"][p] for p in paths)
                and not branch.unresolved(paths)
            ):
                self.log("resolution", dict(files=paths, source=previous.get("attempt")))
                return
        self.ask(
            "按确认需求处理以下 Git 冲突，读取冲突双方代码并直接修正冲突文件，清除冲突标记。"
            "由工作台提交，后续继续执行联调。",
            dict(paths=paths, inputs=self.inputs),
            label="merge",
        )

    def inherited(self):
        specs = []
        with self.board.store._lock:
            for item in self.request["inputs"]:
                checks = self.board.store.validation_checks(
                    self.run, item["task_id"], {item["output_id"]: item["version"]}
                )
                for check in checks:
                    self.test_inputs.update(check.get("test_inputs") or {})
                specs.extend(
                    c["spec"]
                    for c in checks
                    if c.get("spec") and c["kind"] != "inspect" and c["status"] == "passed"
                )
            parent = self.policy.get("parent_run")
            if parent and self.task["phase"] == "verification" and self.board.info(parent):
                store = self.board.store
                old = store.snapshot(parent)
                if old["project_id"] == self.project and old["state"] == "completed":
                    ref = old["plan_ref"]
                    for node in store.plan_tasks(self.project, ref["id"], ref["version"]):
                        if node["phase"] != "verification":
                            continue
                        passed = old["tasks"][node["id"]]["attempts"][-1].get("validation_checks") or []
                        for check in passed:
                            self.test_inputs.update(check.get("test_inputs") or {})
                        previous = [
                            c["spec"]
                            for c in passed
                            if c.get("spec") and c["kind"] != "inspect" and c["status"] == "passed"
                        ]
                        self.log("regression", dict(run=parent, checks=previous))
                        specs.extend(previous)
        return _unique(specs)

    def prepare(self):
        if self.cli is None or self.cli.execution_backend != self.policy["provider"]:
            raise Blocked("capability", "本轮指定的执行器不可用，请恢复原执行器。")
        old = self.board.previous(self.run, self.tid, self.stamp, self.aid)
        if not old:
            old = self.board.repair_seed(self.run, self.tid, self.stamp)
        self.progress("准备独立分支并纳入上游提交")
        branch = self.branch
        carry = {
            k: old[k]
            for k in (
                "required",
                "test_inputs",
                "test_revisions",
                "last_results",
                "failed_checks",
                "diagnostic_evidence",
                "summary",
                "strategy",
            )
            if old and k in old
        }
        self.record(
            workspace=str(branch.path),
            ref=branch.ref,
            inputs=self.inputs,
            base=branch.base,
            observed_requests=[m["request_id"] for m in self.board.pending(self.run, self.tid)],
            **carry,
        )
        self.previous, self.restored = old, []
        branch.init()
        branch.resume_checkout(old)
        branch.merge(self.resolve)
        if old:
            if old.get("seed"):
                restored = branch.seed_repair(old)
                self.log("repair_seed", old["seed"])
            else:
                restored = self.restored if old.get("merging") else branch.restore(old)
            self.log("restore", dict(source=old["attempt"], paths=restored))
            self.history.append(
                dict(
                    previous=old.get("summary"),
                    diagnosis=old.get("failure"),
                    restored=restored,
                    strategy=old.get("strategy"),
                    checks=handoff(old),
                    earlier=recent_failures(self.board, self.run, self.tid),
                    resumed_after=old.get("category"),
                )
            )
        # A failed fetch or restore must not shadow the last recoverable workspace.
        self.record(checkout=branch.checkout, merging=None)
        self.log("checkout", dict(branch=branch.ref, checkout=branch.checkout, inputs=self.inputs))
        self.guard()

    def save_candidate(self, sha, paths, **values):
        # A restore can create a different commit with byte-identical files.
        tree = git(self.branch.path, "rev-parse", sha + "^{tree}")
        self.record(candidate=sha, tree=tree, paths=paths, **values)
        return tree

    def check(self, tree, sha, specs):
        checks = []
        # Fingerprint the original candidate before executing any tool. An earlier
        # command can legitimately generate a fixture or report for a later one.
        originals = [test_inputs(tree, spec) for spec in specs]
        for spec, tracked in zip(specs, originals):
            self.guard()
            folder = self.branch.home / "evidence" / uuid4().hex
            started = self.board.begin(self.run)
            try:
                observed = test_inputs(tree, spec)
                with check_tree(tree, spec) as workspace:
                    item = run_check(
                        workspace,
                        spec,
                        folder,
                        self.progress,
                        git_repo=self.branch.path,
                        baseline=self.branch.checkout,
                    )
                    item["workspace_mode"] = "isolated" if workspace != tree else "shared"
                if observed != tracked:
                    item["runtime_inputs"] = observed
                if tracked:
                    item["test_inputs"] = tracked
                    self.test_inputs.update(tracked)
            finally:
                self.board.charge(self.run, started)
            item.update(commit_sha=sha, tool="workbench", folder=folder.name, inputs=self.inputs)
            self.log("check", item)
            self.attempt_checks.append(item)
            checks.append(item)
            self.record(last_results=checks, test_inputs=self.test_inputs)
            if item["status"] != "passed":
                break
        return checks

    def test_patch(self, names, sha):
        """Give the independent reviewer the real diff against the tested revision."""
        if not names:
            return ""
        base = next(
            (
                item["commit_sha"]
                for item in reversed(self.attempt_checks)
                if item.get("commit_sha") and set(item.get("test_inputs", {})).intersection(names)
            ),
            self.branch.checkout,
        )
        # A diagnostic excerpt must not become another gate on a large or binary change.
        try:
            patch = git(
                self.branch.path,
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                base,
                sha,
                "--",
                *names,
                check=False,
            )
            data = patch.stdout
            return redact(data[:6000].decode("utf8", "replace")) + ("\n…（节选）" if len(data) > 6000 else "")
        except (OSError, ValueError, SubprocessError):
            return ""

    def fail(self, problem, *, sha=None, strategy="", records=None):
        reason = redact(str(problem))
        fault = stable_problem(reason)
        self.log("diagnosis", dict(problem=reason, commit=sha, strategy=strategy))
        self.record(failure=reason, strategy=strategy)
        self.history.append(dict(problem=reason, commit=sha, strategy=strategy, checks=records))
        # Different evidence or a genuinely different strategy may proceed. Time,
        # the attempt number and empty commits do not represent progress.
        tree = git(self.branch.path, "rev-parse", "HEAD^{tree}")
        marker = digest(self.stamp, tree, fault)
        if self.board.repeated(self.run, self.tid, marker, stable_problem(strategy)):
            raise Blocked("stalled", "没有新的诊断、改动或修复策略。" + reason[:2000])
        self.progress("未通过检查，已记录证据并调整处理方式")

    def consult(self, response, sha, strategy):
        requests = response["consult"]
        if not isinstance(requests, list):
            requests = [requests]
        advice = []
        fresh = False
        for request in requests:
            try:
                result, new = confer(self, request, response.get("target"), sha, strategy)
            except Blocked:
                raise
            except ValueError as exc:
                self.fail(exc, sha=sha, strategy=strategy)
                return
            advice.append(result)
            fresh |= new
        if not fresh:
            self.fail(
                "同一问题已有答复，请采用现有证据、检查实际实现或换一种处理方案。", sha=sha, strategy=strategy
            )
        self.history.append(dict(consultations=advice, commit=sha))

    def work(self):
        self.prepare()
        branch = self.branch
        inherited = self.inherited()
        previous = self.previous or {}
        self.test_inputs.update(previous.get("test_inputs") or {})
        required = _unique([*inherited, *previous.get("required", [])])
        last_failed = previous.get("failed_checks")
        if last_failed is None:
            last_failed = [
                c["spec"]
                for c in previous.get("last_results", [])
                if c.get("spec") and c["status"] != "passed"
            ]
        evidence = previous.get("diagnostic_evidence")
        revisions = list(previous.get("test_revisions", []))
        checked_summary = previous.get("summary")
        adjusted = None
        while True:
            self.guard()
            board = self.board.shared(self.run)
            if previous.get("category") == "context":
                dependencies = set(self.task["depends_on"])
                board["results"] = [r for r in board["results"] if r["task"] in dependencies]
                board["tasks"] = [t for t in board["tasks"] if t["id"] in dependencies or t["id"] == self.tid]
            context = dict(
                blackboard=board,
                inputs=self.inputs,
                checkout=branch.checkout,
                regression=required,
                feedback=self.request.get("retry_feedback"),
                recent=self.history[-2:],
                coordination=self.request.get("contract_amendments", []),
                profile=self.request.get("profile"),
            )
            proofs = []
            if adjusted and not self.board.pending(self.run, self.tid):
                answer = adjusted
            else:
                try:
                    with collect_results() as proofs:
                        answer = self.ask(WORK, context, label="repair" if self.history else "implement")
                except RepeatedToolDenial as exc:
                    sha, paths = branch.save("Preserve candidate before switching tools " + self.tid)
                    self.save_candidate(sha, paths)
                    self.fail(exc, sha=sha, strategy="保留分支，改由项目工具或工作台执行")
                    adjusted = None
                    continue
            adjusted = None
            try:
                response = object_reply(answer)
                specs = normalize_checks(response, proofs)
            except (ValueError, TypeError) as exc:
                self.fail(exc, strategy="修正命令协议")
                continue
            summary = str(response.get("summary") or response.get("reason") or self.task["title"])
            strategy = str(response.get("strategy") or response.get("test_change") or "")
            self.record(summary=summary, strategy=strategy)
            if isinstance(response.get("repair"), dict):
                sha, paths = branch.save("Checkpoint before delegated repair " + self.tid)
                self.save_candidate(sha, paths, proposal=response["repair"])
                raise Blocked("reassign", str(response["repair"].get("reason") or summary))
            asking = bool(response.get("consult"))
            if not specs and not asking:
                self.fail("请提供实际检查命令，也可先请求诊断或向其他节点咨询。", strategy=strategy)
                continue
            sha, paths = branch.save(self.tid + " " + self.task["title"][:120])
            tree_id = self.save_candidate(sha, paths)
            self.log("change", dict(summary=summary, files=paths, commit=sha))
            if asking and not specs:
                self.consult(response, sha, strategy)
                continue
            exploring = all(s["kind"] in ("setup", "inspect") for s in specs)
            changed = [] if exploring else changed_inputs(branch.path, self.test_inputs)
            reason, explicit = change_explanation(response, checked_summary, answer)
            replacing = any(s["kind"] in ("test", "entry", "browser") for s in specs)
            if (changed or response.get("test_change")) and not (reason and replacing):
                self.fail(
                    "验证文件有变动，请在摘要或 test_change 中解释修改依据并提供等效实测，不得降低原始要求。涉及 "
                    + "、".join(changed),
                    sha=sha,
                    strategy=strategy,
                )
                continue
            if reason and (changed or explicit):
                revision = dict(
                    reason=redact(reason),
                    files=changed,
                    previous=last_failed,
                    replacement=specs,
                    commit=sha,
                    explanation_source="test_change" if explicit else "reply",
                    patch=self.test_patch(changed, sha),
                )
                self.log("test_change", revision)
                revisions.append(revision)
                # Re-run every other inherited check. Replacing one assertion
                # cannot remove unrelated coverage.
                if explicit:
                    required = [s for s in required if s not in last_failed]
                for name in changed:
                    self.test_inputs.pop(name, None)
                self.record(test_inputs=self.test_inputs, test_revisions=revisions)
            # A diagnostic request runs on its own and cannot complete the task.
            if not exploring:
                try:
                    specs, required, completed = complete_scenes(specs, required, proofs)
                except ValueError as exc:
                    self.fail(exc, sha=sha, strategy="补全浏览器实测场景")
                    continue
                if completed:
                    correction = dict(
                        reason="检查未填写步骤。按相同入口和访问限制补全已有操作及断言，在当前提交重新实测。",
                        previous=[before for before, _ in completed],
                        replacement=[after for _, after in completed],
                        files=[],
                        patch="",
                        commit=sha,
                        explanation_source="scene",
                    )
                    revisions.append(correction)
                    self.record(test_revisions=revisions)
                    self.log("test_change", correction)
            all_checks = _unique(specs) if exploring else regression_checks(specs, required)
            all_checks.sort(key=lambda c: 0 if c["kind"] == "setup" else 1)
            key = digest(
                "commands",
                # A saved command after an engine update now has different
                # isolation and observable browser output. Recheck it once.
                *(("scoped-browser-text-v1",) if any(c["kind"] == "browser" for c in all_checks) else ()),
                self.stamp,
                tree_id,
                all_checks,
                None if exploring else evidence,
                coordination_key(self.board.entries(self.run, self.tid)),
            )
            if self.board.repeated(self.run, self.tid, key, stable_problem(strategy)):
                raise Blocked("stalled", "相同代码和输入已执行过这些检查，请改用新策略或补充诊断。")
            required = _unique([*required, *[s for s in specs if s["kind"] not in ("inspect", "setup")]])
            self.record(required=required)
            with inspection_snapshot(branch.path, sha) as tree:
                if tree is None:
                    raise ValueError("无法检出待验证提交")
                records = self.check(tree, sha, all_checks)
            if not exploring:
                checked_summary = summary
            setup = [c["spec"] for c in records if c["kind"] == "setup" and c["status"] == "passed"]
            failed_setup = [c["spec"] for c in records if c["kind"] == "setup" and c["status"] != "passed"]
            required = _unique([s for s in [*setup, *required] if s not in failed_setup])
            self.record(required=required)
            if exploring:
                evidence = digest([(c["spec"], c["status"], stable_problem(c["detail"])) for c in records])
                self.record(diagnostic_evidence=evidence)
                self.history.append(dict(diagnostics=records, commit=sha, strategy=strategy))
                if asking:
                    self.consult(response, sha, strategy)
                continue
            last_failed = [
                c["spec"]
                for c in records
                if c["kind"] not in ("inspect", "setup") and c["status"] != "passed"
            ]
            self.record(failed_checks=last_failed)
            problem = missing_proof(self.task, self.policy, records, sha)
            if asking:
                self.history.append(dict(problem=problem, checks=records, commit=sha, strategy=strategy))
                self.consult(response, sha, strategy)
                continue
            if problem:
                detail = next((c["detail"] for c in records if c["status"] != "passed"), "")
                self.fail(problem + "\n" + detail, sha=sha, strategy=strategy, records=records)
                failed = next((c for c in records if c.get("unchanged_output")), None)
                if failed and not self.board.pending(self.run, self.tid):
                    marker = digest("source-review", sha, failed["spec"])
                    if not self.board.repeated(self.run, self.tid, marker, "read-only"):
                        with inspection_snapshot(branch.path, sha) as copy:
                            if copy:
                                reply = self.ask(
                                    SOURCE_REVIEW,
                                    dict(check=failed, summary=summary),
                                    write=False,
                                    folder=copy,
                                    label="source_review",
                                )
                                try:
                                    decision = object_reply(reply)
                                    fixed = reclassify_sources(failed, decision, copy)
                                except (ValueError, TypeError):
                                    fixed = None
                                if fixed:
                                    adjusted = dict(
                                        summary=summary,
                                        checks=[fixed],
                                        test_change=rationale(decision["reason"]),
                                        strategy="核实源码归档，保留原命令与断言",
                                    )
                                else:
                                    self.history.append(dict(review=reply, commit=sha))
                continue
            if self.board.pending(self.run, self.tid):
                self.history.append(dict(previous=summary, reason="收到新的人工补充，按新要求复验"))
                continue
            with inspection_snapshot(branch.path, sha) as review_tree:
                if not review_tree:
                    raise ValueError("无法检出供评审阅读的候选")
                verdict = self.ask(
                    REVIEW,
                    dict(
                        paths=paths,
                        checks=records,
                        summary=summary,
                        changed_tests=revisions[-1]["reason"] if revisions else None,
                        test_revisions=revisions,
                        previous=self.history[-1:],
                        inputs=self.inputs,
                        commit=sha,
                    ),
                    write=False,
                    folder=review_tree,
                    label="review",
                )
                verdict = confirm_unclear_review(
                    self.ask, verdict, sha=sha, checks=records, paths=paths, folder=review_tree
                )
            if not accepted(verdict):
                self.fail("独立复核反馈：" + str(verdict), sha=sha, strategy=strategy, records=records)
                continue
            if self.board.pending(self.run, self.tid):
                continue
            self.guard()
            self.progress("核对实测版本并保存分支")
            branch.publish(sha)
            self.record(
                verified=sha,
                proof=digest(sha, records, self.inputs, paths),
                verified_checks=records,
                summary=summary,
                review=str(verdict),
            )
            self.log("verified", dict(commit=sha, paths=paths, summary=summary))
            return [
                dict(
                    output_id=self.task["outputs"][0]["id"],
                    commit_sha=sha,
                    changed_paths=paths,
                    content=redact(summary),
                )
            ], records


def execute(worker, req, session, progress, started_at):
    state = dict(
        provider=req["outcome"]["provider"],
        model=getattr(worker.native_cli, "model", None),
        checkout_commit=None,
        usage=None,
    )
    attempt = None
    try:
        attempt = Attempt(worker, req, session, progress)
        artifacts, checks = attempt.work()
        state.update(checkout_commit=attempt.branch.checkout, validation_checks=checks)
        return worker._result(req, "succeeded", started_at, state=state, artifacts=artifacts)
    except Exception as exc:
        kind = category(exc)
        if (
            isinstance(exc, CodeBuddyRecoveryRequired)
            and attempt
            and attempt.board.hold(attempt.run, attempt.tid)
        ):
            kind = "operator"
        message = redact(str(exc)) or type(exc).__name__
        if attempt:
            state.update(checkout_commit=attempt.branch.checkout, validation_checks=attempt.attempt_checks)
            attempt.log("blocked", dict(category=kind, reason=message))
            attempt.record(failure=message, category=kind)
            if kind in ("login", "permission", "quota", "budget", "capability"):
                attempt.board.suspend(attempt.run, message)
        return worker._result(
            req,
            "failed",
            started_at,
            state=state,
            error=dict(
                code="OUTCOME_" + kind.upper(),
                message=message,
                details={"category": kind, "exception_type": type(exc).__name__},
            ),
        )
