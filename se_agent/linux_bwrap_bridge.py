"""Explicit Python-only Linux QA bridge. Never impersonates Docker or falls back."""
from hashlib import sha256
import os
from pathlib import Path, PurePosixPath
import re
from selectors import DefaultSelector, EVENT_READ
import signal
import stat
import subprocess
from time import monotonic

PIN = {
    "/usr/bin/prlimit": "06275e616ca2b721482aeb564260489be3fdc6d5f86836b4a78e96485845f060",
    "/usr/bin/unshare": "e7d3961bd874d5a4fe531efe6feb61b358b8000bd8c5fe91c5f1bdd9af81a002",
    "/usr/bin/bwrap": "573236e5328ac2ebb08f59ae3a9805b4f8d12bdef14be8af4450d5463294985f",
    "/usr/bin/python3.13": "889c603f0d17cb54060951bcf4c4f9b8c9ebd9e52b392c70209bbb9755d797d9",
}
RUNTIME = {"python": "/usr/bin/python3.13"}
STAGES = Path(__file__).resolve().parents[2] / "sealed-stages"
SHA = re.compile("[a-f0-9]{64}")
PART = re.compile("[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}")
PY_TEST = re.compile("test_[A-Za-z0-9_]+[.]py")
FILE_CAP = 131072
TREE_CAP = 524288
MAX_FILES = 24
MAX_OUTPUT = 16384
MAX_SECONDS = 12.0
BACKEND = "linux-bubblewrap-local"


class Refuse(ValueError):
    pass


def relative_file(value):
    if value in ("app/__init__.py","app/features/__init__.py"):
        return PurePosixPath(value)
    if not isinstance(value,str) or len(value)>192:
        raise Refuse("受测路径必须为简短的普通相对文件。")
    parts=value.split("/")
    if not 1<=len(parts)<=4 or not all(PART.fullmatch(part) for part in parts):
        raise Refuse("拒绝绝对路径、隐藏路径、链接假名或路径穿越。")
    if not value.endswith((".py",".mjs",".cjs",".js",".html",".css",".json",".txt")):
        raise Refuse("暂不支持该受测文件类型。")
    return PurePosixPath(*parts)


def approved_stage(work, manifest):
    base=STAGES.resolve(strict=True)
    if base!=STAGES or STAGES.is_symlink():
        raise Refuse("受测基础目录必须是本地专用、不可改指向的 QA 根。")
    source=Path(work)
    resolved=source.resolve(strict=True)
    if (source!=resolved or resolved.parent!=base or not PART.fullmatch(resolved.name)):
        raise Refuse("只允许已审核的独立平面 QA 暂存副本，不可绑定工作区或仓库。")
    state=resolved.stat()
    if not stat.S_ISDIR(state.st_mode) or state.st_uid!=os.getuid() or state.st_mode&0o022:
        raise Refuse("暂存目录未由运行者独占。")
    if not isinstance(manifest,dict) or not 1<=len(manifest)<=MAX_FILES:
        raise Refuse("缺少受测文件的有限名单和摘要。")
    wanted={str(relative_file(k)):v for k,v in manifest.items()}
    if len(wanted)!=len(manifest) or any(not isinstance(v,str) or not SHA.fullmatch(v) for v in wanted.values()):
        raise Refuse("受测文件 SHA-256 清单无效。")
    parents={str(p) for k in wanted for p in PurePosixPath(k).parents if str(p)!="."}
    found=set(); total=0
    for current,dirs,files in os.walk(resolved, followlinks=False):
        here=Path(current)
        for name in dirs+files:
            p=here/name
            rel=p.relative_to(resolved).as_posix()
            info=p.lstat()
            if (info.st_uid!=state.st_uid or info.st_dev!=state.st_dev or info.st_mode&0o022 or
                stat.S_ISLNK(info.st_mode)):
                raise Refuse("拒绝链接、外部挂载或不受控的暂存文件。")
            if name in dirs:
                if not stat.S_ISDIR(info.st_mode) or rel not in parents or os.path.ismount(p):
                    raise Refuse("暂存副本含未批准目录。")
                continue
            if (rel not in wanted or not stat.S_ISREG(info.st_mode) or info.st_nlink!=1
                or os.path.ismount(p) or info.st_size>FILE_CAP):
                raise Refuse("暂存副本含未批准或过大的文件。")
            fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
            with os.fdopen(fd,"rb") as fp:
                actual=os.fstat(fp.fileno())
                if (actual.st_dev,actual.st_ino)!=(info.st_dev,info.st_ino):
                    raise Refuse("暂存文件身份变化。")
                raw=fp.read(FILE_CAP+1)
            total+=len(raw)
            if (total>TREE_CAP or len(raw)!=info.st_size or
                sha256(raw).hexdigest()!=wanted[rel]):
                raise Refuse("暂存副本字节、摘要或总大小不符合审核清单。")
            found.add(rel)
    if found!=set(wanted):
        raise Refuse("暂存副本不等于批准的完整文件清单。")
    return resolved, wanted


