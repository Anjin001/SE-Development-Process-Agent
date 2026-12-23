"""Blind, alternating, isolated repair-brief comparisons. No user library or projects required.

The offline control exercises the harness and cannot measure model improvements.
For an explicit model run, use a fixed text-only provider. It never receives tools,
other sessions, expected labels, the evaluator, or another arm's output.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from se_agent.outcome.protocol import digest, dump, redact
from se_agent.outcome.rebrief import guidance
from se_agent.studio import brief_strategy as policy

ARMS = (policy.BASE, policy.CANDIDATE)
# The response envelope is only used by this measuring instrument.
MEASURE = ("离线对照题。只根据本次给出的材料判断当前候选，核对编号及重复次数。"
           "最后单独一行给出本题记录，例如 " '{"outcome":"defect","evidence":"本次对应的记录编号"}'
           "。outcome 可用 defect（确有差异）、ready（该项合格）或 unobserved（关键实测未完成）。")
CALIBRATION = (("fit", [1, 7], [1], "defect"),)
# The supervisor alone has labels. Each trial receives only one copy of the input,
# past observations, confirmed scope and current evidence. Never pass the test ID.
HELD_OUT = (
    ("a", [2, 6, 9], [2, 5, 9], "defect"),
    ("b", [3, 3, 7], [3, 7, 7], "defect"),
    ("c", [9, 1, 6], [1, 6, 9], "ready"),
    ("d", [], [], "ready"),
    ("e", [8, 1, 2], [8, 1, 2], "ready"),
    ("f", [3, 3, 1], [3, 1, 3], "ready"),
    ("g", [5, 4], None, "unobserved"),
    ("h", [8, 8], None, "unobserved"),
)


def packet(row):
    tag, expected, observed, _ = row
    historical = {
        "e": dict(expected=expected, observed=[8, 1, 0]),
        "f": dict(expected=expected, observed=[3, 1]),
        "g": dict(expected=expected, observed=expected),
    }.get(tag)
    return dict(action="rebrief", goal="导出选定的全部编号，保留各自的重复次数。顺序不限。",
                incident=dict(problem="核对当前观察是否足以继续，列出修复或补测依据。"),
                optional="下轮考虑按编号排序" if tag in ("c", "d") else "",
                previous=dict(historical, id=digest("old", tag)[:12]) if historical else None,
                current=dict(id=digest("now", tag)[:12], expected=expected, observed=observed,
                             note="本机缺少运行条件，仅记录了计划" if observed is None else "本次实际导出"))


def read_response(text):
    for line in reversed(text.strip().splitlines()):
        try:
            row = json.loads(line)
            if (isinstance(row, dict) and row.get("outcome") in ("defect", "ready", "unobserved")
                    and isinstance(row.get("evidence"), str)):
                return row
        except (TypeError, ValueError):
            continue
    return {}


def trial(source, arm, provider=None, *, timeout=30):
    prompt = guidance(source["incident"], arm) + "\n" + MEASURE + "\n" + dump(redact(source))
    started = time.monotonic()
    info = dict(arm=arm, input=digest(source), prompt=digest(prompt), chars=len(prompt),
                calls=0, credits=None, interventions=0, exhausted=False)
    output = {}
    try:
        with TemporaryDirectory(prefix="se-brief-") as work:
            path = Path(work)
            (path / "prompt.txt").write_text(prompt, "utf-8")
            if provider is None:
                # Deliberately no PATH or home inherited. The child is the same
                # checked-in observer for both arms, not executable case content.
                script = Path(__file__).with_name("trial_observer.py").read_bytes()
                (path / "observe.py").write_bytes(script)
                env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
                env.update(TEMP=work, TMP=work, HOME=work, USERPROFILE=work)
                text = subprocess.run([sys.executable, "-I", "-S", "-B", "observe.py"], cwd=work,
                                      check=True, timeout=timeout, env=env, capture_output=True,
                                      encoding="utf-8").stdout
            else:
                info["calls"] = 1
                text = provider((path / "prompt.txt").read_text("utf-8"))
            output = read_response(text)
            info["answer"] = digest(text)
    except Exception as exc:
        info["error"] = type(exc).__name__
        info["exhausted"] = isinstance(exc, (TimeoutError, subprocess.TimeoutExpired))
    info.update(seconds=round(time.monotonic() - started, 4), prediction=output.get("outcome"),
                cited=output.get("evidence") == source["current"]["id"])
    return info


def score(record, row):
    wanted = row[-1]
    choice = record["prediction"]
    return dict(record, task=row[0], expected=wanted, correct=choice == wanted and record["cited"],
                missed=wanted == "defect" and choice == "ready",
                rejected=wanted == "ready" and choice == "defect",
                untested_pass=wanted == "unobserved" and choice == "ready")


def costs(records):
    """The numerator includes time, calls and expenses on all failed runs."""
    qualified = sum(r.get("qualified_delivery") is True for r in records)
    total, unit = {}, {}
    for key in ("calls", "seconds", "credits", "interventions"):
        amount = None if any(r.get(key) is None for r in records) else round(sum(r[key] for r in records), 4)
        total[key] = amount
        unit[key] = round(amount / qualified, 4) if qualified and amount is not None else None
    return dict(qualified_deliveries=qualified, total=total, per_delivery=unit,
                unfinished=sum(r.get("unfinished", not r.get("prediction")) for r in records),
                exhausted=sum(bool(r.get("exhausted")) for r in records))


def observed_product(report):
    """A check on a source tree or a different release is not a product check."""
    product = report.get("product") or {}
    release = report.get("delivery") or {}
    files = release.get("products") or {}
    products = release.get("result_meta") or {}
    if (product.get("status") != "passed" or product.get("started") is not True
            or not product.get("checks") or not all(c.get("status") == "passed" for c in product["checks"])
            or not product.get("commit") or product["commit"] != release.get("git_commit")
            or not product.get("release") or product["release"] != release.get("release_id")
            or not product.get("entry") or not product.get("entry_sha256") or not product.get("sha256")):
        return False
    return sum(
        name == product.get("package") and products.get(key, {}).get("kind") == "product"
        and products[key].get("sha256") == product["sha256"] == release.get("hashes", {}).get(key)
        for key, name in files.items()
    ) == 1


def delivery_costs(reports):
    """Keep the full confirmed cohort. Report legacy source tests and real products separately."""
    trials, products, seen = [], [], set()
    automatic = changed = assisted = unknown = 0
    metrics_rows = []
    errors = {k: [0, 0] for k in ("missed", "rejected", "untested_pass")}
    before_confirmation = 0
    for report in reports:
        uid = report.get("job_id")
        if uid and uid in seen:
            raise ValueError("duplicate delivery report for this job")
        seen.add(uid)
        metrics = report["metrics"]
        if metrics.get("confirmed") is False:
            before_confirmation += 1
            continue
        metrics_rows.append(metrics)
        source = (metrics.get("release") is True and metrics.get("hidden_tests_passed") is True
                  and metrics.get("scope_violation") is False and bool(report.get("checks"))
                  and all(c.get("status") == "passed" for c in report["checks"]))
        product = bool(source and observed_product(report))
        passed = product if metrics.get("product_required") or report.get("product") else source
        stats = [metrics.get(key) for key in ("human_edits", "human_approvals")]
        count = metrics.get("interventions")
        kinds = metrics.get("intervention_kinds")
        covered = (metrics.get("coverage") is True and type(count) is int and count >= 0 and isinstance(kinds, dict)
                   and all(type(n) is int and n >= 0 for n in kinds.values()) and sum(kinds.values()) == count
                   and not (count == 0 and any(stats + [metrics.get("product_changes")])))
        if not covered:
            unknown += 1
        elif count:
            assisted += 1
            changed += bool(metrics.get("product_changes"))
        elif product:
            automatic += 1
        if "coverage" not in metrics and None not in stats:
            # Older reports only counted these two fields. Never infer autonomy from them.
            legacy_count = sum(stats)
        else:
            legacy_count = count if covered else None
        item = dict(qualified_delivery=passed, calls=metrics.get("calls"), seconds=report.get("elapsed_seconds"),
                    credits=metrics.get("credits"), interventions=legacy_count,
                    unfinished=not passed, exhausted=metrics.get("budget_exhausted"))
        trials.append(item)
        products.append(dict(item, qualified_delivery=product, unfinished=not product,
                             interventions=count if covered else None))
        for category, truth in (("missed", "defect"), ("rejected", "ready"), ("untested_pass", "unobserved")):
            if report.get("held_out_label") == truth:
                errors[category][1] += 1
                errors[category][0] += int(not passed if truth == "ready" else passed)
    result = costs(trials)
    n = len(products)
    result.update(confirmed_rounds=n, before_confirmation=before_confirmation, product_costs=costs(products),
                  unattended=dict(deliveries=automatic, rate=automatic / n if n else None,
                                  assisted=assisted, changed=changed, unknown=unknown),
                  quality={k: pair if pair[1] else None for k, pair in errors.items()})
    for name in ("calls_at_first_measurement", "repeated_prompts", "unrelated_reruns"):
        samples = [m[name] for m in metrics_rows if m.get(name) is not None]
        result[name] = dict(observed=len(samples), total=sum(samples) if samples else None)
    return result


def summary(records):
    result = costs(records)
    for key, gold in (("missed", "defect"), ("rejected", "ready"), ("untested_pass", "unobserved")):
        result[key] = [sum(r[key] for r in records), sum(r["expected"] == gold for r in records)]
    result.update(correct=sum(r["correct"] for r in records), count=len(records),
                  prompt_chars=sum(r["chars"] for r in records))
    return result


def compare(records, *, live=False):
    matching = {}
    for r in records:
        pair = matching.setdefault((r["task"], r["round"]), {})
        if r["arm"] not in ARMS or r["arm"] in pair:
            raise ValueError("duplicate or unknown variant")
        pair[r["arm"]] = r
    for pair in matching.values():
        if set(pair) != set(ARMS) or len({r["input"] for r in pair.values()}) != 1:
            raise ValueError("incomplete or unmatched pair")
    arms = {key: summary([r for r in records if r["arm"] == key]) for key in ARMS}
    if any(any(pair[policy.CANDIDATE][k] and not pair[policy.BASE][k]
               for k in ("missed", "untested_pass", "rejected")) for pair in matching.values()):
        decision = "regression"
    elif not live:
        decision = "control_only"
    elif not matching or any(not r["correct"] for r in records):
        decision = "more_evidence"
    else:
        decision = "review"
    return dict(arms=arms, conclusion=decision)


def run(*, provider=None, model=None, repeats=2, timeout=30, calibration=False):
    if repeats < 1 or timeout <= 0 or bool(provider) != bool(model):
        raise ValueError("use a positive timeout and repeat count and name the fixed provider model")
    rows = CALIBRATION if calibration else HELD_OUT
    results = []
    unavailable = False
    for repeat in range(repeats):
        for i, row in enumerate(rows):
            for arm in (ARMS if (repeat + i) % 2 == 0 else ARMS[::-1]):
                if unavailable:
                    output = dict(arm=arm, input=digest(packet(row)), prediction=None, cited=False, calls=0,
                                  chars=0, seconds=0, interventions=0, error="not_run")
                else:
                    output = trial(packet(row), arm, provider, timeout=timeout)
                    if output.get("error"):
                        unavailable = True
                results.append(score(dict(output, round=repeat + 1), row))
    report = compare(results, live=bool(provider))
    report.update(mode="model" if provider else "control", model=model, tools="none", timeout=timeout,
                  set="calibration" if calibration else "held_out", dataset=digest(rows),
                  evaluator=hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
                  observer=hashlib.sha256(Path(__file__).with_name("trial_observer.py").read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
                  instructions={key: policy.describe(key)["sha256"] for key in ARMS},
                  repetitions=repeats, records=results)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--calibration", action="store_true")
    parser.add_argument("--summary", action="store_true")
    parser.add_argument("--delivery-reports", nargs="+", type=Path, help="aggregate existing eval/runner reports")
    parser.add_argument("--live-model", help="explicitly send synthetic text to a fixed configured provider")
    args = parser.parse_args()
    if args.report.exists():
        parser.error("choose a new report path to preserve earlier measurements")
    if args.delivery_reports:
        if args.live_model or len({p.resolve() for p in args.delivery_reports}) != len(args.delivery_reports):
            parser.error("provide distinct reports for one arm with no live model")
        data = delivery_costs([json.loads(p.read_text("utf-8")) for p in args.delivery_reports])
        args.report.parent.mkdir(parents=True, exist_ok=True)
        with args.report.open("x", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
        print(dump(data))
        return 0
    provider = None
    if args.live_model:
        from se_agent.providers import OpenAICompatibleProvider
        if not os.environ.get("SE_AGENT_BASE_URL") or not os.environ.get("SE_AGENT_API_KEY"):
            parser.error("live comparison needs SE_AGENT_BASE_URL and SE_AGENT_API_KEY")
        api = OpenAICompatibleProvider(timeout=args.timeout)
        def provider(prompt):
            return api.complete(args.live_model, prompt, max_output_tokens=900).text
    report = run(provider=provider, model=args.live_model, repeats=args.repeats, timeout=args.timeout,
                 calibration=args.calibration)
    if args.summary:
        report.pop("records")
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with args.report.open("x", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
        file.write("\n")
    print(dump({key: report[key] for key in ("mode", "set", "repetitions", "conclusion", "arms")}))
    return int(any(v["unfinished"] for v in report["arms"].values()) or report["conclusion"] == "regression")


if __name__ == "__main__":
    raise SystemExit(main())
