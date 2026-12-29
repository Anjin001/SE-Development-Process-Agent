"""Private Git object stores per attempt. Only import a validated, immutable ref."""

import os
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryFile
from uuid import uuid4

from .protocol import Blocked, cached, file_sha256, project_path


def git(root, *args, check=True, raw=False, input_bytes=None, timeout=90, stdin=None, stdout=None,
        private_index=None):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    if private_index is not None:
        env["GIT_INDEX_FILE"] = str(private_index)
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
        input=input_bytes,
        stdin=stdin,
        stdout=subprocess.PIPE if stdout is None else stdout,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    if p.returncode and check:
        raise ValueError(p.stderr.decode("utf8", "replace") or "Git 无法完成操作 " + str(args[0]))
    if not check:
        return p
    if stdout is None:
        return p.stdout if raw else p.stdout.decode("utf8").rstrip("\n")


def _copy_commits(source, destination, commits):
    """Copy only the selected histories between independent local object stores.

    Using the containing branch as a fetch ref can import later work. A direct
    pack has no remote transport, reuses no source links and streams via a
    private temporary file so binary-heavy projects don't occupy Python RAM.
    """
    commits = list(dict.fromkeys(commits))
    if not commits or any(not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", sha) for sha in commits):
        raise Blocked("isolation", "无效的项目提交编号")
    request = "".join(sha + "\n" for sha in commits).encode("ascii")
    try:
        with TemporaryFile(dir=destination.parent) as pack:
            git(source, "--no-replace-objects", "pack-objects", "--revs", "--stdout",
                input_bytes=request, stdout=pack)
            pack.seek(0)
            git(destination, "index-pack", "--stdin", stdin=pack)
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("导入本机项目提交失败（" + "、".join(sha[:10] for sha in commits) + "）" + str(exc)) from exc


def is_git_command(argv):
    return bool(
        isinstance(argv, list)
        and argv
        and isinstance(argv[0], str)
        and argv[0].casefold() in ("git", "git.exe")
    )


def read_git(repo, argv, *, base=None):
    """Serve diagnostics from the actual private attempt, never a parent repository."""
    repo = Path(repo).resolve(strict=True)
    meta = repo / ".git"
    if not meta.is_dir() or meta.resolve() != meta:
        raise ValueError("此处是导出的项目副本，版本库不在这个目录。请使用当前文件和工作台记录。")
    if not is_git_command(argv) or not all(isinstance(a, str) and "\0" not in a for a in argv):
        raise ValueError("Git 查询需要字符串参数数组。")
    args = argv[1:]
    if args[:2] == ["-C", "."]:
        args = args[2:]
    if not args or args[0] not in (
        "status",
        "log",
        "diff",
        "ls-files",
        "rev-parse",
        "show",
        "cat-file",
        "ls-tree",
        "branch",
    ):
        raise ValueError(
            "工作台管理版本写入。请直接修改分支文件，可用 git status、diff、log、show、cat-file、ls-tree、ls-files 或 rev-parse HEAD 查看。"
        )
    action, *rest = args
    options = ["--no-pager", "--no-optional-locks", "-c", "core.fsmonitor=false"]
    if action == "branch" and rest != ["--show-current"]:
        raise ValueError("可以用 git branch --show-current 查看当前分支，工作台负责创建与合并。")
    revision = r"(?:HEAD(?:[~^]\d*)?|[0-9a-fA-F]{7,64})"

    def object_name(name):
        ref, sep, path = name.partition(":")
        if not re.fullmatch(revision, ref):
            raise ValueError("请使用本分支中的提交编号或 HEAD。")
        if sep:
            project_path(repo, path)
        return bool(sep)

    if action == "cat-file":
        if len(rest) != 2 or rest[0] not in ("-t", "-s", "-e", "-p", "blob"):
            raise ValueError("可查询 Git 对象的类型、大小、是否存在，或用 提交:相对路径 查看文件。")
        named = object_name(rest[1])
        if not named and rest[0] in ("-p", "blob"):
            raise ValueError("读取历史文件请带上项目相对路径，如 git show HEAD:src/app.js。")
        result = git(repo, *options, action, *rest, check=False)
        return result.returncode, (result.stdout + result.stderr).decode("utf8", "replace")
    # Read-only flags, no path overrides, external diff drivers or write destinations.
    flags = r"(?:-[sbu]+|-\d{1,3}|--(?:porcelain(?:=v[12])?|short|branch|show-current|untracked-files(?:=\w+)?|name-only|name-status|stat|cached|staged|oneline|no-color|no-patch|abbrev-ref|max-count=\d{1,3})|HEAD(?:~\d+)?|[0-9a-f]{7,64})"
    for i, arg in enumerate(rest):
        if arg == "--":
            for j, path in enumerate(rest[i + 1 :], i + 1):
                # A root pathspec means the current private checkout. This is
                # specific to read-only Git queries, never a file destination.
                if path in (".", "./", ".\\"):
                    rest[j] = "."
                else:
                    project_path(repo, path)
            break
        if action == "log" and (
            arg in ("--all", "--graph", "--decorate", "--no-decorate", "--topo-order", "--date-order")
            or re.fullmatch(
                r"--(?:format|pretty)=(?:[\w., :()\[\]+/-]|%[HhTtPpsfbdn%]|%[ac][nNedtis]){1,180}", arg
            )
        ):
            # These only format ordinary metadata in this private repository.
            # Keep external signature verification and output paths unavailable.
            continue
        if action == "show" and ":" in arg:
            object_name(arg)
            continue
        if action == "ls-tree" and arg in ("-r", "-t", "-l", "--full-tree", "--long"):
            continue
        if action in ("show", "ls-tree") and re.fullmatch(revision, arg):
            kind = git(repo, *options, "cat-file", "-t", arg, check=False)
            if kind.returncode or kind.stdout.strip() != b"commit":
                raise ValueError(
                    "这里需要当前分支可见的提交。请用 git log --oneline 核对提交，查看文件请用 提交:相对路径。"
                )
            continue
        if not re.fullmatch(flags, arg):
            raise ValueError(
                "无法识别本次 Git 查询的参数。每次只传一条命令，多个查询请分开调用，"
                "例如先用 git status --short，再用 git log --oneline。文件路径放在 -- 后。"
            )
    safe = ["--no-ext-diff", "--no-textconv"] if action in ("diff", "log", "show") else []
    if action == "log" and not any(x.startswith("--max-count=") for x in rest):
        safe.append("--max-count=30")
    if base and action == "diff" and not rest:
        rest = [base, "HEAD"]
    result = git(repo, *options, action, *safe, *rest, check=False)
    output = (result.stdout + result.stderr).decode("utf8", "replace")
    if base and action == "status" and not result.returncode:
        diff = git(
            repo,
            *options,
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--name-status",
            "--no-renames",
            base,
            "HEAD",
        )
        output += "\n已保存到当前候选、相对分支起点的变化\n" + (diff or "没有改动")
    return result.returncode, output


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
        info = self.path / ".git" / "info"
        info.mkdir(exist_ok=True)
        with (info / "exclude").open("a", encoding="utf8") as stream:
            stream.write("\n/.se-local/\n")
        # Authorize the exact selected commits by reachability, even for
        # older releases that are no longer branch tips.
        for commit in [self.base, *self.commits]:
            if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
                raise Blocked("isolation", "无效的上游提交编号")
            choices = git(
                self.repo,
                "for-each-ref",
                "--contains",
                commit,
                "--format=%(refname)",
                "refs/heads",
                "refs/tags",
            ).splitlines()
            if not choices:
                raise Blocked("isolation", "上游提交已不在项目分支或版本中，请检查历史版本。")
        _copy_commits(self.repo, self.path, [self.base, *self.commits])
        for commit in [self.base, *self.commits]:
            validate_tree(self.path, commit)
        git(self.path, "checkout", "-q", "-b", self.ref, self.base)

    def prior_source(self, previous):
        if not previous or not previous.get("checkout") or not previous.get("workspace"):
            return None
        old = Path(previous["workspace"])
        if (
            not re.fullmatch(r"[0-9a-f]{40,64}", previous["checkout"])
            or old.resolve() != old
            or old.name != "source"
            or not re.fullmatch("[0-9a-f]{12}", old.parent.name)
            or old.parent.parent != self.home.parent
            or not (old / ".git").is_dir()
            or (old / ".git").resolve() != old / ".git"
        ):
            return None
        return old

    def resume_checkout(self, previous):
        """Reuse only the recorded merge baseline with these exact upstream inputs."""
        old = self.prior_source(previous)
        if not old or previous["checkout"] == self.base:
            return
        commit = previous["checkout"]
        if git(old, "merge-base", "--is-ancestor", commit, "HEAD", check=False).returncode:
            raise Blocked("isolation", "上次工作副本已经脱离保存的合并基线。")
        _copy_commits(old, self.path, [commit])
        validate_tree(self.path, commit)
        if git(self.path, "merge-base", "--is-ancestor", self.base, commit, check=False).returncode:
            raise Blocked("isolation", "上次工作副本没有继承本轮基线。")
        git(self.path, "merge", "--ff-only", commit)

    def conflict_state(self, paths):
        def fingerprint(name):
            file = checked_file(self.path, name)
            if not file.exists():
                return None
            return file_sha256(file)

        return dict(
            incoming=git(self.path, "rev-parse", "MERGE_HEAD"), files={p: fingerprint(p) for p in paths}
        )

    def unresolved(self, paths):
        for name in paths:
            file = checked_file(self.path, name)
            if file.is_file() and re.search(rb"(?m)^(<<<<<<< |=======\r?$|>>>>>>> )", file.read_bytes()):
                return name
        return None

    def _resolution_paths(self, conflicts, remaining):
        # A resolver (or restored attempt) may already have integrated parts of
        # a later input. Let Git merge those edits instead of aborting on a
        # dirty checkout. Leave unrelated work out of this merge commit.
        paths = set(conflicts)
        if remaining:
            extra = names(self.path, "diff", "--name-only", "--no-renames")
            extra.update(names(self.path, "ls-files", "--others", "--exclude-standard"))
            extra.difference_update(paths)
            for tip in remaining:
                if not extra:
                    break
                incoming = names(self.path, "diff", "--name-only", "--no-renames", "HEAD..." + tip)
                overlap = extra & incoming
                paths.update(name for name in overlap if not cached(name))
                extra.difference_update(overlap)
        return sorted(paths)

    def merge(self, resolve):
        for index, sha in enumerate(self.commits):
            merged = git(self.path, "merge", "--no-edit", sha, check=False)
            if merged.returncode:
                paths = sorted(names(self.path, "diff", "--name-only", "--diff-filter=U"))
                if not paths:
                    raise ValueError(merged.stderr.decode("utf8", "replace"))
                resolve(paths)
                paths = self._resolution_paths(paths, self.commits[index + 1:])
                if conflict := self.unresolved(paths):
                    raise ValueError("冲突标记仍存在 " + conflict)
                for pos in range(0, len(paths), 100):
                    git(self.path, "add", "-A", "--", *paths[pos : pos + 100])
                git(self.path, "commit", "-qm", "Resolve integration conflicts")
        self.checkout = self.head()
        return self.checkout

    def seed_repair(self, previous):
        """Copy exact failed tree to this fresh branch. Ignore later edits in the other checkout."""
        old = self.prior_source(previous)
        sha = previous["seed"]["sha"]
        if not old or not re.fullmatch(r"[0-9a-f]{40,64}", sha):
            raise Blocked("isolation", "找不到原任务的候选快照。")
        chain = [previous["checkout"]]
        if anchor := previous["seed"].get("integration"):
            chain.append(anchor["sha"])
        chain.extend([sha, "HEAD"])
        for base, tip in zip(chain, chain[1:]):
            if git(old, "merge-base", "--is-ancestor", base, tip, check=False).returncode:
                raise Blocked("isolation", "原候选已脱离本轮分支基线。")
        if self.checkout != previous["checkout"]:
            raise Blocked("isolation", "修复任务的输入版本已经改变。")
        _copy_commits(old, self.path, [sha])
        validate_tree(self.path, sha)
        paths = sorted(names(self.path, "diff", "--name-only", "--no-renames", self.checkout, sha))
        if paths:
            git(self.path, "restore", "--source=" + sha, "--staged", "--worktree", "--", ".")
        return paths

    def use_point(self, saved):
        """Move only this fresh, isolated branch. Never reset the user's old checkout."""
        old, sha = self.prior_source(saved), saved["candidate"]
        if not old or self.checkout != saved["checkout"] or self.head() != self.checkout:
            raise Blocked("isolation", "来源分支或合并基线不匹配，保留原工作区。")
        _copy_commits(old, self.path, [sha])
        validate_tree(self.path, sha)
        if (git(self.path, "rev-parse", sha + "^{tree}") != saved["tree"]
                or git(self.path, "merge-base", "--is-ancestor", self.checkout, sha, check=False).returncode):
            raise Blocked("isolation", "保存的提交与基线或文件树不一致。")
        git(self.path, "merge", "--ff-only", sha)
        if self.head() != sha or changed(self.path, sha):
            raise Blocked("isolation", "新副本与保存时的代码不符。")
        return sorted(names(self.path, "diff", "--name-only", "--no-renames", self.checkout, sha))

    def restore(self, previous, *, include=()):
        old = self.prior_source(previous)
        if not old:
            return []
        if git(old, "rev-parse", previous["checkout"] + "^{tree}") != git(
            self.path, "rev-parse", "HEAD^{tree}"
        ):
            return []
        paths = sorted(set(changed(old, previous["checkout"])).union(include))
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
        # Restoring a repair with --staged can already have removed a path from
        # both index and disk. Its deletion is in the commit without a second
        # git add. Still check and stage a file recreated at that same name.
        removed = names(self.path, "diff", "--cached", "--no-renames", "--diff-filter=D", "--name-only")
        files = [name for name in files if checked_file(self.path, name).exists() or name not in removed]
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