def vetted_command(kind, path, command, wanted):
    path=str(relative_file(path))
    if not isinstance(command,(list,tuple)) or any(not isinstance(arg,str) for arg in command):
        raise Refuse("必须使用固定 argv，不使用 shell 或求值。")
    args=tuple(command)
    if path not in wanted:
        raise Refuse("验收入口不在审核清单。")
    if kind=="cli_help" and path=="app/cli.py" and args==("python","-B","-m","app.cli","--help"):
        return "python", ["-B","-E","-s","-S","-m","app.cli","--help"]
    if kind!="unit_tests":
        raise Refuse("此适配器只支持明确的 Python 单元测试及 Python CLI 帮助。")
    p=PurePosixPath(path)
    if p.parent!=PurePosixPath("tests"):
        raise Refuse("此版本只支持 tests/ 下明确的单个测试入口。")
    if PY_TEST.fullmatch(p.name) and args==("python","-B","-m","unittest","discover","-s","tests","-p",p.name):
        return "python", ["-B","-E","-s","-S","-m","unittest","discover","-s","tests","-p",p.name]
    raise Refuse("未知解释器、shell、任意脚本、pytest/依赖、网络探针或自定义参数不获准。")


def pinned_runtime(runtime):
    if runtime != "python":
        raise Refuse("显式 Linux 隔离验收只支持 Python；不回退其他运行时。")
    for binary in ("/usr/bin/prlimit","/usr/bin/unshare","/usr/bin/bwrap",RUNTIME[runtime]):
        with open(binary,"rb") as f:
            if sha256(f.read()).hexdigest()!=PIN[binary]:
                raise Refuse("可信宿主工具或运行时指纹变化，须复审；不回退。")


def launch_vector(runtime, args, stage):
    if runtime != "python":
        raise Refuse("显式 Linux 隔离验收只支持 Python；不回退其他运行时。")
    # unshare creates an empty network namespace first, so inner bwrap does
    # not configure loopback and cannot inherit the host network.
    guest_exe="/usr/bin/python3"
    platform=["--ro-bind","/usr/lib/x86_64-linux-gnu","/usr/lib/x86_64-linux-gnu",
              "--ro-bind","/usr/lib64","/usr/lib64","--symlink","usr/lib","/lib",
              "--symlink","usr/lib64","/lib64",
              "--ro-bind","/usr/lib/python3.13","/usr/lib/python3.13"]
    return [
        "/usr/bin/prlimit","--cpu=8:8","--as=1073741824:1073741824",
        "--fsize=8388608:8388608","--nofile=96:96","--core=0:0","--",
        "/usr/bin/unshare","--user","--map-root-user","--mount","--net","--pid",
        "--fork","--kill-child","--","/usr/bin/bwrap",
        "--unshare-user","--unshare-pid","--unshare-ipc","--unshare-uts",
        "--uid","65534","--gid","65534","--disable-userns","--cap-drop","ALL",
        "--die-with-parent","--new-session","--clearenv",
        "--setenv","PATH","/usr/bin","--setenv","HOME","/nonexistent",
        "--setenv","LANG","C.UTF-8","--setenv","LC_ALL","C.UTF-8","--setenv","TMPDIR","/tmp",
        "--dir","/usr/bin","--ro-bind",RUNTIME[runtime],guest_exe,*platform,
        "--dev","/dev","--size","8388608","--tmpfs","/tmp","--ro-bind",str(stage),"/work",
        "--chdir","/work","--remount-ro","/","--",guest_exe,*args,
    ]


