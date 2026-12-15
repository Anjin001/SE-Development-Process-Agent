"""Create a versioned task DAG from a confirmed specification."""
import re

_REVIEW_BOUNDARY = re.compile(r"权限|账户|登录|认证|支付|隐私|外部|公开|删除|审核|发布|加密|密钥|用户数据")

def decompose(spec):
    source = f'{spec["id"]}@{spec["version"]}'
    rows = [
        ("T1", "定义接口与业务规则", (), "plan", "docs/rules.md", 5, False),
        ("T2", "实现主功能", ("T1",), "develop", "app/service.py", 10, True),
        ("T3", "整理使用说明", ("T1",), "docs", "docs/usage.md", 5, False),
        ("T4", "集成交付", ("T2", "T3"), "integrate", "docs/delivery.md", 5, False),
    ]
    tasks = [
        {"id": id_, "title": title, "depends_on": list(deps), "source": source,
         "role": role, "output": path, "write_paths": [path], "estimate_minutes": minutes,
         "review_required": review}
        for id_, title, deps, role, path, minutes, review in rows
    ]
    return {"id": "PLAN-01", "version": 1, "spec": source, "tasks": tasks, "max_parallel": 2}


def decompose_tasks(confirmed_spec):
    """Produce deterministic v2 tasks from confirmed structured decisions.

    Each requirement gets an independent implementation task. Documentation
    runs alongside implementation; integration joins all branches.
    """
    if confirmed_spec.get('status') != 'confirmed':
        raise ValueError('Specification must be confirmed')
    decisions = confirmed_spec['decisions']
    pending = [o for o in confirmed_spec['open_items'] if o['blocking'] and o['resolution'] is None]
    requirements = list(dict.fromkeys([r for d in decisions for r in d['requirement_ids']]
                                      + [r for o in pending for r in o['affected_requirement_ids']]))
    if not requirements:
        raise ValueError('Specification has no actionable requirement references')
    tasks = []
    def task(id_, title, refs, deps, phase, role, path, seconds, review):
        related = [d for d in decisions if set(refs) & set(d['requirement_ids'])]
        return dict(id=id_, title=title, phase=phase, requirement_ids=refs,
                    decision_ids=[d['id'] for d in related], open_item_ids=[],
                    depends_on=deps, role=role, write_paths=[path],
                    outputs=[dict(id='OUT-01', kind='text', path=path)],
                    estimate_seconds=seconds, review_required=review,
                    completion_condition=('逐条验证：' + '；'.join(d['choice'] for d in related)
                                          if related else '补齐未决输入后，按原需求逐条核验。'))
    items = {r['id']: r for r in confirmed_spec.get('requirement_items', [])}
    names = {id_: item['title'] for id_, item in items.items()}
    tasks.append(task('T1', '定义接口与业务规则', requirements, [], 'planning', 'plan', 'docs/rules.md', 300, False))
    for index, requirement in enumerate(requirements, 2):
        item = items.get(requirement, {})
        related = [d['choice'] for d in decisions if requirement in d['requirement_ids']]
        review = not item or bool(_REVIEW_BOUNDARY.search(' '.join([item.get('text', ''), *related])))
        current = task(f'T{index}', f'实现 {requirement}' + (' · ' + names[requirement] if requirement in names else ''), [requirement], ['T1'], 'development', 'develop', f'app/task_{index}.py', 600, review)
        current['open_item_ids'] = [o['id'] for o in pending if requirement in o['affected_requirement_ids']]
        current['outputs'][0]['kind'] = 'git_commit'
        tasks.append(current)
    docs_id = f'T{len(tasks)+1}'
    tasks.append(task(docs_id, '整理使用说明', requirements, ['T1'], 'documentation', 'docs', 'docs/usage.md', 300, False))
    tasks.append(task(f'T{len(tasks)+1}', '集成验收', requirements, [t['id'] for t in tasks[1:]], 'integration', 'integrate', 'docs/delivery.md', 300, True))
    return tasks


