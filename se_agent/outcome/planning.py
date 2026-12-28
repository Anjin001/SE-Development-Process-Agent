"""Functional decomposition. The model decides implementation; Git is the handoff."""

from pathlib import Path
from tempfile import mkdtemp

from ..agent_client import inspection_snapshot
from ..contracts import InvalidState
from ..schedule import _topological
from ..studio.briefing import Reading
from ..studio.assignment import capture
from ..studio.obligations import links, planning_view
from ..studio.retrieval import concepts
from . import references
from .branches import git
from .capabilities import require_tools
from .protocol import (
    POLICY,
    Blocked,
    digest,
    dump,
    review_approved,
    object_reply,
    redact,
    unclear_review,
)
from .subtasks import definitions
from . import sourcing, task_models, toolchain

PLAN_GUIDE = """你是项目主理人。阅读已确认的需求和现有仓库，按可独立验证的用户行为拆开发任务。
只把真正需要先拿到的成果写进依赖，能同时做的并行做。覆盖所有必需结果，不得擅自删减。
自行决定模块数量、技术栈和检查方式。工作台会追加合并复验与独立验收，无需安排填写报告。
先画出最小依赖。将可单独交付和验证的能力分给不同 Agent，让下游尽快启动。底层公共能力只做其他分支真正需要的最小部分。
避免一个前置任务包含多个独立业务和长串端到端验收，导致全队等待。紧密关联的能力可同分支逐项推进，小型任务可直接做完。
画布上的任务和子任务标题给使用者看，优先用短句说清谁能做什么或解决什么问题。字段名、库名和实现细节放在协作或测试说明中。
同一 Agent 有多件工作时，用 subtasks 列出短而可验证的子任务。写清每项行为、前置条件、通过依据和最小单元或组件测试。
先做可独立验证的小功能，联调再走跨模块流程。按可定位的失败点来切分，不按文件或按钮逐项分支。
并行分支应有可单独开发和验证的工作，说明如何汇合，共享接口给出简短的初始协作约定。
如果一项工作必须从其他分支的实现才能开始，明确前置关系。避免多个分支从空目录各自重做整个产品。
若两端可能对同一结果理解不同，给相关分支一个能区分正误的交接例子。先独立列出预期，联调时换一组输入核对内容与边界。
从第一个可运行的用户流程着手，优先验证会影响后续模块的假设，尽早在真实环境试用。
把技术规划中的建议与用户指定条件分开。依赖本机工具或外部服务时，先核对可用性，让首个相关任务尽早验证，不可用时说明保持验收目标的替代路线。
多个模块存在关键衔接风险时，可按需安排阶段联调任务，role 取 integrate，依赖需要接入的分支。后续工作可直接依赖联调结果，其他分支继续并行。
若用户和工程团队对同一概念有不同叫法，可附 concepts（每组为同义表达数组）帮助检索，避免将相关但有区别的概念混为一谈。
按需给出 agreements 说明共享约定、变更影响和回退办法。共享例子可直接写在同一约定的 example、counterexample，并用 tasks 列出相关任务编号，无须向各任务重复粘贴。
开放问题写清在哪项工作中验证，不用等待内部决定。
为各任务挑选应随简报直接读的决定，decision_ids 写相关编号，顶层 shared_decision_ids 写全组要遵守的编号（无则 []）。考虑隐含依赖与跨模块约束。未分配和变更内容仍会保留，别的分支细节可查原文。不确定可省略。
可用 requirement_ids、open_item_ids 关联需求和开放问题。
你为每个节点写的 brief 就是发给执行者的原话。讲清这次要做什么、沿用哪个成果、依据哪条决定或哪份资料、怎么判断完成。涉及上游时用编排中的 id 和成果名，版本由工作台按实际交接附上。只提与该任务有关的内容，可选的 example 和 counterexample 只作举例。
沿用确认的原意，区分环境前置、可降级路径与未实测条件。无需复制整份企划、历史讨论或测试清单。
用 integration_brief、acceptance_brief 分别交代本轮实际需要的集成与验收工作，沿用用户确认的交付范围。
如果旧决定与后续决定同时出现，请核对新决定具体改变了哪些场景。可附 decision_updates 数组，每项用 earlier、later 引用原编号，scope 说明变更及保留部分。只解读已有承诺。
补齐打包、使用说明和全产品操作验证可交由集成、验收承担。迭代时尽量复用既有实现，保留未改变的行为。
返回简短对象 {"tasks":[{"id":"a","title":"具体功能","brief":"给此执行者的原话","acceptance":"可观察结果","tests":"怎么验证","depends_on":[],
"subtasks":[{"title":"一个具体行为","acceptance":"成功和边界结果","tests":"最小验证方法"}]}],
"entry":"真实用户从哪里进入，如何核验","browser":false}。网页需要浏览器实测时 browser 为 true。
除标题外可省略无关字段。不在此处规定文件名、内部字段或测试框架。"""
PLAN_REVIEW = """你是独立可行性审查人。对照确认结果、仓库、依赖，判断能否开工。
只阻止确实缺少的用户行为、真实依赖错误或不可实施的任务，允许不同的实现和测试办法。
检查前置任务是否过大导致多人空等、可否抽出最小依赖，同一分支的不同功能能否分别测试和修复。
沿用户操作走一遍。相邻分支各自都能通过时，最终结果还可能哪里不对？让相关人员尽早验证，缺示例本身不影响开工。
核对任务简报、共享约束、决定变更和验收前提是否与确认材料一致。较新的例外只影响其明确范围，不得把缺少前置环境等同于产品失败或通过。
可对照原始需求提出调整。不强制固定数量、文件结构或测试框架。核对是否有分支依赖尚不存在的产品却从空目录开始。
可行时只答 OK，不需要再论证。否则说清必须怎样调整，可直接给修订的 tasks。"""


