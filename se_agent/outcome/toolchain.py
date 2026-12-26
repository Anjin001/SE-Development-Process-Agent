"""Resolve tool requests against local metadata. No filesystem crawl or speculative launches."""
from __future__ import annotations

import json
import os
import re
import shutil
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

from ..contracts import InvalidReference, InvalidState
from .protocol import digest, file_sha256, redact

BRIEF = """
结合当前需求、已有工程和可用环境自行比较专业工具。需要时说明为何选它、有什么替代路线、先验证什么。
有关键资源时，结合已有文件、效果、授权、成本和可复现性，选择复用、公开获取或自行制作。说明如何在目标环境加载、渲染或核对真实结果，遇阻时如何换路线。
找出可能使整条技术路线失败的假设，尽早验证实际输入、处理和目标产物。再找出最小可用的一条真实用户路径，
写明起点、操作、反馈、验证办法与后续可复用部分。交互项目先验证关键操作与状态变化。简单任务可一并完成。
对专业工具可在末尾附一个可选提示，供工作台查找本机安装。示意
<!--se-tools {"tools":[{"command":"工具命令名","purpose":"用于什么"}],"probe":"优先验证的风险","slice":"最小用户路径"} -->
不填无关项。不传参数、路径或脚本。仅发现程序不等于验证可行。"""

PLAN = """
按真实交付目标选择要尽早验证的假设。任何任务可用 milestone={"label":"该项目的阶段名","objective":"这一步要实际验证什么"}，
或直接给短名称，也可沿用 "probe"（技术验证）和 "slice"（最小可用版）。顺序、数量按需，可并行、合并或略过。只在真正依赖时
使用 depends_on。写清可复用成果、观察方法和换路线的条件。工具可用或展示原型不能代替实测。
需要资源时安排制作或获取、实际接入和验收，明确输入输出与可替换部分，按需合并任务。
若技术路线变更，保留未受影响的成果。可用 tools 列出新发现需要的命令名，不规定工具、数量、文件名和测试框架。"""
MARKER = re.compile(r"<!--\s*se-tools\s+(.+?)-->", re.I | re.S)
KEY = re.compile(r"[a-zA-Z0-9][\w.+-]{0,63}", re.ASCII)
# Match the project runner's command boundary. A local name must never redirect a protected launcher.
RESERVED = {"git", "cmd", "powershell", "pwsh", "bash", "sh", "zsh", "wscript", "cscript", "sudo",
            "runas", "reg", "python", "python3", "pip", "pip3"}
_bound = ContextVar("se_tool_bindings", default={})
_research = ContextVar("se_tool_research", default=False)


@contextmanager
def research(enabled=True):
    token = _research.set(enabled)
    try:
        yield
    finally:
        _research.reset(token)


def researching():
    return _research.get()


def key(name):
    if not isinstance(name, str):
        return ""
    name = name.strip().lower().removesuffix(".exe")
    if not KEY.fullmatch(name) or name in RESERVED or Path(name).stem in RESERVED:
        return ""
    return name


def clean(value, size=300):
    return redact(value.strip())[:size] if isinstance(value, str) else ""


def extract(text):
    data = {}
    for match in MARKER.finditer(text):
        try:
            obj = json.loads(match[1])
        except (ValueError, RecursionError):
            continue
        if isinstance(obj, dict):
            data.update(obj)
    return MARKER.sub("", text).strip() or text, data


def requests(items):
    if isinstance(items, (str, dict)):
        items = [items]
    result = {}
    for item in items if isinstance(items, list) else []:
        obj = item if isinstance(item, dict) else {"command": item}
        alias = key(obj.get("command") or obj.get("name"))
        if alias:
            result[alias] = clean(obj.get("purpose"))
    return result


