"""Start an independent conversation from an exact archived specification and Git tip."""

from copy import deepcopy
from time import time

from ..contracts import InvalidReference, InvalidState, NotFound


def begin(pipeline, pid, rid, body):
    message = body.get("text")
    if not isinstance(message, str) or not message.strip():
        raise InvalidReference("请说明这一版希望增加、修改或移除什么。")
    service = pipeline.workspace.delivery
    reviews = pipeline.workspace.reviews
    with pipeline.review_lock, pipeline.db.tx():
        history = service.releases(pid)
        release = next(
            (x for x in history if x.get("release_id") == body.get("release_id") and x.get("run_id") == rid),
            None,
        )
        if not release:
            raise NotFound("项目与发布记录不匹配。")
        parent = release.get("git_commit")
        if not parent or not service.verifier(pid) or not service.verifier(pid).exists(parent):
            raise InvalidState("找不到父版本提交，请先恢复项目仓库。")
        if release.get("hashes"):
            from .delivery import verify

            verify(release["release_directory"], release["hashes"])
        data = pipeline.workspace.delivery_project(pid, rid)
        if data["run"]["id"] != rid or data["run"]["state"] != "completed":
            raise InvalidState("请选择已完成的运行。")
        spec = data["review"]["specification"]
        state = deepcopy(reviews.get(pid))
        if any(
            row["project_id"] == pid and row["status"] not in ("cancelled", "completed")
            for row in pipeline._all()
        ):
            raise InvalidState("同一项目还有未结束的迭代。请先返回当前项目。")
        version = state["versions"][-1]["version"]
        source_update = build_material = None
        if "history_ticket" in body or "material_ticket" in body:
            staged = getattr(pipeline, "incoming", None)
            owner = body.get("owner")
            if not staged or not isinstance(owner, str) or not owner:
                raise InvalidState("请在本机桌面工作台核对要接入的文件。")
            binding = (pid, rid, release["release_id"], parent)
            repo = service.target(pid)["repo"]
            if "material_ticket" in body:
                build_material = staged.accept(owner, binding, body["material_ticket"], repo, material=True)
            if "history_ticket" in body:
                source_update = staged.accept(owner, binding, body["history_ticket"], repo)
        try:
            if spec["version"] != version:
                spec = reviews.change(
                    pid,
                    "inherit-version",
                    dict(expected_version=version, spec_id=spec["id"], base_version=spec["version"]),
                    actor="steward",
                )["specification"]
            parent_info = pipeline.db.board.info(rid) or {}
            parent_job = pipeline._read(parent_info["job"]) if parent_info.get("job") else {}
            parent_settings = parent_job.get("settings", {})
            cfg = dict(
                engine="outcome",
                studio=body.get("studio", parent_settings.get("studio", False)),
                ui_preview=body.get("ui_preview", parent_settings.get("ui_preview", "auto")),
                skill_network=body.get("skill_network", False),
                research_mode=body.get("research_mode", parent_settings.get("research_mode", "local")),
                task_models=body.get("task_models", parent_settings.get("task_models")),
                quota_fallback=body.get("quota_fallback"),
                parallel=parent_settings.get("parallel", 0),
                max_calls=parent_settings.get("max_calls", 160),
                max_seconds=parent_settings.get("max_seconds", 14400),
                mode="real",
                gates=["spec"],
                goal_only=not data["review"].get("drafts"),
                discussion_mode="classic",
            )
            start = pipeline.start(
                None,
                cfg,
                project_id=pid,
                phase=len({r["run_id"] for r in history}) + 1,
                prior_messages=[dict(role="user", text=message, time=time())],
                defer_revision=True,
            )
            key = start["id"]
            pipeline._update(
                key,
                revision_base_commit=source_update["commit"] if source_update else parent,
                source_update=source_update,
                build_material=build_material,
                revision_base_run=rid,
                revision_parent_release=release["release_id"],
                title=message.strip()[:70],
                markdown=data["review"]["requirement"]["markdown"],
                target=service.target(pid),
            )
            pipeline._message(
                key,
                "steward",
                (f"保留 {rid} 的要求和原交付，接入后续 {source_update['commits']} 次提交。"
                 f"从 {source_update['commit'][:10]} 开始开发，新增内容需要独立验收。")
                if source_update else f"从 {rid} 的交付 {release['release_id'][:8]} 继承代码和已确认要求，保留其他版本。",
            )
            return pipeline._begin_project_revision(key, message, follow_gates=True)
        except BaseException:
            reviews.projects[pid] = state
            raise
