"""Explicit, local edits to inherited checks. Re-run the amended checks on their original inputs."""

from .protocol import digest
from .runner import DEFAULT_CHECK_TIMEOUT, output_literals

OUTPUT_GUIDE = """
旧预期过期可在首次验收前改一处。考虑漏做关键操作、漏测甚至零用例仍返回成功的反例。若输出无法区分，先补能拦截漏项的实测，别只改数字或查成功字样。
"test_change":{"reason":"替代依据及能拦住的反例","replace_expect":{"from":"原完整预期","to":"新行为证据"}}。有重名可加原 argv，其他检查保留。"""

GUIDE = """
当前分支可直接调整继承的验收声明，原开发分支未必含后来的实现。先对照需求、源码和页面实测。
浏览器场景可按步骤修改，序号从 1 开始。failed_assertion.step 说明在哪一步发现问题。
如果是之前点错了对象，可指定实际需要修改的较早一步，只给 step 和 selector，保留输入和后面的断言。
如果确实是失败断言过期，可以修改该步的定位或预期，
例如 {"summary":"保留其他步骤","test_change":{"reason":"改动依据和等效性","assertion":{"step":3,"selector":"新定位","value":"新预期"}}}。
这会重新执行完整场景，无需抄写 checks。选取记录时请核对身份，列表顺序可能改变。如确认相同操作的不同启动命令都需同一修改，可在 assertion 中加 "include_variants":true。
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


RELATED_GUIDE = """
test_change 默认只替换刚失败项。还要替换关联旧项时，查 regression，回复单个对象 {"test_change":{"reason":"依据和等效覆盖","also_replace":["16位清单编号"]},"checks":[...]}。用 change_id 或 setup_id，勿用执行回执号。替换准备项须同时给出新准备或产物及实测，保留原行为并独立复核。"""


def change_key(spec):
    """Identify the entire declaration, not a command prefix or its position."""
    return digest(normalized(spec))[:16]


def change_choices(required, failed):
    """Decorate the read-only prompt. The scheduler keeps the unmodified inputs."""
    if not failed or len(required) < 2:
        return required
    current = {change_key(spec) for spec in failed}
    choices = []
    for spec in required:
        key = change_key(spec)
        if key not in current:
            if spec.get("kind") == "setup":
                spec = dict(spec, setup_id=key)
            elif spec.get("kind") in ("entry", "test", "browser"):
                spec = dict(spec, change_id=key)
        choices.append(spec)
    return choices


def change_targets(change, required, failed, checks, corrected):
    """Resolve explicit companion edits before retiring anything. Never infer equivalence."""
    # Freeform explanations (including lists) are supported. An attempt to
    # identify rows, however, must never be mistaken for explanation alone.
    rows = change if isinstance(change, list) else [change]
    if any(isinstance(row, dict) and (
        {"change_id", "change_ids", "setup_id"} & row.keys()
        or (isinstance(change, list) and "also_replace" in row)
    ) for row in rows):
        raise ValueError("没有替换任何检查。请将编号写入一个 test_change 对象的 also_replace 数组，"
                         "用 regression 的 change_id 或 setup_id，不能用执行回执号。")
    if not isinstance(change, dict) or change.get("also_replace") in (None, []):
        return failed
    keys = change["also_replace"]
    if not failed or corrected or not isinstance(keys, list) or not all(
            isinstance(k, str) and len(k) == 16 for k in keys):
        raise ValueError("also_replace 仅用于本次失败的整项替换。请列出 regression 中要一起更新的 change_id。")
    if not isinstance(change.get("reason"), str) or not change["reason"].strip() or not any(
            c.get("kind") in ("entry", "test", "browser") for c in checks):
        raise ValueError("一并修改旧检查时，请说明共同原因、等效覆盖并给出可运行的替代检查。")
    selected = list(failed)
    known = {change_key(s) for s in selected}
    for key in dict.fromkeys(keys):
        if key in known:
            continue
        matches = [s for s in required if s.get("kind") in ("entry", "test", "browser", "setup")
                   and change_key(s) == key]
        if len({digest(normalized(s)) for s in matches}) != 1:
            raise ValueError("未能唯一定位要一并修订的旧检查，清单已保留。请核对本次 regression 的 change_id。")
        if matches[0]["kind"] == "setup" and not any(
                c.get("kind") == "setup" or (c.get("kind") == "test" and c.get("produces")) for c in checks):
            raise ValueError("替换准备步骤时还要提供新的 setup 或有明确产物的构建。原清单已保留。")
        selected.append(matches[0])
    return selected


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
        if not isinstance(step, dict):
            return None
        details = dict(original=step)
        if step.get("action") not in ("contains", "value", "visible", "hidden"):
            # A measured locator failure is actionable too. Do not repeat form inputs in a hint.
            if type(browser.get("matches_on_failure")) is not int or not step.get("selector"):
                return None
            details = dict(original={k: step.get(k) for k in ("action", "selector")}, selector_only=True)
        return dict(
            step=n + 1,
            total=len(steps),
            **details,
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


def expand_replacement(answer, failed, results):
    """Accept a full check attached to its explanation, using the normal execution path."""
    change = answer.get("test_change")
    if (not isinstance(change, dict) or "replacement" not in change or "replace_expect" in change
            or "assertion" in change or "continue_from" in change):
        return answer
    replacement, reason = change["replacement"], change.get("reason")
    checks = replacement if isinstance(replacement, list) else [replacement]
    if not checks or not all(isinstance(item, dict) for item in checks):
        return answer  # A prose replacement is not a command.
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("请说明为何要替换检查，以及如何保留原要求。")
    key = change.get("check_id")
    if key:
        current = next((r for r in reversed(results or []) if failed == [r.get("spec")]), {})
        if current.get("check_id") != key or current.get("status") != "failed":
            raise ValueError("替代检查的编号与本次失败不符，请核对当前实测记录。")
    update = (dict(reason=reason.strip(), also_replace=change["also_replace"])
              if "also_replace" in change else reason.strip())
    return dict(answer, checks=checks, test_change=update)


def _clean(change, failed, required, results):
    """Change only where a measured independent check starts, never its assertions."""
    reason = change.get("reason")
    current = next((item for item in reversed(results or []) if failed == [item.get("spec")]), {})
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("请说明为何要从提交重新验证，以及原场景为何不依赖本批生成的文件。")
    if (
        len(failed) != 1 or failed[0] not in required or failed[0].get("produces")
        or failed[0].get("kind") not in ("browser", "test", "entry")
        or failed[0].get("workspace", "isolated") != "isolated"
        or current.get("status") != "failed" or current.get("workspace_mode") != "isolated"
        or current.get("tool") != "workbench" or not current.get("commit_sha")
        or not current.get("check_id") or change.get("check_id", current["check_id"]) != current["check_id"]
        or "assertion" in change or "continue_from" in change
    ):
        raise ValueError("只可对当前失败的独立检查原样复测。修改步骤或连续操作时，请说明并提供完整的替代检查。")
    amended = {}
    return {digest(s): amended.setdefault(digest(normalized(s)), dict(s, workspace="clean"))
            for s in replaced(required, failed)}


def _output_edit(change, required):
    """Keep the original command and all other literals. Never infer a replacement from prose."""
    edit = change["replace_expect"]
    if (not isinstance(edit, dict) or not isinstance(change.get("reason"), str)
            or not change["reason"].strip()
            or any(k in change for k in ("assertion", "failed_assertion", "continue_from", "workspace",
                                         "replacement", "check_id"))):
        raise ValueError("请单独说明该输出预期过期的依据和如何保留原要求。")
    old, new = edit.get("from"), edit.get("to")
    if not all(isinstance(s, str) and s.strip() for s in (old, new)):
        raise ValueError("replace_expect 的 from 和 to 需要提供原预期和新预期的完整文字。")
    matches = {}
    for spec in required:
        if spec.get("kind") not in ("test", "entry") or ("argv" in edit and edit["argv"] != spec.get("argv")):
            continue
        expected = output_literals(spec.get("expect"))
        if old in expected:
            matches.setdefault(digest(normalized(spec)), spec)
    if len(matches) != 1:
        raise ValueError("未能唯一定位旧输出预期，请在 regression 核对原文及 argv。也可保留原检查并补充实测。")
    original, = matches.values()
    literals = output_literals(original["expect"])
    if new in literals:
        raise ValueError("新预期已经存在，请保留其他断言，提供能验证替代行为的预期。")
    updated = [new if value == old else value for value in literals]
    amended = dict(original, expect=new if isinstance(original["expect"], str) else updated)
    return {digest(s): amended for s in replaced(required, [original])}


def revise(change, failed, required, target, results=()):
    """Return a replacement map, never mutate the original evidence or unrelated assertions."""
    if isinstance(change, dict) and "replace_expect" in change:
        return _output_edit(change, required)
    # Agents sometimes echo the heading used in the diagnosis for the edit.
    # Keep the browser scenario alongside any supplementary command checks.
    if isinstance(change, dict) and "failed_assertion" in change:
        edit = change["failed_assertion"]
        if "assertion" in change and change["assertion"] != edit:
            raise ValueError("同一次回复对断言提出了不同修改。请说明采用哪一项预期。")
        change = dict(change, assertion=edit)
    if isinstance(change, dict) and change.get("workspace") == "clean":
        return _clean(change, failed, required, results)
    if isinstance(change, dict) and "continue_from" in change:
        return _link(change, failed, required, results)
    if not isinstance(change, dict) or "assertion" not in change:
        return {}
    edit = change["assertion"]
    if not isinstance(change.get("reason"), str) or not change["reason"].strip():
        raise ValueError("请说明修改断言的依据和如何保留原需求。")
    if (
        not target
        or (change.get("check_id") and change["check_id"] != target.get("check"))
        or not isinstance(edit, dict)
        or type(edit.get("step")) is not int
        or not 1 <= edit["step"] <= target["step"]
        or len(failed) != 1
        or failed[0] not in required
    ):
        raise ValueError("这次实测与指定位置不一致，请核对 failed_assertion 或提交完整检查。")
    steps = failed[0]["steps"]
    observed = target["step"] - 1
    pos = edit["step"] - 1
    if observed >= len(steps) or any(steps[observed].get(k) != v for k, v in target["original"].items()):
        raise ValueError("验收场景已变化，请查看当前检查。")
    old = steps[pos]
    # A later assertion can be the first symptom of an earlier targeting error.
    # Let the agent name that step. Never infer a click, input or expected result.
    if pos != observed or target.get("selector_only"):
        if "value" in edit or not old.get("selector") or "selector" not in edit:
            raise ValueError("如需修正操作目标，请只给该步的 step 和 selector。其他变更请提供完整检查。")
    if edit.keys() - {"step", "selector", "value", "include_variants", "action"} or (
        edit.get("action", old["action"]) != old["action"]
        or type(edit.get("include_variants", False)) is not bool
    ):
        raise ValueError("短写只调整定位或失败断言的预期。其他变更请直接给出完整检查。")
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
        if steps[pos] != old:
            raise ValueError("验收场景已变化，请查看当前检查。")
        steps[pos] = new
        corrected[digest(spec)] = amended.setdefault(digest(normalized(spec)), dict(spec, steps=steps))
    return corrected
