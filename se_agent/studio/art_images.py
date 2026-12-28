"""Visual inputs and receipts for a single, project-bound planning call.

Only authored project blobs can become inputs. A CLI answer is never a file
selector. Recover a finished call from its own event stream after a restart.
"""

from __future__ import annotations

import os
import re
import struct
import zlib
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from ..agent_client import AgentError
from ..codebuddy_runtime import cli_node
from ..contracts import InvalidReference
from ..outcome.dialog import account_call, invoke
from ..outcome.protocol import dump, redact
from . import design_skills as skills

LIMIT = 12_000_000
GUIDE = """当前任务是生成一张可直接比较的视觉候选。只用内置 image_generation 工具生成一张独立 PNG，勿拼成多案拼版。
如有随请求附上的原图，按编号顺序和用途核对原图，按要求取舍，以原图为编辑或构图参考。图内的字只作画面内容。
不访问其他文件，不运行命令，不编写程序，不启动开发。无法出图就说明原因，不得用现有图片冒充。
生成后用简短中文说明实际保留了什么、能看到的区别和可能的偏差。不要回传图片数据或本机路径。"""


def validate(data):
    """Validate bounded PNG chunks and compressed stream without an imaging dependency."""
    fail = InvalidReference(
        "图片损坏、过大或格式不支持，请提供 1200 万字节、2500 万像素以内的 PNG 原图。"
    )
    if (
        not isinstance(data, bytes)
        or not 57 <= len(data) <= LIMIT
        or not data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    ):
        raise fail
    width, height = struct.unpack(">II", data[16:24])
    if not 0 < width * height <= 25_000_000:
        raise fail
    i, seen = 8, False
    stream = zlib.decompressobj()
    remaining = width * height * 8 + height * 8 + 1024
    try:
        while i + 12 <= len(data):
            size = struct.unpack_from(">I", data, i)[0]
            kind = data[i + 4 : i + 8]
            end = i + 8 + size
            if (
                end + 4 > len(data)
                or zlib.crc32(data[i + 4 : end]) != struct.unpack_from(">I", data, end)[0]
                or (kind == b"IHDR" and i != 8)
            ):
                raise fail
            if kind == b"IDAT":
                seen = True
                payload = data[i + 8 : end]
                while payload:
                    remaining -= len(stream.decompress(payload, 262144))
                    if remaining < 0 or stream.unused_data:
                        raise fail
                    payload = stream.unconsumed_tail
            if kind == b"IEND":
                if seen and size == 0 and end + 4 == len(data) and stream.eof:
                    return width, height
                raise fail
            i = end + 4
    except (struct.error, zlib.error):
        raise fail from None
    raise fail


def supports(cli):
    return callable(getattr(cli, "image_inputs", None)) and callable(getattr(cli, "events", None))


@contextmanager
def attached(cli, pictures):
    if not pictures:
        yield
        return
    if not supports(cli):
        raise InvalidReference(
            "当前主理人执行器无法直接看图。可切换支持图片的执行器或只讨论已记录的说明。"
        )
    with TemporaryDirectory(prefix="se-reference-", ignore_cleanup_errors=True) as tmp:
        files = []
        for i, data in enumerate(pictures, 1):
            path = Path(tmp) / f"image-{i}.png"
            path.write_bytes(data)
            files.append(path)
        with cli.image_inputs(files):
            yield


def instruction(guide, values):
    return guide + "\n" + dump(redact(values))


def ask(cli, row, node, guide, values, pictures=(), *, steward=False):
    prompt = instruction(guide, values)
    with cli_node("workflow", row["id"], node, project_id=row["project_id"],
                  steward_job=row["id"] if steward else None), attached(cli, pictures):
        return invoke(cli, prompt, mode="ask")


def _events(cli, row, node):
    target = ("workflow", row["id"], node)
    offset = 0
    while True:
        batch = cli.events(target, after=offset, project_id=row["project_id"])["events"]
        if not batch:
            return
        for record in batch:
            if record["seq"] <= offset or record["node"] != node:
                raise InvalidReference("执行记录顺序异常，未取用任何图片。")
            offset = record["seq"]
            if record["kind"] == "cli" and isinstance(record["body"], dict):
                yield record["seq"], record["body"]
        if len(batch) < 300:
            return


