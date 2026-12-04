"""把 Drawer 链接仓库里的 LaTeX 源码编译成 PDF。

用户要的是课程笔记本身，不是网页截图。Drawer 里很多仓库只提交 ``.tex``，
PDF 不进 Git（例如 FAA 的 README 明确写了这一点），所以需要在本机编译。

边界：

* 只接受 ``owner/name`` 形式的 GitHub 仓库；下载地址由宿主拼接，插件给不了
  任意 URL；
* 下载逐跳校验 https + 443 + GitHub 主机；zip 上限 200 MB；
* 解压复用 ``runtime._extract`` 的加固规则（拒绝链接、``..``、ADS、保留名）；
* xelatex 以 ``-no-shell-escape`` 运行，并限制读写到源码目录；单遍 10 分钟超时；
* **TeX 不是沙箱**：只编译用户信任的仓库，不要在不可信的源码上运行。
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import requests

from ..convert.proc import child_env, no_window_flags
from ..version import APP_VERSION

log = logging.getLogger("wsdock.texbuild")

MAX_ZIP_BYTES = 200 * 1024 * 1024
MAX_TEX_BYTES = 200_000
MAX_ENTRIES = 6
PASS_TIMEOUT = 600                  # 单遍 xelatex 上限
MAX_PASSES = 3
DOWNLOAD_TIMEOUT = (15, 60)
CHUNK = 256 * 1024
GITHUB_HOSTS = frozenset({"github.com", "codeload.github.com"})
_OWNER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_BAD_CHARS = set('\\/:*?"<>|') | {chr(code) for code in range(32)}
_RESERVED = {"con", "prn", "aux", "nul"}
_RESERVED.update("com%d" % i for i in range(1, 10))
_RESERVED.update("lpt%d" % i for i in range(1, 10))


class TexBuildError(RuntimeError):
    """编译失败；消息可以直接展示给用户。"""


class Cancelled(Exception):
    """用户取消。"""


Status = Callable[[str], None]


def repo_name(value: str) -> str:
    """校验并归一化 ``owner/name``；不合法返回空串。"""
    text = (value or "").strip()
    if text.count("/") != 1:
        return ""
    owner, name = text.split("/")
    if not _OWNER_RE.match(owner) or not _REPO_RE.match(name):
        return ""
    if name in (".", "..") or ".." in name:
        return ""
    return "%s/%s" % (owner, name)


def safe_pdf_name(stem: str, fallback: str = "notes") -> str:
    cleaned = "".join("_" if ch in _BAD_CHARS else ch
                      for ch in (stem or "")).strip(" .")
    cleaned = cleaned[:116].strip(" .") or fallback
    if cleaned.lower() in _RESERVED:
        cleaned = "_" + cleaned
    return cleaned + ".pdf"


def _status(callback: Status | None, message: str) -> None:
    if callback is not None:
        try:
            callback(message)
        except Exception:               # noqa: BLE001 - 状态栏失败不能中断编译
            log.debug("状态回调失败", exc_info=True)


# ---------------------------------------------------------------- 下载与解压
def _check_hop(url: str) -> None:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.username or parsed.password:
        raise TexBuildError("GitHub 返回了不安全的下载地址")
    try:
        port = parsed.port
    except ValueError as exc:
        raise TexBuildError("GitHub 返回了不合法的下载地址") from exc
    if port not in (None, 443):
        raise TexBuildError("GitHub 返回了不合法的端口")
    host = (parsed.hostname or "").lower()
    if host not in GITHUB_HOSTS and not host.endswith(".githubusercontent.com"):
        raise TexBuildError("GitHub 把下载重定向到了未授权的主机：%s" % host)


def _download(repo: str, dest: Path, cancel: threading.Event,
              status: Status | None) -> None:
    url = "https://github.com/%s/archive/HEAD.zip" % repo
    _status(status, "正在下载源码…")
    headers = {"User-Agent": "VesperBoard/%s" % APP_VERSION}
    try:
        with requests.Session() as session:
            session.headers.update(headers)
            response = session.get(url, stream=True, timeout=DOWNLOAD_TIMEOUT,
                                   allow_redirects=True)
            for hop in [*response.history, response]:
                _check_hop(hop.url)
            if response.status_code == 404:
                raise TexBuildError("仓库不存在，或不是公开仓库（GitHub 返回 404）")
            if response.status_code == 403:
                raise TexBuildError("GitHub 拒绝访问（可能触发了限流），稍后再试")
            if not response.ok:
                raise TexBuildError("GitHub 返回 HTTP %d" % response.status_code)
            declared = response.headers.get("Content-Length")
            if declared and declared.isdigit() and int(declared) > MAX_ZIP_BYTES:
                raise TexBuildError("源码包超过 200 MB，已停止")
            total = 0
            try:
                with open(dest, "wb") as handle:
                    for chunk in response.iter_content(CHUNK):
                        if cancel.is_set():
                            raise Cancelled()
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > MAX_ZIP_BYTES:
                            raise TexBuildError("源码包超过 200 MB，已停止")
                        handle.write(chunk)
            except Exception:
                try:
                    dest.unlink()
                except OSError:
                    pass
                raise
    except requests.RequestException as exc:
        raise TexBuildError("下载源码失败：%s" % exc) from exc
    if not zipfile.is_zipfile(dest):
        raise TexBuildError("GitHub 返回的不是有效的 zip")


def _extract(archive: Path, target: Path, cancel: threading.Event) -> None:
    # 复用运行时安装器的加固解压：条目数、总体积、链接、路径穿越都在那里挡。
    from .runtime import Cancelled as RuntimeCancelled
    from .runtime import PrepareError, _extract as safe_extract

    try:
        safe_extract(archive, target, cancel=cancel)
    except RuntimeCancelled as exc:
        raise Cancelled() from exc
    except PrepareError as exc:
        raise TexBuildError(str(exc)) from exc


# ---------------------------------------------------------------- 找入口
def _strip_comments(text: str) -> str:
    return "\n".join(re.sub(r"(?<!\\)%.*$", "", line) for line in text.splitlines())


def _is_entry(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")[:MAX_TEX_BYTES]
    except OSError:
        return False
    return "\\documentclass" in _strip_comments(text)


def find_entries(root: Path) -> list[Path]:
    """优先根目录的编译入口；没有才向下找两层，最多 ``MAX_ENTRIES`` 个。"""
    base = root
    children = [p for p in root.iterdir() if p.is_dir()]
    if len(children) == 1 and not any(p.is_file() for p in root.iterdir()):
        base = children[0]
    entries = [p for p in sorted(base.glob("*.tex")) if _is_entry(p)]
    if not entries:
        for path in sorted(base.rglob("*.tex")):
            rel = path.relative_to(base)
            if len(rel.parts) > 3 or any(part.startswith(".") for part in rel.parts):
                continue
            if _is_entry(path):
                entries.append(path)
    entries.sort(key=lambda p: (len(p.relative_to(base).parts), str(p).lower()))
    return entries[:MAX_ENTRIES]


# ---------------------------------------------------------------- 编译
def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if sys.platform.startswith("win"):
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           capture_output=True, timeout=10)
        else:
            os.killpg(os.getpgid(proc.pid), 9)
    except Exception:                   # noqa: BLE001 - 进程可能已经退出
        try:
            proc.kill()
        except OSError:
            pass


def _run_pass(exe: str, entry: Path, cache: Path,
              cancel: threading.Event) -> int:
    command = [
        exe,
        "-no-shell-escape",
        "-interaction=nonstopmode",
        "-halt-on-error",
        "-file-line-error",
        "-cnf-line=openin_any=p",
        "-cnf-line=openout_any=p",
        entry.name,
    ]
    env = child_env()
    env["TEXMFVAR"] = str(cache)
    env["TEXMFCACHE"] = str(cache)
    kwargs = {
        "cwd": str(entry.parent),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": env,
        "creationflags": no_window_flags(),
    }
    if not sys.platform.startswith("win"):
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(command, **kwargs)
    started = time.monotonic()
    try:
        while proc.poll() is None:
            if cancel.is_set():
                _kill_tree(proc)
                raise Cancelled()
            if time.monotonic() - started > PASS_TIMEOUT:
                _kill_tree(proc)
                raise TexBuildError("编译 %s 超时（超过 %d 秒）" % (entry.name, PASS_TIMEOUT))
            time.sleep(0.25)
        return proc.returncode
    finally:
        if proc.poll() is None:
            _kill_tree(proc)


def _needs_rerun(log_path: Path) -> bool:
    try:
        with open(log_path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 200_000))
            text = handle.read().decode("utf-8", "replace")
    except OSError:
        return False
    return ("Rerun to get" in text
            or "Label(s) may have changed" in text
            or "There were undefined references" in text)


def _log_tail(path: Path, lines: int = 12) -> str:
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 20_000))
            text = handle.read().decode("utf-8", "replace")
    except OSError:
        return ""
    tail = [line.strip() for line in text.splitlines() if line.strip()]
    return "\n".join(tail[-lines:])[:1500]


def _compile_one(exe: str, entry: Path, cache: Path,
                 cancel: threading.Event, status: Status | None) -> Path:
    for pass_no in range(1, MAX_PASSES + 1):
        _status(status, "正在编译 %s（第 %d 遍）…" % (entry.name, pass_no))
        code = _run_pass(exe, entry, cache, cancel)
        log_path = entry.with_suffix(".log")
        if code != 0:
            detail = _log_tail(log_path)
            raise TexBuildError(
                "编译 %s 失败%s" % (entry.name, ("：\n" + detail) if detail else ""))
        if not _needs_rerun(log_path):
            break
    pdf = entry.with_suffix(".pdf")
    if not pdf.is_file():
        raise TexBuildError("编译完了，但没有生成 %s.pdf" % entry.stem)
    try:
        with open(pdf, "rb") as handle:
            head = handle.read(1024)
    except OSError as exc:
        raise TexBuildError("读不到生成的 PDF：%s" % exc) from exc
    if b"%PDF-" not in head:
        raise TexBuildError("生成的文件不是 PDF：%s" % pdf.name)
    return pdf


def _free_target(folder: Path, stem: str) -> Path:
    base = safe_pdf_name(stem)
    stem = base[:-4]
    candidate = folder / base
    index = 1
    while candidate.exists() and index < 1000:
        candidate = folder / ("%s (%d).pdf" % (stem, index))
        index += 1
    return candidate


def build(repo: str, target: Path, status: Status | None = None,
          cancel: threading.Event | None = None) -> list[Path]:
    """下载仓库源码，编译其中的 LaTeX 入口，返回保存后的 PDF 路径。"""
    name = repo_name(repo)
    if not name:
        raise TexBuildError("仓库名不合法")
    cancel = cancel or threading.Event()
    exe = shutil.which("xelatex")
    if not exe:
        raise TexBuildError(
            "本机没有 xelatex，无法编译。请先安装 TeX Live（Windows）或 "
            "MacTeX（macOS），再回来试。")
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="vesper-tex-"))
    try:
        archive = work / "source.zip"
        source = work / "source"
        cache = work / "cache"
        cache.mkdir()
        _download(name, archive, cancel, status)
        _status(status, "正在解压源码…")
        _extract(archive, source, cancel)
        entries = find_entries(source)
        if not entries:
            raise TexBuildError("仓库里没有找到带 \\documentclass 的 .tex 文件")
        _status(status, "找到 %d 个文档，开始编译…" % len(entries))
        saved: list[Path] = []
        for entry in entries:
            if cancel.is_set():
                raise Cancelled()
            pdf = _compile_one(exe, entry, cache, cancel, status)
            out = _free_target(target, pdf.stem)
            shutil.copy2(pdf, out)
            saved.append(out)
            _status(status, "已生成 %s" % out.name)
        return saved
    finally:
        shutil.rmtree(work, ignore_errors=True)
