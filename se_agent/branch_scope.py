"""Discover project edits before testing; never stage arbitrary untracked trees."""
from pathlib import Path, PurePosixPath
import subprocess


def safe_source(root, name):
    parts = PurePosixPath(name).parts
    if (not parts or PurePosixPath(name).is_absolute() or str(PurePosixPath(name)) != name
            or any(c in name for c in "\\:*?[]\r\n")
            or any(part in ("..", ".") or part.startswith(".") or part.rstrip(" .") != part
                   or part.lower() in {"node_modules","__pycache__","venv","credentials","secrets"}
                   for part in parts)):
        return False
    file = root / name
    if file.suffix.lower() in {".pem",".key",".pfx",".p12",".env",".sqlite",".sqlite3",".db",".pyc"}:
        return False
    if file.name.lower() in {"id_rsa","id_ed25519","credentials.json","secrets.json"}:
        return False
    return file.resolve()==file and not file.is_symlink()


def branch_additions(root, planned):
    root = Path(root).resolve()
    def names(*args):
        return set(subprocess.check_output(["git","-C",str(root),*args,"-z"]).decode().split(chr(0))) - {""}
    changes = names("diff","--name-only","--no-renames","HEAD") | names("ls-files","--others","--exclude-standard")
    extra = sorted(changes-set(planned))
    for name in extra:
        path = root/name
        if not safe_source(root,name) or not path.is_file() or path.stat().st_size > 2000000:
            raise ValueError(f"附加改动不可直接归档，请核对路径、删除操作或文件大小：{name}")
        data = path.read_bytes()
        if b"\x00" in data or b"PRIVATE KEY-----" in data:
            raise ValueError(f"请将二进制产物或密钥移出源码：{name}")
        data.decode("utf8")
    return extra
