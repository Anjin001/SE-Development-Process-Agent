"""Versioned companion documents. No extra file contract for product repositories."""

from __future__ import annotations

from contextlib import ExitStack
from copy import deepcopy

from ..contracts import InvalidReference, InvalidState, NotFound
from ..outcome.protocol import digest, redact
from ..outcome import sourcing, toolchain
from . import ui_design

TITLES = {"product": "产品企划书", "technology": "技术与实施规划"}
ALL_TITLES = {**TITLES, "interface": "界面试用"}
OVERVIEW = """你是项目团队的主理人。依据本轮真实需求、讨论与决定写一份可以直接分发给团队的中文文档。
使用普通 Markdown 标题、短段落、清单及适合对照的表格，自主选择章节，不要用代码围栏包住全文。
直接输出文档正文，不写开场白、写作说明或泛泛的模板。内容具体到本项目的使用情境、操作、产物和可观察的结果。
如果提供 samples，结合本轮决定取舍或修订。说明先验证什么、用什么材料、如何判断和何时改变方案。它们是建议，不能增加额外审批。
用户原话和已经给出的决定优先。区分承诺、建议、假设和未知信息，不杜撰市场数字、已运行的测试或用户授权。
若提供前版企划或技术规划，延续未受影响的内容，包括手工补充。对照最新决定同步修订受影响的场景和验收方法。
分清本轮实际交付条件和未来发布建议。需要额外机器、外部账号或人工操作时，标明验证条件和未测风险，不擅自增加阻塞项。
允许保留开放问题，注明后续由谁在什么条件下验证、暂用的可逆方案和影响。可推迟的事项不挡住当前工作。
把企划阶段的每项决定落实到对应场景与验收结果。标明被否决的解释和原因，避免后续开发重新引入。未答项不要写成用户选择。
这是编写文档的非交互会话。以项目材料为准，可用本次明确提供的只读工具核实公开信息，不操作文件或运行命令。
"""
GUIDES = {
    "interface": ui_design.GUIDE,
    "product": """以正式立项企划书的深度介绍产品。面向业务、开发、设计、验收共同阅读。开篇让读者知道要做什么、
为什么做、谁会使用以及怎样才算成功。写清项目背景与痛点、价值、目标与衡量办法、首版范围与排除项、
按实际需要说明参与者、关键流程、场景起点、行动、状态变化、反馈、例外和需求优先级。
对离散界面交代信息层级、数据、主操作、异常与恢复。对连续体验交代输入、节奏、空间关系、响应和可重复试用的片段。
对文件、命令或服务说明典型输入、可观察的输出、异常与恢复。可根据实际产品组合或改用其他描述。需要视觉一致性时给出具体参考。
按实际产品分析数据生命周期、错误恢复、边界、隐私安全、可访问性、性能与兼容性。给出可执行的验收矩阵，
围绕关键操作说明起点和实际结果，举出看似成功但会损害用户目的的反例，说明从哪里独立核对差异。覆盖正向、反向、回归和用户真实入口，
还有上线或交付条件、风险与缓解、可继续迭代的范围。把关键分歧和取舍放在相应条目中。""",
    "technology": """写独立的技术与实施规划，让工程团队拿到后可以开工。给出适合这个项目规模的技术选型、
选型依据、可能的替代路线和切换条件。明确模块边界、数据流与状态、模块间契约和具体输入输出实例、
持久化与兼容、界面交互、依赖与配置、平台差异、错误处理和安全措施。不要强行引入不需要的服务。
按产品的工作方式说明怎样在目标环境复现核心结果和核对不同机器上的关键差异，区分可由原型确认的部分和必须靠实际运行、数据或设备验证的部分。
规划实施顺序、可并行工作、真实前置关系、关键里程碑和集成点、环境自检、测试分层、具体测试数据和命令示意、
交付打包、上线验证、回滚与后续迭代。技术细节是可修订的工作假设。列出哪些实测结果会触发重新讨论，
哪些成果可以复用、怎样局部变更并复验，哪些用户承诺不可改变。""",
}


def enabled(row):
    return row.get("execution_policy") == "outcome-v1" and row["settings"].get("studio") is True


def binding(row, spec):
    return digest(
        row["project_id"], row["phase"], spec["id"], spec["version"], row.get("boundary_answers", [])
    )


