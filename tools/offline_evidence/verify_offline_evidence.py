"""Read-only verification of pinned, previously recorded offline HTML acceptance."""
import argparse
import datetime as dt
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import stat
import unicodedata
import zipfile
import zlib

MIB = 1024 * 1024
ARCHIVE_LIMIT, JSON_LIMIT, ENTRY_LIMIT = 16 * MIB, 1 * MIB, 1 * MIB
MEMBER_LIMIT, INFLATED_LIMIT, COUNT_LIMIT = 8 * MIB, 32 * MIB, 256
HASH = re.compile(r"[a-fA-F0-9]{64}\Z")
CASE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")
ENGINE = re.compile(r"(?:Edg|Chrome|Chromium)/[0-9]+(?:\.[0-9]+){1,5}\Z")
DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.I)
MODE_ROOT, MODE_REFERENCE = "root-candidate", "independent-reference"
CONTRACT = "offline-evidence-contract-v1"
CONTRACT_V2 = "offline-evidence-contract-v2"
MAX_SAFE_INT = 2**53 - 1  # Exact scalar integer range shared by Python and JS.
TEXT_BYTES_LIMIT, FIELD_LIMIT = 1024, 32
REPORT = "offline-evidence-report-v1"


class Blocked(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def require(condition, code, message):
    if not condition:
        raise Blocked(code, message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def hex_pin(value, code):
    require(isinstance(value, str) and HASH.fullmatch(value), code, "需要事先可信的完整 SHA-256。")
    return value.lower()


def valid_component(value):
    return bool(value) and value not in (".", "..") and not value.endswith((" ", ".")) and not (
        DEVICE.match(value) or any(c in '<>:"\\|?*' or ord(c) < 32 for c in value)
    )


def read_local(path, limit, code):
    # Do not accept Windows UNC/named pipe/device spellings or follow reparse points.
    require(not os.fspath(path).startswith(("\\\\", "//")), code, "只接受本地普通文件，不接受 UNC 或设备路径。")
    p = Path(os.path.abspath(path))
    if os.name == "nt":
        import ctypes
        drive_type = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(p.anchor))
        require(drive_type in (2, 3, 6), code, "只读取本地磁盘，不读取映射网络盘。")
    for component in (*reversed(p.parents), p):
        if component.anchor == str(component):
            continue
        require(valid_component(component.name), code, "输入路径不是普通文件路径。")
        info = component.lstat()
        require(not stat.S_ISLNK(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 0x400),
                code, "输入路径含符号链接或重解析点。")
    require(stat.S_ISREG(p.lstat().st_mode), code, "只能读取普通文件。")
    with p.open("rb") as stream:
        require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), code, "只能读取普通文件。")
        data = stream.read(limit + 1)
    require(len(data) <= limit, code, "文件超过只读复核体积上限。")
    return data


def json_object(data, code):
    def pairs(items):
        result = {}
        for k, v in items:
            require(k not in result, code, "JSON 含重名字段。")
            result[k] = v
        return result

    def invalid(_):
        raise Blocked(code, "JSON 含非有限数字。")
    try:
        result = json.loads(data.decode("utf-8"), object_pairs_hook=pairs, parse_constant=invalid)
    except (UnicodeError, ValueError, RecursionError) as exc:
        if isinstance(exc, Blocked):
            raise
        raise Blocked(code, "不是有效的 UTF-8 JSON。") from exc
    require(isinstance(result, dict), code, "JSON 顶层必须是对象。")
    return result


def capture_time(value, code):
    require(isinstance(value, str) and value.endswith("Z"), code, "验收时间必须是 UTC。")
    try:
        return dt.datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise Blocked(code, "验收时间格式不对。") from exc


def id_ok(value):
    return isinstance(value, str) and CASE.fullmatch(value) is not None


def positive_pair(value):
    return isinstance(value, list) and len(value) == 2 and all(type(n) is int and 0 < n <= 8192 for n in value)


def observation_scalar(value):
    if type(value) is bool:
        return True
    if type(value) is int:
        return -MAX_SAFE_INT <= value <= MAX_SAFE_INT
    if type(value) is str:
        try:
            return len(value.encode("utf-8")) <= TEXT_BYTES_LIMIT
        except UnicodeEncodeError:
            return False
    return False


def safe_member(name):
    require(isinstance(name, str) and name and len(name) <= 240, "ZIP_UNSAFE", "ZIP 成员名为空或太长。")
    body = name[:-1] if name.endswith("/") else name
    pieces = body.split("/")
    require(len(pieces) <= 16 and all(valid_component(piece) for piece in pieces),
            "ZIP_UNSAFE", "ZIP 成员路径不安全。")
    return "/".join(unicodedata.normalize("NFC", p).casefold() for p in pieces)


