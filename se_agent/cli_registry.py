"""Local CLI discovery and per-provider preferences. Never collect provider credentials."""

import json
import os
import re
from contextlib import nullcontext
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
from threading import Lock

from .cli_adapters import PROVIDERS, NativeCLI

TOOLS = {
    "codex": ("Codex", ("codex",)),
    "codebuddy": ("CodeBuddy", ("codebuddy", "cbc", "buddycn")),
    **PROVIDERS,
    "workbuddy": ("WorkBuddy", ("workbuddy",)),
    "deepseek": ("DeepSeek", ("deepseek", "deepseek-cli")),
}
SUPPORTED = ("codex", "codebuddy", *PROVIDERS)
LOCK = Lock()


def event_paths(database):
    path = Path(database).resolve()
    return {
        k: path.with_name(path.stem + ("-node-cli.sqlite3" if k == "codebuddy" else f"-{k}-cli.sqlite3"))
        for k in SUPPORTED
    }


def model_name(value):
    if not isinstance(value, str) or (
        value.strip() and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+@:/-]{0,199}", value.strip())
    ):
        raise ValueError("请填写模型标识，可含厂商前缀。留空沿用 CLI 默认值。")
    return value.strip()


def client(key, database, binary, model="", effort="", *, steward_models=None):
    from .codebuddy_runtime import CodeBuddy
    from .codex_runtime import Codex

    model = model_name(model)
    if key in PROVIDERS:
        return NativeCLI(database, binary, key, model)
    if key not in ("codebuddy", "codex"):
        raise ValueError("此执行器还没有可用的命令行适配器。")
    cli = (Codex if key == "codex" else CodeBuddy)(database, **({"executable": binary} if binary else {}))
    if key == "codex" and isinstance(steward_models, dict):
        # Local operator settings only. Neither a task prompt nor a model reply can select a profile.
        cli.steward_models = dict(steward_models)
    if key == "codex" and effort:
        if effort not in Codex.effort_levels:
            raise ValueError("请从列表选择 Codex 思考强度。")
        cli.reasoning_effort = effort
    if model:
        if key == "codebuddy" and cli.executable.stem.lower() == "buddycn":
            raise ValueError("CodeBuddy CN 桌面入口沿用客户端所选模型。请在客户端切换。")
        cli.model_id = model
        cli.model = TOOLS[key][0] + " · " + model
        cli.selection = (model, effort if key == "codex" else "")
    return cli


def discover(key, manual=""):
    names = TOOLS[key][1]
    configured = manual or os.getenv(f"SE_AGENT_{key.upper()}_EXECUTABLE")
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute() or not path.is_file() or path.stem.lower() not in names:
            return ""
        if os.name == "nt" and path.suffix.lower() not in (
            (".exe",) if key == "codex" else (".exe", ".cmd", ".bat")
        ):
            return ""
        return str(path)
    for name in names:
        found = which(name + ".exe" if key == "codex" and os.name == "nt" else name)
        if found:
            return found
    if key == "codebuddy":
        for root in [Path.home() / "AppData/Local/Programs", Path("C:/Program Files"), Path("E:/")]:
            path = root / "CodeBuddy CN/bin/buddycn.cmd"
            if path.is_file():
                return str(path)
    return ""


class Registry:
    def __init__(self, db):
        self.path = None if str(db) == ":memory:" else Path(db).resolve().with_suffix(".cli-local.json")
        self.state = (
            json.loads(self.path.read_text(encoding="utf8")) if self.path and self.path.exists() else {}
        )

    def model(self, key):
        return self.state.get("models", {}).get(key, "")

    def effort(self, key):
        return self.state.get("codex_effort", "") if key == "codex" else ""

    def tools(self):
        entries = []
        for key, (name, commands) in TOOLS.items():
            manual = self.state.get(key, "")
            found = discover(key, manual)
            cn = key == "codebuddy" and Path(found).stem.lower() == "buddycn"
            entries.append(
                dict(
                    key=key,
                    name=name,
                    supported=key in SUPPORTED,
                    manual=manual,
                    path=found,
                    model=self.model(key),
                    effort=self.effort(key),
                    commands=commands,
                    model_editable=not cn,
                    model_hint=(
                        "跟随 CodeBuddy CN 客户端"
                        if cn
                        else "例如 provider/model"
                        if key == "opencode"
                        else "留空沿用本机 CLI 默认模型"
                    ),
                )
            )
        return entries

    def handle(self, body, runtime):
        with nullcontext() if body.get("action") in ("probe", "permissions", "project_probe") else LOCK:
            action = body.get("action", "list")
            if action == "project_probe":
                from .outcome.capabilities import probe

                return dict(capabilities=probe(runtime, refresh=True), status=runtime.tool_status)
            if action == "permissions":
                if getattr(runtime, "execution_backend", None) != "codex":
                    raise ValueError("当前没有使用 Codex")
                runtime._check_tools(lambda _: None, refresh=True)
                return {"status": runtime.tool_status}
            if action != "list":
                key = body.get("key")
                if not isinstance(key, str) or key not in TOOLS or action not in ("save", "probe", "select"):
                    raise ValueError("未知 CLI 操作")
                manual = body.get("path", self.state.get(key, ""))
                if not isinstance(manual, str) or manual.strip().startswith(("//", "\\\\")):
                    raise ValueError("请指定本地程序路径")
                manual = manual.strip()
                found = discover(key, manual)
                if not found and (manual or action != "save"):
                    raise ValueError("未找到有效 CLI，请检查路径与程序名 " + " / ".join(TOOLS[key][1]))
                if action in ("probe", "select") and key not in SUPPORTED:
                    raise ValueError("仅支持检测路径，尚未接入调用协议")
                model = model_name(body.get("model", self.model(key)))
                effort = self.effort(key)
                if key == "codex":
                    from .codex_runtime import Codex

                    effort = body.get("effort", effort)
                    if effort != "" and effort not in Codex.effort_levels:
                        raise ValueError("请从列表选择 Codex 思考强度。")
                if key == "codebuddy" and Path(found).stem.lower() == "buddycn":
                    if body.get("model"):
                        raise ValueError("CodeBuddy CN 桌面入口请在客户端选择模型。")
                    model = ""
                if action == "probe":
                    with TemporaryDirectory() as tmp:
                        cli = client(key, Path(tmp) / "test.sqlite3", found, model, effort)
                        if cli("connection_probe", {}).get("ok") is not True:
                            raise ValueError("CLI 未返回预期结果")
                    return {"ok": True, "key": key}
                if not self.path:
                    raise ValueError("临时内存工作台不保存配置")
                updated = {**self.state, key: manual, "models": {**self.state.get("models", {}), key: model}}
                if key == "codex":
                    updated["codex_effort"] = effort
                if action == "select":
                    updated["default"] = key
                temp = self.path.with_suffix(".tmp")
                temp.write_text(json.dumps(updated), encoding="utf8")
                temp.replace(self.path)
                self.state = updated
            return dict(
                capabilities=getattr(runtime, "project_capabilities", None),
                access=getattr(runtime, "tool_status", ""),
                active=getattr(runtime, "execution_backend", "api"),
                active_model=getattr(runtime, "model_id", ""),
                default=self.state.get("default"),
                tools=self.tools(),
            )
