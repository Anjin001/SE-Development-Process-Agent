"""Compact, explicit edits to long browser scenarios. Re-run each variant on its own inputs."""

from .protocol import digest
from .runner import DEFAULT_CHECK_TIMEOUT

GUIDE = """
当前分支可直接调整继承的验收声明，原开发分支未必含后来的实现。先对照需求、源码和页面实测。
如果确认只是浏览器断言过期，可选用短写，避免重新生成整段操作。按 failed_assertion 的 step 从 1 开始计数，
例如 {"summary":"保留其他步骤","test_change":{"reason":"改动依据和等效性","assertion":{"step":3,"selector":"新定位","value":"新预期"}}}。
这会重新执行完整场景，无需抄写 checks。如确认相同操作的不同启动命令都需同一修改，可在 assertion 中加 "include_variants":true。
只会更改指定位置的定位或预期。其余操作、启动命令与外部访问限制保持不变。也可给出完整验证方案。"""


def normalized(spec):
    """Keep the scheduler and a later amendment aligned on explicit defaults."""
    key = dict(spec)
    if key.get("timeout_seconds") == DEFAULT_CHECK_TIMEOUT:
        key.pop("timeout_seconds")
    if key.get("cwd") == ".":
        key.pop("cwd")
    return key


def replaced(required, selected):
    """Retain every equivalent original in the audit, including before resumption."""
    if not selected:
        return []
    keys = {digest(normalized(c)) for c in selected}
    return [c for c in required if digest(normalized(c)) in keys] + [c for c in selected if c not in required]


def _variants(spec, required):
    # Different startup arguments can deliberately exercise different data.
    # Only include those cases at the agent's explicit request.
    def scenario(c):
        return {k: v for k, v in c.items() if k != "argv"}

    goal = scenario(spec)
    return [c for c in required if scenario(c) == goal]


def focus(failed, required, results):
    """Report what actually ran. A matching declaration has no implied verdict."""
    if len(failed) != 1 or failed[0].get("kind") != "browser" or failed[0] not in required:
        return None
    spec = failed[0]
    for item in reversed(results or []):
        if item.get("spec") != spec or item.get("status") != "failed":
            continue
        browser = item.get("browser") or {}
        n = browser.get("steps_done")
        steps = spec.get("steps") or []
        if type(n) is not int or not 0 <= n < len(steps) or browser.get("steps_total") != len(steps):
            return None
        step = steps[n]
        if not isinstance(step, dict) or step.get("action") not in ("contains", "value", "visible", "hidden"):
            return None
        return dict(
            step=n + 1,
            total=len(steps),
            original=step,
            check=item.get("check_id"),
            same_steps=len(_variants(spec, required)),
        )
    return None


def _link(change, failed, required, results):
    """Bind a requested replay to two measured scenes, keeping their inputs and expectations."""
    reason = change.get("reason")
    if not isinstance(reason, str) or not reason.strip() or "assertion" in change:
        raise ValueError("请单独说明两次操作为何连续。沿用原步骤和断言复测。")
    key = change.get("continue_from")
    records = list(results or [])
    current = next((r for r in reversed(records) if failed == [r.get("spec")]), {})
    previous = next((r for r in reversed(records) if r.get("check_id") == key), {})
    if not (
        key and previous and current.get("workspace_previous") == key
        and current.get("status") == "failed" and previous.get("status") == "passed"
        and current.get("commit_sha") and previous.get("commit_sha") == current["commit_sha"]
        and previous.get("batch") == current.get("batch")
        and all(r.get("workspace_mode") == "isolated" and r.get("tool") == "workbench"
                and r.get("spec") in required and r["spec"].get("kind") == "browser"
                and not r["spec"].get("produces") for r in (previous, current))
    ):
        raise ValueError("请核对本批独立场景的前一条实测编号，或直接提供要连续验证的完整检查。")
    pair = [previous["spec"], current["spec"]]
    original = replaced(required, pair)
    order = list(dict.fromkeys(digest(normalized(s)) for s in original))
    if len(order) != 2 or order != [digest(normalized(s)) for s in pair]:
        raise ValueError("原检查清单中的顺序不同，请直接给出完整的连续场景。")
    # The label is a batch-local key, never a path or an address of an old workspace.
    group = "linked:" + digest(key, current["check_id"])[:16]
    amended = {}
    return {digest(s): amended.setdefault(digest(normalized(s)), dict(s, workspace=group)) for s in original}


def revise(change, failed, required, target, results=()):
    """Return a replacement map, never mutate the original evidence or unrelated assertions."""
    if isinstance(change, dict) and "continue_from" in change:
        return _link(change, failed, required, results)
    if not isinstance(change, dict) or "assertion" not in change:
        return {}
    edit = change["assertion"]
    if not isinstance(change.get("reason"), str) or not change["reason"].strip():
        raise ValueError("请说明修改断言的依据和如何保留原需求。")
    if (
        not target
        or not isinstance(edit, dict)
        or type(edit.get("step")) is not int
        or edit["step"] != target["step"]
        or len(failed) != 1
        or failed[0] not in required
    ):
        raise ValueError("这次实测与指定位置不一致，请核对 failed_assertion 或提交完整检查。")
    old = target["original"]
    if edit.keys() - {"step", "selector", "value", "include_variants", "action"} or (
        edit.get("action", old["action"]) != old["action"]
        or type(edit.get("include_variants", False)) is not bool
    ):
        raise ValueError("短写只调整原断言的定位或预期。其他变更请直接给出完整检查。")
    patch = {k: edit[k] for k in ("selector", "value") if k in edit}
    if any(not isinstance(v, str) or not v.strip() for v in patch.values()) or (
        "value" in patch and old["action"] not in ("contains", "value")
    ):
        raise ValueError("请给出有效的新定位或预期。保留原动作和其他步骤。")
    new = {**old, **patch}
    if new == old:
        raise ValueError("断言没有变化。请核对页面或提供新的修复。")
    selected = _variants(failed[0], required) if edit.get("include_variants") else failed
    corrected, amended = {}, {}
    for spec in replaced(required, selected):
        steps = list(spec["steps"])
        pos = target["step"] - 1
        if steps[pos] != old:
            raise ValueError("验收场景已变化，请查看当前检查。")
        steps[pos] = new
        corrected[digest(spec)] = amended.setdefault(digest(normalized(spec)), dict(spec, steps=steps))
    return corrected
