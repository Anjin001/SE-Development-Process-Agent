"""Local model settings, isolated by workbench database and operating-system user."""
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import tempfile


def settings_path(db):
    if db == ":memory:":
        return None
    override = os.environ.get("SE_AGENT_MODEL_SETTINGS_DIR")
    root = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_CONFIG_HOME")
    folder = Path(override).resolve() if override else (Path(root) if root else Path.home() / ".config") / "SE-Agent" / "models"
    identity = os.path.normcase(str(Path(db).resolve())).encode()
    return folder / (hashlib.sha256(identity).hexdigest() + ".config")


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _windows_crypt(data, *, encrypt):
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source, result = _Blob(len(data), buffer), _Blob()
    crypt = ctypes.windll.crypt32
    operation = crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise OSError("Windows 无法使用当前账户保护或读取模型配置。")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(result.data)


def load(path):
    if path is None:
        return None
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    if os.name == "nt":
        data = _windows_crypt(data, encrypt=False)
    return json.loads(data.decode("utf-8"))


def save(path, settings):
    if path is None:
        return
    data = json.dumps(settings, ensure_ascii=False).encode("utf-8")
    if os.name == "nt":
        data = _windows_crypt(data, encrypt=True)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp_path = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            temp_path.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)
