"""Progress and delivery services for the local workbench."""
import hashlib
import json
import os
from pathlib import Path
import re
from shutil import copyfile
import subprocess
from tempfile import TemporaryDirectory

from .candidate_checks import inspect_image, run_check
from threading import Lock
from time import monotonic
from uuid import uuid4

from .contracts import InvalidReference, InvalidState, NotFound
from .gitcheck import CommitVerifier
from .project_profile import exam_export_format
from .team_plan import project_profile, requires_windows_exe


class Progress:
    """Publish observable work milestones without saving model prompts or reasoning."""

    def __init__(self):
        self.entries = {}
        self.lock = Lock()

    def record(self, key, label, seconds=0):
        if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9.-]{1,100}", key):
            return
        with self.lock:
            now = monotonic()
            stages = self.entries.setdefault(key, [])
            stages.append((label, now, seconds))
            del stages[:-16]
            if len(self.entries) > 150:
                self.entries.pop(next(iter(self.entries)))

    def read(self, key):
        with self.lock:
            return [dict(label=label, elapsed_seconds=int(monotonic()-started), timeout_seconds=seconds)
                    for label, started, seconds in self.entries.get(key, [])]


class ProjectDelivery:
    def __init__(self, database):
        self.database = database
        database.db.execute("CREATE TABLE IF NOT EXISTS workspace_targets "
                            "(project_id TEXT PRIMARY KEY, path TEXT NOT NULL, repo TEXT UNIQUE)")

        database.db.execute("CREATE TABLE IF NOT EXISTS workspace_takeovers "
                            "(project_id TEXT PRIMARY KEY, baseline TEXT NOT NULL, evidence TEXT NOT NULL)")
        database.db.execute("CREATE TABLE IF NOT EXISTS workspace_model_budgets "
                            "(project_id TEXT PRIMARY KEY, budget REAL NOT NULL)")
        database.db.execute("CREATE TABLE IF NOT EXISTS workspace_releases "
                            "(project_id TEXT NOT NULL, run_id TEXT NOT NULL, payload TEXT NOT NULL, "
                            "PRIMARY KEY(project_id, run_id))")

        from .outcome.delivery import SCHEMA
        for statement in SCHEMA.split(";"):
            if statement.strip():
                database.db.execute(statement)

    def releases(self, project_id):
        # The old table remains a last-per-run index, also readable after rollback.
        releases = {}
        for table in ("release_receipts","workspace_releases"):
            for row in self.database.db.execute(
                    f"SELECT payload FROM {table} WHERE project_id=? ORDER BY rowid DESC",(project_id,)):
                item = json.loads(row["payload"])
                releases.setdefault(item["release_id"],item)
        return list(releases.values())

    def remember_release(self, project_id, run_id, artifact):
        if not run_id or not artifact or not artifact.get("release_id"):
            return
        conflict = ("DO UPDATE SET payload=excluded.payload"
                    if artifact.get("release_directory") else "DO NOTHING")
        with self.database.tx() as db:
            if artifact.get("release_directory"):
                old = db.execute("SELECT payload FROM workspace_releases WHERE project_id=? AND run_id=?",
                                 (project_id,run_id)).fetchone()
                history = ([json.loads(old["payload"])] if old else []) + [{**artifact,"run_id":run_id}]
                for item in history:
                    if item.get("release_directory"):
                        db.execute("INSERT OR IGNORE INTO release_receipts VALUES(?,?,?,?)",
                                   (project_id,item["release_id"],run_id,json.dumps(item,ensure_ascii=False)))
            db.execute("INSERT INTO workspace_releases VALUES(?,?,?) ON CONFLICT(project_id,run_id) " + conflict,
                       (project_id, run_id, json.dumps({**artifact, "run_id":run_id}, ensure_ascii=False)))

    def release_file(self, project_id, release_id, name):
        return self.release_download(project_id, release_id, name)[0]

    def release_download(self, project_id, release_id, name):
        release = next((item for item in self.releases(project_id) if item["release_id"] == release_id), None)
        if not release or name not in release.get("release_files", []) or not release.get("release_directory"):
            raise NotFound("这次交付没有归档该文件。")
        root = Path(release["release_directory"])
        path = root / name
        if (not root.is_absolute() or root.name != release_id or root.parent.name != "releases"
                or root.resolve() != root or path.is_symlink() or path.resolve().parent != root or not path.is_file()):
            raise NotFound("找不到归档文件。请检查交付目录是否被移动。")
        expected = release.get("hashes",{}).get(name)
        if expected and self._file_sha256(path)!=expected:
            raise InvalidState("归档文件摘要不符，已阻止下载。", failure_code="ARCHIVE_MISMATCH")
        label = (release.get("products") or {}).get(name)
        if isinstance(label, str) and label:
            original = label.replace("\\", "/").split("/")[-1]
            if original not in ("", ".", "..") and not any(ord(c)<32 for c in original):
                return path, original
        return path, name

    def budget(self, project_id):
        row = self.database.db.execute(
            "SELECT budget FROM workspace_model_budgets WHERE project_id=?", (project_id,)).fetchone()
        return row["budget"] if row else None

    def set_budget(self, project_id, budget):
        with self.database.tx() as db:
            db.execute("INSERT INTO workspace_model_budgets VALUES(?,?) "
                       "ON CONFLICT(project_id) DO UPDATE SET budget=excluded.budget", (project_id, budget))

    def target(self, project_id):
        row = self.database.db.execute("SELECT * FROM workspace_targets WHERE project_id=?",
                                       (project_id,)).fetchone()
        target = dict(path=row["path"], repo=row["repo"]) if row else dict(path="", repo=None)
        if target["path"]:
            target["delivery_directory"] = str(Path(target["path"]) / self.delivery_name(project_id))
        baseline = self.database.db.execute("SELECT baseline,evidence FROM workspace_takeovers WHERE project_id=?", (project_id,)).fetchone()
        if baseline:
            target["takeover"] = dict(commit=baseline["baseline"], **json.loads(baseline["evidence"]))
        return target

    def verifier(self, project_id):
        repo = self.target(project_id)["repo"]
        return CommitVerifier(repo) if repo else self.database.verifier

    @staticmethod
    def _location(value):
        if (not isinstance(value, str) or not value.strip() or len(value) > 500
                or value.strip().startswith(("\\\\", "//"))):
            raise InvalidReference("请填写本机的完整文件夹路径。")
        path = Path(value.strip()).expanduser()
        if not path.is_absolute():
            raise InvalidReference("请填绝对路径，例如 D:\\Projects\\MyApp。")
        path = path.resolve()
        source = Path(__file__).resolve().parents[1]
        if path == path.parent or path == source or path.is_relative_to(source):
            raise InvalidReference("请选择磁盘根目录和本工作台源码以外的文件夹。")
        if path.exists() and not path.is_dir():
            raise InvalidReference("请选择文件夹。")
        return path

    def configure(self, project_id, value, real, intent=None, *, delivery_path=None):
        path = self._location(value)
        old = self.target(project_id)
        repo = old["repo"]
        output = self._location(delivery_path) if delivery_path is not None else (
            Path(old["path"]) if real and old["path"] else path)
        if intent not in (None, "new", "existing") or intent and not real:
            raise InvalidReference("请选择有效的仓库绑定方式。")
        if intent == "existing" and not (path / ".git").exists():
            raise InvalidReference("接手项目需要选择已有 Git 仓库根目录。", failure_code="EXISTING_REPOSITORY_REQUIRED")
        if real:
            name = str(path)
            changing = bool(repo and Path(repo) != path)
            if changing and self.database.db.execute(
                    "SELECT 1 FROM plans WHERE project_id=? AND base_commit IS NOT NULL", (project_id,)).fetchone():
                raise InvalidState("这个项目已有绑定仓库的执行计划。你仍可修改交付目录。",
                                   failure_code="REPOSITORY_ALREADY_BOUND")
            other = self.database.db.execute("SELECT 1 FROM workspace_targets WHERE repo=? AND project_id<>?",
                                             (name, project_id)).fetchone()
            if other:
                raise InvalidReference("这个 Git 仓库已绑定另一个项目。请选择本项目自己的仓库或空文件夹。",
                                       failure_code="PROJECT_REPOSITORY_CONFLICT", path=name)
            if intent == "new" and (path / ".git").exists() and (not repo or changing):
                raise InvalidReference("该目录已有 Git 项目，请选择「使用已有仓库」。")
            if not (path / ".git").exists():
                if path.exists() and (not path.is_dir() or any(
                        item.name != self.delivery_name(project_id) for item in path.iterdir())):
                    raise InvalidReference("用于真实执行的目录必须是 Git 仓库或空文件夹。")
                path.mkdir(parents=True, exist_ok=True)
                self._git(path, "init")
                self._git(path, "-c", "user.name=SE Agent", "-c", "user.email=se-agent@local",
                          "commit", "--allow-empty", "-m", "Initialize project workspace")
            verifier = CommitVerifier(path)
            verifier._git("rev-parse", "--verify", "HEAD")
            output.mkdir(parents=True, exist_ok=True)
            if changing:
                self.database.db.execute("DELETE FROM workspace_takeovers WHERE project_id=?", (project_id,))
            if intent == "existing" and (changing or not old.get("takeover")):
                head = verifier.head()
                files = verifier._git("ls-tree", "-r", "--name-only", head).splitlines()
                tests = [f for f in files if f.startswith(("tests/", "test/")) or ".test." in f]
                evidence = dict(source_paths=files[:200], tracked_files=len(files), test_files=tests, test_status="尚未运行")
                self.database.db.execute("INSERT OR IGNORE INTO workspace_takeovers VALUES(?,?,?)",
                                         (project_id, head, json.dumps(evidence, ensure_ascii=False)))
            repo = name
        else:
            output.mkdir(parents=True, exist_ok=True)
        self.database.db.execute("INSERT INTO workspace_targets VALUES (?,?,?) "
                                 "ON CONFLICT(project_id) DO UPDATE SET path=excluded.path,repo=excluded.repo",
                                 (project_id, str(output), repo))
        return self.target(project_id)

    def measure_baseline(self, project_id, target):
        baseline = target.get("takeover")
        if not baseline or ("checks" in baseline and all(
                c["status"] != "unavailable" for c in baseline["checks"])):
            return
        paths = baseline["test_files"]
        suites = []
        for directory in ("tests", "test"):
            if any(p.startswith(directory + "/") and Path(p).match("test_*.py") for p in paths):
                suites.append(("python", directory, ["python", "-B", "-m", "unittest", "discover", "-s", directory]))
        node_files = [p for p in paths if p.endswith((".test.js", ".test.mjs", ".test.cjs"))]
        if node_files:
            suites.append(("node", "node tests", ["node", "--test", *node_files]))
        checks = []
        with TemporaryDirectory(prefix="se-baseline-") as temp:
            tree = Path(temp) / "source"
            for runtime, name, command in suites:
                image, detail = inspect_image((runtime,), project_id=project_id)
                if image is None:
                    checks.append(dict(path=name, status="unavailable", detail=detail))
                    continue
                if not tree.exists():
                    self._git(Path(temp), "clone", "--quiet", "--no-local", "--no-checkout", "--",
                              target["repo"], str(tree))
                    self._git(tree, "checkout", "--quiet", "--detach", baseline["commit"])
                checks.append(run_check(tree, image, "unit_tests", name, command))
        evidence = {k:v for k,v in baseline.items() if k != "commit"}
        evidence.update(checks=checks, test_status=("未识别可直接运行的测试套件" if not checks else
            "；".join(c["path"] + " " + c["status"] for c in checks)))
        with self.database.tx() as db:
            db.execute("UPDATE workspace_takeovers SET evidence=? WHERE project_id=? AND baseline=?",
                       (json.dumps(evidence, ensure_ascii=False), project_id, baseline["commit"]))
        baseline.update(evidence)

    @staticmethod
    def _git(path, *args):
        result = subprocess.run(["git", "-C", str(path), *args], capture_output=True,
                                encoding="utf-8", errors="replace", timeout=15)
        if result.returncode:
            raise InvalidState("Git 初始化失败。请检查 Git 和文件夹权限。")

    @staticmethod
    def delivery_name(project_id):
        return "SE-Agent-交付-" + project_id[:8]

    @staticmethod
    def windows_delivery_names(markdown):
        requirement = {"markdown": markdown}
        if not requires_windows_exe(requirement):
            return []
        names = re.findall(r"(?<![A-Za-z0-9_-])[A-Za-z0-9][A-Za-z0-9_-]*\.exe(?![A-Za-z0-9_])", markdown, re.IGNORECASE)
        return list({name.casefold(): name for name in names}.values()) or (
            ["ConsoleApp.exe"] if project_profile(requirement) == "cli" else
            ["MathExamGenerator.exe"] if "计算题" in markdown else ["DesktopApp.exe"])

    @classmethod
    def _check_windows_delivery(cls, root, markdown, *, expected_commit=None, decisions=()):
        names = cls.windows_delivery_names(markdown)
        if not names:
            return []
        evidence_name = "acceptance.json"
        cli = project_profile({"markdown": markdown}) == "cli"
        required = [*names, "README.md", evidence_name, "build.log", "self-test.log"]
        if not cli:
            required += ["gui-verification.md", "gui-test.log"]

        def blocked(message, paths, stage):
            raise InvalidState(message, failure_code="DELIVERY_EVIDENCE_INVALID",
                               paths=paths, responsible_stage=stage, directory=str(root))

        def is_present(name):
            file = root / name
            return not file.is_symlink() and file.is_file() and file.stat().st_size > 0

        missing_exes = [name for name in names if not is_present(name)]
        if missing_exes:
            blocked("交付未完成，缺少实际构建的 EXE：" + "、".join(missing_exes), missing_exes, "build")
        missing = [name for name in required if not is_present(name)]
        if missing:
            blocked("交付未完成，缺少文件：" + "、".join(missing), missing, "verification")
        try:
            evidence = json.loads((root / evidence_name).read_text(encoding="utf-8-sig"))
        except (ValueError, OSError) as error:
            blocked(f"无法读取验收记录：{error}", [evidence_name], "verification")
        if (not isinstance(evidence, dict)
                or not isinstance(evidence.get("build_command"), str) or not evidence["build_command"].strip()
                or any(type(evidence.get(key)) is not int or evidence[key] != 0
                       for key in ("build_exit_code", "self_test_exit_code"))
                or (not cli and evidence.get("gui_verified") is not True)
                or (cli and evidence.get("binary_probe") != "--help")
                or not isinstance(evidence.get("sha256"), dict)):
            blocked("验收记录须包含构建命令、成功退出码、GUI 实跑结果和 EXE SHA-256。",
                    [evidence_name], "verification")
        if expected_commit and evidence.get("source_commit") != expected_commit:
            blocked("构建证据对应的源码与当前验收提交不同，请重新构建。", [evidence_name], "verification")
        windows_tests = evidence.get("windows_acceptance", [])
        if not isinstance(windows_tests, list):
            blocked("Windows EXE 验收记录格式无效。", [evidence_name], "verification")
        for check in windows_tests:
            name = check.get("log", "") if isinstance(check, dict) else ""
            if (not isinstance(name, str) or not re.fullmatch(r"windows-acceptance-[1-9]\d*\.log", name)
                    or check.get("exit_code") != 0 or not is_present(name)):
                blocked("Windows EXE 验收日志缺失或测试未通过。", [evidence_name], "verification")
            required.append(name)
        tested_exports = evidence.get("tested_exports")
        export_format = exam_export_format({"markdown": markdown}, decisions)
        if tested_exports is not None or export_format:
            if export_format is None and isinstance(tested_exports, dict):
                export_format = next((suffix for suffix in ("pdf", "txt")
                                      if set(tested_exports) == {f"self-test-exam.{suffix}", f"gui-test-exam.{suffix}"}), None)
            paths = [f"{label}-exam.{export_format}" for label in ("self-test", "gui-test")]
            if not isinstance(tested_exports, dict) or set(tested_exports) != set(paths):
                blocked("验收记录必须包含两次实际导出的试卷。", paths, "verification")
            for name in paths:
                if (not is_present(name) or (root / name).stat().st_size > 16 * 1024 * 1024
                        or hashlib.sha256((root / name).read_bytes()).hexdigest() != tested_exports[name]):
                    blocked(f"功能验收产物缺失或已变化：{name}", [name], "verification")
            required.extend(paths)
        for name in names:
            digest = hashlib.sha256()
            with (root / name).open("rb") as binary:
                if binary.read(2) != b"MZ":
                    blocked(f"{name} 缺少 Windows 可执行文件标头。", [name], "build")
                binary.seek(0)
                for chunk in iter(lambda: binary.read(1024 * 1024), b""):
                    digest.update(chunk)
            if evidence["sha256"].get(name) != digest.hexdigest():
                blocked(f"{name} 的 SHA-256 与验收记录不符。", [name, evidence_name], "verification")
            if cli:
                continue
            gui_record = (root / "gui-verification.md").read_text(encoding="utf-8-sig")
            if f"SHA-256: {digest.hexdigest()}" not in gui_record.splitlines():
                blocked(f"{name} 的 GUI 验收记录缺少匹配的 SHA-256。", ["gui-verification.md"], "verification")
        return required

    def export(self, project, *, require_delivery_evidence=False, expected_commit=None):
        review, planning, run = (project[k] for k in ("review", "planning", "run"))
        if run and run.get("state")=="completed" and (settings := self.database.board.info(run["id"])):
            from .outcome.delivery import publish
            return publish(self,project,settings)
        target = self.target(review["id"])
        windows_release = self.windows_delivery_names(review["requirement"]["markdown"])
        completed_run = bool(run and run["state"] == "completed")
        if windows_release and completed_run and not require_delivery_evidence:
            published = next((item for item in self.releases(review["id"]) if item["run_id"] == run["id"]), None)
            if published:
                return published
            raise InvalidState("这次 Windows 运行还没有发布交付包，请从交付阶段完成验收。")
        if not target["path"]:
            raise InvalidState("先选择一个保存文件夹。")
        parent = Path(target["path"])
        root = parent / self.delivery_name(review["id"])
        if root.is_symlink() or root.resolve().parent != parent:
            raise InvalidState("交付目录不能指向其他位置。")
        root.mkdir(exist_ok=True)
        decisions = (review.get("specification") or {}).get("decisions", [])
        verified_files = (self._check_windows_delivery(root, review["requirement"]["markdown"],
                                                       expected_commit=expected_commit, decisions=decisions)
                          if require_delivery_evidence else [])
        files = {"requirement.md": review["requirement"]["markdown"]}
        if review["specification"]:
            files["specification.md"] = review["specification"]["markdown"]
        if planning:
            files["task.md"] = planning["task_markdown"]
            files["workflow.json"] = json.dumps(planning["plan"], ensure_ascii=False, indent=2)
        files["project-delivery.json"] = json.dumps(project, ensure_ascii=False, indent=2)
        if run:
            for task in run["tasks"].values():
                for artifact in task["artifacts"]:
                    if artifact["kind"] == "text" and artifact["status"] == "approved":
                        name = f"{task['task_id']}-{artifact['output_id']}-v{artifact['version']}.md"
                        if re.fullmatch(r"[\w.-]+", name):
                            files[name] = artifact["content"] or ""
        release = {}
        if completed_run and planning:
            plan = planning["plan"]
            if (run["plan_ref"] != {"id": plan["id"], "version": plan["version"]}
                    or not review["specification"] or plan["spec_ref"] != {
                        "id": review["specification"]["id"], "version": review["specification"]["version"],
                    }):
                raise InvalidState("交付的方案、编排和运行版本不一致，请重新加载该次运行。")
            manifest = dict(project_id=review["id"], run_id=run["id"], spec_ref=plan["spec_ref"],
                            plan_id=plan["id"], plan_version=plan["version"], baseline=plan.get("base_commit"),
                            takeover_commit=(target.get("takeover") or {}).get("commit"),
                            approved_outputs=[
                                dict(task=task["task_id"], output=item["output_id"], version=item["version"],
                                     commit=item.get("commit_sha"), paths=item.get("changed_paths", []),
                                     **({"reused_from":task["reused_from"]["from_run"]}
                                        if item.get("origin") == "reused" and task.get("reused_from") else {}))
                                for task in run["tasks"].values() for item in task["artifacts"]
                                if item["status"] == "approved"])
            verifier = self.verifier(review["id"]) if target.get("repo") else None
            commits = list(dict.fromkeys(a["commit"] for a in manifest["approved_outputs"] if a["commit"]))
            candidates = list(reversed(commits))
            if expected_commit:
                candidates.insert(0, expected_commit)
            required_commits = [*commits, expected_commit] if expected_commit else commits
            tip = next((candidate for candidate in candidates if commits and verifier and verifier.exists(candidate)
                        and all(verifier.is_ancestor(sha, candidate) for sha in required_commits)), None)
            if require_delivery_evidence and target.get("repo") and not tip:
                raise InvalidState("未找到包含全部已批准源码的交付提交。请重新集成并复验。",
                                   failure_code="DELIVERY_INTEGRATION_REQUIRED",
                                   approved_commits=commits, candidate=expected_commit)
            started = self.database.db.execute(
                "SELECT payload FROM events WHERE run_id=? AND type='run.started'", (run["id"],)).fetchone()
            from .candidate_checks import test_paths
            plan_tasks = self.database.plan_tasks(review["id"], plan["id"], plan["version"])
            planned_tests = [path for item in plan_tasks
                             for path in test_paths(item.get("outputs", []))]
            if (require_delivery_evidence and tip and started
                    and json.loads(started["payload"]).get("git_workflow") and planned_tests):
                verification = self._verified_candidate(plan, run, verifier, tip, expected_commit)
                if not verification:
                    raise InvalidState("交付提交缺少对应的合并后测试记录。请核对最终验收节点。",
                                       failure_code="DELIVERY_REGRESSION_MISSING")
                manifest["verification"] = verification
            elif not planned_tests:
                manifest["verification_note"] = "本计划未声明自动化测试文件，交付按已批准的验收文档和产物清单核对。"
            manifest["integrated_commit"] = tip
            manifest["restore_source"] = (f"git worktree add --detach ../restore-{tip[:12]} {tip}" if tip else None)
            manifest["restore_scope"] = ("在项目仓库执行 restore_source 可将交付源码恢复到独立目录。数据库及外部配置需按交付说明单独恢复。"
                                         if tip else "未找到包含所有批准改动的单一提交；按任务提交追溯。")
            manifest["source_archive"] = "source.zip" if tip else None
            from .cli_sample import wants_sample, generate_sample
            if (tip and require_delivery_evidence and not windows_release and manifest.get("verification")
                    and wants_sample(review["requirement"]["markdown"])
                    and any("app/cli.py" in t.get("write_paths",[]) for t in plan_tasks)
                    and re.search(r"无(?:需|须)?(?:任何)?参数|不带参数|不需要参数|无需设置出题参数|不传参数|无需传参|零参数",
                                  review["requirement"]["markdown"] + "\n".join(d.get("choice","") for d in decisions))):
                content, relative, pages = generate_sample(verifier,tip)
                name = "sample-" + tip[:12] + ".pdf"
                sample = root / name
                if sample.is_symlink():
                    raise InvalidState("样卷路径不可指向链接。")
                tmp = root / (".sample-" + uuid4().hex)
                try:
                    with tmp.open("xb") as dest:
                        dest.write(content)
                    os.replace(tmp, sample)
                finally:
                    tmp.unlink(missing_ok=True)
                verified_files = [*verified_files, name]
                manifest["sample"] = dict(command="python -m app.cli", generated_path=relative,
                                          pages=pages, file=name, commit=tip)
            manifest["verified_files"] = {name:self._file_sha256(root / name) for name in verified_files}
            manifest_text = json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2)
            release_id = hashlib.sha256(manifest_text.encode()).hexdigest()[:16]
            files[f"release-{release_id}.json"] = manifest_text
            archive = self._publish_release(root, release_id, files, manifest, verifier)
            release.update(release_id=release_id, release_directory=str(archive),
                           release_files=[*files, *verified_files, *([manifest["source_archive"]] if tip else [])],
                           run_id=run["id"], plan_ref=run["plan_ref"], spec_ref=plan["spec_ref"],
                           baseline=manifest["baseline"], source_archive=manifest["source_archive"])
            release["hashes"] = {name:self._file_sha256(archive/name) for name in release["release_files"]}
            if tip:
                release["git_commit"] = tip
                branch = f"se-agent/releases/{release_id}"
                verifier._git("update-ref", f"refs/heads/{branch}", tip)
                release["git_branch"] = branch
        for name, content in files.items():
            tmp = root / (".tmp-" + uuid4().hex)
            try:
                with tmp.open("x", encoding="utf8") as out:
                    out.write(content)
                os.replace(tmp, root / name)
            finally:
                tmp.unlink(missing_ok=True)
        result = dict(directory=str(root), files=[*files, *verified_files], **release)
        if release:
            self.remember_release(review["id"], run["id"], result)
        return result

    @staticmethod
    def _verified_candidate(plan, run, verifier, tip, packaged_commit):
        for definition in reversed(plan["tasks"]):
            if definition["phase"] != "verification":
                continue
            task = run["tasks"][definition["id"]]
            approved = {item["commit_sha"] for item in task["artifacts"]
                        if item["status"] == "approved" and item.get("commit_sha")}
            for attempt in reversed(task["attempts"]):
                if attempt["state"] != "succeeded":
                    continue
                checks = [check for check in attempt.get("validation_checks", [])
                          if check["kind"] in {"unit_tests","desktop_gui_test"}
                          and check["status"] == "passed" and check.get("exit_code") == 0
                          and check.get("commit_sha") in approved]
                commits = {check["commit_sha"] for check in checks}
                if packaged_commit in approved:
                    commits.add(packaged_commit)
                for commit in sorted(commits):
                    if not verifier.is_ancestor(commit, tip):
                        continue
                    changed = verifier.changed_paths(tip, commit)
                    if all(Path(path).suffix.lower() in (".md", ".rst") for path in changed):
                        return {"task_id":task["task_id"], "commit":commit,
                                "checks":[check["path"] for check in checks if check["commit_sha"] == commit],
                                "packaged":commit == packaged_commit}
        return None

    @staticmethod
    def _file_sha256(path):
        result = hashlib.sha256()
        with path.open("rb") as artifact:
            for chunk in iter(lambda: artifact.read(1024 * 1024), b""):
                result.update(chunk)
        return result.hexdigest()

    @classmethod
    def _publish_release(cls, root, release_id, files, manifest, verifier):
        releases = root / "releases"
        target = releases / release_id
        if releases.is_symlink() or releases.resolve().parent != root or target.is_symlink():
            raise InvalidState("版本归档目录不能指向其他位置。")
        if target.is_dir():
            manifest_name = f"release-{release_id}.json"
            expected_files = [*files, *manifest["verified_files"]]
            if manifest["source_archive"]:
                expected_files.append(manifest["source_archive"])
            if (any((target / name).is_symlink() or not (target / name).is_file() for name in expected_files)
                    or (target / manifest_name).read_text(encoding="utf8") != files[manifest_name]
                    or any(cls._file_sha256(target / name)!=sha for name,sha in manifest["verified_files"].items())
                    or any((target/name).read_text(encoding="utf8")!=text for name,text in files.items()
                           if name!="project-delivery.json")):
                raise InvalidState("已发布的归档不完整。请恢复已有交付包后重试。")
            return target
        releases.mkdir(exist_ok=True)
        with TemporaryDirectory(prefix=".staging-", dir=releases) as temporary:
            staging = Path(temporary) / "release"
            staging.mkdir()
            for name, content in files.items():
                (staging / name).write_text(content, encoding="utf8")
            for name, expected in manifest["verified_files"].items():
                destination = staging / name
                copyfile(root / name, destination)
                if cls._file_sha256(destination) != expected:
                    raise InvalidState(f"归档时 {name} 已变化，请重新验收后导出。")
            if manifest["source_archive"]:
                try:
                    result = subprocess.run(
                        ["git", "-C", verifier.repo, "archive", "--format=zip", "-o",
                         str(staging / manifest["source_archive"]), manifest["integrated_commit"]],
                        capture_output=True, timeout=120)
                except (OSError, subprocess.TimeoutExpired) as error:
                    raise InvalidState("源码归档未完成，请从交付步骤重试。") from error
                if result.returncode:
                    raise InvalidState("源码归档失败，请检查已验收的 Git 提交和保存目录。")
            try:
                staging.rename(target)
            except OSError:
                if target.is_symlink() or not target.is_dir():
                    raise
        return target


