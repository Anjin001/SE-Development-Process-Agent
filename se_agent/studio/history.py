"""Explain recorded failures. Reading history never evaluates a project or changes its state."""

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import PurePosixPath

from ..outcome.assertions import focus, normalized
from ..outcome.board import parked_attempts
from ..outcome.protocol import digest, redact
from ..outcome.runtime_notes import failure_hint, locator_hint, missing_module, spawn_denial
from .activity import describe
from .usage import provider_name


def _compact(value, limit=780):
    return str(redact(value or "")).strip()[:limit]


def _cmd(spec):
    argv = spec.get("argv")
    if isinstance(argv, list):
        return _compact(" ".join(map(str, argv)), 190)
    return ""


def _missing_element(spec, detail):
    """Explain an observed locator miss without deciding whether the test or UI is wrong."""
    if "element(s) not found" not in detail:
        return None
    locator = re.search(r"""waiting for locator\((['"])([^\n]{1,512}?)\1\)""", detail)
    if not locator:
        return None
    selector = locator[2]
    steps = spec.get("steps")
    goals = {
        _compact(step["value"], 100)
        for step in (steps if isinstance(steps, list) else [])
        if isinstance(step, dict)
        and step.get("selector") == selector
        and step.get("action") == "contains"
        and isinstance(step.get("value"), str)
        and step["value"]
    }
    expected = "找到 " + _compact(selector, 100)
    if len(goals) == 1:
        expected += " 并看到“" + next(iter(goals)) + "”"
    snapshot = detail.partition("Aria snapshot:")[2]
    headings = re.findall(r'^\s*-\s+heading "([^"\n]+)"', snapshot, re.M)
    observed = "检查时未找到该元素"
    if headings:
        observed += "。当时页面的标题有“" + "”、“".join(_compact(h, 52) for h in headings[:3]) + "”"
    return dict(
        title="测试在页面上找不到指定元素",
        impact="这一步未能核对预期内容。需确认产品页面或测试定位方式是否发生了变化。",
        expected=expected,
        actual=observed,
        advice="核对当时的页面和目标功能。如果页面已经改版，请按原需求验证实际功能并补测，不能只删掉旧断言。",
    )


def _observed_text(text, expected):
    """Choose the uniquely corresponding line in a multi-line assertion, never a locator log."""
    body = re.split(r"(?m)^(?:Call log|Aria snapshot):", text, maxsplit=1)[0]
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    if not lines:
        return "未记录可见文字"
    if len(lines) > 1 and re.search(r"\d", expected) and re.search(r"[^\W\d_]", expected):
        def shape(line):
            return re.sub(r"\d+", "#", "".join(line.split()))

        target = shape(expected)
        candidates = [line for line in lines if shape(line) == target]
        if len(candidates) == 1:
            return _compact(candidates[0], 130)
        # Adjacent UI elements may be concatenated in a browser's text dump.
        # Only quote a unique labelled value verbatim, excluding the call log.
        parts = re.split(r"(\d+)", expected)
        if len(parts) == 3 and len((parts[0] + parts[2]).strip()) > 1:
            pattern = re.escape(parts[0]) + r"(?<!\d)\d+(?!\d)" + re.escape(parts[2])
            found = re.findall(pattern, body)
            if len(found) == 1:
                return _compact(found[0], 130)
    return _compact(lines[0], 130)


