"""Windows subprocess for project tools. Called with the host interpreter in isolated mode.

Trusted parent supplies the checkout, target command and inherited output handle.
The token has a second (restricting) SID check. A private per-directory SID
grants modify access to this checkout, with ordinary Users access for installed
tools and Windows. It does not grant access to other private user directories.
"""

import ctypes as C
import hashlib
import os
import subprocess
import sys
from contextlib import nullcontext
from ctypes import wintypes as W
from pathlib import Path

P = C.c_void_p
K = C.WinDLL("kernel32", use_last_error=True)
A = C.WinDLL("advapi32", use_last_error=True)
K.GetCurrentProcess.restype = P
K.GetStdHandle.restype = P
K.CloseHandle.argtypes = [P]
K.LocalFree.argtypes = [P]
K.WaitForSingleObject.argtypes = [P, W.DWORD]
K.GetExitCodeProcess.argtypes = [P, C.POINTER(W.DWORD)]
A.GetTokenInformation.argtypes = [P, W.DWORD, P, W.DWORD, P]
A.OpenProcessToken.argtypes = [P, W.DWORD, C.POINTER(P)]
A.ConvertStringSidToSidW.argtypes = [W.LPCWSTR, C.POINTER(P)]
A.CreateRestrictedToken.argtypes = [P, W.DWORD, W.DWORD, P, W.DWORD, P, W.DWORD, P, C.POINTER(P)]
A.CreateProcessAsUserW.argtypes = [P, W.LPCWSTR, W.LPWSTR, P, P, W.BOOL, W.DWORD, P, W.LPCWSTR, P, P]


class Sid(C.Structure):
    _fields_ = [("value", P), ("flags", W.DWORD)]


class Start(C.Structure):
    _fields_ = [
        ("size", W.DWORD),
        ("reserved", P),
        ("desktop", P),
        ("title", P),
        ("x", W.DWORD),
        ("y", W.DWORD),
        ("width", W.DWORD),
        ("height", W.DWORD),
        ("cols", W.DWORD),
        ("rows", W.DWORD),
        ("attr", W.DWORD),
        ("flags", W.DWORD),
        ("show", W.WORD),
        ("n", W.WORD),
        ("reserved2", P),
        ("stdin", P),
        ("stdout", P),
        ("stderr", P),
    ]


class Handles(C.Structure):
    _fields_ = [("process", P), ("thread", P), ("pid", W.DWORD), ("tid", W.DWORD)]


def need(result):
    if not result:
        raise C.WinError(C.get_last_error())


class Trustee(C.Structure):
    _fields_ = [("parent", P), ("op", W.DWORD), ("form", W.DWORD), ("kind", W.DWORD), ("sid", P)]


class Grant(C.Structure):
    _fields_ = [("rights", W.DWORD), ("mode", W.DWORD), ("inheritance", W.DWORD), ("trustee", Trustee)]


A.GetNamedSecurityInfoW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, P, P, P, P, P]
A.SetNamedSecurityInfoW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, P, P, P, P]
A.SetEntriesInAclW.argtypes = [W.DWORD, P, P, P]
A.GetAce.argtypes = [P, W.DWORD, C.POINTER(P)]
A.EqualSid.argtypes = [P, P]


def check(code):
    if code:
        raise C.WinError(code)


def grant(folder, access, *, sid=None):
    import struct

    if sid is None:
        label = hashlib.sha256(os.fsencode(str(folder).casefold() + ":" + access)).digest()
        sid = "S-1-5-21-" + "-".join(map(str, struct.unpack("<IIII", label[:16])))
    source = P()
    sd = P()
    target = P()
    ptr = P()
    try:
        need(A.ConvertStringSidToSidW(sid, C.byref(ptr)))
        check(A.GetNamedSecurityInfoW(str(folder), 1, 4, None, None, C.byref(source), None, C.byref(sd)))
        if not source.value:
            raise PermissionError("无法验证目录访问限制")
        mask = 0x1301BF if access == "M" else 0x1200A9
        count = C.c_uint16.from_address(source.value + 4).value
        for index in range(count):
            ace = P()
            need(A.GetAce(source, index, C.byref(ace)))
            if C.c_ubyte.from_address(ace.value).value == 0 and A.EqualSid(ace.value + 8, ptr):
                return sid
        # This inheritable ACE is only set on a worker checkout, an exported
        # verification snapshot or the desktop package's private runtime.
        # Never propagate it into other files through links already on disk.
        for parent, dirs, files in os.walk(folder):
            for name in (*dirs, *files):
                info = os.lstat(os.path.join(parent, name))
                if info.st_file_attributes & 0x400 or (
                    not (info.st_file_attributes & 0x10) and info.st_nlink > 1
                ):
                    raise PermissionError("工作目录中存在链接，请使用独立副本。")
        entry = Grant(mask, 1, 3, Trustee(None, 0, 0, 0, ptr))
        check(A.SetEntriesInAclW(1, C.byref(entry), source, C.byref(target)))
        check(A.SetNamedSecurityInfoW(str(folder), 1, 4, None, None, target, None))
        return sid
    finally:
        for mem in (sd, target, ptr):
            if mem:
                K.LocalFree(mem)


