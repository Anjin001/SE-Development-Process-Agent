"""Verify a worker's commit against the plan baseline and its write scope.

docs/接口契约-v2.md §5 asks the orchestration side to check that a reported
commit is readable, descends from the attempt's ``checkout_commit``, already
contains every required upstream SHA, and only touches the task's
``write_paths``. Failures surface as OUTPUT_INVALID so the attempt can be
retried with a structured reason.
"""
import re
import subprocess

from .contracts import OutputInvalid

GIT_METADATA_TIMEOUT = "GIT_METADATA_TIMEOUT"

_CJK_SAMPLE = (0x4E2D, 0x6587, 0x5B57, 0x7B54, 0x5377, 0x8BD5, 0x9898)
_LICENSE_MARKERS = ("license", "copyright", "permission", "许可", "版权", "授权",
                    "ofl", "apache", "mit license", "bsd")


def _u16(data, offset):
    return int.from_bytes(data[offset:offset + 2], "big")


def _u32(data, offset):
    return int.from_bytes(data[offset:offset + 4], "big")


def _sfnt_magic(data, base=0):
    return data[base:base + 4] in (b"\x00\x01\x00\x00", b"OTTO", b"true")


def _sfnt_tables(data, base):
    if base + 12 > len(data):
        return {}
    count = _u16(data, base + 4)
    if count > 512:
        return {}
    tables = {}
    for index in range(count):
        record = base + 12 + index * 16
        if record + 16 > len(data):
            return {}
        tables[data[record:record + 4]] = (_u32(data, record + 8), _u32(data, record + 12))
    return tables


