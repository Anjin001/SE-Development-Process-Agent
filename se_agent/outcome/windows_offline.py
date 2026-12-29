"""Per-command Windows network isolation for a disposable verification checkout.

The workbench owns the profile lifetime so that a terminated command cannot
strand it. The launcher checks the suspended process before it can run.
"""

import ctypes as C
import shutil
import stat
import sys
import time
from contextlib import contextmanager, ExitStack
from ctypes import wintypes as W
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

P = C.c_void_p
USER = C.WinDLL("userenv", use_last_error=True)
USER.CreateAppContainerProfile.argtypes = [W.LPCWSTR, W.LPCWSTR, W.LPCWSTR, P, W.DWORD, P]
USER.DeleteAppContainerProfile.argtypes = [W.LPCWSTR]


def _runtime_files(directory, names):
    # Inspect before copytree descends, including junctions on Windows.
    ignored = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo")(directory, names)
    for name in names:
        if name in ignored:
            continue
        info = (Path(directory) / name).lstat()
        if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise PermissionError("离线复测的运行时包含链接，请检查工作台安装目录。")
    return ignored


@contextmanager
def profile():
    from .windows_child import A, K, need

    name = "SEAgent.Check." + uuid4().hex
    sid = P()
    hr = USER.CreateAppContainerProfile(name, name, "SE-Agent offline check", None, 0, C.byref(sid))
    if hr:
        # Never reuse or remove a pre-existing profile, even on a name collision.
        raise OSError(f"无法新建临时离线容器 (0x{hr & 0xffffffff:08X})")
    try:
        text = W.LPWSTR()
        need(A.ConvertSidToStringSidW(sid, C.byref(text)))
        try:
            yield text.value, name
        finally:
            K.LocalFree(text)
    finally:
        A.FreeSid.argtypes = [P]
        A.FreeSid.restype = P
        A.FreeSid(sid)
        # Windows may still be releasing files after the job handle closes.
        until = time.monotonic() + 5
        while USER.DeleteAppContainerProfile(name):
            if time.monotonic() >= until:
                raise OSError("临时离线容器未能清理，请检查残留的测试进程。容器名 " + name)
            time.sleep(.2)


@contextmanager
def prepare(root, args):
    from .protocol import project_path
    from .windows_child import grant, packaged_runtime

    # Only ephemeral source snapshots are eligible. Do not grant access to a
    # development checkout or to the application installation.
    if (root / ".git").exists():
        raise OSError("请在工作台的提交副本中请求离线复测。")
    with ExitStack() as stack:
        runtime = packaged_runtime()
        if runtime and Path(args[0]).resolve() == Path(sys.executable).resolve():
            folder = Path(stack.enter_context(TemporaryDirectory(prefix="se-offline-")))
            mirror = folder / "runtime"
            mirror.mkdir()
            args = [str(mirror / Path(args[0]).name), *args[1:]]
        else:
            mirror = None
        sid, name = stack.enter_context(profile())
        grant(root, "M", sid=sid)
        # AppContainer rewrites TEMP/TMP below the child's LOCALAPPDATA.
        # Windows created the real profile elsewhere; provision its redirected
        # temp path in this disposable checkout, under the existing grant only.
        package = project_path(root, f".se-local/Packages/{name.lower()}", allow_cache=True)
        package.mkdir(parents=True)
        (package / "AC" / "Temp").mkdir(parents=True)
        if mirror:
            # Inherit both grants on creation. Copy bytes, not source ACLs.
            grant(mirror, "RX", sid=sid)
            grant(mirror, "RX", sid=grant(root, "M"))
            shutil.copytree(runtime, mirror, dirs_exist_ok=True, copy_function=shutil.copyfile,
                            ignore=_runtime_files)
        yield sid, args


class Capabilities(C.Structure):
    _fields_ = [("sid", P), ("groups", P), ("count", W.DWORD), ("reserved", W.DWORD)]


@contextmanager
def attributes(kernel, start, sid, need):
    class Extended(C.Structure):
        _fields_ = [("start", type(start)), ("attributes", P)]

    kernel.InitializeProcThreadAttributeList.argtypes = [P, W.DWORD, W.DWORD, P]
    kernel.UpdateProcThreadAttribute.argtypes = [P, W.DWORD, C.c_size_t, P, C.c_size_t, P, P]
    kernel.DeleteProcThreadAttributeList.argtypes = [P]
    kernel.DeleteProcThreadAttributeList.restype = None
    size = C.c_size_t()
    kernel.InitializeProcThreadAttributeList(None, 1, 0, C.byref(size))
    block = C.create_string_buffer(size.value)
    need(kernel.InitializeProcThreadAttributeList(block, 1, 0, C.byref(size)))
    try:
        # PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES, no network or other capabilities.
        caps = Capabilities(sid, None, 0, 0)
        need(kernel.UpdateProcThreadAttribute(block, 0, 0x20009, C.byref(caps), C.sizeof(caps), None, None))
        extended = Extended(start, C.addressof(block))
        extended.start.size = C.sizeof(extended)
        yield extended
    finally:
        kernel.DeleteProcThreadAttributeList(block)


def attest(kernel, api, process, expected_sid, need, *, write_scope=None):
    """Verify TokenIsAppContainer, TokenCapabilities and TokenAppContainerSid."""
    token = P()
    need(api.OpenProcessToken(process, 8, C.byref(token)))
    try:
        total = W.DWORD()

        def read(kind):
            buf = C.create_string_buffer(512)
            need(api.GetTokenInformation(token, kind, buf, C.sizeof(buf), C.byref(total)))
            return buf

        if not W.DWORD.from_buffer_copy(read(29)).value or W.DWORD.from_buffer_copy(read(30)).value:
            raise OSError("离线容器令牌或能力列表与请求不符。")
        data = read(31)
        actual = P.from_buffer(data)
        if not actual.value or not api.EqualSid(expected_sid, actual):
            raise OSError("离线容器身份不匹配。")
        if write_scope is not None:
            # TokenRestrictedSids is a TOKEN_GROUPS with an aligned, variable
            # length SID_AND_ATTRIBUTES array. Fail closed before ResumeThread.
            class Group(C.Structure):
                _fields_ = [("sid", P), ("flags", W.DWORD)]

            restricted = read(11)
            count = W.DWORD.from_buffer(restricted).value
            groups = (Group * count).from_buffer(restricted, C.alignment(Group))
            if not any(g.sid and api.EqualSid(write_scope, g.sid) for g in groups):
                raise OSError("离线兼容读取缺少本次副本的写入限制。")
    finally:
        kernel.CloseHandle(token)
