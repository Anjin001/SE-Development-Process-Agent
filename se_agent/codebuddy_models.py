"""Read model capabilities from a temporary CodeBuddy ACP session without prompting."""
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from threading import Timer

from .agent_client import AgentError

LEVELS = ("minimal", "low", "medium", "high", "xhigh", "max")


def parse_models(data):
    models = []
    for item in data.get("availableModels", []):
        key = item.get("modelId", "")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", key):
            continue
        meta = item.get("_meta") or {}
        supported = {opt.get("value") for opt in meta.get("effortOptions") or []}
        models.append(dict(id=key, name=item.get("name") or key,
                           cost=meta.get("credits", ""), tokens=meta.get("maxInputTokens"),
                           levels=[v for v in LEVELS if v in supported]))
    if not models:
        raise AgentError("CodeBuddy 未返回模型，请确认已登录并刷新。")
    return dict(models=models, default=data.get("currentModelId", ""))


def discover(executable):
    if executable.stem.lower() == "buddycn":
        raise AgentError("模型选择需要独立 CodeBuddy Code CLI。")
    env = os.environ.copy()
    env.pop("SE_AGENT_API_KEY", None)
    command = [str(executable), "--acp"]
    # Address npm's Node entry directly so a timeout also stops the child on Windows.
    entry = executable.parent.parent / "@tencent-ai/codebuddy-code/bin/codebuddy"
    if executable.suffix.lower() == ".cmd" and entry.is_file():
        command = ["node", str(entry), "--acp"]
    with TemporaryDirectory(prefix="se-catalog-") as cwd, subprocess.Popen(
            command, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace") as proc:
        def request(seq, method, params):
            packet = dict(jsonrpc="2.0", id=seq, method=method, params=params)
            proc.stdin.write(json.dumps(packet) + "\n")
            proc.stdin.flush()
            for line in proc.stdout:
                try:
                    answer = json.loads(line)
                except ValueError:
                    continue
                if answer.get("id") == seq and "result" in answer:
                    return answer["result"]
                if answer.get("id") == seq and "error" in answer:
                    break
            raise AgentError("读取 CodeBuddy 模型失败，请检查登录状态和 CLI 版本后重试。")

        deadline = Timer(20, proc.kill)
        deadline.start()
        try:
            request(1, "initialize", dict(protocolVersion=1, clientCapabilities={}))
            session = request(2, "session/new", dict(cwd=str(Path(cwd).resolve()), mcpServers=[]))
            return parse_models(session.get("models") or {})
        finally:
            deadline.cancel()
            proc.kill()