def _list(value):
    return value if isinstance(value, list) else ([value] if value else [])


def _text(value):
    return "\n".join(str(v).strip() for v in _list(value) if v).strip()


def task_def(index, title, deps, req, spec, *, phase="development", acceptance="", tests="", role=None):
    role = role or {"development": "develop", "integration": "integrate", "verification": "review"}[phase]
    return dict(
        id=f"T{index}",
        title=title,
        phase=phase,
        role=role,
        depends_on=deps,
        write_paths=[],
        review_required=False,
        estimate_seconds=None,
        outputs=[dict(id=f"OUT-{index:02d}", kind="git_commit", path=None, policy=POLICY)],
        requirement_ids=[item["id"] for item in req["items"]],
        decision_ids=[item["id"] for item in spec.get("decisions", [])],
        open_item_ids=[],
        completion_condition=(acceptance or title)
        + "\n测试用例："
        + (tests or "根据本任务实际行为运行检查，核对正常和异常结果。"),
    )


def normalize(proposal, requirement, spec):
    items = proposal.get("tasks") or proposal.get("modules")
    if not isinstance(items, list) or not items:
        raise ValueError("没有可执行的功能任务，请按已确认需求补充实际开发工作。")
    units, ids = [], {}
    for i, item in enumerate(items, 1):
        if isinstance(item, str):
            item = {"title": item}
        if not isinstance(item, dict):
            raise ValueError("每个任务需说明要完成的功能")
        title = _text(item.get("title") or item.get("name") or item.get("goal"))
        raw = str(item.get("id") or f"T{i}").strip()
        if not title or not raw or raw in ids:
            raise ValueError("需要可区分的任务名称和编号")
        ids[raw] = f"T{i}"
        units.append((title, item))
    # Titles are useful shorthand only when unambiguous. Declared ids retain priority.
    names = {}
    for index, (name, _) in enumerate(units, 1):
        names[name] = f"T{index}" if name not in names else None
    tasks = []
    for i, (title, unit) in enumerate(units, 1):
        deps = []
        for ref in _list(unit.get("depends_on") or unit.get("dependencies")):
            if isinstance(ref, dict):
                ref = ref.get("id") or ref.get("title") or ref.get("name")
            key = str(ref or "").strip()
            target = ids.get(key) or names.get(key)
            if not target:
                raise ValueError(f"{title} 的依赖「{key}」不存在或重名，请注明所依赖的任务编号。")
            if target not in deps:
                deps.append(target)
        tasks.append(
            task_def(
                i,
                title,
                deps,
                requirement,
                spec,
                role="integrate" if unit.get("role") == "integrate" or unit.get("phase") == "integration" else None,
                acceptance=_text(
                    unit.get("acceptance") or unit.get("completion_condition") or unit.get("goal")
                ),
                tests=_text(unit.get("tests") or unit.get("test_cases")),
            )
        )
        # Optional trace links are hints for discovery, never a validation gate.
        for field, source in (
            ("requirement_ids", requirement["items"]),
            ("decision_ids", spec.get("decisions", [])),
            ("open_item_ids", spec.get("open_items", [])),
        ):
            proposed = _list(unit.get(field))
            relevant = [item["id"] for item in source if item["id"] in proposed]
            if relevant:
                tasks[-1][field] = relevant
        steps = definitions(tasks[-1]["id"], unit.get("subtasks") or unit.get("milestones"))
        if steps:
            tasks[-1]["subtasks"] = steps
    _topological(tasks)
    used = {dep for t in tasks for dep in t["depends_on"]}
    tips = [t["id"] for t in tasks if t["id"] not in used]
    tasks.append(
        task_def(
            len(tasks) + 1,
            "合并分支并联调",
            tips,
            requirement,
            spec,
            phase="integration",
            acceptance="合入全部上游，解决代码和行为冲突，修复后重跑受影响检查。",
            tests="合并后运行适用回归和跨模块真实操作。",
        )
    )
    tasks.append(
        task_def(
            len(tasks) + 1,
            "从用户入口验收",
            [tasks[-1]["id"]],
            requirement,
            spec,
            phase="verification",
            acceptance="逐项对照原始需求与已确认决定，检查最终交付内容和兼容性。",
            tests=_text(proposal.get("entry")) or "在目标环境实际操作完整用户路径并核对结果。",
        )
    )
    return tasks


