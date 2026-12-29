"""Small wire protocol for outcome-based jobs. No project templates here."""

import hashlib
import json
import re
from pathlib import Path, PurePosixPath

POLICY = "outcome-v1"
DEFAULT_CALLS = 160
DEFAULT_SECONDS = 14400


def dump(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def agent_task(task):
    """Keep storage-only fields out of instructions to workers and their advisers."""
    return {k: v for k, v in task.items() if k not in {"write_paths", "outputs", "review_required"}}


def digest(*values):
    return hashlib.sha256(dump(values).encode()).hexdigest()


def file_sha256(path):
    """Stream project files, including on Python 3.10."""
    h = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def redact(text):
    """Keep command results readable without exporting credentials into the journal."""
    if isinstance(text, dict):
        return {
            k: (
                "[已隐藏]"
                if re.fullmatch(r"(?i)(api[_-]?key|authorization|access_token|password|secret)", k)
                else redact(v)
            )
            for k, v in text.items()
        }
    if isinstance(text, (tuple, list)):
        return [redact(v) for v in text]
    if not isinstance(text, str):
        return text
    text = re.sub(
        r"(?is)-----BEGIN [^-\n]*PRIVATE KEY-----.*?(?:-----END [^-\n]*PRIVATE KEY-----|$)",
        "[密钥已隐藏]",
        text,
    )
    # A redacted assignment can be embedded in a JSON string and then logged
    # again. Leave the escaped closing quote, line break and next field intact.
    text = re.sub(
        r'(?i)\b(bearer\s+|(?:api[_-]?key|access_token|password|secret|token)["\x27]?\s*[:=]\s*["\x27]?)'
        r'(?:\[已隐藏\](?=\\["\\bfnrt])|[^\s,"\x27}]+)',
        r"\1[已隐藏]",
        text,
    )
    return re.sub(r"\b(?:sk-[A-Za-z0-9_-]{18,}|gh[pousr]_[A-Za-z0-9]{20,})\b", "[已隐藏]", text)


_REJECTION = re.compile(
    r"(?im)^\s*(?:[-*#> ]+)?(?:(?:结论|最终结论|verdict)\s*[：:]\s*)?"
    r"(?:不通过|未通过|拒绝|需返工|尚有阻塞|reject(?:ed)?\b|fail(?:ed)?\b|blocked\b|no\b)"
)


def final_ok(reply):
    """A reviewer may put the explicit decision before or after its supporting notes."""
    if not isinstance(reply, str):
        return False
    text = reply.strip()
    if not text:
        return False
    lines = text.splitlines()

    def marker(line):
        return line.strip().rstrip(".。").strip().casefold() in ("ok", "**ok**", "`ok`")

    # Accept a clearly separated opening verdict. Do not interpret inline
    # examples, quoted replies or an unresolved question as approval.
    opening = len(lines) > 2 and marker(lines[0]) and not lines[1].strip()
    if not marker(lines[-1]) and not opening:
        return False
    if text.count("```") % 2:
        return False
    if re.search(r"[?？]\s*$", text, re.M) or _REJECTION.search(text):
        return False
    try:
        data = object_reply(text)
    except ValueError:
        return True
    # An explicit question or structured rejection must remain visible.
    return not any(k in data for k in ("question", "ok", "approved", "verdict", "blocked"))


def review_approved(answer, *, planning=False):
    """Share explicit decisions across planning and execution. Contradictions require clarification."""
    if final_ok(answer):
        return True
    if isinstance(answer, str):
        marker = answer.strip().rstrip("。.").strip().casefold()
        if marker in {"通过", "ok", "approve", "approved", "pass", "可行" if planning else "可交付"}:
            return True
    try:
        info = object_reply(answer)
    except ValueError:
        return False
    verdict = str(info.get("verdict") or "").strip().casefold()
    if (info.get("question") or info.get("blocked") or info.get("ok") is False or info.get("approved") is False
            or verdict in {"reject", "rejected", "fail", "failed", "blocked", "不通过", "拒绝"}):
        return False
    return info.get("ok") is True or info.get("approved") is True or verdict in {"pass","approve","approved","通过"}


def unclear_review(reply):
    """Request clarification of mixed prose, never promote a substring to acceptance."""
    if not isinstance(reply, str) or final_ok(reply):
        return False
    try:
        data = object_reply(reply)
    except ValueError:
        data = {}
    if any(k in data for k in ("ok", "approved", "blocked", "verdict", "question", "tasks")):
        return False
    # This hint only routes a reply back to the independent reviewer. Explicit
    # rejection, concrete change requests and quoted examples stay intact.
    plain = re.sub(r"```[\s\S]*?```", "", reply)
    if _REJECTION.search(plain):
        return False
    # A short result heading can include the name of the item inspected.
    # This is only a request to re-confirm, never a positive verdict.
    heading = plain.strip().split("\n", 1)[0].strip(" *#。.\t\r")
    if (not heading.startswith((">", "-", "引用", "示例"))
            and re.fullmatch(r"[^。！？：:\n]{0,64}(?<![未不])(?:核验|复核|评审|验收|审查)通过", heading)
            and not re.search(r"不通过|未通过|拒绝|需返工|尚有阻塞|建议退回", plain)):
        return True
    return bool(
        re.search(
            r"(?im)^\s*[*#` ]*(?:(?:复核|评审|最终)?结论\s*[：:]\s*)?(?:ok\b|approved\b|通过|可行|可以开工)",
            plain,
        )
    )


def object_reply(value):
    if isinstance(value, dict):
        return value
    text = str(value).strip()
    decoder = json.JSONDecoder()
    found = None
    pos = 0
    while (start := text.find("{", pos)) >= 0:
        try:
            obj, pos = decoder.raw_decode(text, start)
            found = obj
        except ValueError:
            pos = start + 1
    if found is None:
        raise ValueError("没收到可执行的操作对象。请保留工作区，只补充下一步命令或处理意见。")
    return found


class Blocked(ValueError):
    def __init__(self, category, reason):
        super().__init__(reason)
        self.category = category


def category(error):
    if isinstance(error, Blocked):
        return error.category
    text = str(error)
    if re.search(r"session authentication changed|会话(?:的)?登录状态已变更", text, re.I):
        return "login"
    for key, pattern in (
        (
            "quota",
            r"out of credit|insufficient[_ ](?:quota|credits?)|credits? (?:exceeded|exhausted|depleted)|quota (?:exceeded|exhausted)|usage limit|billing limit|(?:额度|积分|点数).{0,6}(?:耗尽|用完|不足|已达上限|超出上限)|余额不足|用量限制|用量.{0,6}上限",
        ),
        (
            "login",
            r"\b401\b|log[ -]?in required|not (?:logged in|authenticated)|unauthorized|invalid api key|未登录|登录.{0,5}(?:过期|失效)|请先登录",
        ),
        ("permission", r"\b403\b|denied authorization|未获授权|拒绝授权"),
        ("context", r"context[_ ](?:length|window)|too many tokens|上下文.{0,4}(过长|超限)"),
        (
            "network",
            r"\b429\b|timeout|timed out|rate[_ ]limit|connection reset|ECONNRESET|workspace routing discovery failed|超时|断线|网络中断|限流",
        ),
        (
            "environment",
            r"no module named|cannot find module|not found|EADDRINUSE|address already in use|缺少依赖|端口占用|找不到指定",
        ),
    ):
        if re.search(pattern, text, re.I):
            return key
    return "execution"


def retry_excerpt(diagnostic):
    """Use one representation for a stored error and its worker retry envelope."""
    return diagnostic if len(diagnostic) <= 2400 else diagnostic[:850] + "\n…\n" + diagnostic[-1500:]


def stable_problem(text):
    """Ignore test-runner noise, never discard assertion payloads or expected/actual."""
    value = str(text).replace("\\n", "\n")
    value = re.sub(
        r"(?i)\b(?:duration_ms|duration|elapsed|took)\s*[:=]?\s*\d+(?:\.\d+)?(?:\s*(?:ms|s))?",
        "duration",
        value,
    )
    value = re.sub(r"(?i)\b\d+(?:\.\d+)?\s*(?:ms|milliseconds?|seconds?|s)\b", "<time>", value)
    value = re.sub(r"\b\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?Z?", "<stamp>", value)
    value = re.sub(r"(?i)se-agent-inspect-[\w-]+(?=[\\/])", "se-agent-inspect-#", value)
    value = re.sub(r"(?i)\.se_agent_worktrees[\\/][0-9a-f]{12}(?=[\\/])", ".se_agent_worktrees/#", value)
    value = re.sub(r"(?<=line )\d+|(?<=127\.0\.0\.1:)\d+", "#", value)
    return " ".join(value.split())


CACHE = {
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".cache",
    ".tox",
    ".se_agent_worktrees",
    ".se-local",
}
PRIVATE = {
    ".git",
    ".ssh",
    ".aws",
    ".gnupg",
    ".npmrc",
    ".pypirc",
    ".netrc",
    "credentials",
    "credentials.json",
    "secrets",
    "secrets.json",
    "id_rsa",
    "id_ed25519",
    ".env",
}


def cached(name):
    path = PurePosixPath(name.lower())
    return bool(CACHE.intersection(path.parts)) or path.suffix in (".pyc", ".pyo", ".tsbuildinfo")


def project_name(name, *, allow_cache=False):
    """Validate an archive/commit path without touching a live working copy."""
    if not isinstance(name, str) or not name or any(c in name for c in '\\:*?"\r\n\0'):
        raise Blocked("isolation", "项目路径无效")
    path = PurePosixPath(name)
    if (
        path.is_absolute()
        or not path.parts
        or str(path) != name
        or any(
            p in (".", "..")
            or p.rstrip(" .") != p
            or p.lower() in PRIVATE
            or (p.lower().startswith(".env.") and p.lower() not in (".env.example", ".env.sample"))
            for p in path.parts
        )
        or path.suffix.lower() in {".key", ".pem", ".pfx", ".p12"}
        or (not allow_cache and cached(name))
    ):
        raise Blocked("isolation", "路径越界或包含私密配置：" + name)
    return name


def project_path(root, name, *, allow_cache=False):
    """Only real files inside this attempt. Reject device names, pathspecs and junctions."""
    project_name(name, allow_cache=allow_cache)
    root = Path(root).resolve()
    file = root / name
    if (
        file.is_reserved()
        or file.resolve() != file
        or file.is_symlink()
        or (file.is_file() and file.stat().st_nlink > 1)
    ):
        raise Blocked("isolation", "禁止工作区外链接或共享文件：" + name)
    return file