def explain(check, detail):
    """Short labels derived from the recorded execution stage, expected value and actual value."""
    detail = str(detail or "").strip()
    status = check.get("exit_code")
    spec = check.get("spec") or {}
    kind = check.get("failure_stage")
    pair = check.get("concurrent")
    if isinstance(pair, dict) and isinstance(pair.get("peer"), dict):
        peer = pair["peer"]
        if check.get("execution") == "not_started" or peer.get("execution") == "not_started":
            return dict(title="两条命令没有一起启动", impact="有一项没能启动，并发行为还没测到。",
                        advice="先查看两份日志，核对命令和运行环境。")
        if not pair.get("observed_at"):
            return dict(title="没能确认两个程序同时运行",
                        impact="分开运行的结果不能说明它们同时使用时会发生什么。",
                        advice="核对两边的启动时机和退出原因，可让双方互相确认就绪后再检查。")
        return dict(title="两个进程曾同时运行，至少一项检查未通过",
                    impact="进程时间有交集，业务交互仍未确认。",
                    advice="逐项查看两份日志和预期结果，排查最先失败的操作。")
    actual = re.search(r"^Actual value:", detail, re.M)
    expected = re.search(r"^Locator expected to (?:contain|have) text (.+)$", detail, re.M)
    if advice := locator_hint(check.get("browser")):
        trace = check["browser"]
        done = trace.get("steps_done")
        stage = f"第 {done + 1} 步" if type(done) is int and done >= 0 else "操作"
        return dict(
            title="同一定位条件找到了多个页面元素",
            impact="这一步未能确认目标。先核对操作对象，再判断产品功能是否有问题。",
            expected="唯一的目标元素",
            actual=f"{stage}失败后匹配到 {trace['matches_on_failure']} 个元素",
            advice=advice,
        )
    if (spec.get("argv") == [] and status is None and kind == "command") or "命令请传非空参数数组" in detail:
        return dict(
            title="测试没能启动，工作台收到了一条空命令",
            impact="这项检查没有运行，无法据此判断产品功能是否正常。",
            expected="提供可执行的测试命令",
            actual="没有提供命令或参数",
            advice="核对这项检查原本要验证的功能。补上等效命令并实际运行，保留原来的验收要求。",
        )
    if spec.get("network") == "offline" and check.get("execution") == "not_started":
        return dict(
            title="离线检查未能启动",
            impact="本次未在断网环境中验证应用。",
            expected="在无网络能力的临时容器内启动项目命令",
            actual=_compact(detail, 130),
            advice="核对命令声明、容器权限和运行时文件。保留原验收项，不要断开主机网络。",
        )
    if spec.get("desktop") == "isolated" and check.get("execution") == "not_started":
        return dict(
            title="独立测试桌面未能启动",
            impact="这次没有运行项目命令，窗口和操作结果仍待验证。",
            expected="在独立后台桌面运行界面检查",
            actual=_compact(detail, 130),
            advice="核对命令和 Windows 登录会话是否支持独立桌面与作业限制。保留原验收项，环境可用后再测。",
        )
    if kind == "declaration":
        return dict(
            title="检查命令需要调整，程序还没启动",
            impact="工作台在启动前退回了命令。尚无这项功能的测试结果。",
            expected="能在独立副本里运行的工具名或项目相对路径",
            actual=_compact(detail, 180),
            advice="由当前节点修正启动方式，保留原断言后复测。若环境确实缺少工具，再请主理人协调可用方案。",
        )
    if check.get("status") == "blocked" and kind == "environment":
        command = _cmd(spec) or _cmd(dict(argv=check.get("command")))
        if detail.startswith("找不到指定工具"):
            return dict(
                title="找不到指定的启动命令",
                impact="这次还没开始检查产品，工作台没有找到要运行的程序或脚本。",
                expected=command or "启动项目命令",
                actual=_compact(detail, 130),
                advice="先看分支文件，确认脚本已保存到当前版本。项目内可用 ./ 加相对路径启动。若是外部工具，请在执行器设置里核对环境。",
            )
        return dict(
            title="运行环境缺少执行条件",
            impact="这项检查未能完成，暂时无法判断目标功能。",
            expected=command or "完成环境准备并执行检查",
            actual=_compact(detail[-180:]),
            advice="对照原始记录确认程序、依赖和路径，补齐项目环境后复测。",
        )
    denied = spawn_denial(detail)
    if denied:
        return dict(
            title="测试脚本启动子进程时被拒绝",
            impact="脚本已运行，其中一条命令未能启动。需要单独验证这一步。",
            expected=_compact(denied[1], 120) or "允许子进程正常启动",
            actual=_compact(denied[0], 180),
            advice=failure_hint(detail),
        )
    if kind == "browser" or check.get("kind") == "browser":
        missing_element = _missing_element(spec, detail)
        if missing_element:
            return missing_element
    if expected and actual:
        goal = _compact(expected[1], 130).strip("'\"")
        return dict(
            title="页面显示的文字与测试预期不同",
            distinguish_actual=True,
            impact="浏览器已打开页面，核对文字时没有通过。",
            expected=goal,
            actual=_observed_text(detail[actual.end():], goal),
            advice="对照需求核对页面文字，再用独立的测试数据复现，排查前一次操作是否改变了数据。",
        )
    if kind == "expectation" or status == 0 and "输出未包含预期内容" in detail:
        marker = detail.partition("输出未包含预期内容")
        required = spec.get("expect")
        if (
            status == 0
            and marker[1]
            and isinstance(required, list)
            and required
            and all(isinstance(s, str) and s and s in marker[0] for s in required)
        ):
            return dict(
                title="输出里能看到全部预期文字，但当时核对未通过",
                impact="命令已正常退出，记录里的文字与当时的判定有冲突。需要复核检查方式。",
                expected=_compact("、".join(required), 180),
                actual=_compact(marker[0].strip()[-180:], 180),
                advice="逐项核对原始输出和断言，保留全部预期项，在同一份代码上重新实测。",
            )
        wanted = marker[2].strip() or required or "包含预期内容"
        return dict(
            title="程序运行结束，输出与测试要求没有匹配",
            impact="程序正常退出，工作台按文字核对结果时未通过。"
            if status == 0
            else "需要核对实际输出和断言。",
            expected=_compact(wanted, 140),
            actual=_compact(marker[0].strip()[-140:], 140) or "没有收到可核对的输出",
            advice="核对真实结果与原需求，检查空格、换行和输出格式。修正有误的断言后重测，不降低标准。",
        )
    missing = missing_module(detail)
    if missing and status not in (0, None):
        name = PurePosixPath(missing.replace("\\", "/")).name
        return dict(
            title="运行时找不到所需模块",
            impact="执行命令时无法加载 " + _compact(name, 120) + "，这次结果不能验证目标行为。",
            advice=check.get("hint") or "确认模块在测试副本中可用，检查文件是否已纳入提交、路径是否正确，或补齐项目依赖再重试。",
        )
    if kind == "browser" or check.get("kind") == "browser":
        return dict(
            title="浏览器操作或页面检查未完成",
            impact=_compact(detail[-240:]),
            advice="查看失败步骤和截图，确认页面是否加载完成、目标元素是否存在，再复验该步骤。",
        )
    if kind == "artifact":
        return dict(
            title="没有得到符合要求的交付文件",
            impact=_compact(detail[-180:]),
            advice="核对生成命令、文件路径和实际内容，再验证交付物能否正常打开。",
        )
    if kind == "environment" or check.get("category") == "environment":
        return dict(
            title="运行环境缺少执行条件",
            impact=_compact(detail[-180:]),
            advice="在项目内检查缺失的依赖或程序，完成配置后再运行该项检查。",
        )
    if check.get("category") == "quota":
        return dict(
            title="执行器的可用额度不足",
            impact="这次调用没有继续。已有分支仍保留。",
            advice="核对账户额度，恢复后从检查点继续，或按已授权的备用执行器设置切换。",
        )
    if "Session authentication changed" in detail:
        return dict(
            title="执行器登录状态发生变化",
            impact="这次调用中断，需要用有效登录继续。",
            advice="确认当前账户能调用执行器，从已保存的分支继续。无需重做已完成节点。",
        )
    if "超时" in detail or "timed out" in detail.lower():
        return dict(
            title="执行器长时间没有返回结果",
            impact="此次调用超时，工作台没有拿到完整回复。",
            advice="检查分支中已落盘的改动，先验证已有成果，再从未完成的步骤继续。",
        )
    if "result 事件" in detail:
        return dict(
            title="执行器退出时没有交回完整结果",
            impact="工作台没有收到最终回复，无法确认这一轮已完成。",
            advice="检查登录状态、命令行版本和执行日志。从原分支核对已有改动后继续。",
        )
    assertion = re.search(r"^(\w*(?:Error|Exception))(:\s*[^\n]+)?$", detail, re.M)
    label = (
        "检查结果与预期不符"
        if assertion and assertion[1] == "AssertionError"
        else ("测试命令执行失败" if status is not None else "当前步骤未完成")
    )
    return dict(
        title=label,
        impact=_compact(assertion[0] if assertion else detail[-220:]),
        advice="先对照需求、代码和这次实际结果确认原因，只修复受影响的部分并重测。",
    )