def render(plan):
    phases = {"development": "开发", "integration": "集成", "verification": "验收"}
    lines = ["# 本轮任务", ""]
    for t in plan["tasks"]:
        acceptance, _, tests = t["completion_condition"].partition("\n测试用例：")
        lines.extend(
            [
                "## " + t["title"],
                "",
                "- **阶段**  " + ("阶段联调" if t["phase"] == "development" and t.get("role") == "integrate" else phases.get(t["phase"], t["phase"])),
                "- **前置**  " + ("、".join(t["depends_on"]) or "可独立开始"),
                "- **需求**  " + t["title"],
                "- **验收条件**  " + acceptance,
                "- **测试用例**  " + tests,
                "",
            ]
        )
    return "\n".join(lines)


def save_requirements(store, db, pid, review):
    spec, req = review["specification"], review["requirement"]
    if spec["status"] != "confirmed":
        raise InvalidState("请先确认方案")
    db.execute(
        "INSERT OR IGNORE INTO requirements VALUES (?,?,?,?)",
        (pid, req["version"], req["markdown"], store.now().isoformat()),
    )
    for item in req["items"]:
        source = item["source"]
        db.execute(
            "INSERT OR IGNORE INTO requirement_items VALUES (?,?,?,?,?,?,?,?)",
            (
                pid,
                req["version"],
                item["id"],
                item["title"],
                item["text"],
                source["section"],
                source["start_line"],
                source["end_line"],
            ),
        )
    if not db.execute(
        "SELECT 1 FROM specifications WHERE project_id=? AND version=?", (pid, spec["version"])
    ).fetchone():
        store.save_spec(
            pid,
            dict(
                spec,
                requirement_version=req["version"],
                requirements=req["items"],
                open_items=[
                    dict(i, requirement_ids=i["affected_requirement_ids"]) for i in spec["open_items"]
                ],
            ),
        )


