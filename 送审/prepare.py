"""把送审文件还原到新目录。仅使用 Python 标准库和本机 Git。"""
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import zipfile

HERE = Path(__file__).resolve().parent
CASES = ("桥湾报修台", "巷口同好会", "钢铁余烬")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def local(root, name):
    # 拒绝跨目录、绝对路径、设备名、Git 元数据和符号链接。
    parts = name.split("/")
    require(all(x and x not in (".", "..") and x.lower() != ".git"
                and not re.search(r'[:\\\x00-\x1f]', x) and x == x.rstrip(" .")
                and not PureWindowsPath(x).is_reserved() for x in parts), f"无效文件名 {name}")
    dest = root.joinpath(*parts)
    require(dest.resolve().is_relative_to(root.resolve()), f"路径越界 {name}")
    return dest


def git(repo, *args, data=None):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    p = subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=repo, input=data,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    require(p.returncode == 0, p.stderr.decode("utf-8", "replace").strip())
    return p.stdout.strip()


def restore_commit(repo, archive, record):
    # 用 Git 原样写入文件，避免 Windows 换行转换改变提交号。未收录的父提交标记为浅边界。
    with TemporaryDirectory(dir=repo.parent) as work, zipfile.ZipFile(archive) as src:
        paths = []
        for item in src.infolist():
            if item.is_dir():
                continue
            file = local(Path(work), item.filename)
            file.parent.mkdir(parents=True, exist_ok=True)
            with src.open(item) as origin, file.open("xb") as result:
                shutil.copyfileobj(origin, result)
            paths.append(item.filename.encode("utf-8"))
        require(len(paths) == record["source_files"], "源文件数量不符")
        git(repo, "read-tree", "--empty")
        # git hash-object 的输入路径相对于工作区。临时目录只存放本轮解压内容。
        listing = b"".join(b"../" + Path(work).name.encode() + b"/" + x + b"\n" for x in paths)
        hashes = git(repo, "hash-object", "-w", "--no-filters", "--stdin-paths", data=listing).splitlines()
        require(len(hashes) == len(paths), "读取 Git 对象失败")
        index = b"".join(b"100644 " + h + b"\t" + x + b"\0" for h, x in zip(hashes, paths))
        git(repo, "update-index", "-z", "--index-info", data=index)
    tree = git(repo, "write-tree").decode()
    raw = record["commit_text"]
    require(raw.startswith("tree " + tree + "\n"), "源码目录与交付提交不匹配")
    sha = git(repo, "hash-object", "-t", "commit", "-w", "--stdin", data=raw.encode()).decode()
    require(sha == record["commit"], "提交校验失败")
    with (repo / ".git/shallow").open("a", encoding="ascii", newline="\n") as f:
        f.write(sha + "\n")
    git(repo, "update-ref", "refs/heads/se-agent/releases/" + record["release"], sha)


def restore_files(source, target, row):
    target.mkdir(parents=True)
    for name, info in row["files"].items():
        check = hashlib.sha256()
        dest = local(target, name)
        with dest.open("xb") as output:
            for part in info["parts"]:
                with local(source, part).open("rb") as f:
                    for block in iter(lambda: f.read(1024 * 1024), b""):
                        check.update(block)
                        output.write(block)
        require(check.hexdigest() == info["sha256"] and dest.stat().st_size == info["size"],
                f"交付文件校验失败 {dest.name}，请重新下载对应轮次")