U = C.WinDLL("user32", use_last_error=True)


class Security(C.Structure):
    _fields_ = [("size", W.DWORD), ("desc", P), ("inherit", W.BOOL)]


U.CreateWindowStationW.restype = P
U.CreateWindowStationW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, P]
U.GetProcessWindowStation.restype = P
U.GetProcessWindowStation.argtypes = []
U.GetUserObjectInformationW.argtypes = [P, C.c_int, P, W.DWORD, P]
U.SetProcessWindowStation.argtypes = [P]
U.CreateDesktopW.restype = P
U.CreateDesktopW.argtypes = [W.LPCWSTR, P, P, W.DWORD, W.DWORD, P]
A.ConvertSidToStringSidW.argtypes = [P, P]
A.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [W.LPCWSTR, W.DWORD, P, P]


def station(token, sid, *, desktop=False, container=None):
    """Select a private station by default, or a fresh non-input desktop for GUI checks."""
    name = "SE" + os.urandom(8).hex()
    owner = C.create_string_buffer(1024)
    total = W.DWORD()
    need(A.GetTokenInformation(token, 1, owner, C.sizeof(owner), C.byref(total)))
    text = W.LPWSTR()
    need(A.ConvertSidToStringSidW(Sid.from_buffer(owner).value, C.byref(text)))
    # The restricted SID only needs read/control of objects, menus, window
    # creation and enumeration on its new desktop. No hooks or desktop switch.
    access = "0x000200C7" if desktop else "GA"
    prefix = "D:P" if desktop else "D:"
    descriptor = prefix + "(A;;GA;;;" + text.value + ")(A;;" + access + ";;;" + sid + ")"
    K.LocalFree(text)
    if container:
        # Only the newly created private objects belong to the low-integrity app.
        descriptor += "(A;;" + access + ";;;" + container + ")S:(ML;;NW;;;LW)"
    sd = P()
    need(A.ConvertStringSecurityDescriptorToSecurityDescriptorW(descriptor, 1, C.byref(sd), None))
    sa = Security(C.sizeof(Security), sd, not desktop)
    try:
        # Windows can map visible windows only on its interactive station.
        # Never switch desktops, change the station ACL or inherit a handle
        # to the desktop. The short-lived launcher owns the new objects.
        if desktop:
            ws = U.GetProcessWindowStation()
            need(ws)
        else:
            ws = U.CreateWindowStationW(None, 0, 0x10000000, C.byref(sa))
            need(ws)
            need(U.SetProcessWindowStation(ws))
        title = C.create_unicode_buffer(512)
        need(U.GetUserObjectInformationW(ws, 2, title, C.sizeof(title), C.byref(total)))
        if desktop and title.value.casefold() != "winsta0":
            raise OSError("当前 Windows 会话没有可创建独立测试桌面的窗口站。")
        need(U.CreateDesktopW(name, None, None, 0, 0x10000000, C.byref(sa)))
        return C.create_unicode_buffer(title.value + "\\" + name)
    finally:
        K.LocalFree(sd)


def private_dacl(child, principal):
    # Also grant the process use of its own private kernel objects.
    size = W.DWORD()
    A.GetTokenInformation(child, 6, None, 0, C.byref(size))
    data = C.create_string_buffer(size.value)
    need(A.GetTokenInformation(child, 6, data, size, C.byref(size)))
    acl = P.from_buffer(data)
    target = P()
    entry = Grant(0x10000000, 1, 0, Trustee(None, 0, 0, 0, principal))
    check(A.SetEntriesInAclW(1, C.byref(entry), acl, C.byref(target)))
    A.SetTokenInformation.argtypes = [P, W.DWORD, P, W.DWORD]
    try:
        need(A.SetTokenInformation(child, 6, C.byref(target), C.sizeof(target)))
    finally:
        K.LocalFree(target)


# Tie all launched descendants to this invocation, including test servers which
# exit their original parent. No process search by name or global kill list.
class Limits(C.Structure):
    _fields_ = [
        ("user", C.c_int64),
        ("job", C.c_int64),
        ("flags", W.DWORD),
        ("minimum", C.c_size_t),
        ("maximum", C.c_size_t),
        ("count", W.DWORD),
        ("affinity", C.c_size_t),
        ("priority", W.DWORD),
        ("scheduling", W.DWORD),
    ]