def export_plan(plan, directory):
    """Export the orchestrator-owned Plan verbatim and readable task cards.

    Does not allocate versions, resolve dependencies or alter the supplied Plan.
    """
    import json
    from pathlib import Path
    snapshot = json.loads(json.dumps(plan, ensure_ascii=False, allow_nan=False))
    destination = Path(directory)
    destination.mkdir(parents=True, exist_ok=True)
    (destination / 'workflow.json').write_text(json.dumps(snapshot, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    (destination / 'task.md').write_text(render_plan_markdown(snapshot), encoding='utf-8')
    return {'workflow': str(destination / 'workflow.json'), 'tasks': str(destination / 'task.md')}


_PHASE_LABELS = {
    "planning": "准备与交接", "development": "功能开发", "integration": "集成",
    "verification": "独立验收", "documentation": "交付说明",
}


def _task_description(task):
    """Read legacy free-form conditions as sections and keep unlabelled text intact."""
    text = task.get("completion_condition", "").strip()
    labels = re.compile(r"(职责|本次范围|本轮范围|验收条件|验收|测试用例|测试场景)[：:]")
    sections = {"scope": [], "acceptance": [], "tests": []}
    keys = {"职责":"scope", "本次范围":"scope", "本轮范围":"scope",
            "验收条件":"acceptance", "验收":"acceptance", "测试用例":"tests", "测试场景":"tests"}
    key, offset = "acceptance", 0
    for match in labels.finditer(text):
        if part := text[offset:match.start()].strip(" 。；\n"):
            sections[key].append(part)
        key, offset = keys[match[1]], match.end()
    if part := text[offset:].strip(" 。；\n"):
        sections[key].append(part)
    return sections


def _task_paths(task):
    return [item.get("path") for item in task.get("outputs", []) if item.get("path")]


def _task_stack(task):
    paths = _task_paths(task)
    if any(path.endswith((".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx")) for path in paths):
        return "node"
    if any(path.endswith(".py") for path in paths):
        return "python"
    return "generic"


def _acceptance_commands(task):
    from .candidate_checks import test_paths
    commands = []
    for path in test_paths(task.get("outputs", [])):
        name = path.rsplit("/", 1)[-1]
        parent = path.rsplit("/", 1)[0] if "/" in path else "tests"
        if path.endswith(".py"):
            commands.append(f"python -m unittest discover -s {parent} -p {name}")
        else:
            commands.append(f"node --test {path}")
    return list(dict.fromkeys(commands))


def _root_npm_files(tasks):
    # A script suffix indicates a runtime, not an npm project. Consider only
    # files explicitly planned at the repository root, not samples or docs.
    found = set()
    for task in tasks:
        for out in task.get("outputs", []):
            if out.get("kind") == "git_commit":
                name = re.sub(r"^(?:\./+)+", "", out.get("path") or "")
                if name in ("package.json", "package-lock.json"):
                    found.add(name)
    return found


def _setup_commands(task):
    paths = _task_paths(task)
    stack = _task_stack(task)
    if stack == "python":
        if any(path.endswith("requirements.txt") for path in paths):
            return ["python -m pip install -r requirements.txt"]
        return ["python -m pip install -e ."]
    return []


def _fixture_paths(task):
    return [path for path in _task_paths(task)
            if any(part in {"fixtures", "testdata", "test_data"} for part in path.split("/"))]


def _run_steps_text(task, npm_files=frozenset()):
    stack = _task_stack(task)
    npm_project = stack == "node" and "package.json" in npm_files
    setup = _setup_commands(task)
    commands = _acceptance_commands(task)
    steps = []
    if npm_project:
        install = "npm ci" if "package-lock.json" in npm_files else "npm install"
        steps.append(f"准备依赖：仅在根清单已生成且此任务需要安装依赖时，使用 `{install}`。")
    elif setup:
        steps.append("准备依赖：" + "；".join(f"`{command}`" for command in setup))
    elif stack == "node":
        steps.append("准备环境：按任务说明确认静态入口或 Node.js 测试环境；没有计划的根依赖清单，不假定 npm 工作流。")
    else:
        steps.append("准备依赖：按任务说明安装当前技术栈依赖。")
    if commands:
        steps.append("运行验收：" + "；".join(f"`{command}`" for command in commands))
        steps.append("预期：命令退出码为 0，测试输出包含通过/OK，且验收条件逐条成立。")
    else:
        steps.append("按验收条件逐条操作，记录实际输入、输出和截图。")
        steps.append("预期：每条验收条件都能观察到对应结果，失败时保留日志并修正后重跑。")
    if npm_project:
        if not commands:
            steps.append("可选 npm 验收：仅在根 package.json 配置 scripts.test 时可用 `npm test`，不是实跑记录。")
        steps.append("如需启动入口，仅在根 package.json 配置 scripts.start 时使用 `npm start`。")
    elif stack == "python":
        steps.append("如需启动真实入口，使用任务约定的 `python ...` 命令，再检查实际输出。")
    steps.append("把命令输出、测试数据和关键截图留在任务记录中，供复核节点核对。")
    return steps


def render_plan_markdown(snapshot, requirements=()):
    from .candidate_checks import test_paths
    from .schedule import schedule_plan

    tasks = snapshot["tasks"]
    npm_files = _root_npm_files(tasks)
    titles = {task["id"]: task["title"] for task in tasks}
    requirement_titles = {item["id"]: item["title"] for item in requirements}
    lines = ["# 任务计划", "", f"计划 {snapshot['id']} v{snapshot['version']} · 最多同时执行 {snapshot['max_parallel']} 项任务", ""]
    schedule = schedule_plan(snapshot) if tasks else None
    if schedule:
        concurrent = []
        for start in sorted({row["early_start_seconds"] for row in schedule}):
            batch = tuple(row["task_id"] for row in schedule
                          if row["early_start_seconds"] <= start < row["early_finish_seconds"])
            if len(batch) > 1 and batch not in concurrent:
                concurrent.append(batch)
        if concurrent:
            lines.extend(["## 预计并行", ""])
            lines.extend("- " + "、".join(f"{key} {titles[key]}" for key in group) for group in concurrent)
            lines.append("")
        else:
            lines.extend(["当前排期逐项执行。各任务的直接前置见下方。", ""])

    for phase in dict.fromkeys(task.get("phase") for task in tasks):
        lines.extend([f"## {_PHASE_LABELS.get(phase, '其他阶段')}", ""])
        for task in (item for item in tasks if item.get("phase") == phase):
            lines.extend([f"### {task['id']} · {task['title']}", ""])
            sections = _task_description(task)
            refs = "、".join(f"{requirement_titles[ref]}（{ref}）" if ref in requirement_titles else ref
                            for ref in task.get("requirement_ids", []))
            lines.append(f"- **需求**  {refs or task['title']}")
            detail = []
            for scope in sections["scope"]:
                if len(scope) > 140:
                    summary = re.split(r"(?<=[。；])", scope, maxsplit=1)[0]
                    lines.append(f"  - {summary}" if len(summary) <= 140 else f"  - {task['title']}。")
                    detail.append(scope)
                else:
                    lines.append(f"  - {scope}")
            if task.get("depends_on"):
                lines.append("- **前置任务**  " + "、".join(f"{key} {titles[key]}" for key in task["depends_on"]))
            lines.append("- **验收条件**")
            scenarios = list(sections["tests"])
            for section in sections["acceptance"]:
                for item in re.split(r"[；\n]+", section):
                    item = item.strip()
                    if not item:
                        continue
                    if re.match(r"(?:用|运行|复跑|编写|执行|保留).{0,28}(?:测试|用例|unittest|pytest|node:test)", item):
                        scenarios.append(item)
                    else:
                        lines.append(f"  - {item}")
            lines.append("- **测试用例**")
            lines.extend(f"  - {scenario}" for scenario in scenarios)
            paths = test_paths(task.get("outputs", []))
            if paths:
                lines.append("  - 计划运行 " + "、".join(f"`{path}`" for path in paths))
                lines.append("  - 在操作台启动此任务。运行日志会列出实际命令、测试输出和通过状态。")
                fixtures = [item["path"] for item in task.get("outputs", [])
                            if item.get("path") and any(part in {"fixtures", "testdata", "test_data"}
                                                       for part in item["path"].split("/"))]
                if fixtures:
                    lines.append("  - 测试数据 " + "、".join(f"`{path}`" for path in fixtures))
                else:
                    lines.append("  - 当前计划未登记独立测试数据。打开上述用例查看内置样例及其引用。")
                if task.get("phase") == "verification" and any(
                        (item.get("validation") or {}).get("windows_exe") for item in task.get("outputs", [])):
                    lines.append("  - 工作台先构建 Windows EXE，再把该次构建的路径传入验收测试。")
                lines.append("  - 核对用例实际执行、退出码为 0，并检查本任务列出的验收条件。")
            elif not scenarios:
                lines.append("  - 本任务未单列自动测试。按验收条件核对。")
            commands = _acceptance_commands(task)
            fixtures = _fixture_paths(task)
            lines.append("- **验收命令**")
            if commands:
                lines.extend(f"  - `{command}`" for command in commands)
            else:
                lines.append("  - 本任务没有独立测试命令；按下面的验收条件逐条执行并记录证据。")
            lines.append("- **测试数据**")
            if fixtures:
                lines.extend(f"  - `{path}`" for path in fixtures)
            elif commands:
                lines.append("  - 未单列数据文件；使用上面用例内置的样例或任务说明中的输入，执行时核对具体数值。")
            else:
                lines.append("  - 未单列数据文件；按验收条件准备最小输入，并记录在任务记录中。")
            lines.append("- **操作步骤**")
            lines.extend(f"  {number}. {step}" for number, step in enumerate(_run_steps_text(task, npm_files), 1))
            lines.append("- **工具权限**")
            lines.append("  - 可读写当前工作区、运行 shell 命令、访问网络并使用 Docker；Agent 可自行安装依赖。")
            if task.get("phase") == "integration":
                lines.append("  - 在合并后的工作区复跑上游单测，核对日志中的回归结果。")
            lines.append("")
            if detail:
                lines.extend(["<details>", "<summary>原任务补充说明</summary>", "", *detail, "", "</details>", ""])
    return "\n".join(lines).rstrip() + "\n"
