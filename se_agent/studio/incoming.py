"""Inspect a trusted, complete Git bundle without checking out the contributor's code.

Only the desktop owns this temporary cache. A ticket refers to bytes uploaded in one
window for one existing release. No server-local path or user-defined ref is accepted.
"""
from hashlib import sha256
from pathlib import Path
import re
from secrets import token_hex
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic
from urllib.parse import parse_qs, urlsplit
from zipfile import is_zipfile

from ..contracts import InvalidState
from ..outcome import materials
from ..outcome.branches import _copy_commits, git, validate_tree


LIMIT = 256 * 1024 * 1024


def _git(repo, *args):
    try:
        return git(repo, "--no-replace-objects", *args, raw=True, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise InvalidState("校验 Git 历史超时。请查看包的大小和磁盘空间。") from None
    except ValueError:
        raise InvalidState("未能核对完整历史，请在后续提交上用 git bundle create update.bundle HEAD 重新导出。") from None


def _receive(archive, source, length):
    digest = sha256()
    with archive.open("xb") as out:
        while length:
            part = source.read(min(length, 512 * 1024))
            if not part:
                raise InvalidState("文件没有传完，请重新选择。")
            digest.update(part)
            out.write(part)
            length -= len(part)
    return digest.hexdigest()


def _inspect(root, source, length, parent):
    archive, repo = root / "history.bundle", root / "inspect.git"
    checksum = _receive(archive, source, length)
    _git(root, "init", "--bare", "--quiet", "--template=", repo.name)
    _git(repo, "bundle", "verify", str(archive))
    heads = _git(repo, "bundle", "list-heads", str(archive), "HEAD").splitlines()
    if len(heads) != 1 or not re.fullmatch(rb"[0-9a-f]{40}(?:[0-9a-f]{24})? HEAD", heads[0]):
        raise InvalidState("历史包没有明确的 HEAD，请从希望继续的提交导出。")
    tip = heads[0].split()[0].decode("ascii")
    _git(repo, "bundle", "unbundle", str(archive))
    _git(repo, "update-ref", "refs/heads/selected", tip)
    _git(repo, "fsck", "--full", "--strict", "--no-dangling", tip)
    if tip == parent:
        raise InvalidState("历史包与原交付是同一个提交。清除文件后可直接迭代。")
    try:
        _git(repo, "merge-base", "--is-ancestor", parent, tip)
    except InvalidState:
        raise InvalidState("历史包没有延续所选发布版，请核对项目和起始版本。") from None
    try:
        validate_tree(repo, tip)
    except ValueError:
        raise InvalidState("源码含有不适合独立工作区的路径、链接或子模块，请检查后重新导出。") from None
    count = int(_git(repo, "rev-list", "--count", parent + ".." + tip))
    names = _git(repo, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", parent, tip)
    return dict(commit=tip, parent=parent, sha256=checksum, commits=count, files=names.count(b"\0"))


class Incoming:
    def __init__(self):
        self.lock = Lock()
        self.pending = {}
        self.closed = False

    def _discard(self, owner):
        old = self.pending.pop(owner, None)
        if old:
            old[-1].cleanup()

    def close(self):
        with self.lock:
            self.closed = True
            for owner in list(self.pending):
                self._discard(owner)

    def preview(self, owner, binding, source, length, *, material=False):
        if not owner or len(owner) > 128 or not 0 < length <= LIMIT:
            raise InvalidState("请在工作台中选择不大于 256 MB 的完整文件。")
        temp = TemporaryDirectory(prefix="se-incoming-")
        try:
            if material:
                owner = (owner, "material")
                archive = Path(temp.name) / "material.zip"
                info = dict(sha256=_receive(archive, source, length), bytes=length)
                if not is_zipfile(archive):
                    raise InvalidState("构建资料须为 ZIP 文件，工作台不自动解压或运行。")
            else:
                info = _inspect(Path(temp.name), source, length, binding[-1])
            ticket = token_hex(24)
            with self.lock:
                if self.closed:
                    raise InvalidState("工作台已关闭，请重新打开项目。")
                now = monotonic()
                for key, (_, _, _, created, _) in list(self.pending.items()):
                    if key == owner or now - created > 3600:
                        self._discard(key)
                self.pending[owner] = ticket, binding, info, now, temp
            return dict(info, ticket=ticket)
        except BaseException:
            temp.cleanup()
            raise

    def accept(self, owner, binding, ticket, target, *, material=False):
        if material:
            owner = (owner, "material")
        with self.lock:
            item = self.pending.get(owner)
            if not item or ticket != item[0] or binding != item[1] or monotonic() - item[3] > 3600:
                raise InvalidState("所选文件已过期或属于其他窗口或版本，请重新选择。")
            info, temp = item[2], item[-1]
            if material:
                materials.retain(target, Path(temp.name) / "material.zip", info)
                self._discard(owner)
                return dict(info)
            tip = info["commit"]
            stage = Path(temp.name) / "inspect.git"
            if _git(stage, "rev-parse", "refs/heads/selected").strip().decode() != tip:
                raise InvalidState("待接入提交已变化，请重新核对。")
            # Use the same ancestry-only transport as development branches. Older Git
            # cannot fetch without modifying FETCH_HEAD. Never move an existing branch.
            target = Path(target).resolve(strict=True)
            ref = "refs/heads/se-agent/incoming/" + tip
            if git(target, "show-ref", "--verify", "--quiet", ref, check=False).returncode:
                _copy_commits(stage, target, [tip])
                _git(target, "update-ref", "--no-deref", ref, tip, "0" * len(tip))
            if _git(target, "rev-parse", ref).strip().decode() != tip:
                raise InvalidState("已有同名接入分支指向不同提交，保留原分支。")
            _git(target, "merge-base", "--is-ancestor", info["parent"], tip)
            self._discard(owner)
            return dict(info)


def route(handler):
    handler.close_connection = True
    pipeline = handler.server.steward
    try:
        if handler.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            return handler.respond(403, {"message": "请在本地工作台中接入历史。"})
        if handler.headers.get_content_type() != "application/octet-stream" or handler.headers.get("Transfer-Encoding"):
            raise InvalidState("请选择本地 Git 历史包。")
        query = parse_qs(urlsplit(handler.path).query)
        pid, rid = (query[k][0] for k in ("project", "run"))
        if query.get("kind") == ["evidence"]:
            from ..outcome.supplements import binding

            scope = binding(pipeline, pid, rid, query["task"][0])
            material = True
        else:
            uid = query["release"][0]
            delivery = pipeline.workspace.delivery
            with pipeline.db._lock:
                match = next((r for r in delivery.releases(pid) if r["run_id"] == rid and r["release_id"] == uid), None)
            if not match or not match.get("git_commit"):
                raise InvalidState("请先选择工作台中的正式交付。")
            scope = pid, rid, uid, match["git_commit"]
            material = query.get("kind") == ["material"]
        owner = handler.headers.get("X-Window-Id")
        result = pipeline.incoming.preview(owner, scope, handler.rfile,
                                           int(handler.headers.get("Content-Length", 0)), material=material)
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, InvalidState) as exc:
        return handler.respond(400, {"message": str(exc) if isinstance(exc, InvalidState) else "请检查历史包和项目版本。"})
    return handler.respond(200, result)
