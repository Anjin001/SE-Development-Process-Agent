"""Optional controls measured by the packaged host on the same kind of desktop as a test."""
import json
from pathlib import Path
import re
import secrets
import shutil
import sys
from tempfile import TemporaryDirectory
import time

_LABELS = {"controls": "窗口按钮", "view": "WebView2 页面", "path": "上级路径属性", "mutex": "同进程重开命名互斥锁"}
_OFFLINE = {"resources": ".NET 窗口资源", "forms": "窗口显示、关闭与释放"}
_COMPONENTS = ("SE-Agent.exe", "Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll",
               "WebView2Loader.dll")


def describe(detail, marker, *, offline=False):
    labels = _OFFLINE if offline else _LABELS
    raw = json.loads(detail.splitlines()[-1])
    if not isinstance(raw, dict) or raw.get("marker") != marker:
        raise ValueError("环境自检没有返回本次随机标记")
    results = {}
    for key in labels:
        code = raw.get(key)
        if not isinstance(code, str) or not re.fullmatch(r"ok|unobserved|navigation|content|timeout|0x[A-F0-9]{8}", code):
            raise ValueError("窗口检查未取得可核对的结果")
        results[key] = code
    passed = [name for key, name in labels.items() if results[key] == "ok"]
    missing = [f"{name}（{results[key]}）" for key, name in labels.items() if results[key] != "ok"]
    lines = []
    if passed:
        lines.append("已验证 " + "、".join(passed))
    if missing:
        lines.append("未通过 " + "、".join(missing))
    return dict(ok=not missing, limited=bool(missing and passed), detail="。".join(lines),
                results=results, observed_at=time.time())


def measure(receipts, *, offline=False):
    """Use a separate temporary checkout, never a program from a generated project."""
    if sys.platform != "win32":
        return None
    from .runner import run_check
    from .windows_child import packaged_runtime

    runtime = packaged_runtime()
    if runtime is None or not Path(__file__).resolve().is_relative_to(runtime.parent / "app"):
        return None
    info = dict(label="离线隔离窗口" if offline else "独立桌面与窗口组件", optional=True)
    try:
        if offline:
            # An older shell would interpret an unknown flag as a request to
            # open the application. Never launch that shell for this probe.
            build = json.loads((runtime.parent / "app/build.json").read_text("utf-8"))
            if not isinstance(build, dict) or build.get("offline_forms_probe") is not True:
                return None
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
            if offline:
                spec.update(network="offline", argv=["./SE-Agent.exe", "--check-offline-forms", marker])
            target = Path(receipts) / ("offline-controls" if offline else "controls")
            action = run_check(root, spec, target, timeout=22)
            if action.get("status") != "passed" or action.get("execution") != "windows-isolated-desktop":
                raise ValueError("缺少独立桌面的回执")
            if offline and action.get("network") != dict(mode="offline", isolation="windows-appcontainer", capabilities=0):
                raise ValueError("缺少本次离线隔离回执")
            return dict(info, **describe(action["detail"], marker, offline=offline))
    except (OSError, ValueError, RuntimeError, KeyError, IndexError, TypeError):
        return dict(info, ok=False, detail="本次未能核实独立桌面组件。可从执行器设置重新检查本机环境。")


def _probe(offline):
    # A session can outlive a transient desktop failure. Use a fresh control
    # for this failure, never a cached observation from a different run.
    with TemporaryDirectory(prefix="se-probe-", ignore_cleanup_errors=True) as tmp:
        return measure(tmp, offline=offline)


def _component_failure(item, controls, offline):
    """Require both an observed component failure and a matching native code.

    A timeout, a generic access error or an old host probe is not a match.
    This can stop a retry but can never grant a verification or change ACLs.
    """
    if (item.get("tool") != "workbench" or not item.get("check_id")
            or item["spec"].get("desktop") != "isolated" or not item.get("exit_code")
            or item["spec"].get("kind") not in ("entry", "test")):
        return None
    detail = item.get("detail") or ""
    if offline:
        key, component = "forms", r"System\.Windows\.Forms\b|System\.Resources\.ResourceManager\b"
        if controls.get("resources") != controls.get(key):
            return None
    else:
        key, component = "view", r"\b(?:Core)?WebView2\b"
        if controls.get("controls") != "ok" or controls.get("path") != "ok":
            return None
    code = controls.get(key)
    if not isinstance(code, str) or not re.fullmatch(r"0x[89A-F][0-9A-F]{7}", code):
        return None
    for match in re.finditer(r"(?ai)\b" + code + r"\b", detail):
        # The application error and a driver exception can be several
        # lines apart. Do not search hints or the blank control's own log.
        nearby = detail[max(0, match.start() - 1024):match.end() + 1024]
        for line in nearby.splitlines():
            if not re.search(component, line, re.I | re.ASCII):
                continue
            if code.lower() in line.lower() or re.search(r"error|exception|missing|fail|失败|异常|无法", line, re.I):
                return dict(component=(_OFFLINE if offline else _LABELS)[key], code=code)
    return None


