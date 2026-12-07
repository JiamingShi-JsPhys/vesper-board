"""TeX → PDF/PNG/JPG：假 xelatex 垫片离线跑通编译与转换（本机没装 TeX 也能跑）。

垫片思路与 tests/test_convert.py 相同：一个脚本 + 一个可执行入口，再
monkeypatch 掉 ``shutil.which`` 的 xelatex 定位。垫片忽略所有编译参数，把
夹具 PDF 抄到入口名对应的位置——texbuild 的编译内核只检查返回码、.log 是否
要求重跑、.pdf 是否存在且带 ``%PDF-`` 魔数，垫片把这几样都喂满足。
"""

from __future__ import annotations

import shutil
import sys
import threading
from pathlib import Path

import pytest

from wsdock.convert import runner, texpdf
from wsdock.convert.runner import ConvertError


@pytest.fixture(scope="module")
def qt_app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _fixture_pdf(path: Path) -> Path:
    """QPdfWriter 手搓一页正经 PDF。

    texbuild 的编译内核只验 ``%PDF-`` 魔数，但转 png 时 native 要真能打开并
    渲染它，所以这里必须是有效 PDF，不能只写几个魔数字节。
    """
    from PySide6.QtGui import QPainter, QPdfWriter
    writer = QPdfWriter(str(path))
    painter = QPainter(writer)
    painter.drawRect(100, 100, 1000, 1000)
    painter.end()
    return path


# 假 xelatex：最后一个参数是入口 .tex 名，把夹具 PDF 抄到同名 .pdf 处。
FAKE_XELATEX = """\
import pathlib, shutil, sys
entry = pathlib.Path(sys.argv[-1])
shutil.copyfile(FIXTURE_PDF, entry.with_suffix(".pdf"))
"""

# 一编就失败的假 xelatex：留下 .log（texbuild 的错误消息会截取它的尾部）。
FAILING_XELATEX = """\
import pathlib, sys
log = pathlib.Path(sys.argv[-1]).with_suffix(".log")
log.write_text("! LaTeX Error: File `chapter.tex' not found.\\n",
               encoding="utf-8")
sys.exit(1)
"""


def _write_source(tmp_path: Path) -> Path:
    source = tmp_path / "notes.tex"
    source.write_text(
        "\\documentclass{article}\n\\begin{document}\nhello\n\\end{document}\n",
        encoding="utf-8")
    return source


def _install_fake(tmp_path: Path, monkeypatch, body: str = FAKE_XELATEX) -> None:
    """PATH 上放一个假 xelatex。Windows 用 .cmd 垫片（同 test_convert.py），
    其它平台用带 shebang 的 shell 入口，两平台同一套用例都能跑。"""
    pdf = _fixture_pdf(tmp_path / "fixture.pdf")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    script = bin_dir / "xelatex.py"
    script.write_text(body.replace("FIXTURE_PDF", repr(str(pdf))),
                      encoding="utf-8")
    if sys.platform.startswith("win"):
        shim = bin_dir / "xelatex.cmd"
        shim.write_bytes(
            ('@echo off\r\n"%s" "%%~dp0xelatex.py" %%*\r\n' % sys.executable)
            .encode("mbcs"))
    else:
        shim = bin_dir / "xelatex"
        shim.write_text("#!/bin/sh\nexec '%s' \"$0.py\" \"$@\"\n"
                        % sys.executable, encoding="utf-8")
        shim.chmod(0o755)
    monkeypatch.setattr(shutil, "which", lambda _name: str(shim))


# ------------------------------------------------------------------ supports
def test_supports_tex_needs_suffix_and_xelatex(tmp_path, monkeypatch):
    source = _write_source(tmp_path)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert not texpdf.supports_tex(source)
    other = tmp_path / "notes.md"
    other.write_text("x", encoding="utf-8")
    monkeypatch.setattr(shutil, "which", lambda _name: "C:/tex/xelatex.exe")
    assert not texpdf.supports_tex(other)


