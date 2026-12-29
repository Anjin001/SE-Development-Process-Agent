"""Assemble a self-contained Windows x64 directory, without including local state."""

import argparse
import hashlib
import io
import json
import os
import shutil
import stat
import struct
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SDK = "1.0.4402.50"
PIN = "ce932a5fc2e49a050839434eec3d31f8ff0b7cb8e2ffcc79cb541b256f4b1f2b"
HOST = "SE-Agent.exe"


def filehash(p):
    with p.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def webview(out, source):
    if source:
        data = source.read_bytes()
    else:
        url = f"https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/{SDK}/microsoft.web.webview2.{SDK}.nupkg"
        with urlopen(url, timeout=100) as request:
            data = request.read()
    if hashlib.sha256(data).hexdigest() != PIN:
        raise RuntimeError("WebView2 SDK checksum mismatch")
    with ZipFile(io.BytesIO(data)) as sdk:
        for name in [
            "lib/net462/Microsoft.Web.WebView2.Core.dll",
            "lib/net462/Microsoft.Web.WebView2.WinForms.dll",
            "runtimes/win-x64/native/WebView2Loader.dll",
        ]:
            (out / Path(name).name).write_bytes(sdk.read(name))
        (out / "WebView2-LICENSE.txt").write_bytes(sdk.read("LICENSE.txt"))


def icon(out):
    # Use Chromium's SVG renderer for the repository's vector logo.
    from playwright.sync_api import sync_playwright

    images = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, channel="msedge")
        page = browser.new_page(viewport={"width": 256, "height": 256})
        svg = (REPO / "prototypes/studio/mark.svg").read_text("utf8")
        for side in [16, 20, 24, 32, 40, 48, 64, 128, 256]:
            page.set_content(
                f"<style>body{{margin:0}}svg{{display:block;width:{side}px;height:{side}px}}</style>" + svg
            )
            png = page.locator("svg").screenshot(omit_background=True)
            images.append((side, png))
        browser.close()
    directory = bytearray(struct.pack("<HHH", 0, 1, len(images)))
    offset = 6 + len(images) * 16
    for side, data in images:
        directory.extend(struct.pack("<BBBBHHII", side % 256, side % 256, 0, 0, 1, 32, len(data), offset))
        offset += len(data)
    out.write_bytes(bytes(directory) + b"".join(data for size, data in images))


def compile_host(out):
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    with TemporaryDirectory() as temp:
        ico = Path(temp) / "studio.ico"
        icon(ico)
        subprocess.run(
            [
                str(csc),
                "/nologo",
                "/target:winexe",
                "/platform:x64",
                "/optimize+",
                "/utf8output",
                "/codepage:65001",
                "/win32manifest:" + str(HERE / "Studio.manifest"),
                "/win32icon:" + str(ico),
                "/out:" + str(out / HOST),
                "/r:System.Web.Extensions.dll",
                "/r:System.Drawing.dll",
                "/r:System.Windows.Forms.dll",
                "/r:" + str(out / "Microsoft.Web.WebView2.Core.dll"),
                "/r:" + str(out / "Microsoft.Web.WebView2.WinForms.dll"),
                str(HERE / "Program.cs"),
                str(HERE / "DesktopProbe.cs"),
            ],
            check=True,
        )


def tree(source, dest, *skip):
    ignore = shutil.ignore_patterns(
        "__pycache__",
        "*.pyc",
        "*.pyo",
        ".git",
        ".env",
        "*.sqlite*",
        "*.log",
        "*.tmp",
        "direct_url.json",
        "*.pdb",
        *skip,
    )
    shutil.copytree(source, dest, ignore=ignore, dirs_exist_ok=True)


def runtime(out, packages):
    # Copy a clean CPython installation plus explicit --target folders. Never
    # copy a developer's whole site-packages directory or environment files.
    base = Path(sys.base_prefix)
    out.mkdir(exist_ok=True)
    for name in (
        "python.exe",
        "pythonw.exe",
        "python3.dll",
        "python311.dll",
        "vcruntime140.dll",
        "vcruntime140_1.dll",
        "LICENSE.txt",
    ):
        shutil.copy2(base / name, out / name)
    for name in ("DLLs", "tcl"):
        tree(base / name, out / name, "*_test*")
    tree(base / "Lib", out / "Lib", "test", "tests", "idlelib", "site-packages")
    site = out / "Lib/site-packages"
    site.mkdir(exist_ok=True)
    for stem in ["pip", "pypdf"]:
        if any((path / stem).is_dir() for path in packages):
            continue
        src = Path(sys.prefix) / "Lib/site-packages"
        for pkg in [src / stem, *src.glob(stem + "-*.dist-info")]:
            tree(pkg, site / pkg.name, "tests")
    for path in packages:
        if path.resolve() in (base.resolve(), (base / "Lib/site-packages").resolve(), REPO):
            raise RuntimeError("Supply a dedicated dependency directory")
        tree(path, site, "bin", "Scripts", "*.pth", "*.egg-link", "*.bat", "*.cmd", "*.ps1")
    test = "import sys,venv,sqlite3,ctypes,ssl,tkinter,pip,pypdf,playwright.sync_api,langgraph.graph,autogen_agentchat,autogen_ext; print('runtime',sys.version)"
    subprocess.run([str(out / "python.exe"), "-I", "-B", "-c", test], check=True)