def create_library(folder, work, repo, deliveries, releases):
    db = work / "workbench.sqlite3"
    rows = json.loads(gzip.decompress((folder / "工作台索引.json.gz").read_bytes()))
    target = dict(path=str(deliveries.parent), repo=str(repo), delivery_directory=str(deliveries))

    def locate(rel):
        rid = rel["release_id"]
        require(rid in releases and releases[rid]["commit"] == rel["git_commit"], "交付版本不一致")
        rel.update(directory=str(deliveries), release_directory=str(deliveries / "releases" / rid))
        rel["hashes"] = {k: f["sha256"] for k, f in releases[rid]["files"].items()}

    conn = sqlite3.connect(db)
    try:
        conn.executescript((HERE / "工具/结构.sql").read_text(encoding="utf-8"))
        for table, items in rows.items():
            columns = [x[1] for x in conn.execute("SELECT * FROM pragma_table_info(?)", (table,))]
            require(columns and all(re.fullmatch("[a-z_][a-z_0-9]*", k) for k in [table]+columns),
                    f"索引结构有误 {table}")
            sql = f'INSERT INTO "{table}" VALUES (' + ",".join("?" for _ in columns) + ")"
            for item in items:
                require(set(item) == set(columns), f"索引字段不符 {table}")
                if table == "workspace_targets":
                    item.update(path=target["path"], repo=target["repo"])
                if table in ("steward_jobs", "workspace_releases", "release_receipts"):
                    obj = json.loads(item["payload"])
                    if table == "steward_jobs":
                        require(obj["status"] == "completed", "仅支持已交付的案例")
                        obj["target"] = target
                        locate(obj["delivery"])
                    else:
                        locate(obj)
                    item["payload"] = json.dumps(obj, ensure_ascii=False)
                conn.execute(sql, [item[k] for k in columns])
        if (folder / "选稿/索引.json").exists():
            for job, digest, linked in read(folder / "选稿/索引.json"):
                require(re.fullmatch("[0-9a-f]{64}", digest), "选稿索引有误")
                if linked:
                    file = local(folder, "/".join(linked))
                else:
                    file = folder / "选稿" / (digest + ".png")
                    if not file.exists():
                        file = file.with_suffix(".txt")
                data = file.read_bytes()
                require(hashlib.sha256(data).hexdigest() == digest, f"设计稿校验失败 {file.name}")
                conn.execute("INSERT INTO studio_art(job,digest,content) VALUES(?,?,?)", (job,digest,data))
        require(not conn.execute("PRAGMA foreign_key_check").fetchone(), "库内引用不完整")
        require(conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "资料库结构异常")
        require(conn.execute("SELECT count(*) FROM runs WHERE state='completed'").fetchone()[0]
                == len(releases), "已完成轮次不符")
        conn.commit()
    finally:
        conn.close()
    return db


def prepare(name, dest):
    folder, work = HERE / name, dest / name
    index = read(folder / "交付清单.json")
    require(index["project"] == name and re.fullmatch("[0-9a-f]{32}", index["id"]), "案例编号不一致")
    repo = work / "Project"
    deliveries = work / "Delivery" / ("SE-Agent-交付-" + index["id"][:8])
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main", "--template=")
    releases = {}
    for row in index["releases"]:
        rid = row["release"]
        require(re.fullmatch("[0-9a-f]{16}", rid), "交付编号不符")
        archive = deliveries / "releases" / rid
        print(f"  {name}  {row['folder']}  {row['commit'][:8]}", flush=True)
        restore_files(local(folder,row["folder"]), archive, row)
        restore_commit(repo, archive / "source.zip", row)
        releases[rid] = row
    latest = index["releases"][-1]
    git(repo, "update-ref", "refs/heads/main", latest["commit"])
    git(repo, "read-tree", "--reset", "-u", "HEAD")
    require(not git(repo, "status", "--porcelain"), "工程文件核验失败")
    for key in latest["files"]:
        shutil.copyfile(local(archive, key), local(deliveries, key))
    return create_library(folder, work, repo, deliveries, releases)


def main():
    parser = argparse.ArgumentParser(description="从交付文件创建独立的 SE-Agent 送审副本")
    parser.add_argument("--case", choices=CASES, help="只准备一个案例，默认准备三份")
    parser.add_argument("--output", type=Path, default=Path.home() / "SE-Agent-Review",
                        help="输出目录。已有同名案例时不覆盖")
    opts = parser.parse_args()
    dest = opts.output.resolve()
    selected = [opts.case] if opts.case else CASES
    require(shutil.which("git"), "请先安装 Git 并加入 PATH")
    require(not dest.is_relative_to(HERE), "请在送审目录之外选择工作目录")
    for name in selected:
        require(not (dest / name).exists(), f"{dest / name} 已存在。请直接打开已有副本，或用 --output 选新目录。")
    files = [prepare(name, dest) for name in selected]
    print("\n校验完成。在 SE-Agent 桌面端依次点「打开已有项目」「选择主数据库」，每次选择一个文件。")
    print(*files, sep="\n")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, sqlite3.Error, zipfile.BadZipFile, KeyError) as error:
        sys.exit(f"未能完成准备。{error}\n请检查文件是否下载齐全，并改用新的空目录重试。")

