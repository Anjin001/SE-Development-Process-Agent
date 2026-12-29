"""A project-local, explicitly supplied build input. Never open it as a program or extract its contents."""
from pathlib import Path
import re
import shutil
from tempfile import NamedTemporaryFile

from .protocol import Blocked, file_sha256, project_path

INPUT = ".se-local/inputs/material.zip"


def _location(repo, info):
    sha = info.get("sha256", "")
    if not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{64}", sha):
        raise Blocked("isolation", "构建资料缺少文件校验值，请在工作台重新选择。")
    return project_path(repo, ".se_agent_worktrees/inputs/" + sha + ".zip", allow_cache=True)


def _verify(path, info):
    if not path.is_file() or path.stat().st_size != info["bytes"] or file_sha256(path) != info["sha256"]:
        raise Blocked("environment", "构建资料已移动或内容变化，请恢复原件后继续。")


def _copy(source, dest, info):
    dest.parent.mkdir(parents=True, exist_ok=True)
    # No links to the retained file. A build is free to write to its local cache.
    with NamedTemporaryFile(dir=dest.parent, delete=False) as pending:
        temp = Path(pending.name)
    try:
        shutil.copyfile(source, temp)
        _verify(temp, info)
        temp.replace(dest)
    finally:
        temp.unlink(missing_ok=True)


def retain(repo, source, info):
    archive = _location(repo, info)
    if archive.exists():
        _verify(archive, info)
    else:
        _copy(source, archive, info)


def _requested(spec, relative):
    return any(isinstance(arg, str) and relative in arg.replace("\\", "/") for arg in spec.get("argv") or ())


def place_review(repo, root, info, checks):
    """Give the isolated reviewer only inputs named in the actual batch."""
    for check in checks or ():
        spec = check.get("spec") if isinstance(check, dict) else None
        if isinstance(spec, dict) and _requested(spec, INPUT):
            place(repo, root, info, spec)
            return


def place(repo, root, info, spec=None, *, relative=INPUT):
    """Branches receive a copy. Clean test trees opt in by naming the input in argv."""
    if not info:
        return
    if spec is not None and not _requested(spec, relative):
        return
    source = _location(repo, info)
    dest = project_path(root, relative, allow_cache=True)
    if dest.exists() and dest.is_file() and file_sha256(dest) == info["sha256"]:
        return
    if not source.is_file():
        raise Blocked("environment", "项目构建资料不可用，请恢复原件后继续。")
    _copy(source, dest, info)


def describe(info):
    return dict(**info, path=INPUT,
                usage="用户为本轮提供的可信构建资料 ZIP。开发分支可直接读取副本，"
                      "在独立实测的 argv 中传入上述相对路径，工作台会放入同一份资料。"
                      "资料不随源码提交。只按需要取用，不把上一版成品当本轮成果。")
