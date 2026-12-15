"""Learn from checked workbench results without sharing project source or model output."""
import json
import logging
import re
import sqlite3
from .execution_context import fingerprint


LIBRARY = "end-runtime-library"
AUTHOR = "runtime-observer"
REVIEWER = "runtime-validator"

ROLES = {
    "plan": ("规划数字人", "任务分解与依赖", "按规格核对每项交付、接口责任和可执行的验收路径。"),
    "develop": ("开发数字人", "模块实现与局部修复", "优先复用已批准的接口。根据失败检查修复责任文件，保留其余行为。"),
    "integrate": ("集成数字人", "入口、打包与模块联通", "核对当前提交的真实模块签名和运行入口，运行适用的集成检查。"),
    "review": ("复核数字人", "规格与实测证据", "用当前提交的检查结果核对规格。依据不足时明确缺少的证据。"),
    "docs": ("交付数字人", "使用说明与交付记录", "以实际产物和执行结果为准，列清启动方式和未实测的项目。"),
}

# Shared text is maintained by the workbench. Run identifiers, file paths, user input,
# exceptions, source code, and generated repair instructions stay in the source project.
RULES = {
    "PYTHON": ("Python 校验", ("Python", ".py", "语法检查", "SyntaxError"),
               "生成的 Python 文件含无效语法或额外说明文字。",
               "只保留完整文件正文，按诊断行修复并重跑编译检查。",
               "Python 编译检查通过。", "python_compile"),
    "JSON": ("结构化产物", ("JSON", ".json", "解析失败"),
             "生成的 JSON 文件无法解析。",
             "按解析失败位置修正结构，并保留规格要求的字段和引用。",
             "同一文件通过 JSON 解析。", "json_parse"),
    "API": ("模块接口", ("上游接口", "参数", "unexpected keyword argument", "无法从"),
            "调用方的导入或参数与上游模块不一致。",
            "读取当前已批准的上游实现和函数签名，修正调用方，再检查实际联通。",
            "基于当前上游源码进行的调用签名检查通过。", "python_upstream"),
    "FONT": ("PDF 字体", ("ReportLab", "TTFont", "中文字体", "PDF"),
             "字体构造或注册参数与 PDF 库接口不一致。",
             "用 ReportLab 的 TTFont(注册名, 字体路径) 注册现有字体，绘制时使用同一注册名，再验证真实导出。",
             "字体 API 静态检查通过。实际 PDF 另行验收。", "reportlab_api"),
    "GUI": ("桌面入口", ("Tkinter", "桌面", "desktop_main", "窗口"),
            "窗口初始化失败，集成入口被阻塞。",
            "按已实现的窗口工厂签名初始化真实窗口，检查窗口可见后关闭。",
            "实际窗口探针成功退出。", "desktop_window"),
    "WEB": ("Web 启动", ("Web", "健康检查", "/health"),
            "运行入口未启动或健康检查未返回成功。",
            "使用约定入口和端口启动真实服务，检查健康请求的响应状态。",
            "启动探针观测到健康检查成功。", "web_health"),
    "CLI": ("命令行启动", ("CLI", "命令行", "--help"),
            "命令行入口退出失败或缺少帮助输出。",
            "使用模块入口处理 --help，输出帮助并正常退出，再实测主要命令。",
            "命令行帮助探针成功退出并有输出。", "cli_help"),
    "EXE": ("Windows 交付", ("Windows", "EXE", "PyInstaller", "打包"),
            "源码自测、打包或构建后的入口实跑失败。",
            "先用命令日志定位失败步骤。修复后重新构建，并以同一提交的真实 EXE 和实跑结果作为验收依据。",
            "构建和必需的实跑检查通过，产物 SHA-256 已记录。", "windows_package"),
}


