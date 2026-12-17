"""Report measured tool limitations without changing commands, permissions or verdicts."""

import json
import re
import secrets
import shutil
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


def failure_hint(output):
    match = spawn_denial(output)
    if match:
        name = (match[1] or "").replace("\\", "/").rsplit("/", 1)[-1][:60]
        return (
            f"系统拒绝启动子进程 {name}（{match[2]}）。可把目标命令直接交给工作台，"
            "也可检查子进程能否直接输出。需要核对输出时保留断言，不能用跳过检查代替实测。"
        )
    return ""