def _applications(winreg, hive, aliases):
    """Read installer metadata only. Probe exact names, not an entire installation tree."""
    if not aliases:
        return
    for base in (r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
                 r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
        try:
            with winreg.OpenKey(hive, base) as root:
                for index in range(winreg.QueryInfoKey(root)[0]):
                    try:
                        with winreg.OpenKey(root, winreg.EnumKey(root, index)) as item:
                            info = {}
                            for key_name in ("DisplayIcon", "DisplayName", "InstallLocation"):
                                try:
                                    info[key_name] = str(winreg.QueryValueEx(item, key_name)[0])
                                except OSError:
                                    continue
                    except OSError:
                        continue
                    icon = re.sub(r",\s*-?\d+\s*$", "", info.get("DisplayIcon", "")).strip(' "')
                    if icon.lower().endswith(".exe"):
                        yield icon
                    location = Path(info.get("InstallLocation", "").strip(' "'))
                    if not location.is_absolute() or str(location).startswith(("\\\\", "//")):
                        continue
                    hints = (info.get("DisplayName", "") + " " + location.name).lower()
                    for alias in aliases:
                        if len(alias) >= 3 and alias in hints and key(alias):
                            for folder in (location, location / "bin"):
                                yield str(folder / (alias + ".exe"))
        except OSError:
            continue


def installed(aliases=()):
    """Local application records, including portable Windows tools. Do not enumerate user documents."""
    if os.name != "nt":
        return
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        yield from _applications(winreg, hive, aliases)
        try:
            with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\App Paths") as root:
                for n in range(winreg.QueryInfoKey(root)[0]):
                    try:
                        with winreg.OpenKey(root, winreg.EnumKey(root, n)) as sub:
                            yield winreg.QueryValueEx(sub, None)[0]
                    except OSError:
                        continue
        except OSError:
            pass
    try:
        name = r"Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Compatibility Assistant\Store"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, name) as root:
            for n in range(winreg.QueryInfoKey(root)[1]):
                yield winreg.EnumValue(root, n)[0]
    except OSError:
        pass


def native_file(value):
    if not isinstance(value, str) or not value or "\x00" in value:
        return None
    path = Path(value.strip('" '))
    if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
        return None
    if os.name == "nt" and (path.suffix.lower() != ".exe" or ":" in str(path)[2:]):
        return None
    try:
        resolved = path.resolve(strict=True)
        if (resolved != path or not path.is_file() or not os.access(path, os.X_OK)
                or path.stem.lower() in RESERVED):
            return None
        return path
    except (OSError, RuntimeError, ValueError):
        return None


def inspect_path(name):
    if key(name) != name:
        return None
    path = shutil.which(name)
    if path and os.path.isabs(path):
        return dict(command=name, source="PATH", file=Path(path).name)
    return None


def discover(text, tools=None, *, registry=None):
    """Return matching names only. Off-PATH entries require an explicit project selection."""
    wanted = requests(tools)
    # Also accept ordinary prose that mentions an installed command in inline code.
    for word in re.findall(r"`([A-Za-z0-9][A-Za-z0-9_.+-]{0,63})`", text):
        alias = key(word)
        if alias and alias not in wanted and inspect_path(alias):
            wanted[alias] = ""
    words = {x.lower() for x in re.findall(r"[A-Za-z][A-Za-z0-9_.+-]{2,63}", text)}
    choices = {}
    for value in (installed(wanted.keys() | words) if registry is None else registry):
        if not isinstance(value, str):
            continue
        stem = Path(value.strip('" ')).stem.lower()
        family = re.split(r"[_ .-]+(?:v?\d|x64|win64|win32)", stem, maxsplit=1)[0]
        aliases = [name for name in wanted if name in (stem, family)]
        if not aliases and family in words and key(family) and len(family) >= 3:
            aliases = [family]
        if not aliases:
            continue
        path = native_file(value)
        if path is not None:
            for alias in aliases:
                choices.setdefault(alias, {})[str(path)] = path.name
    result = []
    for alias in dict.fromkeys([*wanted, *choices]):
        direct = inspect_path(alias)
        local = choices.get(alias, {})
        result.append(dict(command=alias, purpose=wanted.get(alias, ""), direct=direct,
                           options=[dict(path=p, file=f, id=digest(alias, p)) for p, f in local.items()]))
    return result


def suggest(text, data):
    return dict(programs=discover(text, data.get("tools")), probe=clean(data.get("probe"), 600),
                slice=clean(data.get("slice"), 600))