# Only internal choices with a fixed, reversible default may be resolved automatically.
_SAFE_DEFAULTS = (
    (r"数据库|持久化方案|数据存储方案",
     "原型使用本地 SQLite；保留替换存储的接口，不作上线或数据保留决定。"),
    (r"目录结构|代码目录|文件组织",
     "沿用当前任务计划的输出路径，按功能组织代码，不移动已有文件。"),
    (r"测试框架|单元测试框架|怎么写测试",
     "使用当前仓库已有测试框架；如没有，Python 原型使用 unittest。"),
    (r"前端框架|界面框架",
     "沿用仓库现有框架；空仓库原型用 HTML、CSS 和原生 JavaScript。"),
)
_RISK = re.compile(r"支付|付费|退款|价格|隐私|授权|权限|删除|密码|密钥|保存多久|保留期限|审核|公开|"
                   r"谁可以|谁能|登录|认证|署名|实名|外部|上线|发布|取消|推送|通知|用户.{0,12}(能|可|应|必须)")


def steward_question(id_, item, tasks, requirement):
    original = " ".join(item["question"].split())
    refs = set(item.get("affected_requirement_ids", []))
    explicit = any(
        req["id"] in refs and ("待确认" in req["source"]["section"] or "澄清" in req["source"]["section"]
                              or req["text"].rstrip().endswith(("?", "？")))
        for req in requirement["items"]
    )
    safe = None
    multi_topic = re.search(r"[；;？?].{4,}", original)
    if not explicit and not item.get("options") and not _RISK.search(original) and not multi_topic:
        for pattern, default in _SAFE_DEFAULTS:
            if re.search(pattern, original):
                safe = default
                break
    options = [{"label": opt["text"][:100], "value": opt["text"]}
               for opt in item.get("options", []) if isinstance(opt.get("text"), str) and opt["text"]]
    question = original if len(original) <= 130 else original[:120].rstrip("。！？?；，, ") + "…"
    technical_note = None
    if not explicit and "图文笔记" in original and "编辑" in original and "删除" in original:
        question = "发布后，作者可以编辑或删除自己的笔记吗？"
        options = [{"label": label, "value": value} for label, value in (
            ("可编辑、可删除", "作者可以编辑和删除自己的笔记。"),
            ("只可编辑", "作者可以编辑自己的笔记，首版不支持删除。"),
            ("首版都不支持", "首版不支持编辑或删除已发布的笔记。"),
        )]
        technical_note = "发布字段校验与图片数量、大小上限采用可配置的原型默认值，并在使用说明中列出。"
    elif not explicit and "内容审核" in original and "发布限流" in original:
        question = "首版需要加入内容审核吗？"
        options = [{"label": label, "value": value} for label, value in (
            ("首版先不做", "首版不包含内容审核。"),
            ("首版加入", "首版提供基本的人工审核状态，不接入外部审核服务。"),
        )]
        technical_note = "发布限流采用可配置的原型默认值，不作为独立的首版功能。"
    elif options and original.startswith("多组对该需求提出了不同做法"):
        title = next((req["title"].rstrip("。！？?") for req in requirement["items"] if req["id"] in refs), "此功能")
        question = f"「{title}」首版采用哪种做法？"
    if not question.endswith(("?", "？")):
        question = question.rstrip("。") + "？"
    return dict(id=id_, question=question, detail=original, options=options, default=safe,
                note=technical_note, tasks=tasks)