def explain(item, environment, *, probe=False):
    """Show a comparison only on a failed app command in the matching environment."""
    spec = item.get("spec") or {}
    if (item.get("status") != "failed" or item.get("execution") != "windows-isolated-desktop"
            or item.get("failure_stage") != "command" or spec.get("alongside") or item.get("desktop_compat")):
        return
    offline = spec.get("network") == "offline"
    record = (environment or {}).get("offline_desktop_runtime" if offline else "desktop_runtime") or {}
    fresh = None
    if probe and sys.platform == "win32":
        try:
            fresh = _probe(offline)
            record = fresh or record
        except OSError:
            pass
    if record.get("results") and record.get("detail") and not record.get("ok"):
        note = ("离线隔离窗口自检　" if offline else "独立桌面自检　") + record["detail"]
        note += "。这是空白对照，不能判定应用通过。核对失败环节，保留原要求，避免原样重试。"
        item["environment_controls"] = record["results"]
        if fresh:
            item["environment_probed"] = True
            conflict = _component_failure(item, fresh["results"], offline)
            if conflict:
                item["desktop_conflict"] = conflict
                note = (
                    f"本次命令和同条件空白自检均出现 {conflict['code']}，涉及{conflict['component']}。"
                    "该项未通过，已停止自动返工。请保留原件，核对隔离环境后再复测。" + record["detail"]
                )
            if offline:
                note += " 离线桌面支持单次手动兼容读取，工作台不会自动放宽权限。"
        item["environment_note"] = note
        if not item.get("hint"):
            item["hint"] = note


def prior_failure(board, run, task, attempt, diagnosis, checks):
    """Offer the steward a comparable desktop incident, never a product verdict."""
    failed = next((r for r in checks if r.get("status") == "failed"), {})
    if not failed.get("environment_probed") or not failed.get("check_id"):
        return None
    # Bind the checkpoint to the workbench's own failed command, not a
    # quoted log, a superseded task or a model-provided reference.
    with board.store._lock:
        anchor = board.db.execute(
            "SELECT json_extract(body,'$.failed_check') FROM outcome_journal "
            "WHERE run=? AND task=? AND attempt=? AND seq=? AND kind='diagnosis'",
            (run, task, attempt, diagnosis),
        ).fetchone()
        if not anchor or anchor[0] != failed["check_id"]:
            return None
        rows = board.db.execute(
            "SELECT seq,task,attempt,body FROM outcome_journal WHERE run=? AND seq<? AND kind='check' "
            "AND json_extract(body,'$.execution')='windows-isolated-desktop' "
            "AND json_extract(body,'$.status')='failed' ORDER BY seq DESC LIMIT 64",
            (run, diagnosis),
        ).fetchall()
    mode, codes = None, {}
    for seq, owner, aid, raw in rows:
        item = json.loads(raw)
        spec = item.get("spec") or {}
        if (item.get("tool") != "workbench" or item.get("failure_stage") != "command"
                or not item.get("check_id") or not isinstance(spec, dict) or spec.get("alongside")
                or item.get("desktop_compat")
                or not isinstance(item.get("detail"), str)):
            continue
        detail = item["detail"]
        errors = {m[0].lower(): m.start() for m in re.finditer(r"(?ai)\b0x[0-9a-f]{8}\b", detail)}
        if item["check_id"] == anchor[0]:
            if owner != task or aid != attempt or not item.get("environment_probed"):
                return None
            mode = spec.get("network")
            labels = _OFFLINE if mode == "offline" else _LABELS
            codes = {code.lower(): labels[key] for key, code in item.get("environment_controls", {}).items()
                     if key in labels and isinstance(code, str) and code.lower() in errors}
            if not codes:
                return None
        elif codes and spec.get("network") == mode and codes.keys() & errors.keys():
            # Only the error and its immediate context cross the node boundary.
            code = min(errors.keys() & codes.keys())
            start = errors[code]
            return dict(seq=seq, task=owner, component=codes[code], code=code,
                        observation=" ".join(detail[max(0, start - 80):start + 45].split()))
    return None