def brief(survey):
    out = {k: survey[k] for k in ("probe", "slice") if survey.get(k)}
    programs = []
    for info in survey.get("programs", []):
        chosen = info.get("chosen")
        if chosen:
            programs.append(dict(command=info["command"], file=chosen["file"], source="project",
                                 id=chosen["id"], sha=chosen["sha"], purpose=info["purpose"]))
        elif info["direct"]:
            programs.append(dict(info["direct"], purpose=info["purpose"]))
        else:
            programs.append(dict(command=info["command"], source="unavailable", purpose=info["purpose"]))
    if programs:
        out["programs"] = programs
    return out


def plan(survey, proposal, tasks):
    result = brief(survey)
    existing = {p["command"] for p in result.get("programs", [])}
    wanted = requests(proposal.get("tools"))
    units = proposal.get("tasks") or proposal.get("modules") or []
    for unit in units:
        if isinstance(unit, dict):
            for alias, purpose in requests(unit.get("tools")).items():
                wanted.setdefault(alias, purpose)
    for alias, purpose in wanted.items():
        if alias not in existing:
            resolved = inspect_path(alias) or dict(command=alias, source="unavailable")
            result.setdefault("programs", []).append(dict(resolved, purpose=purpose))
    from ..studio.assignment import task_scope

    stages = {}
    for task, unit in zip(tasks, units):
        stage = unit.get("milestone") if isinstance(unit, dict) else None
        if stage in ("probe", "slice"):
            mark = dict(kind=stage, objective=result.get(stage, ""))
        else:
            details = stage if isinstance(stage, dict) else {"label": stage}
            label = " ".join(clean(details.get("label"), 80).split())
            if not label:
                continue
            mark = dict(kind="custom", label=label, objective=clean(details.get("objective"), 600))
        stages[task["id"]] = dict(mark, title=task["title"], scope=task_scope(task))
    if stages:
        result["milestones"] = stages
    return result


def stage(policy, task):
    from ..studio.assignment import task_scope

    mark = ((policy or {}).get("workshop") or {}).get("milestones", {}).get(task["id"])
    if not mark or mark.get("title") != task["title"]:
        return None
    # Existing runs stored only a title. New marks also follow the actual task definition.
    return mark if "scope" not in mark or mark["scope"] == task_scope(task) else None


def env_name(alias):
    return "SE_TOOL_" + re.sub("[^A-Z0-9]", "_", alias.upper())


def describe(info):
    if info["source"] == "project":
        return f"命令 {info['command']} · 工作台已绑定，脚本可读 {env_name(info['command'])}"
    if info["source"] == "PATH":
        return f"命令 {info['command']} · 已定位，实际能力待验证"
    return f"{info['command']} · 暂不可直接调用，检查项目已有工具或评估替代路线"


def lookup(names):
    """Answer an agent's explicit query without exposing paths, changing bindings or launching a tool."""
    if not isinstance(names, list) or not names:
        raise ValueError("请提供要查询的命令名。")
    # A path-only check is safe even for tools whose executable must never be rebound.
    targets = [n.strip().lower().removesuffix(".exe") if isinstance(n, str) else "" for n in names]
    if not all((n and key(n) == n) or n in RESERVED for n in targets):
        raise ValueError("请按名称查询需要的工具，不能传入路径或参数。")
    ordinary = [n for n in targets if n not in RESERVED]
    visible = {v["command"]: v for v in discover("", ordinary)} if ordinary else {}
    results = []
    for alias in dict.fromkeys(targets):
        if alias in RESERVED:
            path = shutil.which(alias)
            found = bool(path and os.path.isabs(path))
            results.append(dict(command=alias, source="PATH" if found else "unavailable"))
            continue
        item = visible[alias]
        if alias in active():
            try:
                resolve(alias)
            except (OSError, ValueError):
                results.append(dict(command=alias, source="changed", note="已选版本发生变化，请调整路线或重新确认。"))
            else:
                results.append(dict(command=alias, source="project", sha=active()[alias]["sha"],
                                    variable=env_name(alias)))
        elif item["direct"]:
            results.append(item["direct"])
        else:
            results.append(dict(command=alias, source="unselected" if item["options"] else "unavailable"))
    return results