class ExtendedLimits(C.Structure):
    _fields_ = [("basic", Limits), ("counters", C.c_uint64 * 6), ("memory", C.c_size_t * 4)]


K.CreateJobObjectW.restype = P
K.CreateJobObjectW.argtypes = [P, W.LPCWSTR]
K.SetInformationJobObject.argtypes = [P, C.c_int, P, W.DWORD]
K.QueryInformationJobObject.argtypes = [P, C.c_int, P, W.DWORD, P]
K.AssignProcessToJobObject.argtypes = [P, P]
K.TerminateJobObject.argtypes = [P, W.UINT]
K.ResumeThread.argtypes = [P]
K.TerminateProcess.argtypes = [P, W.DWORD]


def cli_job(process):
    """Attach a single CLI before sending its prompt; leave normal exits alone.

    A CLI may start a resident helper. Unlike sandboxed commands below, we
    never set kill-on-close for a successful CLI. Only an explicit stop or a
    deadline asks Windows to terminate this group. A parent job can prohibit
    nested assignment; in that case the caller keeps the PID-based fallback.
    """
    handle = getattr(process, "_handle", None)
    if not isinstance(handle, int):
        return None
    job = K.CreateJobObjectW(None, None)
    if job and not K.AssignProcessToJobObject(job, handle):
        K.CloseHandle(job)
        return None
    return job


def job_object():
    obj = K.CreateJobObjectW(None, None)
    need(obj)
    limits = ExtendedLimits()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    need(K.SetInformationJobObject(obj, 9, C.byref(limits), C.sizeof(limits)))
    return obj


def guard_desktop(job):
    # JobObjectBasicUIRestrictions: USER handles, both clipboard directions,
    # system parameters, display settings, atoms, desktop changes, logoff.
    # Some nested jobs disallow this. Fail before launching any project code.
    requested = W.DWORD(0xFF)
    actual = W.DWORD()
    need(K.SetInformationJobObject(job, 4, C.byref(requested), C.sizeof(requested)))
    need(K.QueryInformationJobObject(job, 4, C.byref(actual), C.sizeof(actual), None))
    if actual.value != requested.value:
        raise OSError("无法确认独立桌面的作业限制。")


def _resume_stamp():
    stamp = C.c_uint64()
    K.GetSystemTimePreciseAsFileTime(C.byref(stamp))
    return stamp.value


def _record_span(path, process, resumed):
    # Only the trusted launcher writes this private receipt. Command output is
    # never interpreted as timing evidence. Exclude setup and wrapper shutdown.
    stamps = [C.c_uint64() for _ in range(4)]
    need(K.GetProcessTimes(P(process), *(C.byref(t) for t in stamps)))
    with Path(path).open("x", encoding="ascii") as receipt:
        receipt.write(f"{resumed} {stamps[1].value}")