def select(store, job, bound, revisions=None):
    """Pin historical releases by revision. A live design change never rewrites an older release."""
    result = {}
    with store._lock:
        for kind, title in ALL_TITLES.items():
            limit = (revisions or {}).get(kind) if revisions is not None else None
            if revisions is not None and not limit:
                continue
            record = store.db.execute(
                "SELECT * FROM studio_documents WHERE job=? AND binding=? AND kind=?"
                + (" AND revision=?" if limit else "")
                + " ORDER BY revision DESC LIMIT 1",
                (job, bound, kind, limit) if limit else (job, bound, kind),
            ).fetchone()
            if record:
                result[kind] = dict(record, title=title)
    return result


def revision_map(documents):
    return {kind: item["revision"] for kind, item in documents.items()}


def replacement(kind, saved, replan, request):
    """Use the same revision test for the writer and its read-only progress view."""
    if kind not in saved:
        return False
    current = saved[kind]["revision"]
    return replan.get(kind) == current or (kind == "interface" and request.get("replace") == current)


def pending(row, saved):
    """An earlier revision remains readable while its successor is being prepared."""
    if row.get("stage") != "confirm" or row.get("status") not in ("running", "pausing", "paused", "failed"):
        return []
    art = row.get("design") or {}
    if art.get("step") and art["step"] != "selected":
        return []
    request = row.get("interface_request") or {}
    if art.get("binding") and request.get("binding") != art["binding"]:
        request = {}
    replan = art.get("replan") or {}
    wants_ui = request.get("wanted") or art.get("interactive") or (row.get("settings") or {}).get("ui_preview") == "on"
    return [
        kind for kind in ALL_TITLES
        if (kind != "interface" or wants_ui or kind in saved)
        and (kind not in saved or replacement(kind, saved, replan, request))
    ]


def insert(store, row, spec, kind, content, author, reason):
    if kind not in ALL_TITLES or not isinstance(content, str) or not content.strip():
        raise InvalidReference("请保留文档正文。")
    job = row["id"]
    with store.tx() as db:
        version = db.execute(
            "SELECT coalesce(max(revision),0)+1 FROM studio_documents WHERE job=?", (job,)
        ).fetchone()[0]
        db.execute(
            "INSERT INTO studio_documents VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                job,
                version,
                binding(row, spec),
                spec["version"],
                row["phase"],
                kind,
                redact(content.strip()),
                author,
                redact(reason),
                store.now().isoformat(),
            ),
        )
        return version