_HELP = (
    (r"保存|目录|文件.*哪|源码|导出",
     "在顶部点「产物位置」，填写本机文件夹。点「导出项目文件」会写入该目录；想写出真实代码，还要勾选绑定 Git 仓库。"),
    (r"模拟|API|密钥|真实",
     "顶部「模型 API」配置赛马、评审和执行模型。真实写代码另外需要在「产物位置」绑定 Git 仓库并使用绑定后的计划启动。"),
    (r"暂停|停止|继续|恢复",
     "在右侧主理栏暂停派发；正在执行的任务会收尾。空闲后可继续，也可结束本次运行并保留已有产物。"),
    (r"卡|没动|还要|进度|等待|运行|多久",
     "看顶部运行状态。正在执行时会显示当前步骤和耗时；等确认、失败或暂停时没有可靠的完成时间。右侧主理栏提供下一步。"),
    (r"任务|评审|赛马|怎么用|开始|流程|确认",
     "先确认需求并运行赛马，再交接评审。点「主理人整合方案」查看合并稿，确认后进入任务分解；设置产物位置后可启动自动开发。"),
)


def help_answer(question, agent=None, state=None):
    if not isinstance(question, str) or not question.strip() or len(question) > 500:
        raise InvalidReference("请输入一条使用问题（500 字以内）。")
    if state and re.search(r"卡|没动|进度|等待|多久|是不是在跑", question):
        if state["state"] == "not_started":
            return dict(answer="当前项目还没启动开发。先生成任务计划，再点「主理人启动自动开发」。", source="guide")
        status = state["run_id"] + "：已完成 " + str(state["done"]) + " 项。"
        if state["state"] in ("stopped", "completed"):
            reply = "这次运行已经结束。"
        elif state["executing"]:
            reply = "有 " + str(state["executing"]) + " 项正在执行，详情见顶部进度条。"
        elif state["dispatch"] == "paused":
            reply = "当前没有任务在跑，派发已暂停。"
        elif state["waiting"]:
            reply = str(state["waiting"]) + " 项等业务确认，请先处理右栏显示的问题。"
        else:
            reply = "当前没有任务在跑，请查看右栏是否有待派发或审核的任务。"
        return dict(answer=status+reply, source="guide")
    for pattern, answer in _HELP:
        if re.search(pattern, question, re.IGNORECASE):
            return dict(answer=answer, source="guide")
    if agent:
        result = agent("help", {"question": question, "guide": [answer for _, answer in _HELP],
                                "status": state or {}})
        answer = result.get("answer") if isinstance(result, dict) else None
        if isinstance(answer, str) and answer.strip():
            return dict(answer=answer.strip()[:600], source="model")
    return dict(answer="暂时没有找到对应帮助。可以问我怎么配置 API、启动开发、了解卡点或查看产物位置。",
                source="guide")
