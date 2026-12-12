"""Prepare workbench-owned Windows build tools independently of project source."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep


PACKAGES = (
    "PyInstaller==6.22.3", "pyinstaller-hooks-contrib==2026.11", "reportlab==5.1.3",
    "altgraph==0.17.5", "packaging==26.4", "pefile==2024.8.26", "pywin32-ctypes==0.2.3",
    "setuptools==65.5.0", "pillow==13.0.0", "charset-normalizer==3.5.3",
)
PYTEST_PACKAGES = (
    "pytest==8.3.5", "iniconfig==2.0.0", "pluggy==1.5.0", "colorama==0.4.6",
    "exceptiongroup==1.2.2", "tomli==2.2.1",
)
SYSTEM_ENV = {
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP",
    "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "PROGRAMDATA", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "TCL_LIBRARY", "TK_LIBRARY",
}


class BuildEnvironmentError(OSError):
    pass


def build_process_env():
    return {key:value for key,value in os.environ.items() if key.upper() in SYSTEM_ENV} | {
        "PYTHONIOENCODING":"utf-8", "PYTHONUTF8":"1", "PYTHONUNBUFFERED":"1"}


def has_imports(candidate, modules):
    if not candidate.is_file():
        return False
    try:
        result = subprocess.run([str(candidate), "-I", "-c", "import " + ", ".join(modules)],
                                env=build_process_env(), capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


@contextmanager
def _setup_lock(path):
    import msvcrt

    with path.open("a+b") as lock:
        deadline = monotonic() + 270
        while True:
            try:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as error:
                if monotonic() >= deadline:
                    raise BuildEnvironmentError("另一个工作台仍在准备 Windows 打包工具，请稍后从当前步骤重试。") from error
                sleep(1)
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def _run_setup(command, cache, log, timeout):
    env = build_process_env() | {"PIP_CONFIG_FILE":os.devnull}
    with log.open("ab") as output:
        output.write(("\n" + subprocess.list2cmdline(command) + "\n").encode("utf-8"))
        output.flush()
        try:
            result = subprocess.run(command, cwd=cache, env=env, stdout=output,
                                    stderr=subprocess.STDOUT, timeout=timeout)
        except subprocess.TimeoutExpired as error:
            raise BuildEnvironmentError(f"准备 Windows 打包工具超时。日志：{log}") from error
    if result.returncode:
        raise BuildEnvironmentError(f"准备 Windows 打包工具失败，退出码 {result.returncode}。"
                                    f"请检查 PyPI 连接和本地 Python 版本。日志：{log}")


def prepare_build_python(base, required, progress=None):
    if progress is None:
        progress = lambda *_: None
    base_identity = subprocess.run([str(base), "-I", "-c", "import sys; print(sys.version)"],
                                   env=build_process_env(), capture_output=True, check=True, timeout=15)
    packages = PACKAGES
    if "pytest" in required:
        if "PyInstaller" not in required:
            dependencies = {"packaging"}
            if "reportlab" in required:
                dependencies.update({"reportlab", "pillow", "charset-normalizer"})
            packages = tuple(package for package in PACKAGES if package.partition("==")[0] in dependencies)
        packages += PYTEST_PACKAGES
    fingerprint = hashlib.sha256(str(base.resolve()).encode("utf-8") + base_identity.stdout
                                 + "\n".join(packages).encode("ascii")).hexdigest()[:16]
    parent = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    cache = Path(os.environ.get("SE_AGENT_BUILD_CACHE") or parent / "SE-Agent" / "windows-build").resolve()
    cache.mkdir(parents=True, exist_ok=True)
    folder = cache / fingerprint
    interpreter = folder / "Scripts" / "python.exe"
    ready = folder / ".ready"
    log = cache / f"{fingerprint}.log"
    if ready.is_file() and has_imports(interpreter, required):
        return str(interpreter)
    progress("正在准备隔离的 Windows 打包环境", 270)
    with _setup_lock(cache / f"{fingerprint}.lock"):
        if ready.is_file() and has_imports(interpreter, required):
            return str(interpreter)
        ready.unlink(missing_ok=True)
        if not has_imports(interpreter, ["pip"]):
            _run_setup([str(base), "-I", "-m", "venv", str(folder)], cache, log, 60)
        progress("正在安装 Windows 验证所需的工具", 180)
        _run_setup([str(interpreter), "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
                    "install", "--no-input", "--only-binary=:all:", "--no-deps",
                    "--index-url", "https://pypi.org/simple", *packages], cache, log, 180)
        if not has_imports(interpreter, required):
            raise BuildEnvironmentError(f"Windows 打包工具安装后未通过导入检查。日志：{log}")
        ready.touch()
    return str(interpreter)