def create_pair(pipeline, row, cli):
    """Persist each generation before moving on, including a reply received during a pause."""
    key, pid, store = row["id"], row["project_id"], pipeline.db
    with pipeline.review_lock, store._lock:
        review = deepcopy(pipeline.workspace.reviews.snapshot(pipeline.workspace.reviews.get(pid)))
        spec = review["specification"]
        bound = binding(row, spec)
        documents = select(store, key, bound)
    feedback = row.get("spec_return") or {}
    iteration = row.get("revision_intake") or feedback or None
    if isinstance(iteration, dict):
        iteration = {k: v for k, v in iteration.items() if k not in (
            "handoff_id", "created_at", "pending", "base_documents", "requested_by", "discussion_context"
        )}
    materials = dict(
        goal=row["markdown"],
        iteration=iteration,
        guidance=row["settings"].get("guidance"),
        answers=row.get("boundary_answers", []),
        intake=row.get("intake_answers", []),
        decisions=spec["decisions"],
        open_questions=spec["open_items"],
        notes=spec.get("notes_markdown"),
    )
    prior = {}
    if row.get("revision_base_run"):
        parent_policy = store.board.info(row["revision_base_run"]) or {}
        prior = read_pinned(store, parent_policy)
    if feedback.get("base_documents") and feedback.get("revised_version") == spec["version"]:
        prior.update(read_pinned(store, dict(job=key, documents=feedback["base_documents"])))
    if prior:
        materials["prior_product"] = prior.get("product")
        materials["prior_technical_plan"] = prior.get("technology")
    mode = row["settings"].get("ui_preview", "auto")
    if prior.get("interface") and mode != "off":
        materials["prior_interface"] = prior["interface"]
    from . import design
    if not design.prepare(pipeline, row, cli, spec, bound, materials):
        return False
    request = row.get("interface_request") or {}
    if request.get("binding") != bound:
        request = {}
    wanted = (request.get("wanted", False) or mode == "on" or materials.get("interactive", False)
              or (mode == "auto" and bool(prior.get("interface"))) or "interface" in documents)
    if materials.get("selected_design"):
        materials.pop("prior_interface", None)
    replan = (row.get("design") or {}).get("replan") or {}
    for kind, title in ALL_TITLES.items():
        replace = replacement(kind, documents, replan, request)
        if replace and kind != "interface":
            materials["previous_draft"] = documents[kind]["content"]
        if kind == "interface":
            if not wanted:
                continue
            if request.get("feedback"):
                materials["interface_feedback"] = request["feedback"]
            if request.get("discussion_context"):
                materials["discussion_context"] = request["discussion_context"]
            if replace:
                materials["prior_interface"] = documents[kind]["content"]
        if kind not in documents or replace:
            if pipeline._current_status(key) != "running":
                return False
            from .long_form import draft

            guide = OVERVIEW + GUIDES[kind]
            if kind == "interface" and materials.get("discussion_context"):
                guide += "\n讨论摘要仅用于理解用户本次指代，不要自动采用其他建议。"
            if kind == "technology":
                guide += toolchain.BRIEF
                sample = row["markdown"] + "\n" + materials.get("product", "")
                names = toolchain.discover(sample)
                if names:
                    materials["local_candidates"] = [p["command"] for p in names]
                    guide += "\nlocal_candidates 来自本机应用记录，尚未授权或验证。只选适合本项目的工具。"
            if materials.get("selected_design"):
                guide += "\n以 selected_design 为已选视觉基准，反推布局、交互、素材交接与验证，明确哪些是主观取舍。"
            if mode == "auto" and kind == "product" and not wanted:
                guide += "\n仅在离线可点击页面能验证本轮操作时在末尾单独写 <!--se-ui-->。若核心体验需要实时运行或没有界面，写清真实验证方法即可。"
            if replace and kind != "interface":
                guide += "\n只对照新选稿修改 previous_draft 中受影响的部分，保留用户其他修订。输出更新后的全文。"
            with toolchain.research(kind == "technology"), ExitStack() as attachments:
                if kind != "interface":
                    attachments.enter_context(sourcing.session(store, key, kind))
                visual_note = ""
                if kind == "interface" and materials.get("selected_design"):
                    from . import visual_brief

                    visual_note = visual_brief.attach_prototype(attachments, pipeline, row, cli, bound)
                    if visual_note:
                        materials["prototype_references"] = visual_note
                pipeline._event(key, "主理人正在编写" + title, visual_note.partition("。")[0])
                content = draft(pipeline, row, cli, bound, kind, title, guide, materials)
            materials.pop("previous_draft", None)
            materials.pop("local_candidates", None)
            if content is None:
                return False
            if kind == "technology":
                content, hints = toolchain.extract(content)
                survey = toolchain.suggest(sample + "\n" + content, hints)
            if kind == "product" and isinstance(content, str):
                wanted = wanted or (mode == "auto" and bool(ui_design.MARKER.search(content)))
                content = ui_design.MARKER.sub("", content).strip()
            with pipeline.review_lock, store.tx():
                current = pipeline._read(key)
                latest = pipeline.workspace.reviews.get(pid)["versions"][-1]
                if (
                    current["stage"] != "confirm"
                    or current["status"] not in ("running", "pausing", "paused")
                    or binding(current, latest) != bound
                ):
                    return False
                active = select(store, key, bound)
                if revision_map(active) != revision_map(documents):
                    return False
                if kind not in active or replace:
                    reason = request.get("feedback") if kind == "interface" else ""
                    revision = insert(store, row, spec, kind, content, "主理人", reason or "根据方案及讨论起草")
                    if kind == "technology":
                        pipeline._update(key, workshop=dict(survey, binding=bound, revision=revision))
                    if kind == "interface":
                        request = {}
                    elif wanted:
                        request = dict(request, binding=bound, wanted=True)
                    pipeline._update(key, document_progress=None, interface_request=request)
                    pipeline._event(key, title + "已保存")
                documents = select(store, key, bound)
        materials[kind] = documents[kind]["content"]
    return True


