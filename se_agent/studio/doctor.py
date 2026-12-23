"""Offline sanity checks that use the same runtime and project runner as the desktop."""

import secrets
import sys
import tempfile
from pathlib import Path
from threading import Lock

from ..contracts import InvalidState
from ..outcome import desktop_support
from ..outcome.branches import git
from ..outcome.capabilities import check_boundary
from ..outcome.protocol import redact
from ..outcome.runner import run_check
from ..outcome.runtime_notes import node_info

_busy = Lock()


def local_check():
    if not _busy.acquire(blocking=False):
        raise InvalidState("正在检查这台电脑，请稍候。")
    try:
        with tempfile.TemporaryDirectory(prefix="se-studio-check-") as temp:
            return inspect(Path(temp))
    finally:
        _busy.release()


def inspect(base):
    root = base / "独立项目 A"
    root.mkdir()
    token = secrets.token_hex(6)
    results = []

    def step(label, func, optional=False):
        try:
            text = func()
            if not text:
                raise ValueError("没有取得预期结果")
            results.append(dict(label=label, ok=True, detail=text, optional=optional))
        except Exception as exc:
            why = redact(str(exc)).replace(str(base), "临时目录")
            results.append(dict(label=label, ok=False, detail=why[-620:], optional=optional))

    def repo():
        git(root, "init", "-q")
        name = "示例 文档.md"
        (root / name).write_text(token, encoding="utf8")
        git(root, "add", "--", name)
        git(root, "commit", "-q", "-m", "check")
        if git(root, "show", "HEAD:" + name) != token:
            raise ValueError("提交后的文件校验未通过。")
        return git(root, "--version").replace("git version ", "Git ") + " · 已核对中文文件提交"

    def run(tag, spec):
        action = run_check(root, spec, base / tag)
        if action["status"] != "passed":
            raise ValueError(action.get("detail") or "命令执行失败")
        return action

    def terminal():
        (root / "probe.py").write_text(
            "from pathlib import Path\nimport sqlite3,sys\n"
            "db=sqlite3.connect('probe.db')\n"
            "db.execute('create table items(id text)')\n"
            "db.execute('insert into items values(?)',(sys.argv[1],))\n"
            "db.commit()\nprint(db.execute('select id from items').fetchone()[0])\n",
            encoding="utf8",
        )
        run("terminal", dict(argv=["python", "probe.py", token], expect=token))
        return "Python " + sys.version.split()[0] + " · 已写入并读取临时数据库"

    def browser():
        (root / "index.html").write_text(
            "<button onclick=\"this.textContent='" + token + "'\">点击</button>", encoding="utf8"
        )
        result = run(
            "edge",
            dict(
                kind="browser",
                expect_no_external=True,
                steps=[
                    dict(action="click", selector="button"),
                    dict(action="contains", selector="button", value=token),
                ],
            ),
        )
        return result["browser"]["engine"] + " · 已启动本地服务并点击按钮"

    step("版本管理", repo)
    step("终端与数据读写", terminal)
    if sys.platform == "win32":
        step("相邻目录隔离", lambda: "临时项目外的读取、写入均被拒绝" if check_boundary(base, root) else None)
    step("本地服务与浏览器", browser)
    results.append(node_info(base))
    desktop = desktop_support.measure(base)
    if desktop:
        results.append(desktop)
    return dict(ready=all(x["ok"] or x["optional"] for x in results), items=results)