def _result_context(store, run, node):
    with store._lock:
        states = dict(store.db.execute("SELECT task_id,state FROM run_tasks WHERE run_id=?", (run,)))
        rows = store.db.execute(
            """SELECT seq,task,attempt,kind,created,body FROM outcome_journal
             WHERE run=? AND (kind IN ('verified','test_change','repair_seed') OR ((? IS NULL OR task=?) AND
             (kind IN ('diagnosis','blocked','failed','problem','checkout','check_plan')
               OR (kind IN ('check','manual') AND json_extract(body,'$.status') IN ('failed','blocked')))))
             ORDER BY seq""",
            (run, node, node),
        ).fetchall()
        counts = {
            a: dict(total=n, passed=k)
            for a, n, k in store.db.execute(
                # Multiple fixes can share an attempt. Show the final batch on the
                # proof, while retaining every prior failure in the incident list.
                """WITH batches AS (
                  SELECT attempt, max(seq) AS start FROM outcome_journal
                  WHERE run=? AND kind='check_plan' GROUP BY attempt
                )
                SELECT j.attempt, count(*), sum(json_extract(j.body,'$.status')='passed')
                FROM outcome_journal j LEFT JOIN batches b ON j.attempt=b.attempt
                WHERE j.run=? AND j.kind='check' AND j.seq>coalesce(b.start,0) GROUP BY j.attempt""",
                (run, run),
            )
        }
        events = store.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'"
        ).fetchone()
        parked = parked_attempts(store.db, run) if events else set()
    return states, rows, counts, parked


