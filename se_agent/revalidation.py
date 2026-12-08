"""Recover superseded source on the current checkout, with fresh checks and review."""
import os
import re
import subprocess
from pathlib import PurePosixPath


def reusable_outputs(workspace, context, progress, *, test_image=None):
    candidate = context.get("revalidate_source")
    if not candidate:
        return None
    outputs = context["task"].get("outputs", [])
    commits = candidate.get("commits", {})
    checkout = candidate.get("checkout")
    if not outputs or not context["task"].get("review_required") or not isinstance(commits, dict):
        return None
    if any(not isinstance(sha, str) or not re.fullmatch(r"(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})", sha)
           for sha in [checkout, *(commits.get(o["id"]) for o in outputs)]):
        return None

    def git(*args):
        return subprocess.run(["git", "--literal-pathspecs", "-C", str(workspace.path), *args],
                              capture_output=True, timeout=5)

    produced = {}
    prior = {}
    paths = []
    try:
        for output in outputs:
            path = output.get("path")
            parts = PurePosixPath(path or "").parts
            if (not path or not parts or output["kind"] != "git_commit" or ".." in parts or path.startswith("/")
                    or any(char in path for char in ("\\", "\0", ":"))
                    or path not in context["task"].get("write_paths", [])):
                return None
            # Results and packaged files must always be freshly produced.
            if PurePosixPath(path).suffix.lower() not in {
                    ".md", ".rst", ".py", ".js", ".ts", ".mjs", ".html", ".css", ".sql"}:
                return None
            sha = commits[output["id"]]
            entry = git("ls-tree", sha, "--", path)
            if entry.returncode or not entry.stdout.startswith((b"100644 blob ", b"100755 blob ")):
                return None
            spec = f"{sha}:{path}"
            size = git("cat-file", "-s", spec)
            if size.returncode or not 0 < int(size.stdout) <= 128_000:
                return None
            source = git("cat-file", "blob", spec)
            if source.returncode:
                return None
            body = source.stdout.decode("utf-8")
            produced[output["id"]] = prior[path] = body
            paths.append(path)
        # A changed upstream can supply revised content for the same path.
        # Never blindly copy the superseded version over that change.
        if git("diff", "--quiet", checkout, "HEAD", "--", *paths).returncode:
            return None
        same_checkout = checkout == workspace.head()
        runnable_tests = ((os.environ.get("SE_AGENT_TEST_RUNNER", "").strip().lower() == "host"
                           or os.environ.get("SE_AGENT_TEST_IMAGE"))
                          and context["task"]["phase"] in ("development", "verification")
                          and all(path.startswith("tests/") and path.endswith((".py", ".test.mjs"))
                                  for path in paths))
        if not (same_checkout and candidate.get("was_approved")) and not runnable_tests:
            # When upstream inputs differ the model must check docs and implementation claims;
            # give it the real previous source so only the affected portion needs regeneration.
            context.setdefault("rework_files", {}).update(prior)
            progress("上游输入已更新，使用上一版源码修订并重新审核")
            return None
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None
    progress("复用已提交的源文件，按当前输入重新执行检查和审核")
    return produced