def verify_zip(data, path):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            records, total, entries = {}, 0, archive.infolist()
            require(0 < len(entries) <= COUNT_LIMIT, "ZIP_LIMIT", "ZIP 成员数超限或为空。")
            for member in entries:
                name = member.orig_filename  # ZipInfo.filename may truncate NUL or normalize separators.
                key = safe_member(name)
                require(name == member.filename and key not in records, "ZIP_UNSAFE", "ZIP 含重复或歧义成员。")
                posix = stat.S_IFMT(member.external_attr >> 16)
                is_dir = member.is_dir()
                require(not (member.flag_bits & 1) and not (member.external_attr & 0x400)
                        and posix in (0, stat.S_IFDIR if is_dir else stat.S_IFREG)
                        and member.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                        and (is_dir or not (member.external_attr & 0x10)),
                        "ZIP_UNSAFE", "ZIP 含加密、链接、特殊类型或不支持的压缩。")
                require(0 <= member.file_size <= MEMBER_LIMIT and (not is_dir or member.file_size == 0),
                        "ZIP_LIMIT", "ZIP 单成员体积超限或目录有内容。")
                total += member.file_size
                records[key] = member
            require(total <= INFLATED_LIMIT, "ZIP_LIMIT", "ZIP 解压总量超限。")
            for key in records:
                pieces = key.split("/")
                parents = ("/".join(pieces[:i]) for i in range(1, len(pieces)))
                require(not any(p in records and not records[p].is_dir() for p in parents),
                        "ZIP_UNSAFE", "ZIP 中普通文件与目录层级冲突。")
            entry = records.get(safe_member(path))
            require(entry is not None and entry.orig_filename == path and not entry.is_dir(),
                    "ENTRY_MISSING", "未找到契约指定的准确 HTML 成员。")
            require(0 < entry.file_size <= ENTRY_LIMIT, "ENTRY_LIMIT", "HTML 文件为空或太大。")
            with archive.open(entry) as stream:
                body = stream.read(ENTRY_LIMIT + 1)
            require(len(body) == entry.file_size, "ZIP_INVALID", "HTML 成员长度与 ZIP 记录不符。")
            return sha(body)
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as exc:
        raise Blocked("ZIP_INVALID", "ZIP 无法安全读取或 HTML 校验损坏。") from exc


def trust_contract(contract, mode):
    version = contract.get("schema")
    require(contract.get("mode") == mode and
            (version == CONTRACT or (mode == MODE_ROOT and version == CONTRACT_V2)),
            "CONTRACT_MODE", "契约版本或证据用途与命令不一致。")
    expected_observations = {} if version == CONTRACT_V2 else None
    member = contract.get("entry_path")
    safe_member(member)
    if mode == MODE_ROOT:
        require(member == "index.html", "ROOT_REQUIRED", "根目录模式严格要求 index.html，不会寻找同名文件。")
    else:
        require(member.split("/")[-1] == "index.html",
                "ENTRY_PATH", "历史参考必须在可信契约中写明 index.html 的准确相对路径。")
    archive_sha = hex_pin(contract.get("archive_sha256"), "CONTRACT_ARCHIVE")
    entry_sha = hex_pin(contract.get("entry_sha256"), "CONTRACT_ENTRY")
    engine = contract.get("engine")
    require(isinstance(engine, str) and ENGINE.fullmatch(engine), "CONTRACT_ENGINE", "契约未声明真实浏览器引擎。")
    begin = capture_time(contract.get("capture_not_before_utc"), "CONTRACT_TIME")
    end = capture_time(contract.get("capture_not_after_utc"), "CONTRACT_TIME")
    require(begin < end, "CONTRACT_TIME", "可信采集时间窗口无效。")
    views = contract.get("viewports")
    require(isinstance(views, dict) and 0 < len(views) <= 12, "CONTRACT_CASES", "必须声明实际验收的非空视口和用例。")
    expected = set()
    for view, spec in views.items():
        require(id_ok(view) and isinstance(spec, dict) and positive_pair(spec.get("pixels")),
                "CONTRACT_VIEWPORT", "契约视口名称或像素尺寸无效。")
        cases = spec.get("required_cases")
        require(isinstance(cases, list) and 0 < len(cases) <= 128 and all(id_ok(cid) for cid in cases)
                and len(set(cases)) == len(cases), "CONTRACT_CASES", "每个视口的必需用例必须非空且唯一。")
        expected |= {(view, cid) for cid in cases}
        if expected_observations is None:
            require("expected_observations" not in spec, "CONTRACT_EXPECTATIONS",
                    "预期观察值必须使用根目录 v2 契约，不能按 v1 忽略。")
        else:
            observations = spec.get("expected_observations")
            require(isinstance(observations, dict) and set(observations) == set(cases),
                    "CONTRACT_EXPECTATIONS", "v2 的预期观察必须与每个视口的用例 ID 一一对应。")
            for cid in cases:
                fields = observations[cid]
                require(isinstance(fields, dict) and 0 < len(fields) <= FIELD_LIMIT and
                        all(id_ok(key) and observation_scalar(value) for key, value in fields.items()),
                        "CONTRACT_EXPECTATIONS", "v2 预期必须是具名、受限、非空的一组布尔、整数或字符串。")
                expected_observations[view, cid] = fields
    if mode == MODE_REFERENCE:
        fields = contract.get("legacy_observation_fields")
        require(isinstance(fields, list) and 0 < len(fields) <= 8 and all(id_ok(f) for f in fields)
                and len(set(fields)) == len(fields) and not (set(fields) & {"view", "label", "docWidth", "passed"}),
                "CONTRACT_CASES", "历史报告需要明列原报告里的观察字段。")
        require(isinstance(contract.get("legacy_capture_scope"), str)
                and contract["legacy_capture_scope"].startswith("File URL only,"),
                "CONTRACT_SCOPE", "历史报告的可信采集声明缺失。")
    return member, archive_sha, entry_sha, engine, begin, end, views, expected, expected_observations


