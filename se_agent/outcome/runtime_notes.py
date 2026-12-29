"""Report measured tool limitations without changing commands, permissions or verdicts."""

import json
import re
import secrets
import shutil
import sys
from pathlib import Path

from .protocol import redact

# Use an isolated child and a random value to check actual output transfer.
# Inheriting standard streams and opening new pipes need different rights on Windows.
_NODE_PROBE = """
const cp = require('node:child_process');
const key = process.argv[2];
const run = stdio => cp.spawnSync(process.execPath, ['-p',JSON.stringify(key)],
    {stdio,encoding:'utf8',windowsHide:true,timeout:4000});
const capture=run('pipe');
const inherited=run('inherit');
console.log(JSON.stringify({
    version:process.version,
    capture:capture.status === 0 && capture.stdout.trim()===key,
    inherited:inherited.status===0,
    issue:capture.error?.code || inherited.error?.code || ''
}));
"""


def node_info(temp):
    """An optional local capability report. A missing Node runtime never stops the workflow."""
    from .runner import run_check

    base = Path(temp)
    info = dict(label="Node.js", optional=True, ok=False)
    if not shutil.which("node"):
        return dict(info, detail="没有检测到 Node.js，仅在项目需要时配置。")
    try:
        key = secrets.token_hex(9)
        root = base / "node-probe"
        root.mkdir()
        (root / "check.cjs").write_text(_NODE_PROBE, encoding="utf8")
        observed = run_check(
            root, dict(kind="inspect", argv=["node", "check.cjs", key]), base / "node-receipt", timeout=15
        )
        if observed["status"] != "passed":
            raise ValueError(observed["detail"])
        lines = observed["detail"].splitlines()
        result = json.loads(lines[-1])
        inherited = bool(result["inherited"] and key in lines[:-1])
        captured = bool(result["capture"])
        detail = result["version"] + " · 已实际运行脚本"
        limited = not (inherited and captured)
        info.update(ok=True, inherited=inherited, capture=captured, limited=limited)
        if limited:
            code = result.get("issue") or "输出未核实"
            if not captured:
                detail += f"。捕获子进程输出未通过（{code}）"
            if inherited:
                detail += "。子进程直接向终端输出已通过"
            else:
                detail += "。子进程直接输出未通过"
            info["guidance"] = detail + "。可将需要的命令直接交给工作台逐条运行，保留检查内容。"
        else:
            detail += "，子进程直接输出和捕获输出均通过"
        return dict(info, detail=detail)
    except Exception as exc:
        return dict(
            info, detail="未完成 Node.js 自检。" + redact(str(exc)).replace(str(base), "临时目录")[-300:]
        )


def spawn_denial(output):
    return re.search(r"\bspawn(?:Sync)?(?:[ \t]+([^\r\n]{1,180}?))?[ \t]+(EPERM|EACCES)\b", output)


def missing_module(output):
    quoted = re.search(r"""(?:Cannot find (?:module|package)|No module named) ['"]([^'"\n]+)['"]""", output)
    if quoted:
        return quoted[1]
    # Python's -m diagnostic usually omits quotes, unlike an import traceback.
    plain = re.search(r"No module named ([\w.-]+)\b", output)
    return plain[1] if plain else ""


def failure_hint(output, argv=None):
    match = spawn_denial(output)
    if match:
        name = (match[1] or "").replace("\\", "/").rsplit("/", 1)[-1][:60]
        return (
            f"系统拒绝启动子进程{' ' + name if name else ''}（{match[2]}）。可把目标命令直接交给工作台，"
            "也可检查子进程能否直接输出。需要核对输出时保留断言，不能用跳过检查代替实测。"
        )
    if (isinstance(argv, list) and argv and argv[0] in ("python", "python3", "pip", "pip3")
            and "No module named" in output and missing_module(output)):
        # The runner maps these aliases to its own executable. Only describe a
        # PATH difference when observed here. Never search the user's packages.
        on_path = shutil.which("python")
        distinct = False
        if on_path:
            try:
                distinct = not Path(on_path).samefile(sys.executable)
            except OSError:
                pass
        return (
            "复测使用启动工作台的 Python 解释器。"
            + ("当前 PATH 中的 python 指向另一程序，两边的模块可能不同。" if distinct else "")
            + "请用 inspect 核对项目依赖与命令入口。可按项目配置依赖或验证已安装的独立工具，再保留原断言复测。"
        )
    return ""