def _symptom(info):
    return (
        info["title"],
        info.get("expected", info.get("impact")),
        info.get("actual") if info.get("distinguish_actual") else "",
    )


def _cases(group, *, separate=False):
    """One attempt can contain several independent symptoms and several subtask targets."""
    if not group["checks"]:
        yield group
        return
    failures = {}
    for check in reversed(group["checks"]):
        key = check["seq"] if separate else (check["category"], tuple(check["step"]), _symptom(check["context"]))
        failures.setdefault(key, []).append(check)
    for i, checks in enumerate(failures.values()):
        head = checks[0]
        item = dict(
            group, checks=checks, context=head["context"], category=head["category"], reason=head["detail"]
        )
        if i:
            # Keep the attempt's final diagnosis only with the last issue.
            item.update(seq=head["seq"], created=head["created"], analysis="")
            item.pop("block", None)
        yield item


def _assertion_updates(previous, replacement):
    """Describe only an unambiguous one-assertion change with all inputs retained."""
    def identity(spec):
        return digest({k: v for k, v in spec.items() if k != "steps"})

    copies = {}
    for spec in replacement:
        if isinstance(spec, dict) and spec.get("kind") == "browser":
            copies.setdefault(identity(spec), []).append(spec.get("steps"))
    changed = {}
    for spec in previous:
        if not isinstance(spec, dict) or spec.get("kind") != "browser":
            continue
        before = spec.get("steps")
        candidates = copies.get(identity(spec), [])
        if len(candidates) != 1 or not isinstance(before, list):
            continue
        after = candidates[0]
        if not isinstance(after, list) or len(before) != len(after):
            continue
        delta = [n for n, (a, b) in enumerate(zip(before, after)) if a != b]
        if len(delta) != 1:
            continue
        n = delta[0]
        a, b = before[n], after[n]
        if not isinstance(a, dict) or not isinstance(b, dict):
            continue
        if a.get("action") not in {"contains", "visible", "hidden", "value"}:
            if a.get("selector") and b.get("selector") and dict(a, selector=b["selector"]) == b:
                # A locator may include a name or a form value. Keep the summary generic.
                changed[digest(spec)] = dict(step=n + 1, total=len(before), action="更换操作目标的定位，保留原输入和断言")
            continue
        if {k: v for k, v in a.items() if k not in ("selector", "value")} != {
            k: v for k, v in b.items() if k not in ("selector", "value")
        }:
            continue
        if a.get("value") != b.get("value") and b.get("action") in ("contains", "value"):
            phrase = "核对“" + _compact(b.get("value"), 90) + "”"
        elif b.get("selector"):
            phrase = "用 " + _compact(b["selector"], 90) + " 定位元素"
        else:
            continue
        changed[digest(spec)] = dict(step=n + 1, total=len(before), action=phrase)
    return changed


