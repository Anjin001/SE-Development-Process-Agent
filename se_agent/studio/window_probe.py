"""Non-activating checks for a single preview process. No focus changes or input injection."""
from __future__ import annotations

import os


def _visible_window(pid):
    import ctypes as c
    from ctypes import wintypes as w

    dll = c.WinDLL("user32", use_last_error=True)
    callback = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    dll.EnumWindows.argtypes = (callback, w.LPARAM)
    dll.GetWindowThreadProcessId.argtypes = (w.HWND, c.POINTER(w.DWORD))
    dll.IsWindowVisible.argtypes = (w.HWND,)
    dll.GetClientRect.argtypes = (w.HWND, c.POINTER(w.RECT))
    dll.SendMessageTimeoutW.argtypes = (
        w.HWND, w.UINT, w.WPARAM, w.LPARAM, w.UINT, w.UINT, c.POINTER(c.c_size_t),
    )
    dll.SendMessageTimeoutW.restype = c.c_ssize_t
    windows = []

    @callback
    def visit(handle, _):
        owner = w.DWORD()
        dll.GetWindowThreadProcessId(handle, c.byref(owner))
        if owner.value == pid and dll.IsWindowVisible(handle):
            box = w.RECT()
            if dll.GetClientRect(handle, c.byref(box)) and box.right > 0 and box.bottom > 0:
                windows.append((box.right * box.bottom, handle))
        return True

    if not dll.EnumWindows(visit, 0) or not windows:
        return "process"
    # WM_NULL only. A responsive window may still be blank or incomplete.
    handle = max(windows)[1]
    owner = w.DWORD()
    dll.GetWindowThreadProcessId(handle, c.byref(owner))
    if owner.value != pid:
        return "process"
    result = c.c_size_t()
    ok = dll.SendMessageTimeoutW(handle, 0, 0, 0, 0x0002 | 0x0020, 180, c.byref(result))
    return "responding" if ok else "visible"


def status(process):
    code = process.poll()
    if code is not None:
        return dict(state="exited", code=code, message=f"启动进程已退出（代码 {code}），未确认程序窗口。请检查运行库、关联进程或系统托盘。")
    state = "process"
    if os.name == "nt":
        try:
            state = _visible_window(process.pid)
        except (OSError, AttributeError, ValueError):
            pass
    return dict(state=state, message={
        "responding": "已检测到可响应的窗口。画面内容和功能仍需实际查看。",
        "visible": "已检测到窗口，尚未确认响应。可能还在加载。",
        "process": "进程运行中，可用性未核实。可能仍在加载，或在系统托盘运行。",
    }[state])