def locator_hint(trace):
    """Only structural observations transfer. Do not include page content or input values."""
    count = trace.get("matches_on_failure") if isinstance(trace, dict) else None
    if type(count) is int and count == 1 and trace.get("hidden_input_on_failure") is True:
        return (
            "定位到了一个隐藏表单字段，当前步骤要求它可见。请检查用户看得到的选中项或操作结果。"
            "如需核对隐藏值，可用包含该条件的表单定位可见控件，保留原业务断言。"
        )
    if type(count) is int and count > 1:
        return (
            f"浏览器操作失败后复查，定位条件匹配了 {count} 个元素。"
            "先按目标记录或所在区域缩小范围，核对身份和状态后再操作。保留原断言，不要随意选择第一项。"
        )
    return ""


def explain_isolation(item, earlier):
    """Explain an observed filesystem boundary, without assuming it caused a failure."""
    spec = item.get("spec") or {}
    if (item.get("status") != "failed" or item.get("workspace_mode") != "isolated"
            or spec.get("kind") != "browser" or not spec.get("argv")):
        return
    for previous in reversed(earlier):
        prior = previous.get("spec") or {}
        if (previous.get("status") == "passed" and previous.get("workspace_mode") == "isolated"
                and previous.get("commit_sha") == item.get("commit_sha")
                and previous.get("batch") == item.get("batch") and previous.get("check_id")
                and prior.get("kind") == "browser" and prior.get("argv") == spec["argv"]
                and (prior.get("cwd") or ".") == (spec.get("cwd") or ".")):
            item["workspace_previous"] = previous["check_id"]
            item["workspace_note"] = (
                "同批中相同启动命令的两次检查用的是独立副本。上一场景在副本里写的文件没有带入本次。"
                '若要验证连续操作或重启，请按顺序给关联检查都标 workspace:"shared"，保留原断言，'
                "核对读到的确实是本次新建的记录。若场景无关，继续排查当前失败。"
            )
            return


def _workspace_history(notes, task, result):
    from .replay import operation

    if not (result.get("tool") == "workbench" and result.get("commit_sha") and result.get("check_id")):
        return
    key = operation({k: v for k, v in result["spec"].items() if k != "workspace"})
    if not key:
        return
    key = "workspace-" + key
    if result.get("status") == "failed":
        hint = result.get("workspace_note", "") if result.get("workspace_previous") else ""
        if (result.get("workspace_mode") == "isolated" and result["spec"].get("kind") == "browser"
                and result.get("shared_predecessors")):
            hint += "本次启动副本也可能带入同批共享检查的文件。核对该场景实际需要的初始数据。"
        if hint:
            notes[key] = dict(key=key, program="project_browser", task=task, tried="独立副本的初始数据",
                              hint=hint, check=result["check_id"], passed=[])
    elif key in notes and result.get("status") == "passed":
        if result.get("workspace_mode") == "isolated":
            notes.pop(key)
        elif result.get("workspace_mode") in ("shared", "linked", "clean"):
            label = {"linked": "专用连续副本", "shared": "共享工作区", "clean": "当前提交的新副本"}[
                result["workspace_mode"]
            ]
            notes[key]["passed"] = [dict(command=f"相同步骤与断言在{label}复测通过，未证实因果关系",
                                         task=task, commit=result["commit_sha"][:10], check=result["check_id"])]


