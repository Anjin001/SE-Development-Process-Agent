"""Portable, declarative UI sketches. Never execute generated code or fetch assets."""

from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
from html import escape
from html.parser import HTMLParser
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2] / "prototypes" / "studio"
MARKER = re.compile(r"<!--\s*se-ui\s*-->", re.I)
FENCE = re.compile(r"(?ims)^[ \t]*(?P<f>~{3,}|`{3,})[ \t]*(?:se-ui|html|htm)[ \t]*\r?\n(?P<body>.*?)(?:^[ \t]*(?P=f)[ \t]*\r?$|\Z)")
GUIDE = """为本轮用户会操作的关键界面编写可离线试用的交互原型，并用简短中文说明设计取舍。
从用户进入产品到完成主要操作安排连续可点击的页面。按确认的业务、角色、入口和视觉要求设计，保留术语与未变的布局。不使用真实个人信息。
每个关键页面尽量提供正常、空白、出错三个可直接切换的状态，必要时补充加载、无权、冲突或完成状态。选择贴合业务的示例内容。
让用户能从首屏直接点通代表性流程。仅示例数据或进入方式不同的页面尽量复用已有场景，通过输入回显演示变化，不为每种测试组合重复造页。
写清谁在此做什么、先看什么、哪些操作可用、按钮原文、操作后去向、出错保留哪些输入及怎样恢复。
用具体颜色、字号、间距、列宽、断点与控件状态做出实际布局。先定一个主场景，提供小窗口行为和可复验的可见结果。
在简短说明后输出一个 ```se-ui 代码块。它是 HTML 片段，写一个共享 style 和多个同级 section，每个 section 是一个可试用场景。
示意 <section id="list" data-page="名称" data-state="正常" data-note="操作和预期"><button data-go="detail">查看</button></section>。
id 在整份原型内唯一，同页各状态用同一个 data-page。data-note 放一条实际操作与能看见的结果。以第一个场景作起点。
主要按钮用 data-go 指向已有场景 id，出错后可重试或返回。表单字段用 name 跨场景保留，用 data-show="字段名" 在目标元素显示输入，按钮加 data-clear 可清空试填。
仅用静态 HTML、CSS、文本和标准表单控件，不写脚本、事件代码、外链、图片、真实提交或原生应用代码。不能操作的背景控件禁用。
每个页面都应可单独试用。不要为演示新增业务承诺。若有多段，每段使用独立完整的代码围栏并共享场景标识。"""
_TAGS = set(("section main header footer nav article aside div p h1 h2 h3 h4 h5 h6 span b i strong em "
             "small code pre ol ul li label button input textarea select option optgroup fieldset legend "
             "table caption thead tbody tfoot tr td th colgroup col details summary output dl dt dd "
             "br hr time sub sup s u kbd abbr blockquote mark progress meter address figure figcaption").split())
_VOID = {"input", "hr", "br", "col"}
_ATTRS = set(("id class style title role aria-label aria-describedby aria-hidden aria-live aria-current "
              "aria-expanded aria-selected aria-pressed aria-disabled data-go data-show data-clear name "
              "placeholder value checked selected disabled readonly multiple required for rows cols "
              "colspan rowspan scope max min step maxlength size open dir").split())
_TYPES = set("text number textarea radio checkbox search range date datetime-local time email tel month color".split())
_BLOCK = {"script", "iframe", "object", "svg", "math", "noscript", "template"}
_DEFAULTS = ("正常", "空白", "出错")


def _css(value):
    # CSP on the frame also denies every resource. Keep responsive CSS and local typography.
    return re.sub(r"(?is)@(?:import|font-face)\b[^;{}]*(?:;|\{[^{}]*\})|url\s*\([^)]*\)", "", value)


