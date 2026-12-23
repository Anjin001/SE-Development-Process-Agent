"""Optional controls measured by the packaged host on the same kind of desktop as a test."""
import json
from pathlib import Path
import re
import secrets
import shutil
import sys
from tempfile import TemporaryDirectory
import time

_LABELS = {"controls": "窗口按钮", "view": "WebView2 页面", "path": "上级路径属性", "mutex": "跨进程命名互斥锁"}
_COMPONENTS = ("SE-Agent.exe", "Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll",
               "WebView2Loader.dll")


def describe(detail, marker):
    raw = json.loads(detail.splitlines()[-1])
    if not isinstance(raw, dict) or raw.get("marker") != marker:
        raise ValueError("环境自检没有返回本次随机标记")
    results = {}
    for key in _LABELS:
        code = raw.get(key)
        if not isinstance(code, str) or not re.fullmatch(r"ok|unobserved|navigation|content|timeout|0x[A-F0-9]{8}", code):
            raise ValueError("窗口检查未取得可核对的结果")
        results[key] = code
    passed = [name for key, name in _LABELS.items() if results[key] == "ok"]
    missing = [f"{name}（{results[key]}）" for key, name in _LABELS.items() if results[key] != "ok"]
    lines = []
    if passed:
        lines.append("已验证 " + "、".join(passed))
    if missing:
        lines.append("未通过 " + "、".join(missing))
    return dict(ok=not missing, limited=bool(missing and passed), detail="。".join(lines),
                results=results, observed_at=time.time())


def measure(receipts):
    """Use a separate temporary checkout, never a program from a generated project."""
    if sys.platform != "win32":
        return None
    from .runner import run_check
    from .windows_child import packaged_runtime

    runtime = packaged_runtime()
    if runtime is None or not Path(__file__).resolve().is_relative_to(runtime.parent / "app"):
        return None
    info = dict(label="独立桌面与窗口组件", optional=True)
    try:
        with TemporaryDirectory(prefix="se-controls-", ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            for name in _COMPONENTS:
                source = runtime.parent / name
                if source.resolve(strict=True) != source:
                    raise ValueError("安装组件路径有变化")
                shutil.copyfile(source, root / name)
            marker = secrets.token_hex(12)
            spec = dict(kind="inspect", desktop="isolated", argv=["./SE-Agent.exe", "--check-isolated-ui", marker],
                        expect=marker)
            action = run_check(root, spec, Path(receipts) / "controls", timeout=22)
            if action.get("status") != "passed" or action.get("execution") != "windows-isolated-desktop":
                raise ValueError("缺少独立桌面的回执")
            return dict(info, **describe(action["detail"], marker))
    except (OSError, ValueError, RuntimeError, KeyError, IndexError, TypeError):
        return dict(info, ok=False, detail="本次未能核实独立桌面组件。可从执行器设置重新检查本机环境。")


def explain(item, environment):
    """Show a comparison only on a failed app command in the matching environment."""
    spec = item.get("spec") or {}
    if (item.get("status") != "failed" or item.get("execution") != "windows-isolated-desktop"
            or item.get("failure_stage") != "command" or spec.get("network") or spec.get("alongside")):
        return
    record = (environment or {}).get("desktop_runtime") or {}
    if record.get("results") and record.get("detail") and not record.get("ok"):
        note = "独立桌面自检　" + record["detail"] + "。请对照本次失败步骤核实原因，保留原验收要求。"
        item["environment_note"] = note
        if not item.get("hint"):
            item["hint"] = note
