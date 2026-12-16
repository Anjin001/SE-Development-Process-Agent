"""Local CLI discovery. Store paths only, never provider credentials."""
import json
import os
from pathlib import Path
from shutil import which
from threading import Lock
from contextlib import nullcontext

TOOLS = {
    "codex": ("Codex", ("codex",)),
    "codebuddy": ("CodeBuddy", ("codebuddy", "cbc", "buddycn")),
    "workbuddy": ("WorkBuddy", ("workbuddy",)),
    "deepseek": ("DeepSeek", ("deepseek", "deepseek-cli")),
    "qwen": ("Qwen", ("qwen", "qwen-code")),
}
SUPPORTED = ("codex", "codebuddy")
LOCK = Lock()


def discover(key, manual=""):
    names = TOOLS[key][1]
    configured = manual or os.getenv(f"SE_AGENT_{key.upper()}_EXECUTABLE")
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute() or not path.is_file() or path.stem.lower() not in names:
            return ""
        if os.name == "nt" and path.suffix.lower() not in ((".exe",) if key=="codex" else (".exe",".cmd",".bat")):
            return ""
        return str(path)
    for name in names:
        found = which(name + ".exe" if key=="codex" and os.name=="nt" else name)
        if found:
            return found
    if key == "codebuddy":
        for root in [Path.home()/"AppData/Local/Programs", Path("C:/Program Files"), Path("E:/")]:
            path = root/"CodeBuddy CN/bin/buddycn.cmd"
            if path.is_file():
                return str(path)
    return ""


class Registry:
    def __init__(self, db):
        self.path = None if str(db)==":memory:" else Path(db).resolve().with_suffix(".cli-local.json")
        self.state = json.loads(self.path.read_text(encoding="utf8")) if self.path and self.path.exists() else {}

    def handle(self, body, runtime):
        with (nullcontext() if body.get("action") in ("probe","permissions","project_probe") else LOCK):
            action = body.get("action", "list")
            if action == "project_probe":
                from .outcome.capabilities import probe
                return dict(capabilities=probe(runtime, refresh=True), status=runtime.tool_status)
            if action == "permissions":
                if getattr(runtime,"execution_backend",None) != "codex":
                    raise ValueError("当前没有使用 Codex")
                runtime._check_tools(lambda _:None, refresh=True)
                return {"status":runtime.tool_status}
            if action != "list":
                key = body.get("key")
                if key not in TOOLS or action not in ("save","probe","select"):
                    raise ValueError("未知 CLI 操作")
                manual = body.get("path", self.state.get(key,""))
                if not isinstance(manual, str) or manual.startswith(("//","\\\\")):
                    raise ValueError("请指定本地程序路径")
                found = discover(key, manual)
                if not found and (manual or action != "save"):
                    raise ValueError("未找到有效 CLI，请检查路径与程序名 " + " / ".join(TOOLS[key][1]))
                if action == "probe":
                    if key not in SUPPORTED:
                        raise ValueError("仅支持检测路径，尚未接入调用协议")
                    from .codex_runtime import Codex
                    from .codebuddy_runtime import CodeBuddy
                    from tempfile import TemporaryDirectory
                    with TemporaryDirectory() as tmp:
                        cli = (Codex if key=="codex" else CodeBuddy)(Path(tmp)/"test.sqlite3",found)
                        if cli("connection_probe",{}).get("ok") is not True:
                            raise ValueError("CLI 未返回预期结果")
                    return {"ok":True}
                if action == "select" and key not in SUPPORTED:
                    raise ValueError("此 CLI 尚未接入主流程")
                if not self.path:
                    raise ValueError("临时内存工作台不保存配置")
                updated = {**self.state,key:manual}
                if action == "select":
                    updated["default"] = key
                temp = self.path.with_suffix(".tmp")
                temp.write_text(json.dumps(updated),encoding="utf8")
                temp.replace(self.path)
                self.state = updated
            return dict(capabilities=getattr(runtime,"project_capabilities",None),
                        access=getattr(runtime,"tool_status",""),active=getattr(runtime,"execution_backend","api"), default=self.state.get("default"),
                        tools=[dict(key=k,name=v[0],supported=k in SUPPORTED,
                                    manual=self.state.get(k,""), path=discover(k,self.state.get(k,"")))
                               for k,v in TOOLS.items()])
