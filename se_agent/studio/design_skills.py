"""Project skill discovery. Remote instructions are reviewed text, never host plugins."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from ..contracts import InvalidReference
from ..outcome.protocol import redact

# Originals bundled with the workbench. External recommendations are not vendored.
CATALOG = {
    "interface": ("界面构图与中文排版", "用真实文案试排，验证信息层级、窗口和焦点。", "构图从首要操作开始，给真实中文长标题、空值和错误留出空间。统一间距与对齐基线，检查键盘顺序和缩放。记录关键组件在宽窄窗口的布局与可操作区域。"),
    "art": ("美术指导与风格迁移", "在同一镜头下比较美术，检查新资源是否延续风格。", "先锁定相机、角色尺寸和主交互，在同样场景下比较轮廓、材质、明暗分组、色板和界面密度。按游玩尺寸试放新道具与背景，验证辨识度、风格迁移和资源预算。"),
    "states": ("交互走查", "把操作状态与失败恢复整理成可复现的使用路径。", "用一组固定的虚构数据走完成功、无数据、失败恢复三条路径。核对保留输入、重复提交、返回和重开后的变化。将可执行的业务断言与偏好分别记录。"),
    "release": ("交付体验检查", "从实际安装和首次打开验证交付。", "从用户最终收到的包验证安装、启动、升级和失败恢复。使用隔离的虚构资料检查保留与回退，分别说明本机实测和未覆盖环境。"),
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


class _Direct(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kw):
        return None


def fetch(url, *, payload=None, limit=1_500_000):
    """All callers construct endpoints from constants and quoted path components."""
    headers = {"User-Agent": "SE-Agent-design", "Accept": "application/json"}
    if payload is not None:
        if url not in ("https://api.openai.com/v1/images/generations", "https://api.openai.com/v1/images/edits") or not os.getenv("SE_AGENT_IMAGE_API_KEY"):
            raise InvalidReference("未配置绘图服务。仍可使用本地图片和可点击原型。")
        headers["Content-Type"] = "application/json"
        headers["Authorization"] = "Bearer " + os.environ["SE_AGENT_IMAGE_API_KEY"]
    req = urllib.request.Request(url, headers=headers, data=json.dumps(payload).encode() if payload else None)
    try:
        with urllib.request.build_opener(_Direct()).open(req, timeout=110 if payload else 7) as response:
            raw = response.read(limit + 1)
        if len(raw) <= limit:
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        if not payload and exc.headers.get("X-RateLimit-Remaining") == "0":
            try:
                reset = time.strftime("%H:%M", time.localtime(int(exc.headers["X-RateLimit-Reset"])))
                retry = f"请在 {reset} 后重试"
            except (KeyError, TypeError, ValueError, OSError, OverflowError):
                retry = "请稍后重试"
            raise InvalidReference(f"GitHub 公开查询额度已用完。{retry}，或导入本地 SKILL.md。") from None
        raise InvalidReference(f"服务返回 HTTP {exc.code}。保留已有成果，可手动选择或跳过。") from None
    except (OSError, ValueError, RecursionError):
        pass
    raise InvalidReference("服务暂不可用或结果过大。可使用本地资料，稍后再试。")


def builtin(name):
    title, summary, instructions = CATALOG[name]
    return dict(id=name, title=title, summary=summary, source="工作台内置", content=instructions,
                sha=sha(instructions.encode()), origin="bundled")


def search(query):
    query = str(query).strip()
    if not 1 < len(query) <= 72 or not re.fullmatch(r"[\w .+#-]+", query):
        raise InvalidReference("请使用简短的公开技术关键词。")
    args = urllib.parse.urlencode({"q": query + " skill in:name,description", "per_page": 8})
    result = fetch("https://api.github.com/search/repositories?" + args)
    return [dict(repo=r["full_name"], summary=str(r.get("description") or "")[:230],
                 license=(r.get("license") or {}).get("spdx_id") or "未注明")
            for r in result.get("items", []) if isinstance(r, dict) and valid_repo(r.get("full_name"))]


def valid_repo(repo):
    return isinstance(repo, str) and re.fullmatch(r"[a-zA-Z0-9_-]+/[a-zA-Z0-9_][\w.-]{0,99}", repo)


def inspect(repo):
    if not valid_repo(repo):
        raise InvalidReference("请填写 GitHub 的所有者与仓库名。")
    result = fetch(f"https://api.github.com/repos/{repo}/git/trees/HEAD?recursive=1", limit=4_000_000)
    return [dict(path=r["path"], blob=r["sha"]) for r in result.get("tree", [])
            if r.get("type") == "blob" and r.get("mode") in ("100644", "100755")
            and r.get("path", "").split("/")[-1] == "SKILL.md" and r.get("size", 0) <= 96000][:100]


def preview(repo, path, blob):
    if not isinstance(path, str) or not re.fullmatch("[a-f0-9]{40}", str(blob)):
        raise InvalidReference("请选择可核验的技能版本。")
    if dict(path=path, blob=blob) not in inspect(repo):
        raise InvalidReference("远程技能已更新，请重新预览。")
    data = fetch(f"https://api.github.com/repos/{repo}/git/blobs/{blob}")
    raw = base64.b64decode(data["content"])
    if len(raw) > 96000 or hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest() != blob:
        raise InvalidReference("原文与预览版本不符。")
    return _description(raw, repo, path, blob, "github")


def local(value):
    if not isinstance(value, str):
        raise InvalidReference("请选择一份文本技能说明。")
    raw = value.encode("utf8")
    if len(raw) > 96000:
        raise InvalidReference("技能说明超过 96 KB，请选择精简的 SKILL.md。")
    return _description(raw, "本地文件", "SKILL.md", sha(raw), "local")


def _description(raw, repo, path, blob, origin):
    try:
        content = redact(raw.decode("utf-8-sig").strip())
    except UnicodeError:
        raise InvalidReference("请提供 UTF-8 编码的技能说明。") from None
    if not content or "\x00" in content:
        raise InvalidReference("无法读取技能说明。")
    title = re.search(r"(?mi)^name:\s*(.+)$", content)
    name = (title[1] if title else path)[:96]
    summary = re.search(r"(?mi)^description:\s*(.+)$", content)
    return dict(id=sha((repo+path+blob).encode()), title=name, source=repo, path=path, blob=blob,
                content=content, origin=origin, sha=sha(content.encode()),
                summary=(summary[1] if summary else content)[:260])


def image_model():
    if os.getenv("SE_AGENT_IMAGE_API_KEY"):
        return os.getenv("SE_AGENT_IMAGE_MODEL") or None


def image(prompt, references=(), *, expected_model=None):
    model = image_model()
    if not model:
        raise InvalidReference("请先配置绘图模型和密钥，或导入本地参考图。")
    if expected_model and model != expected_model:
        raise InvalidReference("绘图服务有变化，请核对模型后重新选择。")
    payload = dict(model=model, prompt=prompt, n=1, size="auto", output_format="png")
    if references:
        payload["images"] = [{"image_url": "data:image/png;base64," + base64.b64encode(b).decode()}
                             for b in references]
    route = "edits" if references else "generations"
    data = fetch("https://api.openai.com/v1/images/" + route, payload=payload, limit=16_500_000)
    try:
        return base64.b64decode(data["data"][0]["b64_json"], validate=True), model, data.get("usage")
    except (KeyError, IndexError, TypeError, ValueError):
        raise InvalidReference("没有收到可用的图像。保留原稿。") from None