def prompt(policy, task, review):
    ws = policy.get("workshop") or {}
    mark = stage(policy, task)
    notes = [describe(v) for v in ws.get("programs", [])]
    if not notes and not mark:
        return ""
    if notes:
        notes.append("项目复测直接用命令名作为 argv 首项，勿使用绝对路径。仅在需要时使用，不更改系统设置。")
    if mark:
        if mark["kind"] == "probe":
            focus = "优先验证技术风险，用真实输入和产物检验路线，说明局限和可复用结果。"
        elif mark["kind"] == "slice":
            focus = "先走通最小用户路径，实际执行入口、操作并核对结果，保留可扩展的实现。"
        else:
            focus = f"本步验证「{mark['label']}」。在合适的环境核对实际结果，说明依据和局限。"
        notes.append(focus + mark.get("objective", ""))
        notes.append("仅版本号、程序启动、截图或模拟界面不能证明核心行为。请对照实测与需求核实。")
        if review:
            notes.append("独立核对本次假设是否成立，指出未覆盖项，不要求当前节点完成未来的整个产品。")
    return "\n" + "\n".join(notes)


def for_document(row, bound, revision):
    ws = row.get("workshop") or {}
    if ws.get("binding") == bound and ws.get("revision") == revision:
        return ws
    return {}


def update(pipeline, job, body):
    """A local user chooses an executable at the existing proposal checkpoint, never a model."""
    def current():
        row = pipeline._read(job)
        if (row.get("stage") != "confirm" or row.get("gate") != "spec" or row["status"] != "gate"
                or not body.get("confirmation") or pipeline._confirmation_ref(row, "spec") != body["confirmation"]):
            raise InvalidState("请在当前待确认方案中选择本轮工具。")
        from ..studio import documents
        spec = pipeline.workspace.reviews.get(row["project_id"])["versions"][-1]
        bound = documents.binding(row, spec)
        rev = body["confirmation"]["documents"]["technology"]
        return row, bound, rev

    with pipeline.review_lock, pipeline.db._lock:
        row, bound, rev = current()
        survey = for_document(row, bound, rev) or dict(binding=bound, revision=rev, programs=[])
        alias = key(body.get("command"))
        if not alias:
            raise InvalidReference("请输入独立的专业工具命令名，不能使用系统或脚本启动器。")
        info = next((p for p in survey["programs"] if p["command"] == alias), None)
    if body.get("find"):
        match, = discover("", [alias])
        if body.get("path"):
            path = native_file(body["path"])
            if not path:
                raise InvalidReference("请指定本机已安装的独立程序完整路径，不能使用目录、快捷方式或网络路径。")
            candidate = dict(path=str(path), file=path.name, id=digest(alias, str(path)))
            match["options"] = [candidate, *(x for x in match["options"] if x["id"] != candidate["id"])]
        if info:
            info.update(options=match["options"], direct=match["direct"])
        else:
            survey["programs"].append(match)
    elif info is not None:
        if body.get("id"):
            choice = next((p for p in info["options"] if p["id"] == body["id"]), None)
            path = native_file(choice["path"]) if choice else None
            if not path:
                raise InvalidReference("所选工具已变化，请重新查找。")
            if any(p is not info and p.get("chosen") and env_name(p["command"]) == env_name(alias)
                   for p in survey["programs"]):
                raise InvalidReference("工具的环境变量名冲突，请换一个命令名。")
            info["chosen"] = dict(choice, sha=file_sha256(path))
        else:
            info.pop("chosen", None)
    else:
        raise InvalidReference("请重新核对所选工具。")
    with pipeline.review_lock, pipeline.db.tx():
        current()
        survey["token"] = digest(bound, rev, survey["programs"])
        pipeline._update(job, workshop=survey)
        pipeline._event(job, "已更新本轮工具选择 · " + alias)
        return pipeline._confirmation_ref(pipeline._read(job), "spec")