def run(base, command, private_runtime=None, *, desktop=False, container=None, measure=None,
        offline_desktop_compat=False):
    if offline_desktop_compat and not (desktop and container):
        raise ValueError("兼容读取必须保留独立桌面和离线容器。")
    root = Path(base).resolve(strict=True)
    cwd = Path.cwd().resolve(strict=True)
    if root == Path(root.anchor) or not cwd.is_relative_to(root) or not (root / ".se-local").is_dir():
        raise ValueError("工作目录不属于本次项目")
    # Everyone, Restricted Code and Users cover system libraries and installed
    # tools. Neither the user's SID nor the logon SID is a restricting SID.
    scope = grant(root, "M")
    ids = [scope, "S-1-1-0", "S-1-5-12", "S-1-5-32-545"]
    if container:
        # Isolated-mode launcher: import only our sibling module, never the project.
        if __package__:
            from . import windows_offline as offline
        else:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import windows_offline as offline
    elif private_runtime:
        ids.append(grant(private_runtime, "RX"))
    token = P()
    child = P()
    package_sid = P()
    handles = Handles()
    job = job_object()
    table = (Sid * len(ids))()
    try:
        for idx, name in enumerate(ids):
            ptr = P()
            need(A.ConvertStringSidToSidW(name, C.byref(ptr)))
            table[idx].value = ptr
        need(A.OpenProcessToken(K.GetCurrentProcess(), 0x0002 | 0x0008 | 0x0001 | 0x0080, C.byref(token)))
        # With explicit host consent only, rely on AppContainer access checks
        # for reads of shared Windows resources. The extra SID restriction
        # still applies to writes, including those made by child processes.
        DISABLE_MAX_PRIVILEGE, WRITE_RESTRICTED = 0x1, 0x8
        restrictions = DISABLE_MAX_PRIVILEGE | (WRITE_RESTRICTED if offline_desktop_compat else 0)
        need(A.CreateRestrictedToken(token, restrictions, 0, None, 0, None, len(table), table, C.byref(child)))
        private_dacl(child, table[0].value)
        startup = Start(size=C.sizeof(Start), flags=0x100)
        if desktop or container:
            guard_desktop(job)
        target = station(token, scope, desktop=desktop, container=container)
        startup.desktop = C.addressof(target)
        startup.stdin = K.GetStdHandle(-10)
        startup.stdout = K.GetStdHandle(-11)
        startup.stderr = K.GetStdHandle(-12)
        for handle in set([startup.stdin, startup.stdout, startup.stderr]):
            if handle:
                os.set_handle_inheritable(handle, True)
        cmd = C.create_unicode_buffer(subprocess.list2cmdline(command))
        flags = subprocess.CREATE_NO_WINDOW | 4  # CREATE_SUSPENDED
        context = nullcontext(startup)
        if container:
            # The package identity belongs in SECURITY_CAPABILITIES, not
            # the list of ordinary restricting SIDs in CreateRestrictedToken.
            need(A.ConvertStringSidToSidW(container, C.byref(package_sid)))
            flags |= 0x80000  # EXTENDED_STARTUPINFO_PRESENT
            context = offline.attributes(K, startup, package_sid, need)
        with context as launch:
            need(A.CreateProcessAsUserW(
                child, command[0], cmd, None, None, True, flags, None, str(cwd), C.byref(launch), C.byref(handles),
            ))
        try:
            need(K.AssignProcessToJobObject(job, handles.process))
            if container:
                offline.attest(K, A, handles.process, package_sid, need,
                               write_scope=table[0].value if offline_desktop_compat else None)
            need(K.ResumeThread(handles.thread) != -1)
            if measure:
                resumed = _resume_stamp()
        except BaseException:
            K.TerminateProcess(handles.process, 1)
            raise
        if K.WaitForSingleObject(handles.process, 0xFFFFFFFF) != 0:
            raise C.WinError(C.get_last_error())
        status = W.DWORD()
        need(K.GetExitCodeProcess(handles.process, C.byref(status)))
        if measure:
            _record_span(measure, handles.process, resumed)
        if status.value >= 0x40000000:
            # Preserve the native status even for fatal exits in the informational NTSTATUS range.
            print(f"Windows process ended with status 0x{status.value:08X}", file=sys.stderr)
        return C.c_int32(status.value).value
    finally:
        for handle in (job, handles.thread, handles.process, child, token):
            if handle:
                K.CloseHandle(handle)
        for item in table:
            if item.value:
                K.LocalFree(item.value)
        if package_sid:
            K.LocalFree(package_sid)


def packaged_runtime():
    runtime = Path(sys.executable).resolve().parent
    packaged = (
        runtime.name == "runtime"
        and (runtime.parent / "app" / "build.json").is_file()
        and (runtime.parent / "SE-Agent.exe").is_file()
    )
    return runtime if packaged else None


if __name__ == "__main__":
    # This one-shot launcher only. Command failures belong in the captured log and exit
    # code, not in modal fault dialogs which can stall the whole unattended run.
    # The host, preview apps, and user desktop keep their own error modes.
    SEM_FAILCRITICALERRORS, SEM_NOGPFAULTERRORBOX, SEM_NOOPENFILEERRORBOX = 0x1, 0x2, 0x8000
    K.SetErrorMode(K.GetErrorMode() | SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX)
    options = sys.argv[1:]
    desktop = options[0] == "--isolated-desktop"
    if desktop:
        options.pop(0)
    container = None
    if options[0] == "--offline":
        _, container, *options = options
    offline_desktop_compat = options[0] == "--offline-desktop-compat"
    if offline_desktop_compat:
        options.pop(0)
    measure = None
    if options[0] == "--measure":
        _, measure, *options = options
    root, *command = options
    try:
        raise SystemExit(run(root, command, packaged_runtime(), desktop=desktop, container=container,
                             measure=measure, offline_desktop_compat=offline_desktop_compat))
    except (ValueError, OSError) as error:
        reason = "无法启动独立测试桌面。" if desktop else "无法启动隔离的项目命令。"
        if container:
            reason = "无法启动离线测试容器。"
        sys.stderr.buffer.write((reason + str(error) + "\n").encode("utf8", "replace"))
        raise SystemExit(126) from None
