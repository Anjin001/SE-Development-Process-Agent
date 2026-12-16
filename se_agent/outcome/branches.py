"""Private Git object stores per attempt. Only import a validated, immutable ref."""

import os
import re
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

from .protocol import Blocked, cached, project_path


def git(root, *args, check=True, raw=False):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    p = subprocess.run(
        [
            "git",
            "--literal-pathspecs",
            "-c",
            "user.name=SE Agent",
            "-c",
            "user.email=agent@localhost",
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.hooksPath=" + os.devnull,
            "-c",
            "core.quotePath=false",
            *args,
        ],
        cwd=root,
        env=env,
        capture_output=True,
        timeout=90,
    )
    if p.returncode and check:
        raise ValueError(p.stderr.decode("utf8", "replace") or "Git 无法完成操作 " + str(args[0]))
    if not check:
        return p
    return p.stdout if raw else p.stdout.decode("utf8").rstrip("\n")


def names(root, *args):
    return set(git(root, *args, "-z").split("\0")) - {""}


def checked_file(root, name):
    file = project_path(root, name)
    if file.exists():
        if not file.is_file():
            raise Blocked("isolation", "不支持嵌套仓库或特殊设备 " + name)
        with file.open("rb") as stream:
            while block := stream.read(1024 * 1024):
                if b"PRIVATE KEY-----" in block or re.search(
                    rb"(?:^|\s)(?:sk-[A-Za-z0-9_-]{28,}|gh[pousr]_[A-Za-z0-9]{30,})\b", block
                ):
                    raise Blocked("isolation", "疑似包含私密材料，请移出 " + name)
    return file


def validate_tree(root, commit):
    for entry in git(root, "ls-tree", "-r", "-z", commit).split("\0"):
        if not entry:
            continue
        meta, name = entry.split("\t", 1)
        if meta.split()[0] not in ("100644", "100755"):
            raise Blocked("isolation", "请先隔离仓库链接或子模块：" + name)
        project_path(root, name, allow_cache=True)


def changed(root, base):
    paths = names(root, "diff", "--name-only", "--no-renames", base)
    new = names(root, "ls-files", "--others", "--exclude-standard")
    return sorted(paths | {s for s in new if not cached(s)})


class Branch:
    def __init__(self, repo, request):
        self.repo = Path(repo).resolve()
        self.base = request["base_commit"]
        self.run = request["run_id"]
        self.task = request["task"]["id"]
        self.attempt = request["attempt_id"]
        self.commits = list(dict.fromkeys(i["commit_sha"] for i in request["inputs"] if i.get("commit_sha")))
        suffix = uuid4().hex[:12]
        if any(not re.fullmatch(r"[\w.-]+", x) or x in (".", "..") for x in (self.run, self.attempt)):
            raise ValueError("无效的任务编号")
        self.ref = f"attempt/{self.run}/{self.attempt}/{suffix}"
        # Resolve existing directories only. On Windows a parallel mkdir between
        # the prefix checks of non-strict resolve() can produce a false mismatch.
        pool = self.repo / ".se_agent_worktrees"
        pool.mkdir(exist_ok=True)
        if pool.is_symlink() or pool.resolve(strict=True) != pool:
            raise Blocked("isolation", "项目分支目录不能指向其他位置。")
        self.home = pool / suffix
        self.home.mkdir()
        if self.home.resolve(strict=True) != self.home:
            raise Blocked("isolation", "工作区路径不安全")
        self.path = self.home / "source"
        self.path.mkdir()
        self.checkout = None

    def init(self):
        git(self.path, "init", "-q")
        git(self.path, "fetch", "--no-tags", "-q", str(self.repo), self.base, *self.commits)
        for commit in [self.base, *self.commits]:
            validate_tree(self.path, commit)
        git(self.path, "checkout", "-q", "-b", self.ref, self.base)

    def merge(self, resolve):
        for sha in self.commits:
            merged = git(self.path, "merge", "--no-edit", sha, check=False)
            if merged.returncode:
                paths = sorted(names(self.path, "diff", "--name-only", "--diff-filter=U"))
                if not paths:
                    raise ValueError(merged.stderr.decode("utf8", "replace"))
                resolve(paths)
                for name in paths:
                    file = checked_file(self.path, name)
                    if file.is_file() and re.search(
                        rb"(?m)^(<<<<<<< |=======\r?$|>>>>>>> )", file.read_bytes()
                    ):
                        raise ValueError("冲突标记仍存在 " + name)
                git(self.path, "add", "-A", "--", *paths)
                git(self.path, "commit", "-qm", "Resolve integration conflicts")
        self.checkout = self.head()
        return self.checkout

    def restore(self, previous):
        if not previous or not previous.get("checkout") or not previous.get("workspace"):
            return []
        old = Path(previous["workspace"])
        if old.resolve() != old or old.parent.parent != self.home.parent or not (old / ".git").is_dir():
            return []
        if git(old, "rev-parse", previous["checkout"] + "^{tree}") != git(
            self.path, "rev-parse", "HEAD^{tree}"
        ):
            return []
        paths = changed(old, previous["checkout"])
        for name in paths:
            source = checked_file(old, name)
            dest = project_path(self.path, name)
            if not source.exists():
                dest.unlink(missing_ok=True)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, dest)
        return paths

    def head(self):
        return git(self.path, "rev-parse", "HEAD")

    def save(self, message):
        files = changed(self.path, "HEAD")
        for name in files:
            checked_file(self.path, name)
        for pos in range(0, len(files), 100):
            git(self.path, "add", "-A", "--", *files[pos : pos + 100])
        if git(self.path, "diff", "--cached", "--quiet", check=False).returncode:
            git(self.path, "commit", "-qm", message)
        sha = self.head()
        validate_tree(self.path, sha)
        paths = sorted(names(self.path, "diff", "--name-only", "--no-renames", self.checkout, sha))
        for name in paths:
            checked_file(self.path, name)
        return sha, paths

    def publish(self, sha):
        if self.head() != sha or changed(self.path, sha):
            raise ValueError("验证之后源码又有变化，需要重跑检查")
        if git(self.path, "merge-base", "--is-ancestor", self.checkout, sha, check=False).returncode:
            raise Blocked("isolation", "候选提交不再继承本次分支基线")
        git(self.path, "push", "-q", str(self.repo), sha + ":refs/heads/" + self.ref)