def task_issues(store, run, node=None, *, job_status=None, separate=False):
    if not run:
        return []
    states, rows, counts, parked = _result_context(store, run, node)
    groups, verified, latest, seeds, fixes = {}, {}, {}, {}, {}
    batches, signatures, plans, updates = {}, {}, {}, {}
    first_checks = {}
    for seq, task, attempt, kind, stamp, body in rows:
        x = json.loads(body)
        if attempt in parked:
            continue  # The attempt remains available in its own branch and transcript.
        if kind == "verified":
            verified[task] = dict(seq=seq, at=stamp, attempt=attempt, **counts.get(attempt, {}))
            continue
        if kind == "check_plan":
            batches[attempt] = batches.get(attempt, 0) + 1
            if type(x.get("planned")) is int and x["planned"] > 0:
                plans[attempt] = x["planned"]
            else:
                plans.pop(attempt, None)
            continue
        if kind == "checkout":
            latest[task] = attempt
            continue
        if kind == "repair_seed":
            seeds[attempt] = x.get("task")
            continue
        if kind == "test_change":
            changes = x.get("replacement") or []
            prior = x.get("previous") or []
            cmd = next((_cmd(s) for s in changes if isinstance(s, dict) and _cmd(s)), "")
            fix = dict(
                task=task,
                seq=seq,
                attempt=attempt,
                note=_compact(x.get("reason"), 400),
                command=cmd,
                empty=any(isinstance(s, dict) and s.get("argv") == [] for s in prior),
                explicit=x.get("explanation_source") == "test_change",
            )
            signatures[seq] = {digest(s) for s in prior if isinstance(s, dict)}
            updates[seq] = _assertion_updates(prior, changes)
            fixes.setdefault(seeds.get(attempt) or task, []).append(fix)
            continue
        if x.get("category") in ("suspended", "paused", "takeover", "cancelled"):
            continue
        group = groups.setdefault(
            (task, attempt),
            dict(
                task=task,
                attempt=attempt,
                scope="task",
                checks=[],
                reason="",
                analysis="",
                category="执行受阻",
            ),
        )
        group.update(seq=seq, created=stamp)
        if kind in ("check", "manual"):
            spec = x.get("spec") or {}
            cmd = _cmd(spec) or _cmd(dict(argv=x.get("command")))
            raw = _compact(x.get("detail") or x.get("error"), 20000)
            reason = raw[-780:]
            signatures[seq] = digest(spec)
            first = None
            if kind == "check" and spec:
                first = first_checks.setdefault((task, digest(normalized(spec))), seq)
            explanation = explain(x, raw)
            assertion = focus([spec], [spec], [x])
            group["checks"].append(
                dict(
                    seq=seq,
                    created=stamp,
                    category="检查未启动"
                    if x.get("failure_stage") == "declaration" or x.get("execution") == "not_started"
                    else "执行受阻"
                    if x.get("status") == "blocked"
                    else "实测失败"
                    if kind == "check"
                    else "手动命令失败",
                    command=cmd,
                    detail=reason,
                    step=x.get("subtask_ids") or [],
                    check_id=x.get("check_id"),
                    first_same_check=first,
                    position=[assertion["step"], assertion["total"]] if assertion else None,
                    batch=x.get("batch") or (batches.get(attempt) if kind == "check" else None),
                    carried_from=x.get("carried_from"),
                    empty=spec.get("argv") == [],
                    context=explanation,
                )
            )
        elif kind == "diagnosis":
            group["analysis"] = _compact(x.get("problem") or x.get("summary"))
        else:
            group["block"] = _compact(x.get("reason") or x.get("problem") or x.get("summary"))
            if not group["checks"]:
                group["category"] = {
                    "quota": "额度不足",
                    "context": "上下文过长",
                    "stalled": "修复未推进",
                    "execution": "执行中断",
                    "runtime": "执行中断",
                }.get(x.get("category"), "执行受阻")
                group["context"] = explain(x, group["block"])
    cases = [item for group in groups.values() for item in _cases(group, separate=separate)]
    for item in cases:
        key = item["task"]
        item["reason"] = item["reason"] or item["analysis"] or item.get("block") or "需查看当时的过程日志。"
        if "context" not in item:
            item["context"] = explain({}, item["reason"])
        proof = verified.get(key)
        if proof and proof["seq"] > item["seq"] and states.get(key) == "done":
            item.update(follow="节点已通过", verified=proof)
        elif latest.get(key) and latest[key] != item["attempt"]:
            item["follow"] = "已有后续尝试"
        elif states.get(key) == "running":
            item["follow"] = "节点执行中"
        else:
            item["follow"] = "待跟进"
        if states.get(key) == "running" and job_status == "running":
            active = latest.get(key)
            live = dict(attempt=active)
            if active in plans:
                live.update(batch=batches[active], planned=plans[active], **counts.get(active, dict(total=0, passed=0)))
            item["processing"] = live
        elif not item.get("verified") and job_status in {"paused", "pausing"}:
            item["paused"] = job_status
        # A later edit to an unrelated test is not the resolution of this incident.
        for fix in fixes.get(key, []):
            if fix["seq"] <= item["seq"] or (proof and fix["seq"] >= proof["seq"]):
                continue
            if any(
                signatures[check["seq"]] in signatures[fix["seq"]] or (fix["empty"] and check["empty"])
                for check in item["checks"]
            ):
                item["change"] = fix
                edit = updates[fix["seq"]].get(signatures[item["checks"][0]["seq"]])
                if edit:
                    item["adjustment"] = edit
                break
    return cases


