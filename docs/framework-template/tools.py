"""Workspace tools exposed to the task agent."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from langchain_core.tools import tool


def _root() -> Path:
    return Path(os.environ.get("SE_AGENT_WORKSPACE", ".")).resolve()


def _path(value: str) -> Path:
    target = (_root() / value).resolve()
    if not target.is_relative_to(_root()):
        raise ValueError(f"path escapes workspace: {value}")
    return target


@tool
def list_files(path: str = ".") -> str:
    """List files under a workspace-relative directory."""
    target = _path(path)
    if not target.is_dir():
        raise ValueError("not a directory")
    return "\n".join(sorted(item.name + ("/" if item.is_dir() else "") for item in target.iterdir()))


@tool
def read_file(path: str) -> str:
    """Read a UTF-8 text file, at most 24 KB."""
    target = _path(path)
    if not target.is_file():
        raise ValueError("file not found")
    return target.read_text(encoding="utf-8", errors="replace")[:24000]


@tool
def write_file(path: str, content: str) -> str:
    """Write a complete UTF-8 file. Prefer this over many small appends."""
    target = _path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="")
    return f"wrote {target.relative_to(_root())} ({len(content)} chars)"


@tool
def run_command(command: str, timeout: int = 180) -> str:
    """Run a shell command in the workspace and return exit code and output."""
    if not command.strip():
        raise ValueError("empty command")
    result = subprocess.run(
        command,
        shell=True,
        cwd=str(_root()),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=max(1, min(int(timeout), 600)),
    )
    output = (result.stdout or "") + ("\n" + result.stderr if result.stderr else "")
    return f"exit={result.returncode}\n{output[-12000:]}"


TOOLS = [list_files, read_file, write_file, run_command]
