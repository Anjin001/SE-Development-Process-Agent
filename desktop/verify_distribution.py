"""Check a fresh build and exercise Inno Setup only in a throwaway installation."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

if __package__:
    from . import build
else:
    import build


def verify_archive(folder, archive):
    files = {p.relative_to(folder).as_posix(): build.filehash(p) for p in build.payload(folder)}
    if not files:
        raise ValueError("Application folder is empty")
    with ZipFile(archive) as bundle:
        if len(bundle.infolist()) != len(files):
            raise ValueError("Unexpected number of archive members")
        remaining = set(files)
        for entry in bundle.infolist():
            if not entry.filename.startswith("SE-Agent/"):
                raise ValueError("Unexpected archive root")
            name = entry.filename[len("SE-Agent/"):]
            if name not in remaining:
                raise ValueError("Unexpected or duplicate member: " + name)
            with bundle.open(entry) as src:
                if hashlib.file_digest(src, "sha256").hexdigest() != files[name]:
                    raise ValueError("File does not match the packaged version: " + name)
            remaining.remove(name)
    return files


def check_install(target, files):
    for name, digest in files.items():
        if build.filehash(target / name) != digest:
            raise ValueError("Installed copy changed: " + name)


def run(exe, *extra):
    subprocess.run([str(exe), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-", *extra],
                   timeout=420, check=True, creationflags=subprocess.CREATE_NO_WINDOW)


def verify_installation(folder, files, compiler):
    """A distinct test AppId. No user shortcuts, registration or existing application directory."""
    with TemporaryDirectory(prefix="se-package-") as temp:
        root = Path(temp)
        setup = root / "isolated.exe"
        target = root / "用户目录" / "SE-Agent"
        db = root / "profile" / "workbench.sqlite3"
        db.parent.mkdir()
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE projects(label)")
            conn.execute("INSERT INTO projects VALUES('保存的工程')")
            conn.commit()
        before = build.filehash(db)
        build.installer(folder, setup, compiler, build.payload(folder), isolated=True)
        run(setup, "/DIR=" + str(target))
        check_install(target, files)
        app = target / "app/build.json"
        user_file = target / "PreviewIndex/local.txt"
        user_file.parent.mkdir()
        user_file.write_text("local-only", "utf8")
        app.write_text("obsolete", "utf8")
        run(setup, "/DIR=" + str(target))
        check_install(target, files)
        run(target / "unins000.exe")
        deadline = time.monotonic() + 30
        while (target / build.HOST).exists() and time.monotonic() < deadline:
            time.sleep(.2)
        if any((target / name).exists() for name in files):
            raise RuntimeError("Packaged files still present after uninstall")
        if build.filehash(db) != before or user_file.read_text("utf8") != "local-only":
            raise RuntimeError("Local state changed during setup or removal")
        return dict(checked_files=len(files), reinstall=True, uninstall=True, local_files_preserved=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--zip", type=Path, required=True)
    parser.add_argument("--iscc", type=Path, help="On Windows, compile and run the isolated setup check")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    folder = args.out.resolve()
    files = verify_archive(folder, args.zip)
    meta = json.loads((folder / "app/build.json").read_text("utf8"))
    if meta["executable_sha256"] != files.get(build.HOST):
        raise ValueError("The host does not match its build record")
    report = dict(commit=meta["source_commit"], archive=args.zip.name, sha256=build.filehash(args.zip),
                  files=len(files), host=files[build.HOST], bytes=args.zip.stat().st_size)
    if args.iscc:
        if os.name != "nt":
            raise RuntimeError("The installer needs Windows")
        report["isolated_setup"] = verify_installation(folder, files, args.iscc)
    result = json.dumps(report, indent=2, ensure_ascii=False)
    if args.report:
        build.check_output(folder, args.report)
        with args.report.open("x", encoding="utf8") as dest:
            dest.write(result + "\n")
    print(result)


if __name__ == "__main__":
    main()