def _format4(data, offset, wanted):
    if offset + 14 > len(data):
        return set()
    seg_x2 = _u16(data, offset + 6)
    if not 0 < seg_x2 <= 0x2000:
        return set()
    ends = offset + 14
    starts = ends + seg_x2 + 2
    deltas = starts + seg_x2
    ranges = deltas + seg_x2
    found = set()
    for index in range(seg_x2 // 2):
        if ends + index * 2 + 2 > len(data) or starts + index * 2 + 2 > len(data):
            return found
        end = _u16(data, ends + index * 2)
        start = _u16(data, starts + index * 2)
        for code in wanted:
            if not start <= code <= end:
                continue
            delta = _u16(data, deltas + index * 2)
            range_offset = _u16(data, ranges + index * 2)
            if range_offset == 0:
                glyph = (code + delta) & 0xFFFF
            else:
                address = ranges + index * 2 + range_offset + (code - start) * 2
                if address + 2 > len(data):
                    continue
                glyph = _u16(data, address)
                if glyph:
                    glyph = (glyph + delta) & 0xFFFF
            if glyph:
                found.add(code)
    return found


def _format12(data, offset, wanted):
    if offset + 16 > len(data):
        return set()
    groups = _u32(data, offset + 12)
    if groups > 1_000_000:
        return set()
    found = set()
    for index in range(groups):
        record = offset + 16 + index * 12
        if record + 12 > len(data):
            break
        start, end = _u32(data, record), _u32(data, record + 4)
        for code in wanted:
            if start <= code <= end:
                found.add(code)
    return found


def _cmap_coverage(data, tables):
    table = tables.get(b"cmap")
    if not table:
        return set()
    start, length = table
    if start + 4 > len(data) or length < 4:
        return set()
    count = _u16(data, start + 2)
    if count > 64:
        return set()
    found = set()
    for index in range(count):
        record = start + 4 + index * 8
        if record + 8 > len(data):
            break
        platform, encoding = _u16(data, record), _u16(data, record + 2)
        offset = start + _u32(data, record + 4)
        if offset + 4 > len(data):
            continue
        fmt = _u16(data, offset)
        if fmt == 4 and (platform, encoding) in ((3, 1), (0, 3)):
            found |= _format4(data, offset, _CJK_SAMPLE)
        elif fmt == 12 and (platform, encoding) in ((3, 10), (0, 4), (0, 6)):
            found |= _format12(data, offset, _CJK_SAMPLE)
    return found


def _sfnt_covers_cjk(data, base):
    if not _sfnt_magic(data, base):
        return False
    tables = _sfnt_tables(data, base)
    if b"cmap" not in tables:
        return False
    return len(_cmap_coverage(data, tables)) >= 2


def font_covers_cjk(data):
    """True for a TTF/OTF/TTC whose cmap maps common Chinese characters."""
    if data.startswith(b"ttcf"):
        count = _u32(data, 8) if len(data) >= 12 else 0
        if not 0 < count <= (len(data) - 12) // 4:
            return False
        return any(_sfnt_covers_cjk(data, _u32(data, 12 + index * 4)) for index in range(count))
    return _sfnt_covers_cjk(data, 0)


def license_name(path):
    name = path.rsplit("/", 1)[-1].casefold()
    return name.startswith("license") or name in ("copying", "copying.txt", "ofl.txt", "notice", "notice.txt")


def license_text_ok(data):
    if len(data.strip()) < 32:
        return False
    text = data[:128 * 1024].decode("utf-8", errors="ignore").casefold()
    return any(marker in text for marker in _LICENSE_MARKERS)


class CommitVerifier:
    def __init__(self, repo):
        self.repo = str(repo)

    def _metadata(self, *args, **options):
        # These reads may run inside Store.report's transaction. Never treat a
        # timeout as an empty repository, a missing commit or a valid result.
        seconds = 5
        try:
            return subprocess.run(["git", "-C", self.repo, *args],
                                  capture_output=True, timeout=seconds, **options)
        except subprocess.TimeoutExpired:
            raise OutputInvalid(f"读取 Git 提交信息超时（{seconds} 秒），请检查仓库后重试。",
                                command=args[0], timeout_seconds=seconds,
                                reason=GIT_METADATA_TIMEOUT) from None

    def _git(self, *args):
        if args and args[0] in ("diff", "show", "rev-parse", "ls-tree"):
            result = self._metadata(*args, encoding="utf-8", errors="replace")
        else:
            # Delivery also uses this helper for update-ref; leave writes alone.
            result = subprocess.run(["git", "-C", self.repo, *args],
                                    capture_output=True, encoding="utf-8", errors="replace")
        if result.returncode != 0:
            raise OutputInvalid("Git 命令失败", command=" ".join(args),
                                stderr=result.stderr.strip())
        return result.stdout

    def head(self):
        """Return HEAD or an empty string for an empty repository."""
        result = self._metadata("rev-parse", "HEAD", encoding="utf-8", errors="replace")
        return result.stdout.strip() if result.returncode == 0 else ""

    def exists(self, commit_sha):
        if not isinstance(commit_sha, str) or not re.fullmatch(r"[a-fA-F0-9]{7,64}", commit_sha):
            return False
        result = self._metadata("cat-file", "-e", f"{commit_sha}^{{commit}}")
        return result.returncode == 0

    def is_ancestor(self, ancestor, descendant):
        result = self._metadata("merge-base", "--is-ancestor", ancestor, descendant)
        return result.returncode == 0

    def same_approved_paths(self, commit, baseline, paths):
        if not paths or not all(isinstance(path, str) and path for path in paths):
            return False
        try:
            if not self.exists(commit) or not self.is_ancestor(commit, baseline) or not self.file_info(baseline, paths[0]):
                return False
            result = subprocess.run(
                ["git", "--literal-pathspecs", "-C", self.repo, "diff", "--quiet", "--no-ext-diff",
                 "--no-textconv", commit, baseline, "--", *dict.fromkeys(paths)], capture_output=True, timeout=5)
        except (OSError, OutputInvalid, subprocess.TimeoutExpired, ValueError):
            return False
        return result.returncode == 0

    def tracked_paths(self, commit_sha):
        return [name for name in self._git("ls-tree", "-r", "--name-only", "-z", commit_sha).split("\0") if name]

    def changed_paths(self, commit_sha, base_commit=None):
        # Match the manifest on the branch, independent of quotePath and rename settings.
        options = ("--name-only", "--no-renames", "-z")
        if base_commit:
            output = self._git("diff", *options, f"{base_commit}..{commit_sha}")
        else:
            output = self._git("show", "--pretty=format:", *options, commit_sha)
        return [name for name in output.split("\0") if name]

    def file_info(self, commit_sha, path):
        """Return size/blob for one exact repository file, or None."""
        if not self.exists(commit_sha) or not isinstance(path, str) or not path:
            return None
        tree = self._git("ls-tree", "-r", "-l", "-z", commit_sha, "--", path)
        for row in tree.split("\x00"):
            if not row:
                continue
            entry, name = row.split("\t", 1)
            if name != path:
                continue
            mode, kind, oid, size = entry.split()
            if mode not in ("100644", "100755") or kind != "blob":
                return None
            return dict(path=name, size=int(size), blob=oid)
        return None

    def bundled_fonts(self, commit_sha):
        """List baseline font/license blobs and whether each font covers Chinese."""
        if not self.exists(commit_sha):
            return []
        selected = []
        tree = self._git("ls-tree", "-r", "-l", "-z", commit_sha, "--", "assets/fonts/")
        for row in tree.split("\x00"):
            if not row:
                continue
            entry, path = row.split("\t", 1)
            mode, kind, oid, size = entry.split()
            if mode not in ("100644", "100755") or kind != "blob":
                continue
            if license_name(path):
                if not 0 < int(size) <= 128 * 1024:
                    continue
                result = subprocess.run(["git", "-C", self.repo, "cat-file", "blob", oid],
                                        capture_output=True)
                if result.returncode or not license_text_ok(result.stdout):
                    continue
                selected.append(dict(path=path, size=int(size), blob=oid, kind="license"))
                continue
            if not path.lower().endswith((".ttf", ".otf", ".ttc")):
                continue
            if not 0 < int(size) <= 64 * 1024 * 1024:
                continue
            result = subprocess.run(["git", "-C", self.repo, "cat-file", "blob", oid],
                                    capture_output=True)
            if result.returncode:
                continue
            data = result.stdout
            selected.append(dict(path=path, size=int(size), blob=oid, kind="font",
                                 cjk=font_covers_cjk(data)))
        return selected

    def review_patch(self, base, commit, paths):
        if not paths or not self.exists(base) or not self.exists(commit):
            return {"patch": "", "truncated": False}
        try:
            result = subprocess.run(
                ["git", "--literal-pathspecs", "-C", self.repo, "diff",
                 "--no-ext-diff", "--no-textconv", "--no-color", base, commit, "--", *paths],
                capture_output=True, timeout=5)
        except subprocess.TimeoutExpired:
            raise OutputInvalid("读取 Git 补丁超时") from None
        if result.returncode:
            raise OutputInvalid("无法读取 Git 补丁")
        limit = 48_000
        return {"patch": result.stdout[:limit].decode("utf-8", errors="replace"),
                "truncated": len(result.stdout) > limit}

    def verify_checkout(self, checkout, baseline, upstreams):
        if not self.exists(checkout) or not self.is_ancestor(baseline, checkout):
            raise OutputInvalid("执行起点不是已绑定的基线提交", field="checkout_commit")
        unique = list(dict.fromkeys(sha for sha in upstreams if sha))
        if any(not self.exists(sha) or not self.is_ancestor(sha, checkout) for sha in unique):
            raise OutputInvalid("执行起点没有纳入所有批准的上游提交", field="checkout_commit")
        allowed = {p for sha in unique if not self.is_ancestor(sha, baseline)
                   for p in self.changed_paths(sha, baseline)}
        outside = set(self.changed_paths(checkout, baseline)) - allowed
        if outside:
            raise OutputInvalid("执行起点包含上游之外的文件", field="checkout_commit",
                                paths=sorted(outside))

    def verify(self, commit_sha, checkout_commit=None, required_shas=(),
               allowed_paths=()):
        if not self.exists(commit_sha):
            raise OutputInvalid("产物提交不可读", field="commit_sha",
                                commit_sha=commit_sha)
        if checkout_commit and not self.is_ancestor(checkout_commit, commit_sha):
            raise OutputInvalid("产物提交不是本次基线的后代", field="commit_sha",
                                checkout_commit=checkout_commit,
                                commit_sha=commit_sha)
        missing = [sha for sha in required_shas
                   if sha and not self.is_ancestor(sha, commit_sha)]
        if missing:
            raise OutputInvalid("上游提交未纳入本次产物", field="inputs",
                                missing=missing)
        if allowed_paths:
            outside = [path for path in self.changed_paths(commit_sha, checkout_commit)
                       if not any(path == allowed or path.startswith(allowed.rstrip("/") + "/")
                                  for allowed in allowed_paths)]
            if outside:
                raise OutputInvalid("变更超出允许的写入范围", field="changed_paths",
                                    paths=outside)
        return None
