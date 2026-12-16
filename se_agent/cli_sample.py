"""Build requested CLI sample PDFs from the reviewed commit, never from a live branch."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import re
import subprocess
import sys
from zipfile import ZipFile

from .contracts import InvalidState
from .windows_build_env import build_process_env


def wants_sample(markdown):
    return bool(re.search(r"(?i)pdf",markdown) and re.search(r"样卷|样例文件|示例文件|sample pdf",markdown,re.I))


def generate_sample(verifier, commit):
    from pypdf import PdfReader
    with TemporaryDirectory(prefix="se-release-check-") as temp:
        root = Path(temp)
        archive = root/"checked.zip"
        cwd = root/"run"
        try:
            subprocess.run(["git","-C",str(verifier.repo),"archive","--format=zip","-o",str(archive),commit],
                           check=True, capture_output=True, timeout=90)
            with ZipFile(archive) as source:
                if "app/cli.py" not in source.namelist():
                    raise InvalidState("交付提交缺少计划中的命令行入口。")
                source.extractall(cwd)
            previous = set(cwd.rglob("*.pdf"))
            result = subprocess.run([sys.executable,"-B","-m","app.cli"],cwd=cwd,
                                    env=build_process_env(),stdin=subprocess.DEVNULL,
                                    capture_output=True,timeout=60)
            if result.returncode:
                raise InvalidState("交付版本运行失败。"+result.stderr.decode("utf8","replace")[-450:])
            found = [f for f in cwd.rglob("*.pdf") if f not in previous and f.is_file()
                     and not f.is_symlink() and f.resolve().is_relative_to(cwd.resolve())]
            if len(found)!=1 or found[0].stat().st_size>32000000:
                raise InvalidState("实跑未得到一份可归档的新 PDF。请核对入口与输出路径。")
            content=found[0].read_bytes()
            pdf=PdfReader(BytesIO(content))
            if not pdf.pages or not content.startswith(b"%PDF-") or b"%%EOF" not in content[-1024:]:
                raise InvalidState("生成的样卷没有完整的 PDF 页面。")
            return content, found[0].relative_to(cwd).as_posix(), len(pdf.pages)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            raise InvalidState(f"样卷实跑失败。{error}") from error