class RuntimeMemory:
    def __init__(self, store):
        self.store = store
        self.memory = store.memory
        with store.tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS workspace_learning (
                project_id TEXT NOT NULL, run_id TEXT NOT NULL, task_id TEXT NOT NULL,
                attempt_id TEXT NOT NULL, check_id TEXT NOT NULL, path TEXT NOT NULL,
                state TEXT NOT NULL, rule TEXT, commit_sha TEXT, profile_id TEXT, checked_at TEXT NOT NULL,
                conditions TEXT NOT NULL,
                PRIMARY KEY (run_id, task_id, attempt_id, check_id, path, state))""")
            db.execute("CREATE INDEX IF NOT EXISTS workspace_learning_project ON workspace_learning(project_id, checked_at)")
            db.execute("CREATE INDEX IF NOT EXISTS workspace_learning_attempt ON workspace_learning(attempt_id)")
            db.execute("""CREATE TABLE IF NOT EXISTS workspace_profile_lessons (
                project_id TEXT NOT NULL, profile_id TEXT NOT NULL, rule TEXT NOT NULL,
                run_id TEXT NOT NULL, task_id TEXT NOT NULL, attempt_id TEXT NOT NULL, commit_sha TEXT NOT NULL,
                recoveries INTEGER NOT NULL, checked_at TEXT NOT NULL,
                PRIMARY KEY (project_id, profile_id, rule))""")
            if not db.execute("SELECT 1 FROM dm_roles WHERE project=?", (LIBRARY,)).fetchone():
                self.memory.bootstrap(LIBRARY, REVIEWER)
                self.memory.grant(LIBRARY, REVIEWER, AUTHOR, "member")
            for key in RULES:
                if not db.execute("SELECT 1 FROM dm_records WHERE id=?", (self.card_id(key),)).fetchone():
                    self._publish(db, key, recovered=False)

    @staticmethod
    def card_id(key):
        return f"EXP-AUTO-{key}"

    def _publish(self, db, key, *, recovered):
        domain, tags, problem, correction, condition, _ = RULES[key]
        id_ = self.card_id(key)
        if db.execute("SELECT 1 FROM dm_revoked WHERE id=?", (id_,)).fetchone():
            return
        latest = db.execute("SELECT version,body FROM dm_records WHERE id=? ORDER BY version DESC LIMIT 1", (id_,)).fetchone()
        previous = latest["version"] if latest else 0
        if previous:
            status = db.execute("SELECT state FROM dm_status WHERE id=? AND version=?", (id_, previous)).fetchone()
            if status and status["state"] != "published":
                return
        recoveries = (json.loads(latest["body"]).get("recoveries", 0) if latest else 0) + int(recovered)
        evidence = (f"累计记录 {recoveries} 次同一任务、同一文件和检查的失败及后续通过。"
                    if recovered else "内置经验，依据工作台的检查规则和验收条件整理。")
        source = self.memory.save(f"{id_}-E{previous + 1}", "artifact", LIBRARY, AUTHOR,
                                  {"evidence": evidence}, visibility="project")
        source = self.memory.publish(LIBRARY, REVIEWER, source, source["version"], "仅共享检查类别和验证结论")
        body = dict(origin="runtime_memory", domain=domain, tags=list(tags), problem=problem, trigger=problem,
                    cause="对应的工作台检查未满足通过条件。", correction=correction, pass_condition=condition,
                    evidence=evidence, evidence_state="pilot" if recovered else "walkthrough",
                    recoveries=recoveries, sources=[source])
        ref = self.memory.save(id_, "experience", LIBRARY, AUTHOR, body, "project", previous)
        self.memory.publish(LIBRARY, REVIEWER, ref, ref["version"], "通过工作台记忆规则校验")

    def update_baseline(self, project_id, actor):
        """Advance the managed rules while keeping explicitly selected cards pinned."""
        with self.store.tx() as db:
            row = db.execute("SELECT refs FROM dm_baselines WHERE project=?", (project_id,)).fetchone()
            if row is None:
                return
            refs = json.loads(row["refs"])
            managed = {self.card_id(key) for key in RULES}
            updated = [ref for ref in refs if ref["id"] not in managed]
            for id_ in sorted(managed):
                row = db.execute(
                    "SELECT r.version, s.state FROM dm_records r LEFT JOIN dm_status s USING(id,version)"
                    " WHERE r.id=? AND r.project=? AND r.visibility='published'"
                    " AND NOT EXISTS (SELECT 1 FROM dm_revoked v WHERE v.id=r.id)"
                    " ORDER BY r.version DESC LIMIT 1", (id_, LIBRARY)).fetchone()
                if row and row["state"] == "published":
                    ref = dict(id=id_, version=row["version"])
                    try:
                        self.memory.read(id_, ref["version"], project_id, actor, "execution")
                    except (PermissionError, KeyError):
                        continue
                    updated.append(ref)
            if updated != refs:
                db.execute("UPDATE dm_baselines SET refs=? WHERE project=?",
                           (json.dumps(updated, ensure_ascii=False), project_id))

    def seed_profiles(self, project_id):
        existing = self.store.db.execute(
            "SELECT id,payload FROM workspace_profiles WHERE project_id=?", (project_id,)).fetchall()
        ids = {row["id"] for row in existing}
        if all(f"DEFAULT-{role}" in ids for role in ROLES):
            return
        with self.store.tx() as db:
            roles = {json.loads(row["payload"]).get("task_role") for row in db.execute(
                "SELECT payload FROM workspace_profiles WHERE project_id=?", (project_id,))}
            for role, (name, domain, focus) in ROLES.items():
                id_ = f"DEFAULT-{role}"
                profile = dict(id=id_, name=name, role=name, domain=domain, focus=focus, version=1,
                               task_role="" if role in roles else role, history="按工作台执行角色自动初始化")
                db.execute("INSERT OR IGNORE INTO workspace_profiles VALUES(?,?,?)",
                           (project_id, id_, json.dumps(profile, ensure_ascii=False)))

    def observations(self, project_id):
        return [dict(row) for row in self.store.db.execute(
            "SELECT run_id,task_id,attempt_id,check_id,path,state,commit_sha,checked_at"
            " FROM workspace_learning WHERE project_id=? ORDER BY checked_at DESC, rowid DESC LIMIT 30",
            (project_id,))]

    def backfill(self, project_id):
        """Read recent historical check records when opening the memory panel."""
        ids = [row["id"] for row in self.store.db.execute(
            "SELECT a.id FROM attempts a JOIN runs r ON r.id=a.run_id JOIN attempt_validation v ON v.attempt_id=a.id"
            " WHERE r.project_id=? AND a.worker_id='workspace-worker' AND a.checkout_commit IS NOT NULL"
            " AND (a.state='failed' OR EXISTS(SELECT 1 FROM artifacts p WHERE p.attempt_id=a.id AND p.status='approved'))"
            " AND NOT EXISTS(SELECT 1 FROM workspace_learning l WHERE l.attempt_id=a.id)"
            " AND EXISTS(SELECT 1 FROM json_each(v.checks) c"
            " WHERE json_extract(c.value,'$.status') IN ('passed','failed'))"
            " ORDER BY a.ended_at DESC,a.rowid DESC LIMIT 60", (project_id,))]
        for attempt_id in reversed(ids):
            self.observe_attempt(attempt_id)

    def profile_stats(self, project_id):
        return {row["profile_id"]: dict(passed=row["passed"], failed=row["failed"], last=row["last"])
                for row in self.store.db.execute(
                    "SELECT profile_id, SUM(state='passed') AS passed, SUM(state='failed') AS failed,"
                    " MAX(checked_at) AS last FROM workspace_learning WHERE project_id=? AND profile_id IS NOT NULL"
                    " GROUP BY profile_id", (project_id,))}

    def profile_calls(self, project_id):
        return {row["profile"]: row["calls"] for row in self.store.db.execute(
            "SELECT json_extract(e.payload,'$.profile.id') AS profile, COUNT(*) AS calls"
            " FROM runs r JOIN events e ON e.run_id=r.id WHERE r.project_id=? AND e.type='worker.model_requested'"
            " AND json_extract(e.payload,'$.profile.id') IS NOT NULL GROUP BY profile", (project_id,))}

    def profile_lessons(self, project_id):
        lessons = {}
        for row in self.store.db.execute(
                "SELECT l.* FROM workspace_profile_lessons l"
                " JOIN dm_records r ON r.id='EXP-AUTO-' || l.rule AND r.project=?"
                " AND r.version=(SELECT MAX(version) FROM dm_records WHERE id=r.id)"
                " JOIN dm_status s ON s.id=r.id AND s.version=r.version AND s.state='published'"
                " WHERE l.project_id=? AND NOT EXISTS(SELECT 1 FROM dm_revoked v WHERE v.id=r.id)"
                " ORDER BY l.checked_at DESC, l.rule", (LIBRARY, project_id)):
            fields = RULES.get(row["rule"])
            if fields:
                lessons.setdefault(row["profile_id"], []).append({
                    "card_id": self.card_id(row["rule"]), "domain": fields[0], "correction": fields[3],
                    **{key: row[key] for key in ("recoveries", "run_id", "task_id", "attempt_id", "commit_sha")},
                })
        return lessons

    def observe_attempt(self, attempt_id):
        """Called after report/approval. A replay or a non-real candidate is harmless."""
        try:
            with self.store.tx() as db:
                attempt = db.execute(
                    "SELECT a.*,r.project_id,v.checks FROM attempts a JOIN runs r ON r.id=a.run_id"
                    " JOIN plans p ON p.project_id=r.project_id AND p.id=r.plan_id AND p.version=r.plan_version"
                    " JOIN attempt_validation v ON v.attempt_id=a.id WHERE a.id=? AND a.worker_id='workspace-worker'"
                    " AND p.base_commit IS NOT NULL AND a.checkout_commit IS NOT NULL"
                    " AND a.state IN ('failed','succeeded')", (attempt_id,)).fetchone()
                if attempt is None or attempt["provider"] == "mock":
                    return
                observed = db.execute(
                    "SELECT json_extract(payload,'$.profile.id') FROM events WHERE run_id=? AND attempt_id=?"
                    " AND type='worker.model_requested' ORDER BY seq LIMIT 1",
                    (attempt["run_id"], attempt_id)).fetchone()
                profile_id = observed[0] if observed else None
                commits = {row["commit_sha"] for row in db.execute(
                    "SELECT a.commit_sha FROM artifacts a WHERE a.attempt_id=? AND a.status='approved'"
                    " AND a.origin='agent' AND a.commit_sha IS NOT NULL"
                    " AND NOT EXISTS (SELECT 1 FROM artifacts b WHERE b.id=a.id AND b.run_id=a.run_id"
                    " AND b.version>a.version AND b.status='approved')", (attempt_id,))}
                for check in json.loads(attempt["checks"]):
                    if check["status"] == "passed":
                        if check.get("commit_sha") not in commits:
                            continue
                        if check.get("kind") in {"web_health", "desktop_window", "cli_help"} and check.get("exit_code") != 0:
                            continue
                    elif check["status"] != "failed" or attempt["state"] != "failed":
                        continue
                    self._observe_check(db, attempt, profile_id, check)
        except (sqlite3.Error, ValueError, TypeError, KeyError, PermissionError):
            logging.exception("Could not update execution memory for %s", attempt_id)

    def observe_build(self, run_id, task_id, commit, result=None):
        if not run_id or not task_id:
            return
        try:
            with self.store.tx() as db:
                if result is not None:
                    if (not isinstance(result, dict) or result.get("source_commit") != commit
                            or result.get("build_exit_code") != 0 or result.get("self_test_exit_code") != 0
                            or not result.get("sha256")):
                        return
                attempt = db.execute(
                    "SELECT a.*,r.project_id FROM attempts a JOIN runs r ON r.id=a.run_id"
                    " JOIN artifacts p ON p.attempt_id=a.id AND p.commit_sha=?"
                    " WHERE a.run_id=? AND a.task_id=? AND a.state='succeeded' AND p.status IN ('draft','approved')"
                    " ORDER BY a.number DESC LIMIT 1", (commit, run_id, task_id)).fetchone()
                if attempt:
                    from .store import _stamp
                    stamp = _stamp(self.store.now())
                    status = "passed" if result is not None else "failed"
                    self._observe_check(db, dict(attempt, ended_at=stamp), None, {
                        "check_id": "windows_package", "kind": "windows_package", "path": "Windows EXE",
                        "commit_sha": commit, "status": status,
                    })
        except (sqlite3.Error, ValueError, TypeError, KeyError, PermissionError):
            logging.exception("Could not record Windows delivery evidence for %s", run_id)

    def _observe_check(self, db, attempt, profile_id, check):
        state, path, check_id = check["status"], check.get("path"), check["check_id"]
        if not isinstance(path, str) or not 0 < len(path) <= 240 or len(check_id) > 240 or not attempt["ended_at"]:
            return
        kind = check.get("kind")
        if kind == "source_validation" and state == "failed":
            message = str(check.get("detail", ""))
            if "Python 语法检查未通过" in message and path.endswith(".py"):
                kind = "python_compile"
            elif "JSON 解析失败" in message and path.endswith(".json"):
                kind = "json_parse"
            elif "reportlab.pdfbase.ttfonts.TTFont" in message and path.endswith(".py"):
                kind = "reportlab_api"
            elif path.endswith(".py") and re.search(r"第 \d+ 行(?:不符合 [\w.]+\.[\w]+\(|无法从 [\w.]+ 导入)", message):
                kind = "python_upstream"
        rule = next((key for key, fields in RULES.items() if fields[-1] == kind), None)
        conditions = fingerprint(kind, check.get("image"), check.get("command"))
        recorded = db.execute("INSERT OR IGNORE INTO workspace_learning VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                              (attempt["project_id"], attempt["run_id"], attempt["task_id"], attempt["id"],
                               check_id, path, state, rule, check.get("commit_sha"), profile_id,
                               attempt["ended_at"], conditions))
        if not (recorded.rowcount and rule and state == "passed"):
            return
        previous = db.execute(
            "SELECT state,commit_sha,profile_id FROM workspace_learning WHERE run_id=? AND task_id=? AND rule=?"
            " AND path=? AND conditions=? AND rowid<>? AND checked_at<=? ORDER BY checked_at DESC,rowid DESC LIMIT 1",
            (attempt["run_id"], attempt["task_id"], rule, path, conditions,
             recorded.lastrowid, attempt["ended_at"])).fetchone()
        if previous and previous["state"] == "failed" and previous["commit_sha"] != check.get("commit_sha"):
            self._publish(db, rule, recovered=True)
            if profile_id and profile_id == previous["profile_id"] and check.get("commit_sha"):
                db.execute(
                    "INSERT INTO workspace_profile_lessons VALUES (?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(project_id,profile_id,rule) DO UPDATE SET recoveries=recoveries+1,"
                    " run_id=excluded.run_id,task_id=excluded.task_id,attempt_id=excluded.attempt_id,"
                    " commit_sha=excluded.commit_sha,checked_at=excluded.checked_at",
                    (attempt["project_id"], profile_id, rule, attempt["run_id"], attempt["task_id"],
                     attempt["id"], check["commit_sha"], 1, attempt["ended_at"]))