def grouped(records, *, separate=False):
    """Combine identical symptoms by node and status, preserving links for every occurrence."""
    cards = {}
    for x in records:
        if "context" not in x:
            x["context"] = explain({}, x["reason"])
        info = x["context"]
        key = (
            x["seq"] if separate else None,
            x["scope"],
            x["task"],
            x["follow"],
            x["category"],
            _symptom(info),
            tuple(x["checks"][0]["step"]) if x["checks"] else (),
        )
        if key not in cards:
            cards[key] = dict(x, occurrences=[], failed_count=0)
        card = cards[key]
        card["failed_count"] += len(x["checks"])
        card["occurrences"].append(
            {
                k: x[k]
                for k in ("attempt", "created", "seq", "checks", "reason", "analysis", "block")
                if x.get(k)
            }
        )
    for card in cards.values():
        if card["failed_count"] > 1:
            methods = {c.get("first_same_check") for o in card["occurrences"] for c in o.get("checks", [])}
            if None not in methods:
                card["distinct_checks"] = len(methods)
    return list(cards.values())


def _time(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp()


def _last_tool(con, where, params, since):
    """A running invocation can spend minutes working between its prompt and reply."""
    row = con.execute(
        "SELECT node,stamp,json_extract(body,'$.message.content[0]'),json_extract(body,'$.item.type')"
        " FROM node_events WHERE "
        + where
        + " AND seq>? AND kind='cli' AND (json_extract(body,'$.message.content[0].type')='tool_use' "
        " OR (json_extract(body,'$.type') IN ('item.started','item.completed') "
        " AND json_extract(body,'$.item.type') IN ('command_execution','file_change','mcp_tool_call')))"
        " ORDER BY seq DESC LIMIT 1",
        (*params, since),
    ).fetchone()
    if not row:
        return None
    node, stamp, raw, item_type = row
    action = dict(name=item_type) if item_type else json.loads(raw)
    return dict(node=node, stamp=stamp, title=describe(action)[:54])


def summary(server, job, q):
    separate = q.get("layout") == "single"
    """Node activity and interrupt counts across the two distinct event sources."""
    provider = provider_name(q.get("provider") or job.get("outcome_provider"))
    node = q.get("node") or None
    run = job.get("run_id")
    result = {
        "issues": task_issues(server.steward.db, run, node, job_status=job.get("status"), separate=separate),
        "scopes": {},
    }
    path = server.usage_index.paths.get(provider)
    if path and path.is_file():
        con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=4)
        try:
            for scope, owner in (("task", run), ("workflow", job["id"])):
                if not owner:
                    continue
                where = "scope=? AND owner=? AND (? IS NULL OR node=?)"
                params = (scope, owner, node, node)
                clause = """ AND (kind IN ('prompt','human','failure')
                        OR (kind='cli' AND json_extract(body,'$.type')='result'))"""
                entries = con.execute(
                    "SELECT seq,node,kind,stamp,CASE WHEN kind='failure' OR "
                    "(kind='cli' AND json_extract(body,'$.is_error')) THEN body END FROM node_events WHERE "
                    + where
                    + clause
                    + " ORDER BY seq DESC",
                    params,
                ).fetchall()
                if entries:
                    result["scopes"][scope] = dict(count=len(entries), stamp=entries[0][3], seq=entries[0][0])
                action = _last_tool(con, where, params, entries[0][0] if entries else 0)
                if action:
                    result.setdefault("tools", {})[scope] = action
                completed = set()
                for seq, name, kind, stamp, failed in entries:
                    if failed:
                        body = json.loads(failed)
                        reason = body
                        if isinstance(body, dict):
                            reason = body.get("message") or body.get("result") or body.get("errors")
                        result["issues"].append(
                            dict(
                                scope=scope,
                                task=name,
                                category="调用中断",
                                seq=seq,
                                created=_time(stamp),
                                reason=_compact(reason) or "执行器未返回有效回复。",
                                checks=[],
                                follow="后续已有回复" if name in completed else "待跟进",
                            )
                        )
                    elif kind == "cli":
                        completed.add(name)
        finally:
            con.close()
    result["issues"].sort(key=lambda x: (x["created"], x["seq"]), reverse=True)
    result["issues"] = grouped(result["issues"], separate=separate)
    return redact(result)