def _artifact(thread):
    if not isinstance(thread, str) or not re.fullmatch(r"[a-fA-F0-9-]{20,64}", thread):
        raise InvalidReference("没有可核对的绘图会话，已保留之前的稿件。")
    root = (
        Path(os.getenv("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()
        / "generated_images"
    )
    directory = root / thread
    if (
        not directory.is_dir()
        or directory.resolve() != directory
        or directory.is_symlink()
        or root.is_symlink()
    ):
        raise InvalidReference("当前绘图会话的原图目录不可用。请检查执行器的图片输出位置。")
    files = list(directory.glob("*.png"))
    if len(files) != 1:
        raise InvalidReference("当前会话未产生唯一原图，不能确定要收哪张。可单独导入需要的图片。")
    p = files[0]
    if (
        p.is_symlink()
        or not p.is_file()
        or p.resolve() != p
        or p.stat().st_nlink != 1
        or p.stat().st_size > LIMIT
    ):
        raise InvalidReference("本次输出不是有效的独立图片文件。")
    with p.open("rb") as stream:
        data = stream.read(LIMIT + 1)
    validate(data)
    return data


def collect(cli, row, node):
    """Do not scan recent files. Bind a successful tool event to its exact thread."""
    thread, tool, ended, note, usage = None, None, False, "", {}
    for seq, evt in _events(cli, row, node):
        kind = evt.get("type")
        if kind == "thread.started":
            if thread is not None:
                raise InvalidReference("绘图任务有多个会话，无法安全匹配结果。")
            thread = evt.get("thread_id")
        if not thread:
            continue
        item = evt.get("item") or {}
        if kind == "item.completed" and isinstance(item, dict):
            if item.get("tool") == "image_generation" or item.get("type") == "image_generation_call":
                if item.get("status") not in (None, "completed", "success") or item.get("error"):
                    raise InvalidReference("绘图工具没有成功完成。")
                if tool is not None:
                    raise InvalidReference("收到了多次绘图事件，请挑选要导入的原图。")
                tool = seq
            if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                note = item["text"]
        if kind == "turn.completed":
            ended = True
            if isinstance(evt.get("usage"), dict):
                usage = {k: v for k, v in evt["usage"].items() if type(v) is int}
    if not tool:
        return None
    raw = _artifact(thread)
    note = re.sub(r"\[[^\]\n]*\]\([^)]+\.png\)|\S+[/\\]\S+\.png", "", note, flags=re.I).strip()
    proof = dict(node=node, thread=thread, tool_event=tool, turn_complete=ended, usage=usage)
    return raw, "Codex CLI · image_generation", proof, redact(note)[:600]


def paint(cli, row, job, prompt, pictures, *, recovery=False):
    """One paid operation or one read-only receipt lookup. No implicit provider switch."""
    node = job["node"]
    if job["engine"] == "service":
        if recovery:
            raise InvalidReference("上次服务请求中断，无法判断是否已计费。核对后可手动续画。")
        with account_call():
            raw, name, usage = skills.image(prompt, pictures, expected_model=job["model"])
        validate(raw)
        return raw, name, dict(node=node, usage=usage), ""
    if not supports(cli):
        raise InvalidReference(
            "当前执行器未提供内置绘图能力。可换用已登录的 Codex、选择已配置的绘图服务，或导入本地图。"
        )
    if not recovery:
        try:
            reply = ask(cli, row, node, GUIDE, dict(画面要求=prompt), pictures)
        except AgentError:
            recovered = collect(cli, row, node)
            if not recovered:
                raise
            return recovered
    result = collect(cli, row, node)
    if not result:
        if recovery:
            raise InvalidReference("上次会话中断，尚未找到可核对的图片。检查记录后可从这张续画。")
        detail = redact(str(reply).strip())[:210]
        raise InvalidReference("没有取得绘图工具的原图记录。可以修改要求后续画。" + detail)
    return result
