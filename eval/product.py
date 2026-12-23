"""An evaluator-owned launch of the archived product in an empty directory.

Only the trusted case chooses the command, independent checks and new inputs.
Neither release notes nor worker-produced scripts can configure this observer.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from zipfile import BadZipFile

from se_agent.contracts import InvalidState
from se_agent.outcome.protocol import file_sha256
from se_agent.studio.preview_cache import Package, prepare, safe_name


def environment():
    names = ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "NODE_BIN", "LANG", "LC_ALL", "TEMP", "TMP", "TMPDIR")
    return dict({k: os.environ[k] for k in names if k in os.environ}, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")


def select(receipt, root, case):
    """Select one named, receipt-backed file. No basename search or latest build."""
    package = case.get("package")
    if not isinstance(package, str) or not package:
        raise ValueError("missing product name")
    products, hashes = receipt.get("products") or {}, receipt.get("hashes") or {}
    meta = receipt.get("result_meta") or {}
    matches = [(key, meta[key]) for key, name in products.items()
               if name == package and key in meta and meta[key].get("kind") == "product"]
    if len(matches) != 1:
        raise ValueError("delivery product is missing or ambiguous")
    key, data = matches[0]
    digest = hashes.get(key)
    if not digest or digest != data.get("sha256") or not receipt.get("git_commit"):
        raise ValueError("no matching package digest and release commit")
    if safe_name(key) != key or "/" in key or "\\" in key or (root / key).resolve().parent != root.resolve():
        raise ValueError("invalid product path")
    name = Path(safe_name(package)).name
    return Package(root / key, name, digest, "release"), data


def _run(case_dir, definition, check, root, entry, proof):
    scripts = definition.get("checks")
    if not isinstance(scripts, list) or not scripts or not all(isinstance(s, str) for s in scripts):
        raise ValueError("independent product checks were not specified")
    tests = case_dir / "hidden_tests"
    for script in scripts:
        file = case_dir / script
        if (not file.is_file() or tests.is_symlink() or file.resolve() != file.absolute()
                or not file.resolve().is_relative_to(tests.resolve())
                or file.suffix not in (".py", ".js", ".mjs", ".cjs")):
            raise ValueError("missing independent product check")
    command = definition.get("command", ["{entry}"])
    if (not isinstance(command, list) or not all(isinstance(s, str) for s in command)
            or command.count("{entry}") != 1):
        raise ValueError("the case command must run the selected entry")
    argv = [{"{python}": sys.executable, "{entry}": str(entry)}.get(s, s) for s in command]
    seconds = int(definition.get("timeout", 90))
    if seconds <= 0:
        raise ValueError("invalid observation timeout")
    live = definition.get("while_running") is True
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="observer-", dir=root.parent) as out:
        dest = Path(out)
        env = dict(environment(), TEMP=out, TMP=out, TMPDIR=out)
        results = []
        with (dest / "stdout").open("wb") as log, (dest / "stderr").open("wb") as errors:
            proc = subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=errors)
            proof["started"] = True
            try:
                if not live:
                    code = proc.wait(timeout=seconds)
                    proof["exit_code"] = code
                    if code != definition.get("expected_exit", 0):
                        return [dict(name="entry", status="failed", exit_code=code)]
                extra = dict(CASE_ENTRY=str(entry), CASE_PROCESS_ID=str(proc.pid),
                             CASE_STDOUT=str(dest / "stdout"), CASE_STDERR=str(dest / "stderr"))
                results = check(case_dir, root, scripts, extra=extra, deadline=start + seconds)
                if live and proc.poll() is not None and proc.returncode:
                    results.append(dict(name="entry", status="failed", exit_code=proc.returncode))
                return results
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                proof["seconds"] = round(time.monotonic() - start, 3)


def assess(receipt, release_dir, case_dir, definition, check):
    """Report launch separately from behavior and never write in the release."""
    proof = dict(started=False, status="unobserved")
    try:
        if not isinstance(definition, dict) or not isinstance(definition.get("entry"), str):
            raise ValueError("missing product entry")
        package, meta = select(receipt, release_dir, definition)
        with tempfile.TemporaryDirectory(prefix="product-observer-") as cache:
            folder, names, _ = prepare(Path(cache).resolve(), package)
            name = safe_name(definition["entry"])
            if name not in names:
                raise ValueError("selected entry does not exist in delivered package")
            entry = folder / name
            sha = file_sha256(entry)
            commit = receipt["git_commit"]
            history = [r for r in meta.get("launches", []) if r.get("entry") == name]
            matches = [r for r in history if r.get("commit") == commit and r.get("sha256") == package.sha
                       and r.get("product") == definition["package"] and r.get("entry_sha256") == sha
                       and bool(r.get("archive")) == package.zipped and r.get("check_id")]
            if history and not matches:
                raise ValueError("recorded launch belongs to a different product, commit or entry")
            proof.update(package=definition["package"], sha256=package.sha, entry=name,
                         entry_sha256=sha, commit=commit, release=receipt.get("release_id"),
                         prior_checks=[r["check_id"] for r in matches])
            checks = _run(case_dir, definition, check, folder, entry, proof)
            package.verify()
            if file_sha256(entry) != sha:
                raise ValueError("entry was replaced during observation")
            if checks and all(item.get("status") == "passed" for item in checks):
                proof["status"] = "passed"
            elif any(item.get("status") == "failed" for item in checks):
                proof["status"] = "failed"
            proof["checks"] = checks
    except (InvalidState, OSError, ValueError, RuntimeError, TypeError, BadZipFile, subprocess.TimeoutExpired) as exc:
        proof["error"] = str(exc)
    return proof
