"""Small public HTTPS reader shared by research and resource acquisition.

Every redirect gets a fresh public-address check. Connect to the checked IP,
while keeping the original DNS name for TLS verification and the Host header.
No browser profile, cookies, proxy credentials or project files are sent.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit

from .protocol import redact

AGENT = "SE-Agent/1.0 (+https://github.com/Anjin001/SE-Development-Process-Agent)"
MAX_PAGE = 2 * 1024 * 1024
MAX_FILE = 32 * 1024 * 1024
_PRIVATE = re.compile(
    r"(?i)(?:\b(?:file|smb)://|(?:[a-z]:[\\/]|\\\\)[^ ]+|/(?:home|Users)/[^ /]+/"
    r"|[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?:^|[^\w])(?:sk-|gh[pousr]_|github_pat_)[\w-]{12,}"
    r"|\b(?:api[_-]?key|secret|cookie|password|authorization|token|credential|signature)\s*[:=])"
)
_HIDDEN = re.compile(
    r"(?i)(?:api[-_]?key|token|auth|credential|signature|secret|password|session|^key$|^sig$)"
)


def _public_text(value):
    visible = unquote(value)
    if _PRIVATE.search(visible) or redact(visible) != visible or any(ord(c) < 32 for c in visible):
        raise ValueError("只发送公开关键词或无凭据的网址，请去掉本机路径、个人信息和密钥。")


def public_url(value):
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 2048
        or "\\" in value
        or value != value.strip()
    ):
        raise ValueError("请给出完整的公开 HTTPS 网址。")
    try:
        part = urlsplit(value)
        host = (part.hostname or "").encode("idna").decode("ascii").rstrip(".").lower()
        valid = part.scheme == "https" and part.port in (None, 443) and part.username is None
    except (UnicodeError, ValueError):
        raise ValueError("无法解析公开网址。") from None
    if not valid or not host or any(ord(c) < 32 or c.isspace() for c in value) or "%" in host:
        raise ValueError("仅支持不含登录信息的公开 HTTPS 地址和标准端口。")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if (
            "." not in host
            or host.endswith((".local", ".internal", ".localhost", ".home.arpa"))
            or len(host) > 253
            or any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", s) or len(s) > 63
                for s in host.split(".")
            )
        ):
            raise ValueError("仅支持公开网站。") from None
    else:
        _check_address(ip)
        if ip.version == 6:
            host = "[" + host + "]"
    _public_text(part.path + "?" + part.query)
    if any(_HIDDEN.search(k) for k, _ in parse_qsl(part.query, keep_blank_values=True)):
        raise ValueError("请使用无需密钥、签名或登录即可访问的公开链接。")
    return urlunsplit(
        (
            "https",
            host,
            quote(part.path or "/", safe="/%:@!$&'()*+,;=-._~"),
            quote(part.query, safe="/?%:@!$&'()*+,;=-._~"),
            "",
        )
    )


def _check_address(ip):
    if (
        not ip.is_global
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_unspecified
        or ip.is_private
        or (ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip.is_site_local))
    ):
        raise ValueError("已拒绝本机、内网或非公网地址。")


def _left(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("本次公网读取时间已用完。")
    return min(left, 12)


class _Pinned(http.client.HTTPSConnection):
    def __init__(self, host, deadline):
        self.deadline = deadline
        super().__init__(host, timeout=_left(deadline), context=ssl.create_default_context())
        self._create_connection = self._dial

    def _dial(self, address, timeout, source_address):
        records = socket.getaddrinfo(self.host, 443, 0, socket.SOCK_STREAM)
        for _, _, _, _, addr in records:
            _check_address(ipaddress.ip_address(addr[0]))
        error = OSError("没有可用的公网地址")
        for family, kind, protocol, _, addr in records:
            sock = socket.socket(family, kind, protocol)
            try:
                sock.settimeout(_left(self.deadline))
                sock.connect(addr)
                return sock
            except OSError as exc:
                sock.close()
                error = exc
        raise error


@dataclass(frozen=True)
class Page:
    url: str
    mime: str
    data: bytes
    charset: str = "utf-8"


def fetch(url, *, deadline=0, limit=MAX_PAGE):
    end = min(time.monotonic() + 30, deadline or float("inf"))
    url = public_url(url)
    seen = set()
    while url not in seen and len(seen) < 5:
        seen.add(url)
        parts = urlsplit(url)
        conn = _Pinned(parts.hostname, end)
        try:
            path = parts.path + ("?" + parts.query if parts.query else "")
            conn.request(
                "GET",
                path,
                headers={
                    "User-Agent": AGENT,
                    "Accept-Encoding": "identity",
                    "Accept": "*/*",
                    "Connection": "close",
                },
            )
            with conn.getresponse() as response:
                if response.status in (301, 302, 303, 307, 308):
                    url = public_url(urljoin(url, response.getheader("Location") or ""))
                    continue
                if response.status != 200:
                    raise ValueError(
                        f"公开来源返回 HTTP {response.status}。可换官方页面、其他来源或在项目内制作。"
                    )
                if response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise ValueError("来源返回压缩内容，请使用普通公开直链。")
                size = response.length
                if size is not None and size > limit:
                    raise ValueError("内容超出单次读取上限，请选用更小的原件或分项资料。")
                data = bytearray()
                while len(data) <= limit:
                    _left(end)
                    chunk = response.read1(min(65536, limit + 1 - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
                if len(data) > limit or (size is not None and size != len(data)) or not data:
                    raise ValueError("结果为空、不完整或过大，未采用。")
                return Page(
                    url,
                    response.headers.get_content_type(),
                    bytes(data),
                    response.headers.get_content_charset() or "utf-8",
                )
        except (OSError, http.client.HTTPException) as exc:
            raise ValueError("无法直连此公开来源或验证证书。可换来源、复用现有资料或采用本地方案。") from exc
        finally:
            conn.close()
    raise ValueError("公开链接跳转重复或过多，请改用最终公开地址。")


class _Article(HTMLParser):
    """Extract readable fragments and outgoing public links without running any page code."""

    excluded = frozenset(("script", "style", "svg", "template", "noscript", "iframe"))
    blocks = frozenset(
        (
            "address",
            "article",
            "aside",
            "blockquote",
            "br",
            "dd",
            "div",
            "dl",
            "dt",
            "footer",
            "form",
            "header",
            "hr",
            "li",
            "main",
            "nav",
            "ol",
            "p",
            "pre",
            "section",
            "table",
            "td",
            "th",
            "tr",
            "ul",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
        )
    )

    def __init__(self, base=""):
        super().__init__()
        self.base = base
        self.hidden = []
        self.words, self.heading, self.links = [], [], {}
        self.in_title = False
        self.link = None

    def handle_starttag(self, tag, attrs):
        if tag in self.excluded:
            self.hidden.append(tag)
        if self.hidden:
            return
        if tag in self.blocks:
            self.words.append(" ")
        if tag == "title":
            self.in_title = True
        if self.base and tag == "a" and len(self.links) < 300:
            href = dict(attrs).get("href") or ""
            if href and not href.startswith("#"):
                try:
                    self.link = public_url(urljoin(self.base, href))
                except (ValueError, UnicodeError):
                    self.link = None

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
            return
        if tag in self.blocks:
            self.words.append(" ")
        if tag == "title":
            self.in_title = False
        if tag == "a":
            self.link = None

    def handle_data(self, data):
        if self.hidden:
            return
        # Inline markup may split a command, identifier or Chinese phrase into many fragments.
        (self.heading if self.in_title else self.words).append(data)
        if self.link and data.strip():
            self.links.setdefault(self.link, " ".join(data.split())[:100])

    def body(self):
        return " ".join("".join(self.words).split())


def _plain(value, length=240):
    html = _Article()
    html.feed(str(value or "")[:4000])
    html.close()
    return redact(html.body())[:length]


def _link(url):
    try:
        return public_url(url)
    except (ValueError, UnicodeError):
        return ""


def read(page, offset=0, find=""):
    if not isinstance(offset, int) or offset < 0 or not isinstance(find, str):
        raise ValueError("请使用正文字符位置或要定位的短语。")
    if not (
        page.mime.startswith("text/")
        or page.mime
        in ("application/json", "application/xhtml+xml", "application/xml", "application/ld+json")
    ):
        raise ValueError("这里读取网页、文档或公开元数据。二进制文件请先查看来源和使用条件。")
    try:
        text = page.data.decode(page.charset, errors="replace")
    except (LookupError, UnicodeError, ValueError):
        text = page.data.decode("utf8", errors="replace")
    title, links = urlsplit(page.url).hostname, []
    if page.mime in ("text/html", "application/xhtml+xml"):
        html = _Article(page.url)
        html.feed(text)
        html.close()
        title = " ".join("".join(html.heading).split())[:180] or title
        text = html.body()
        links = [dict(title=v, url=k) for k, v in html.links.items() if len(k) <= 400]
    if not text.strip():
        raise ValueError("网页无可读正文，可尝试其公开文档或数据接口。")
    if find:
        target = text.lower().find(find.lower(), offset)
        links = [r for r in links if find.lower() in (r["title"] + r["url"]).lower()]
        if target < 0 and not links:
            raise ValueError("没有定位到该短语，可换一个短语或从头查阅。")
        offset = max(offset, target - 240) if target >= 0 else offset
    result = dict(
        title=title, url=page.url, offset=offset, text=text[offset : offset + 2800], links=links[:6]
    )
    if offset + 2800 < len(text):
        result["next"] = offset + 2800
    return redact(result)


def _results(source, data):
    if source == "tools":
        for x in data.get("items", []):
            yield dict(
                title=x.get("full_name"),
                url=x.get("html_url"),
                summary=x.get("description"),
                license=(x.get("license") or {}).get("spdx_id"),
            )
    elif source == "papers":
        for x in data["message"].get("items", []):
            yield dict(title=(x.get("title") or [""])[0], url=x.get("URL"), summary=x.get("publisher"))
    elif source == "web":
        for x in data.get("results", []):
            yield dict(title=x.get("title"), url=x.get("url"), summary=x.get("content"))
    elif source == "media":
        for x in data.get("query", {}).get("pages", []):
            media = (x.get("imageinfo") or [{}])[0]
            if not media.get("mime", "").startswith("image/"):
                continue
            metadata = media.get("extmetadata", {})

            def prop(name):
                return (metadata.get(name) or {}).get("value", "")

            yield dict(
                title=x.get("title"),
                url=media.get("descriptionurl"),
                download=_link(media.get("url")),
                credit=prop("Artist"),
                license=prop("LicenseShortName"),
                terms=_link(prop("LicenseUrl")),
                bytes=media.get("size"),
                mime=media["mime"],
            )
    else:
        host = "zh" if source == "zh" else "en"
        for x in data.get("query", {}).get("search", []):
            yield dict(
                title=x["title"],
                url=f"https://{host}.wikipedia.org/wiki/" + quote(x["title"].replace(" ", "_")),
                summary=x.get("snippet"),
            )


def search(query, source, *, deadline=0, endpoint=""):
    if not isinstance(query, str) or not query.strip() or len(query) > 180:
        raise ValueError("请使用简短的公开关键词。")
    _public_text(query)
    if source == "tools":
        base, params = "https://api.github.com/search/repositories", dict(q=query, per_page=6)
    elif source == "papers":
        base = "https://api.crossref.org/works"
        params = dict(query=query, rows=6, select="title,URL,publisher")
    elif source == "web":
        if not endpoint:
            raise ValueError("此工作台未配置通用搜索服务。可选 tools、media、zh、en 或直接读取公开网址。")
        base, params = public_url(endpoint), dict(q=query, format="json")
    elif source == "media":
        base = "https://commons.wikimedia.org/w/api.php"
        params = dict(
            action="query",
            format="json",
            formatversion=2,
            generator="search",
            gsrnamespace=6,
            gsrsearch=query,
            gsrlimit=10,
            prop="imageinfo",
            iiprop="url|size|mime|extmetadata",
            iiextmetadatafilter="Artist|LicenseShortName|LicenseUrl",
        )
    elif source in ("zh", "en"):
        base = f"https://{source}.wikipedia.org/w/api.php"
        params = dict(action="query", format="json", list="search", srsearch=query, srlimit=6)
    else:
        raise ValueError("请选择资料来源，或指定公开资料网址。")
    page = fetch(base + "?" + urlencode(params), deadline=deadline)
    rows = []
    try:
        data = json.loads(page.data)
        if "error" in data:
            raise ValueError()
        for row in _results(source, data):
            url = _link(row.pop("url", ""))
            if not url:
                continue
            rows.append(
                dict(
                    url=url,
                    **{
                        k: v if k in ("bytes", "download", "terms") else _plain(v)
                        for k, v in row.items()
                        if v
                    },
                )
            )
            if len(rows) >= 6:
                break
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("公开检索服务未返回可用的结果，请换来源或使用官方资料链接。") from None
    return dict(source=source, query=query, results=rows)