def inherit(board, run, inputs, prior):
    """Only the current attempt and its approved input commits can supply tool history."""
    seen = {}

    def add(rows):
        for item in rows if isinstance(rows, list) else ():
            if (isinstance(item, dict) and all(isinstance(item.get(k), str)
                                               for k in ("key", "program", "task", "tried", "hint"))
                    and isinstance(item.get("passed"), list) and all(
                        isinstance(v, dict) and isinstance(v.get("command"), str) for v in item["passed"]
                    )):
                seen[item["key"]] = item

    with board.store._lock:
        for ref in inputs:
            row = board.db.execute(
                "SELECT json_extract(o.data,'$.tool_history') FROM artifacts a JOIN outcome_attempts o "
                "ON o.attempt=a.attempt_id AND o.run=a.run_id AND o.task=a.task_id "
                "WHERE a.run_id=? AND a.task_id=? AND a.output_id=? AND a.version=? "
                "AND a.commit_sha=? AND a.status='approved'",
                (run, ref["task_id"], ref["output_id"], ref["version"], ref["commit_sha"])
            ).fetchone()
            if row and isinstance(row[0], str):
                try:
                    add(json.loads(row[0]))
                except ValueError:
                    continue
    add(prior.get("tool_history"))
    return list(seen.values())[-3:]


def update(history, task, probes, receipts):
    """Short-lived environment observations, never diagnoses of a product defect."""
    from .replay import operation

    notes = {item["key"]: dict(item) for item in history}
    # MCP results come back in arbitrary filename order. Compare only measured
    # operations. A subsequent successful run of the same operation clears it.
    probes = [p for p in probes if isinstance(p, dict) and isinstance(p.get("finished"), (int, float))]
    for result in [*sorted(probes, key=lambda p: p["finished"]), *receipts]:
        spec = result.get("spec")
        if isinstance(spec, dict) and spec.get("kind") == "browser":
            _workspace_history(notes, task, result)
            key = result.get("operation") or operation(spec)
            if isinstance(key, str):
                if result.get("status") == "passed":
                    notes.pop(key, None)
                elif result.get("status") == "failed" and (hint := locator_hint(result.get("browser"))):
                    notes[key] = dict(key=key, program="project_browser", task=task, tried="浏览器定位",
                                      hint=hint, check=result.get("check_id"), passed=[])
                    continue
        argv = spec.get("argv") if isinstance(spec, dict) else None
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            continue
        program = Path(argv[0]).name
        if not re.fullmatch(r"[\w.-]{1,52}", program):
            continue
        key = result.get("operation") or operation(spec)
        if not isinstance(key, str):
            continue
        if result.get("status") == "failed" and result.get("hint"):
            from ..studio.lessons import clean

            switch = argv[1] if len(argv) > 1 and re.fullmatch(r"--?[\w-]{1,32}", argv[1]) else ""
            cmd = (program + " " + switch).strip()
            notes[key] = dict(key=key, program=program, task=task, tried=cmd, hint=clean(result["hint"], 200),
                              check=result.get("check_id"), passed=[])
        elif result.get("status") == "passed":
            notes.pop(key, None)
            if (not notes or result.get("tool") != "workbench" or not result.get("commit_sha")
                    or result.get("kind") not in ("entry", "test")):
                continue
            # Show examples only when every argument is a tracked file or a
            # plain switch. Do not copy credentials, inline scripts or input.
            files = result.get("test_inputs") or {}
            if len(argv) < 2 or not any(a in files for a in argv[1:]) or not all(
                a in files or re.fullmatch(r"--?[\w-]{1,32}", a) for a in argv[1:]
            ):
                continue
            display = " ".join([program, *argv[1:]])
            if len(display) > 150 or redact(display) != display:
                continue
            for note in notes.values():
                if note.get("program") != program:
                    continue
                sample = dict(command=display, task=task, commit=result["commit_sha"][:10],
                              check=result.get("check_id"))
                prior = [v for v in note["passed"] if v["command"] != display]
                note["passed"] = [sample, *prior][:2]
    return list(notes.values())[-3:]


def briefing(history):
    """Keep audit IDs at the workbench and short examples in the model's working context."""
    result = {}
    for note in history:
        item = dict(task=note["task"], tried=note["tried"], observed=note["hint"],
                    passed_examples=[v["command"] for v in note.get("passed") or []])
        # A later branch can encounter the same environment without having
        # retested it yet. Do not lose the earlier branch's measured comparison.
        key = (item["task"], item["tried"], item["observed"])
        if key not in result or item["passed_examples"]:
            result[key] = item
    return list(result.values())