def new_project_directory(root, pid):
    """Allocate only unclaimed space. Old directories may predate a saved binding."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    candidate = root / pid[:12]
    try:
        candidate.mkdir()
        return candidate
    except FileExistsError:
        return Path(mkdtemp(prefix=pid[:12] + "-", dir=root))


def plan_job(pipeline, row, cli):
    key, pid = row["id"], row["project_id"]
    workspace, store, cfg = pipeline.workspace, pipeline.db, row["settings"]
    if not cli or getattr(cli, "execution_backend", None) != row.get("outcome_provider"):
        raise InvalidState("当前执行器与本轮绑定不一致，请恢复原配置。")

    def progress(message, *_):
        pipeline._event(key, message)

    capabilities = require_tools(cli, progress)
    with pipeline.review_lock, store.tx():
        data = workspace.project(pid)
        target = data["target"]
        review = data["review"]
        spec, requirement = review["specification"], review["requirement"]
        if not target["repo"]:
            root = pipeline.output_root or Path.home() / "Documents" / "Codex" / "SE-Agent-Projects"
            path = cfg["directory"].strip()
            if not path and cfg.get("repository_intent") != "existing":
                reserved = new_project_directory(root, pid)
                path = str(reserved)
                if reserved.name != pid[:12]:
                    pipeline._event(key, "默认位置已有未绑定目录，已保留原内容并分配新的项目目录", path)
            target = workspace.delivery.configure(
                pid,
                path,
                True,
                cfg.get("repository_intent") or "new",
                delivery_path=cfg.get("delivery_directory") or None,
            )
        verifier = store.verifier_for(pid)
        parent = row.get("revision_base_commit") or verifier.head()
        if not verifier.exists(parent):
            raise InvalidState("选中的交付提交无法读取，请核对历史版本。")
        pipeline._update(key, target=target)
    from ..studio.documents import pin, read_pinned

    documents = pin(store, row, spec)
    tracked = git(target["repo"], "ls-tree", "-r", "--name-only", "-z", parent).split("\0")
    paths = [path for path in tracked if path]
    inputs = dict(
        repository={
            "tracked_files": len(paths),
            "examples": paths[:45],
            "note": (
                "工作台已核实该版本为空白项目，直接设计，不需要再次探测目录。"
                if not paths
                else "根据版本中的真实实现制定增量计划，优先检查相关源码。"
            ),
        },
        requirement=requirement["markdown"],
        requirements=[dict(id=r["id"], title=r.get("title")) for r in requirement["items"]],
        decisions=spec["decisions"],
        plan=spec.get("markdown"),
        answers=spec["open_items"],
        user_decisions=row.get("boundary_answers", []),
        guidance=cfg.get("guidance"),
        base=parent,
        iteration=row.get("spec_return"),
        feedback=row.get("plan_checkpoint"),
    )
    profiles = cfg.get("task_models") if cli.execution_backend == "codex" and not row.get("switched_executor") else None
    if profiles and profiles.get("focus"):
        inputs["deep_focus"] = profiles["focus"]
    reading = Reading(cli, topic=dump([inputs["requirement"], inputs["decisions"], inputs["iteration"]]))
    update = row.get("source_update")
    material = row.get("build_material")
    if material:
        from .materials import describe

        inputs["repository"]["build_material"] = describe(material)
    if update and update["commit"] == parent:
        inputs["repository"]["source_update"] = update
        inputs["repository"]["note"] += "交付后还有外部提交，按实际源码复核差异，之前的验收没有覆盖新增行为。"
    inputs = planning_view(inputs, spec.get("notes_markdown", ""), reading.sources if reading.enabled else None)
    if paths:
        reading.repository(target["repo"], parent)
        if reading.code.get("files"):
            inputs["repository"]["index"] = reading.code
    from ..studio import design
    pinned = read_pinned(store, {"documents": documents, "job": key}) if documents else {}
    visual = design.snapshot(store, row, pinned)
    art = row.get("design") or {}
    samples = []
    if documents and art.get("binding") == documents.get("binding") and art.get("owner") == row["project_id"]:
        samples = art.get("samples") or []
        if samples:
            inputs["samples"] = samples
    if visual:
        inputs["design"] = dict(target=visual.get("summary", "")[:1800],
                                capabilities=[s["title"] for s in visual["skills"] if "plan" in s["scope"]])
        if visual.get("primary_use"):
            inputs["design"]["primary_use"] = visual["primary_use"]
        handoff = visual.get("handoff", {})
        if handoff.get("images"):
            inputs["design"]["primary_number"] = handoff["primary"]
            inputs["design"]["reference_images"] = [
                dict(number=item["number"], title=item["title"], use=item["use"]) for item in handoff["images"]]
            inputs["design"]["handoff"] = "按任务需要分配图号、用途与实测方式。执行和复核时会在工作区提供图组索引。"
        if handoff.get("issues"):
            inputs["design"]["reference_issues"] = handoff["issues"]
        descriptions = [dict(title=item["card"]["title"], use=item["use"] or item["card"]["summary"])
                        for item in visual.get("companions", []) if not item["card"].get("image")]
        if descriptions:
            inputs["design"]["supporting_views"] = descriptions
        with store._lock:
            inputs["planning_skills"] = design._instructions(store.db, key, row["design"], "plan")
    if documents:
        inputs["planning_note"] = (
            "将产品企划和用户答复落实到各任务验收。将技术规划作为协作起点，发现冲突可复议。"
            "非阻塞问题保留验证时机，不能自动变成前置审批。避免为了分工把小功能切成许多互相等待的节点。"
        )
        if pinned.get("interface"):
            inputs["planning_note"] += ("把已选设计的关键特征和可操作流程交给相关任务。需要实际输入、运动、"
                                         "持久化或其他环境能力时，尽早在目标环境验证。不能用设计稿替代实测。")
    survey = (toolchain.for_document(row, documents["binding"], documents["revisions"].get("technology"))
              if documents else {})
    if toolchain.brief(survey):
        inputs["workshop"] = toolchain.brief(survey)
    with inspection_snapshot(target["repo"], parent) as source:
        if not source:
            raise InvalidState("无法检出方案复核所需的版本。")
        attempted = set()
        feedback = ""
        while True:

            def ask(guide, context, name, *, review=False, documents=None):
                if pipeline._current_status(key) != "running":
                    raise InvalidState("已暂停编排")
                from .dialog import invoke

                progress(name)
                prompt = reading.planning_prompt(guide, context, documents, review=review)
                with (references.attached(reading.sources), toolchain.research(not review),
                      task_models.steward(key if not review else None),
                      sourcing.session(store, key if not review else None, "plan")):
                    return invoke(cli, prompt, workdir=source, mode="ask")

            guide = PLAN_GUIDE + toolchain.PLAN + (task_models.GUIDE if profiles else "")
            if samples:
                guide += ("\nsamples 是对关键不确定性的验证建议。结合确认目标调整，在最小可运行成果上验证高风险点。"
                          "可用 sample_ids 将适用建议分给相关任务。可直接在现有任务中验证，不为建议额外设关。")
            reply = ask(guide, {**inputs, "correction": feedback}, "按功能和真实依赖拆分开发工作", documents=pinned)
            try:
                proposal = object_reply(reply)
                tasks = normalize(proposal, requirement, spec)
                answer = ask(
                    PLAN_REVIEW + "\n若有前置风险，核对先行验证能否真正排除风险，后续是否仅按实际依赖展开。允许合并到日常开发。",
                    dict(confirmed=inputs, proposal=proposal, workshop=toolchain.plan(survey, proposal, tasks)),
                    "独立复核可行性和遗漏的用户行为",
                    review=True, documents=pinned,
                )
                if not review_approved(answer, planning=True) and unclear_review(answer):
                    answer = ask(
                        "上次评审同时写了结论词和说明。请只提取原意见，不重新设计。若明确允许按当前方案开工，"
                        "只答 OK。若仍有必须修改的事项，复述具体阻塞。引用、示例和有条件同意不等于通过。",
                        dict(previous_review=answer),
                        "沿用当前编排，核实上次评审结论",
                        review=True, documents=pinned,
                    )
                if not review_approved(answer, planning=True):
                    try:
                        verdict = object_reply(answer)
                    except ValueError:
                        verdict = {}
                    raise ValueError(str(verdict.get("reason") or verdict.get("question") or answer))
                break
            except Blocked:
                raise
            except ValueError as exc:
                feedback = str(exc)[:2400]
                fingerprint = digest(reply, feedback)
                if fingerprint in attempted:
                    raise InvalidState("编排未出现新证据，已停止重复生成。" + feedback)
                attempted.add(fingerprint)
                progress("按审查意见修订编排 · " + feedback[:180])
    if proposal.get("browser") is True and not capabilities.get("browser"):
        raise Blocked(
            "environment", "本轮需要浏览器，实测未通过。" + capabilities.get("browser_error", "请复测浏览器")
        )
    with pipeline.review_lock, store.tx() as db:
        current = pipeline._read(key)
        if current["status"] != "running" or current["stage"] != "plan":
            return
        latest = workspace.reviews.get(pid)["versions"][-1]
        if latest["version"] != spec["version"] or latest["status"] != "confirmed":
            raise InvalidState("方案已变更，请按最新确认内容编排")
        save_requirements(store, db, pid, review)
        plan = dict(
            id=store._plan_id(pid),
            version=1,
            spec_ref={"id": spec["id"], "version": spec["version"]},
            base_commit=parent,
            max_parallel=cfg["parallel"] or 3,
            tasks=tasks,
        )
        store._insert_plan(db, pid, plan)
        settings = dict(
            policy=POLICY,
            task_briefs=capture(proposal, tasks, spec["decisions"], samples=samples),
            decision_updates=links(spec["decisions"], proposal.get("decision_updates")),
            agreements=redact(proposal.get("agreements") or []),
            concepts=concepts(redact(proposal.get("concepts"))),
            subtasks={t["id"]: t["subtasks"] for t in tasks if t.get("subtasks")},
            provider=cli.execution_backend,
            job=key,
            browser=proposal.get("browser") is True,
            entry=_text(proposal.get("entry")),
            max_calls=current["settings"]["max_calls"],
            max_seconds=current["settings"]["max_seconds"],
            planning_calls=current.get("planning_calls", 0),
            planning_seconds=current.get("planning_seconds", 0),
            parent_run=row.get("revision_base_run"),
            parent_release=row.get("revision_parent_release"),
            base=parent,
            goal=requirement["markdown"],
            decisions=spec["decisions"],
            answers=spec["open_items"],
            clarification=[*(row.get("intake_answers") or []), *row.get("boundary_answers", [])],
            environment=capabilities,
        )
        if update and update["commit"] == parent:
            settings["source_update"] = update
        if material:
            settings["build_material"] = material
        if cfg.get("quota_fallback") and cli.execution_backend == "codebuddy":
            settings.update(fallback="codex", deferred_fallback=cfg["quota_fallback"])
        if current.get("switched_executor"):
            settings["switched_executor"] = current["switched_executor"]
        if visual:
            settings["visual"] = visual
        if profiles and current["settings"].get("task_models") == profiles:
            settings["model_assignments"] = task_models.capture(proposal, tasks, profiles)
        workshop = toolchain.plan(survey, proposal, tasks)
        if workshop:
            settings["workshop"] = workshop
            vault = dict(current.get("tool_files") or {})
            for item in survey.get("programs", []):
                if item.get("chosen"):
                    choice = item["chosen"]
                    vault[choice["id"]] = choice["path"]
            if vault:
                pipeline._update(key, tool_files=vault)
        if documents:
            settings["documents"] = documents
        db.execute("INSERT INTO outcome_plans VALUES(?,?,?,?)", (pid, plan["id"], 1, dump(redact(settings))))
        pipeline._update(
            key,
            reviewed_plan={"id": plan["id"], "version": 1},
            plan_checkpoint=None,
            delivery_scope=None,
            stage="start",
        )
        progress(f"编排完成，共 {len(tasks)} 项。功能分支独立，合并后从用户入口复验。")