def verify_report(report, contract, mode, authority):
    member, archive_hash, entry_hash, engine, begin, end, views, expected, expected_observations = authority
    require(report.get("artifactKind") == mode and report.get("productRelease") is False
            and report.get("synthetic", False) is False and report.get("mock", False) is False
            and report.get("product_release", False) is False,
            "REPORT_KIND", "不能核验模拟、未知记录或任何发布标记。")
    require(report.get("archiveSha") == archive_hash and report.get("entrySha256") == entry_hash,
            "REPORT_ARTIFACT", "报告对应的 ZIP 或 HTML 与契约不同。")
    require(report.get("engine") == engine, "REPORT_ENGINE", "报告浏览器引擎与可信契约不同。")
    if mode == MODE_ROOT:
        require(report.get("schema") == REPORT and report.get("entryPath") == member
                and report.get("captureMode") == "file-url-offline"
                and report.get("evidenceOrigin") == "independent-browser",
                "REPORT_SCOPE", "缺少根目录模式所需的独立断网浏览器记录格式。")
    else:
        require(report.get("scope") == contract["legacy_capture_scope"]
                and report.get("entryPath", member) == member and report.get("modelGenerated", False) is False,
                "REPORT_SCOPE", "历史独立参考的采集说明或来源不一致。")
    started = capture_time(report.get("started"), "REPORT_TIME")
    ended = capture_time(report.get("ended"), "REPORT_TIME")
    require(begin <= started < ended <= end, "REPORT_STALE", "报告不在可信采集窗口，或时序无效。")
    executed = report.get("exit")
    require(isinstance(executed, dict) and type(executed.get("code")) is int and executed["code"] == 0
            and "signal" in executed and executed["signal"] is None and report.get("status") == "passed"
            and all(report.get(k) == [] for k in ("failures", "browserErrors", "blocked", "dialogs")),
            "REPORT_FAILED", "报告未通过、被阻断，或执行记录不完整。")
    layouts = report.get("layouts")
    require(isinstance(layouts, list) and len(layouts) == len(views), "REPORT_VIEWPORT", "报告视口记录不完整。")
    seen_views = set()
    for layout in layouts:
        require(isinstance(layout, dict) and id_ok(layout.get("view")), "REPORT_VIEWPORT", "报告视口格式无效。")
        view = layout["view"]
        require(view in views and view not in seen_views and positive_pair(layout.get("viewport")) and layout["viewport"] == views[view]["pixels"]
                and layout.get("offline") is True and type(layout.get("docWidth")) is int
                and 0 < layout["docWidth"] <= views[view]["pixels"][0],
                "REPORT_VIEWPORT", "报告视口重复、尺寸不符、溢出或未记录断网。")
        seen_views.add(view)
    rows = report.get("tests")
    require(isinstance(rows, list) and 0 < len(rows) == len(expected),
            "REPORT_CASES", "没有足够已观察的用例，或用例数与契约不符。")
    seen = set()
    for row in rows:
        require(isinstance(row, dict) and id_ok(row.get("view")) and id_ok(row.get("label")),
                "REPORT_CASES", "有用例未提供明确 ID 或视口。")
        key = (row["view"], row["label"])
        require(key in expected and key not in seen and type(row.get("docWidth")) is int
                and 0 < row["docWidth"] <= views[key[0]]["pixels"][0],
                "REPORT_CASES", "有未声明、重复或越界的用例。")
        if mode == MODE_ROOT:
            observed = row.get("observed")
            require(row.get("passed") is True and isinstance(observed, dict) and observed
                    and any(value is not None for value in observed.values()),
                    "REPORT_OBSERVATION", "有用例未提供通过状态或非空观察。")
            if expected_observations is not None:
                fields = expected_observations[key]
                location = f"{key[0]}/{key[1]}"
                require(set(observed) == set(fields), "REPORT_OBSERVATION_FIELDS",
                        f"{location} 的观察字段与独立契约不完全一致。")
                for name, wanted in fields.items():
                    found = observed[name]
                    require(observation_scalar(found) and type(found) is type(wanted) and found == wanted,
                            "REPORT_OBSERVATION_VALUE", f"{location} 的观察字段 {name} 类型或值不匹配。")
        else:
            require(row.get("passed", True) is True and all(field in row and row[field] is not None
                    for field in contract["legacy_observation_fields"]),
                    "REPORT_OBSERVATION", "有历史用例缺少实际观察。")
        seen.add(key)
    return len(seen)