class _Sketch(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.pages, self.warnings, self.styles = [], [], []
        self.ids, self.targets = set(), set()
        self.stack, self.ignored = [], []
        self.style = False

    def handle_starttag(self, tag, attrs):
        if self.ignored or tag in _BLOCK:
            if tag in _BLOCK:
                self.ignored.append(tag)
            return
        properties = dict(attrs)
        if tag == "style":
            self.style = True
            return
        if tag == "section" and properties.get("data-page"):
            self.stack.clear()
            identity = (properties.get("id") or "").strip()
            page = properties["data-page"].strip()
            if not identity or identity in self.ids or not page:
                self.warnings.append("有场景缺少唯一编号或页面名称，暂未展示。")
                return
            self.ids.add(identity)
            state = (properties.get("data-state") or "正常").strip() or "正常"
            self.pages.append(dict(id=identity, page=page, state=state, note=properties.get("data-note") or ""))
        elif not self.stack:
            return
        if tag == "a":
            tag = "button"
            target = properties.get("href") or ""
            if target.startswith("#"):
                properties.setdefault("data-go", target[1:])
        if tag not in _TAGS:
            return
        safe = {k: v or "" for k, v in properties.items() if k in _ATTRS}
        if "style" in safe:
            safe["style"] = _css(safe["style"])
        if tag == "input":
            kind = properties.get("type")
            safe["type"] = kind if kind in _TYPES else "text"
        if tag == "button":
            safe["type"] = "button"
        target = safe.get("data-go", "").lstrip("#").strip()
        if target:
            safe["data-go"] = target
            self.targets.add(target)
        node = dict(tag=tag, attrs=safe, children=[])
        if self.stack:
            self.stack[-1]["children"].append(node)
        else:
            self.pages[-1]["root"] = node
        if tag not in _VOID:
            if len(self.stack) >= 64:
                raise ValueError("界面嵌套过深")
            self.stack.append(node)

    def handle_data(self, data):
        if self.ignored:
            return
        if self.style:
            self.styles.append(_css(data))
        elif self.stack:
            self.stack[-1]["children"].append(data)

    def handle_endtag(self, tag):
        if self.ignored:
            if tag == self.ignored[-1]:
                self.ignored.pop()
            return
        if tag == "style":
            self.style = False
            return
        if tag == "a":
            tag = "button"
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i]["tag"] == tag:
                del self.stack[i:]
                break


def parse(text):
    """Invalid or incomplete sketches remain visible as drafts, never block older plans."""
    player = _Sketch()
    text = text.replace("\r\n", "\n").strip()
    blocks = [m["body"] for m in FENCE.finditer(text)]
    notes = FENCE.sub("", text).strip()
    if not blocks and (opening := re.search(r"<(?:style\b|section\b[^>]*data-page\s*=)", text, re.I)):
        notes, blocks = text[:opening.start()].strip(), [text[opening.start():]]
    try:
        for block in blocks:
            player.feed(block)
            player.stack.clear()
        player.close()
    except (ValueError, AssertionError, RecursionError):
        player.warnings.append("部分页面标记未能解析，建议请主理人检查。")
    if not player.pages:
        player.warnings.append("当前版本尚无可试用页面。可以请主理人补全，也可保留为设计说明。")
    if player.pages and not player.targets:
        player.warnings.append("暂未提供可点击的跨页面操作。")
    missing = player.targets.difference(player.ids)
    if missing:
        player.warnings.append("有跳转缺少目标页面，按钮已禁用。请核对 " + "、".join(sorted(missing)))
    index = {}
    for page in player.pages:
        index.setdefault(page["page"], []).append(page["state"])
    # Names are authored by the designer. Avoid treating a vocabulary mismatch as missing behavior.
    custom = [page for page, states in index.items() if not all(k in states for k in _DEFAULTS)]
    if custom:
        player.warnings.append("部分页面使用自定义状态名，可在试用时核对正常、空白和出错的表现。涉及 " + "、".join(custom) + "。")
    return dict(pages=player.pages, styles="\n".join(player.styles), warnings=list(dict.fromkeys(player.warnings)),
                notes=notes, index=index, fingerprint=sha256(text.encode("utf8")).hexdigest())


def summary(text):
    view = parse(text)
    routes = "，".join(k + "（" + "、".join(v) + "）" for k, v in view["index"].items())
    checks = "\n".join(dict.fromkeys(
        p["page"] + " · " + p["state"] + "　" + p["note"] for p in view["pages"] if p["note"]))
    return "\n".join(v for v in ("界面稿 " + view["fingerprint"][:12] + "　" + routes,
                              view["notes"], checks, *view["warnings"]) if v)


def standalone(text):
    """The same renderer used by Studio, with all resources embedded and no network privileges."""
    payload = json.dumps(parse(text), ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    style = (ROOT / "interface-player.css").read_text(encoding="utf8")
    script = (ROOT / "interface-player.js").read_text(encoding="utf8")
    start = '\nSEInterface.mount(document.getElementById("player"),JSON.parse(document.getElementById("design").textContent));'
    code = script + start
    signature = b64encode(sha256(code.encode("utf8")).digest()).decode()
    policy = (f"default-src 'none'; frame-src 'self' about:; script-src 'sha256-{signature}'; "
              "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; object-src 'none'")
    return ('<!doctype html>\n<html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta http-equiv="Content-Security-Policy" content="{escape(policy)}">'
            '<title>界面试用 · 企划附件</title><style>body{margin:0;background:#f5f8fe}'
            f'{style}</style></head><body><main class="ui-offline" id="player"></main>'
            f'<script id="design" type="application/json">{payload}</script>'
            f'<script>{code}</script></body></html>\n')
