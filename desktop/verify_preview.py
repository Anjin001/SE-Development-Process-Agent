"""Opt-in Windows integration test. Use a private desktop and throwaway GUI fixtures.

Run with Python 3.11, pywin32 and pywinauto. No focus switch, keyboard or mouse input.
The caller can supply a private wheel directory using --tools. This script is not shipped.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import site
import subprocess
import sys
import time
from ctypes import wintypes as w
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile

CS = """
using System;
using System.IO;
using System.Windows.Forms;
class Check {
  [STAThread] static int Main(string[] args) {
    if (args.Length == 1 && args[0] == "--check") {
      return File.ReadAllText("version.txt") == "reviewed" ? 0 : 10;
    }
    if (System.IO.File.Exists("missing")) return 27;
    if (System.IO.File.Exists("delay")) System.Threading.Thread.Sleep(1600);
    var window = new Form { Text="SE-Agent Preview Test", Width=400, Height=240 };
    if (!File.Exists("blank")) {
      var save = new Button { Text=File.Exists("save.txt") ? File.ReadAllText("save.txt") : "test-ready", Width=225 };
      save.Click += delegate {
        File.WriteAllText("save.txt", File.ReadAllText("version.txt"));
        window.Close();
      };
      window.Controls.Add(save);
    }
    var timer = new Timer { Interval=16000 };
    timer.Tick += delegate { window.Close(); };
    timer.Start();
    Application.Run(window);
    return 0;
  }
}
"""


def private_process(tools):
    import win32api
    import win32event
    import win32process

    desktop = "SE_Preview_" + uuid4().hex
    ui = ctypes.WinDLL("user32", use_last_error=True)
    ui.CreateDesktopW.argtypes = (w.LPCWSTR, w.LPCWSTR, w.LPVOID, w.DWORD, w.DWORD, w.LPVOID)
    ui.CreateDesktopW.restype = w.HANDLE
    ui.CloseDesktop.argtypes = (w.HANDLE,)
    handle = ui.CreateDesktopW(desktop, None, None, 0, 0x10000000, None)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        info = win32process.STARTUPINFO()
        info.lpDesktop = desktop
        args = [sys.executable, "-B", str(Path(__file__).resolve()), "--isolated"]
        if tools:
            args.extend(["--tools", str(tools)])
        process, thread, _, _ = win32process.CreateProcess(
            sys.executable, subprocess.list2cmdline(args), None, None, False, 0, None, None, info,
        )
        win32api.CloseHandle(thread)
        try:
            if win32event.WaitForSingleObject(process, 75000) != 0:
                win32process.TerminateProcess(process, 2)
                raise TimeoutError("Private preview timeout")
            return win32process.GetExitCodeProcess(process)
        finally:
            win32api.CloseHandle(process)
    finally:
        ui.CloseDesktop(handle)


def verify_zip(folder, exe):
    """Only this synthetic preview gets an interaction. No user archive is opened."""
    from pywinauto import Application
    from se_agent.outcome import runner
    from se_agent.outcome.protocol import file_sha256
    from se_agent.studio import preview_runtime as runtime
    from se_agent.studio.preview_cache import Package, prepare
    from se_agent.studio.preview_sources import find_entries

    project = folder / "project"
    project.mkdir()
    bundle = project / "product.zip"
    with ZipFile(bundle, "w") as archive:
        archive.write(exe, "产品/main.exe")
        archive.writestr("产品/version.txt", "reviewed")
    spec = dict(kind="entry", package=bundle.name, cwd="产品", desktop="isolated",
                argv=["./main.exe", "--check"])
    check = runner.run_check(project, spec, folder / "evidence")
    assert check["status"] == "passed", check.get("detail")
    assert check["launch"]["sha256"] == file_sha256(bundle)
    assert check["launch"]["entry"] == "产品/main.exe"
    package = Package(bundle, bundle.name, file_sha256(bundle), "product")
    entry, = find_entries(package)
    for expected in ("test-ready", "reviewed"):
        base, files, reused = prepare(folder / "cache", package)
        assert reused == (expected == "reviewed")
        active = runtime.launch(entry, base, files)
        try:
            app = Application(backend="win32").connect(process=active.process.pid, timeout=6)
            window = app.window(title="SE-Agent Preview Test")
            window.wait("visible enabled", timeout=8)
            button, = window.children()
            assert button.window_text() == expected, button.window_text()
            button.click()
            assert active.process.wait(timeout=8) == 0
        finally:
            if active.alive():
                active.process.terminate()
                active.process.wait(timeout=5)
    assert file_sha256(bundle) == package.sha
    return dict(mode="archive", launch=check["launch"]["entry"], save=True, reopened=True)


def verify(folder):
    from pywinauto import Application
    from se_agent.contracts import InvalidState
    from se_agent.studio import preview_runtime as runtime
    from se_agent.studio.preview_sources import Entry
    from se_agent.studio.preview_cache import Package
    from se_agent.outcome.protocol import file_sha256

    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    exe = folder / "fixture.exe"
    (folder / "fixture.cs").write_text(CS, encoding="utf-8")
    subprocess.run([str(csc), "/nologo", "/target:winexe", "/r:System.Windows.Forms.dll",
                    "/out:fixture.exe", "fixture.cs"], cwd=folder, check=True)
    item = Entry(Package(exe, exe.name, file_sha256(exe), "local"), exe.name, "app")
    results = []
    for mode in ("normal", "delay", "blank", "missing"):
        marker = folder / mode
        marker.touch()
        active = None
        try:
            try:
                active = runtime.launch(item, folder, [item.file])
            except InvalidState as error:
                if mode != "missing" or "27" not in str(error):
                    raise
                results.append(dict(mode=mode, exit=27))
                continue
            first = active.status()["state"]
            deadline = time.monotonic() + 9
            if mode == "missing":
                assert active.process.wait(timeout=8) == 27
                assert active.status()["state"] == "exited"
                results.append(dict(mode=mode, exit=27))
                continue
            if mode == "delay":
                assert first == "process", first
            while (obs := active.status())["state"] != "responding" and time.monotonic() < deadline:
                time.sleep(0.15)
            assert obs["state"] == "responding", obs
            assert "内容" in obs["message"]
            gui = Application(backend="win32").connect(process=active.process.pid, timeout=5)
            controls = gui.window(title="SE-Agent Preview Test").children()
            ready = any(c.window_text() == "test-ready" for c in controls)
            assert ready == (mode != "blank"), mode
            results.append(dict(mode=mode, initial=first, final=obs["state"], control=ready))
        finally:
            marker.unlink()
            if active and active.alive():
                active.process.terminate()
                active.process.wait(timeout=5)
    return [*results, verify_zip(folder, exe)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tools", type=Path)
    parser.add_argument("--isolated", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("Windows only")
    if args.tools:
        site.addsitedir(str(args.tools.resolve()))
    if not args.isolated:
        return private_process(args.tools)
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    with TemporaryDirectory(prefix="se-ui-probe-") as temp:
        print(json.dumps(verify(Path(temp).resolve())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