def app_files(out):
    app = out / "app"
    app.mkdir(exist_ok=True)
    shutil.copy2(HERE / "start.py", app / "start.py")
    for base, ext in (
        ("se_agent", {".py", ".md", ".json", ".txt", ".sql", ".ps1", ".sh", ".html", ".js"}),
        ("prototypes", {".html", ".svg", ".js", ".css", ".png", ".woff", ".woff2", ".ico"}),
    ):
        for source in (REPO / base).rglob("*"):
            if not source.is_file() or source.suffix not in ext or "__pycache__" in source.parts:
                continue
            target = app / source.relative_to(REPO)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    (app / "docs").mkdir(exist_ok=True)
    for name in ("整合运行说明.md", "接口契约-v2.md", "outcome-workbench.md", "desktop-p8-p14.md",
                 "desktop-p15-p21.md", "desktop-p22-p28.md", "professional-tools.md",
                 "desktop-design-workflow.md", "visual-chat.md"):
        shutil.copy2(REPO / "docs" / name, app / "docs" / name)
    for name in ("requirements-smoke.txt", "requirements-workbench.txt"):
        shutil.copy2(REPO / name, app / name)
    if (HERE / "README.md").is_file():
        shutil.copy2(HERE / "README.md", out / "使用说明.md")
    version = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip()
    meta = {
        "source_commit": version,
        "offline_forms_probe": True,
        "sdk": SDK,
        "sdk_sha256": PIN,
        "executable_sha256": filehash(out / HOST),
    }
    (app / "build.json").write_text(json.dumps(meta, indent=2), "utf8")


def payload(out):
    """Enumerate one distribution file set. Both formats omit machine-local state."""
    files = []
    for path in sorted(out.rglob("*")):
        parts = path.relative_to(out).parts
        if parts[0].casefold() == "previewindex" or "__pycache__" in parts:
            continue
        if path.suffix in {".pyc", ".pyo"}:
            continue
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Use a clean staging folder without links: " + str(path))
        if stat.S_ISREG(info.st_mode):
            if path.name.casefold() in {".env", "workbench.cli-local.json"} or path.suffix.lower().startswith(".sqlite"):
                raise ValueError("Unexpected local data in distribution: " + str(path))
            files.append(path)
    return files


def check_output(out, dest):
    if out.resolve() in dest.resolve().parents or dest.resolve() == out.resolve():
        raise ValueError("Place distribution files outside the application folder.")
    if dest.exists():
        raise FileExistsError(dest)


def archive(out, dest, files=None):
    check_output(out, dest)
    with ZipFile(dest, "x", ZIP_DEFLATED, compresslevel=5) as zipfile:
        for path in files if files is not None else payload(out):
            zipfile.write(path, Path("SE-Agent") / path.relative_to(out))
    print("zip", dest, filehash(dest))


def install_sources(out, files):
    # Avoid wildcard expansion picking up an old profile or preview binding between builds.
    for path in files:
        parent = path.relative_to(out).parent
        target = "{app}" if not parent.parts else "{app}\\" + str(parent).replace("{", "{{")
        source = str(path.resolve()).replace("{", "{{")
        yield f'Source: "{source}"; DestDir: "{target}"; Flags: ignoreversion'


def installer(out, dest, compiler, files=None, *, isolated=False):
    check_output(out, dest)
    if dest.suffix.casefold() != ".exe":
        raise ValueError("The installer filename must end in .exe")
    meta = json.loads((out / "app/build.json").read_text("utf8"))
    version = meta["source_commit"][:10]
    files = files if files is not None else payload(out)
    with TemporaryDirectory() as temp:
        include = Path(temp) / "payload.iss"
        include.write_text("\n".join(install_sources(out, files)) + "\n", "utf-8-sig")
        args = [str(compiler), "/Qp", "/O" + str(dest.resolve().parent), "/F" + dest.stem,
                "/DSourceCommit=" + version, "/DPayload=" + str(include)]
        if isolated:
            args.append("/DIsolatedCheck")
        subprocess.run([*args, str(HERE / "installer.iss")], check=True)
    print("installer", dest, filehash(dest))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--vendor", action="append", type=Path, default=[])
    parser.add_argument("--sdk", type=Path)
    parser.add_argument("--zip", type=Path)
    parser.add_argument("--installer", type=Path, help="Generate a per-user Inno Setup installer")
    parser.add_argument("--iscc", type=Path, default="ISCC.exe", help="Path to the Inno Setup compiler")
    parser.add_argument(
        "--refresh-app", action="store_true", help="Local development only, refresh a previous isolated build"
    )
    args = parser.parse_args()
    if os.name != "nt" or sys.version_info[:2] != (3, 11) or struct.calcsize("P") != 8:
        raise RuntimeError("Build on Windows with Python 3.11 x64.")
    out = args.out.resolve()
    out.mkdir(exist_ok=True, parents=True)
    if args.refresh_app:
        if not (out / "app/build.json").is_file() or args.zip or args.installer:
            raise RuntimeError("Only an existing, unpackaged development build can be refreshed.")
    else:
        if any(out.iterdir()):
            raise FileExistsError("Choose an empty output folder")
        print("copying verified WebView2 package", flush=True)
        webview(out, args.sdk)
        print("bundling runtime", flush=True)
        runtime(out / "runtime", args.vendor)
    print("compiling host", flush=True)
    compile_host(out)
    app_files(out)
    print("desktop", out / HOST, filehash(out / HOST))
    if args.zip or args.installer:
        files = payload(out)
        if args.zip:
            archive(out, args.zip, files)
        if args.installer:
            installer(out, args.installer, args.iscc, files)


if __name__ == "__main__":
    main()