def edit(pipeline, job, body):
    with pipeline.review_lock, pipeline.db.tx():
        row = pipeline._read(job)
        if (
            not enabled(row)
            or row["status"] != "gate"
            or row["gate"] != "spec"
            or pipeline._confirmation_ref(row, "spec") != body.get("confirmation")
        ):
            raise InvalidState("文件已有新版本或已进入开发，请刷新后查看。执行中可以发起技术复议。")
        spec = pipeline.workspace.reviews.get(row["project_id"])["versions"][-1]
        kind = body.get("kind")
        existing = select(pipeline.db, job, binding(row, spec)).get(kind)
        if not existing:
            raise NotFound("未找到待编辑的文档。")
        if body.get("content") != existing["content"]:
            revision = insert(
                pipeline.db,
                row,
                spec,
                kind,
                body.get("content"),
                "用户",
                str(body.get("reason") or "确认前修订"),
            )
            if kind == "technology":
                survey = toolchain.suggest(row["markdown"] + "\n" + body["content"], {})
                pipeline._update(job, workshop=dict(survey, binding=binding(row, spec), revision=revision))
            pipeline._event(job, "已保存" + ALL_TITLES[kind] + "的新版本")
        return pipeline._confirmation_ref(row, "spec")


def request_preview(pipeline, job, body, *, conversation=False, discussion=None):
    """Return to the same confirmation after a targeted redraw. No automatic approval."""
    with pipeline.review_lock, pipeline.db.tx():
        row = pipeline._read(job)
        if (not enabled(row) or row["status"] != "gate" or row["gate"] != "spec"
                or row["stage"] != "confirm" or not body.get("confirmation")
                or pipeline._confirmation_ref(row, "spec") != body["confirmation"]):
            raise InvalidState("方案已更新。请返回当前方案核对。")
        spec = pipeline.workspace.reviews.get(row["project_id"])["versions"][-1]
        ref = pin(pipeline.db, row, spec)
        if not TITLES.keys() <= ref.get("revisions", {}).keys():
            raise InvalidState("请等待企划与技术规划完成。")
        feedback = body.get("feedback") or ""
        if not isinstance(feedback, str) or len(feedback) > 8000:
            raise InvalidReference("请简要说明希望怎样调整界面。")
        request = dict(binding=ref["binding"], wanted=True, replace=ref["revisions"].get("interface"),
                       feedback=redact(feedback.strip()))
        if discussion:
            request["discussion_context"] = redact(discussion)
        pipeline._update(job, interface_request=request, document_progress=None,
                         status="running", gate=None, timeout=0)
        if conversation:
            pipeline._message(job, "user", request["feedback"])
            pipeline._message(job, "steward", "已请求生成界面试用稿，完成后回到企划确认。")
        pipeline._event(job, "按当前企划更新界面试用稿", request["feedback"][:280])
    pipeline._spawn(job)
    return dict(job=job, requested=True)


def listing(pipeline, job, revision=None):
    store = pipeline.db
    with store._lock:
        row = pipeline._read(job)
        history = [
            dict(item)
            for item in store.db.execute(
                "SELECT revision,kind,author,created,reason,spec,phase FROM studio_documents WHERE job=? ORDER BY revision DESC",
                (job,),
            )
        ]
        if revision is not None:
            detail = store.db.execute(
                "SELECT * FROM studio_documents WHERE job=? AND revision=?", (job, revision)
            ).fetchone()
            if not detail:
                raise NotFound("未找到文档版本。")
            return dict(detail)
        project = pipeline.workspace.reviews.projects.get(row.get("project_id")) or {}
        spec = (project.get("versions") or [None])[-1]
        policy = store.board.info(row["run_id"]) if row.get("run_id") else {}
        ref = (policy or {}).get("documents")
        if ref:
            docs = select(store, job, ref["binding"], ref["revisions"])
            version = next(iter(docs.values()), {}).get("spec")
            spec = next((v for v in project["versions"] if v["version"] == version), None)
        else:
            docs = select(store, job, binding(row, spec)) if spec else {}
        return dict(
            documents=docs,
            workshop=toolchain.for_document(row, binding(row, spec), docs["technology"]["revision"])
            if spec and "technology" in docs else {},
            history=history,
            specification=spec,
            answers=row.get("boundary_answers", []),
            drafts=list(row["drafts"].values()),
            evaluations=project.get("evaluations", []),
        )


def pin(store, row, spec):
    if not enabled(row):
        return {}
    bound = binding(row, spec)
    documents = select(store, row["id"], bound)
    if not documents:
        return {}
    return {"binding": bound, "revisions": revision_map(documents)}


def read_pinned(store, settings):
    ref = settings.get("documents")
    if not ref:
        return {}
    docs = select(store, settings["job"], ref["binding"], ref["revisions"])
    if revision_map(docs) != ref["revisions"]:
        raise InvalidState("规划文档版本不完整，请恢复对应的工作台历史。")
    return {kind: item["content"] for kind, item in docs.items()}