# ------------------------------------------------------------------ compile
def test_compile_tex_produces_pdf(tmp_path, monkeypatch):
    source = _write_source(tmp_path)
    _install_fake(tmp_path, monkeypatch)
    pdf = texpdf.compile_tex(source)
    assert pdf.is_file() and pdf.name == "notes.pdf"
    assert pdf.read_bytes()[:5] == b"%PDF-"
    # 编译发生在模块自管的临时目录里，用户的源文件旁边不该多出产物。
    assert not (tmp_path / "notes.pdf").exists()


def test_compile_tex_missing_engine(tmp_path, monkeypatch):
    source = _write_source(tmp_path)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    with pytest.raises(ConvertError) as error:
        texpdf.compile_tex(source)
    assert "xelatex" in str(error.value)


def test_compile_tex_missing_source(tmp_path):
    with pytest.raises(ConvertError):
        texpdf.compile_tex(tmp_path / "ghost.tex")


def test_compile_failure_becomes_convert_error(tmp_path, monkeypatch):
    """编译失败要把 texbuild 的消息（含 .log 尾部）原样递给上层。"""
    source = _write_source(tmp_path)
    _install_fake(tmp_path, monkeypatch, body=FAILING_XELATEX)
    with pytest.raises(ConvertError) as error:
        texpdf.compile_tex(source)
    message = str(error.value)
    assert "notes.tex" in message and "LaTeX Error" in message


def test_texbuild_cancel_translates_to_runner_cancelled(tmp_path, monkeypatch):
    from wsdock.hub import texbuild
    source = _write_source(tmp_path)
    _install_fake(tmp_path, monkeypatch)

    def explode(*args, **kwargs):
        raise texbuild.Cancelled()

    monkeypatch.setattr(texbuild, "_compile_one", explode)
    with pytest.raises(runner.Cancelled):
        texpdf.compile_tex(source)


# ------------------------------------------------------------------ convert
def test_convert_tex_pdf_lands_in_out_dir(tmp_path, monkeypatch):
    source = _write_source(tmp_path)
    _install_fake(tmp_path, monkeypatch)
    results = texpdf.convert_tex(source, "pdf", tmp_path / "out")
    assert results == [tmp_path / "out" / "notes.pdf"]
    assert results[0].is_file()
    assert results[0].read_bytes()[:5] == b"%PDF-"


def test_convert_tex_pdf_never_overwrites(tmp_path, monkeypatch):
    source = _write_source(tmp_path)
    _install_fake(tmp_path, monkeypatch)
    first = texpdf.convert_tex(source, "pdf", tmp_path / "out")[0]
    second = texpdf.convert_tex(source, "pdf", tmp_path / "out")[0]
    assert first != second
    assert second.name == "notes (1).pdf"


def test_convert_tex_png_renders_pages(tmp_path, monkeypatch, qt_app):
    source = _write_source(tmp_path)
    _install_fake(tmp_path, monkeypatch)
    pages = texpdf.convert_tex(source, "png", tmp_path / "pages")
    assert len(pages) == 1
    assert pages[0].name == "notes-001.png"
    assert pages[0].read_bytes()[:4] == b"\x89PNG"


def test_convert_tex_rejects_unknown_target(tmp_path):
    source = _write_source(tmp_path)
    with pytest.raises(ConvertError) as error:
        texpdf.convert_tex(source, "xlsx", tmp_path / "out")
    assert "只能" in str(error.value)


# ------------------------------------------------------------------ cancel
def test_cancel_beats_missing_engine(tmp_path, monkeypatch):
    """取消已置位时最先停：哪怕本机连 xelatex 都没有，报的也是取消。"""
    source = _write_source(tmp_path)
    cancel = threading.Event()
    cancel.set()
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    with pytest.raises(runner.Cancelled):
        texpdf.compile_tex(source, cancel=cancel)
    with pytest.raises(runner.Cancelled):
        texpdf.convert_tex(source, "pdf", tmp_path / "out", cancel=cancel)