def bindings(store, policy):
    items = [p for p in (policy.get("workshop") or {}).get("programs", []) if p["source"] == "project"]
    if not items:
        return {}
    with store._lock:
        row = store.db.execute("SELECT payload FROM steward_jobs WHERE id=?", (policy["job"],)).fetchone()
        vault = (json.loads(row[0]).get("tool_files") or {}) if row else {}
    return {p["command"]: dict(path=vault.get(p["id"], ""), sha=p["sha"]) for p in items}


@contextmanager
def use(files):
    token = _bound.set(files)
    try:
        yield
    finally:
        _bound.reset(token)


def active():
    return _bound.get()


@lru_cache(maxsize=64)
def _hash(path, modified, size, inode, changed):
    return file_sha256(path)


def resolve(name):
    alias = key(name)
    binding = active().get(alias)
    if not binding or name.lower() not in (alias, alias+".exe"):
        return None
    path = native_file(binding["path"])
    if path:
        st = path.stat()
        if _hash(path, st.st_mtime_ns, st.st_size, st.st_ino, st.st_ctime_ns) == binding["sha"]:
            return str(path)
    raise ValueError(f"本轮工具 {alias} 已移动或版本改变。请重新核对，或由主理人调整技术路线。")


def environment():
    result = {}
    for alias in active():
        try:
            path = resolve(alias)
        except (OSError, ValueError):
            continue
        if path:
            result[env_name(alias)] = path
    return result


def receipt(policy, task, sha, records, summary):
    """Only report a milestone for an actual functional check on the independently reviewed tree."""
    from .evidence import verified_kinds
    mark = stage(policy, task)
    if not mark or not sha or not records or not all(verified_kinds([c], sha) for c in records):
        return None
    tests = [dict(id=c["check_id"], kind=c["kind"], tool=c.get("project_tool"),
                  screenshots=c.get("screenshots", []))
             for c in records if c["kind"] in ("entry", "test", "browser")]
    if not tests:
        return None
    return dict(mark, task=task["id"], commit=sha, summary=clean(summary, 680), checks=tests)


def approved(store, policy, tasks, state):
    """Follow the current approvals, not the latest failed or abandoned attempt."""
    results = []
    for task in tasks:
        if not stage(policy, task):
            continue
        current = state["tasks"].get(task["id"], {})
        if current.get("state") != "done":
            continue
        art = next((a for a in reversed(current["artifacts"]) if a["status"] == "approved"), {})
        if not art.get("attempt_id"):
            continue
        data = store.board.get(art["attempt_id"]) or {}
        if art["commit_sha"] != data.get("verified"):
            continue
        note = receipt(policy, task, art["commit_sha"], data.get("verified_checks"), art.get("content"))
        if note:
            results.append(note)
    return results


def handover(worker):
    """An upstream result is useful only when its exact commit is an input."""
    policy = worker.policy
    ids = (policy.get("workshop") or {}).get("milestones", {})
    refs = {v["task_id"]: v["commit_sha"] for v in worker.inputs if v["task_id"] in ids}
    if not refs:
        return []
    store = worker.board.store
    with store._lock:
        ref = store.db.execute("SELECT plan_id, plan_version FROM runs WHERE project_id=? AND id=?",
                               (worker.project, worker.run)).fetchone()
        tasks = store.plan_tasks(worker.project, ref["plan_id"], ref["plan_version"])
        state = {"tasks": {}}
        for item in worker.inputs:
            tid = item["task_id"]
            if tid not in refs:
                continue
            row = store.db.execute(
                "SELECT a.status,a.content,a.attempt_id,a.commit_sha,t.state FROM artifacts a "
                "JOIN run_tasks t ON t.run_id=a.run_id AND t.task_id=a.task_id "
                "WHERE a.run_id=? AND a.task_id=? AND a.id=? AND a.version=? AND a.status='approved'",
                (worker.run, tid, item["id"], item["version"])).fetchone()
            if row:
                state["tasks"][tid] = dict(state=row["state"], artifacts=[dict(row)])
        notes = approved(store, policy, tasks, state)
    return [dict(task=n["task"], commit=n["commit"], result=n["summary"], checks=len(n["checks"]))
            for n in notes if n["commit"] == refs.get(n["task"])]