def run(archive_path, report_path, contract_path, report_pin, contract_pin, mode):
    expected_report = hex_pin(report_pin, "REPORT_PIN")
    expected_contract = hex_pin(contract_pin, "CONTRACT_PIN")
    contract_data = read_local(contract_path, JSON_LIMIT, "CONTRACT_INPUT")
    require(hmac.compare_digest(sha(contract_data), expected_contract), "CONTRACT_HASH", "契约 SHA-256 不匹配。")
    contract = json_object(contract_data, "CONTRACT_FORMAT")
    authority = trust_contract(contract, mode)
    report_data = read_local(report_path, JSON_LIMIT, "REPORT_INPUT")
    require(hmac.compare_digest(sha(report_data), expected_report), "REPORT_HASH", "报告 SHA-256 不匹配。")
    report = json_object(report_data, "REPORT_FORMAT")
    member, archive_sha, entry_sha, _, _, _, views, _, expected_observations = authority
    count = verify_report(report, contract, mode, authority)
    archive_data = read_local(archive_path, ARCHIVE_LIMIT, "ARCHIVE_INPUT")
    require(hmac.compare_digest(sha(archive_data), archive_sha), "ARCHIVE_HASH", "ZIP 与可信契约的 SHA-256 不匹配。")
    require(hmac.compare_digest(verify_zip(archive_data, member), entry_sha), "ENTRY_HASH", "HTML 字节与可信契约不同。")
    result = {"verdict":"verified-reference-only" if mode == MODE_REFERENCE else "verified-record-only",
            "mode":mode, "product_release":False, "ran_browser":False, "executed_archive":False,
            "observed_cases":count, "viewports":{k:v["pixels"] for k,v in views.items()},
            "archive_sha256":archive_sha, "entry_path":member, "entry_sha256":entry_sha,
            "report_sha256":expected_report, "contract_sha256":expected_contract}
    if expected_observations is not None:
        result.update(contract_schema=CONTRACT_V2,
                      matched_observation_fields=sum(map(len, expected_observations.values())))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="只读核验已记录的离线 HTML 验收证据，不运行、不发布。")
    for key in ("zip", "report", "contract", "report-sha256", "contract-sha256"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--mode", choices=(MODE_ROOT, MODE_REFERENCE), default=MODE_ROOT)
    parser.add_argument("--json", action="store_true", help="输出机器可读判定")
    args = parser.parse_args(argv)
    try:
        result = run(args.zip, args.report, args.contract, args.report_sha256, args.contract_sha256, args.mode)
    except Blocked as exc:
        result = {"verdict":"blocked", "code":exc.code, "reason":str(exc), "product_release":False}
    except (OSError, ValueError, RecursionError):
        result = {"verdict":"blocked", "code":"INPUT_READ", "reason":"输入文件无法读取或格式无效。", "product_release":False}
    if args.json:
        print(json.dumps(result, ensure_ascii=True, sort_keys=True))
    elif result["verdict"] == "blocked":
        print(f"拒绝核验 [{result['code']}]：{result['reason']}")
    else:
        word = "历史独立参考" if args.mode == MODE_REFERENCE else "独立验收记录"
        fields = result.get("matched_observation_fields")
        checked = f"，逐项匹配 {fields} 个观察字段" if fields is not None else ""
        print(f"{word}匹配：{result['observed_cases']} 条已观察记录{checked}。未运行网页，不代表项目或模型通过发布。")
    return 1 if result["verdict"] == "blocked" else 0


if __name__ == "__main__":
    raise SystemExit(main())