def bounded(vector, seconds):
    seen={0:bytearray(),1:bytearray()}
    process=subprocess.Popen(vector,shell=False,close_fds=True,start_new_session=True,
                             stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                             env={"PATH":"/usr/bin","LANG":"C.UTF-8"})
    deadline=monotonic()+seconds
    stop=""
    try:
        with DefaultSelector() as mux:
            for i,fp in enumerate((process.stdout,process.stderr)):
                os.set_blocking(fp.fileno(),False)
                mux.register(fp,EVENT_READ,i)
            while mux.get_map():
                left=deadline-monotonic()
                if left<=0:
                    stop="timeout"
                    break
                for key,_ in mux.select(left):
                    try: piece=os.read(key.fd,4096)
                    except BlockingIOError: continue
                    if not piece:
                        mux.unregister(key.fileobj)
                        continue
                    remaining=MAX_OUTPUT-sum(map(len,seen.values()))
                    seen[key.data].extend(piece[:remaining])
                    if len(piece)>remaining:
                        stop="output-limit"
                        break
                if stop: break
        if not stop:
            try: process.wait(timeout=max(0,deadline-monotonic()))
            except subprocess.TimeoutExpired: stop="timeout"
    finally:
        if process.poll() is None:
            try: os.killpg(process.pid,signal.SIGKILL)
            except ProcessLookupError: pass
        process.wait(timeout=2)
        process.stdout.close()
        process.stderr.close()
    return process.returncode,bytes(seen[0]),bytes(seen[1]),stop


def run_check(work, kind, path, command, *, approved, observed_passed_tests, seconds=MAX_SECONDS):
    """A caller must bind a fresh trusted approval manifest; no env opt-in here."""
    def record(state, msg, *, rc=None, elapsed=None):
        return {"kind":kind,"path":str(path),"status":state,"detail":msg,"exit_code":rc,
                "test_backend":BACKEND,"docker":False,"elapsed_ms":elapsed}
    started=monotonic()
    if (os.name!="posix" or os.uname().sysname!="Linux" or
        type(seconds) not in (int,float) or not 0.2<=seconds<=MAX_SECONDS):
        return record("blocked","未启用此 Linux 隔离桥或超时参数超出许可。")
    try:
        stage, wanted=approved_stage(work,approved)
        runtime, args=vetted_command(kind,path,command,wanted)
        pinned_runtime(runtime)
        rc, out, err, stop=bounded(launch_vector(runtime,args,stage),seconds)
        approved_stage(stage,approved)
    except (Refuse,OSError,subprocess.TimeoutExpired) as exc:
        return record("blocked","隔离验收未运行或环境受阻："+str(exc))
    log=(out+b"\n"+err).decode("utf-8",errors="replace").strip()
    elapsed=int((monotonic()-started)*1000)
    if stop:
        return record("failed","达到隔离运行时间或输出上限："+stop+"\n"+log[-1000:],rc=rc,elapsed=elapsed)
    if rc and err.startswith((b"unshare:",b"bwrap:",b"prlimit:")):
        return record("blocked","Linux 隔离机制启动失败，未回退："+log[-1400:],rc=rc,elapsed=elapsed)
    if rc:
        return record("failed",log[-1400:] or "测试正常结束并报告非零退出码。",rc=rc,elapsed=elapsed)
    if kind=="unit_tests" and not observed_passed_tests(runtime,log,path):
        return record("failed","没有观测到实际通过的行为测试。\n"+log[-1400:],rc=rc,elapsed=elapsed)
    if kind=="cli_help" and not out.strip():
        return record("failed","未观测到 CLI 帮助正文。",rc=rc,elapsed=elapsed)
    return record("passed",log[-1400:] or "隔离测试正常退出。",rc=rc,elapsed=elapsed)
