"""转换页的删除按钮与历史记录：只动列表/记录，不动磁盘文件。"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from wsdock import paths, vault
from wsdock.convert import history
from wsdock.settings import Settings


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path)
    vault.reset_cache()
    yield tmp_path
    vault.reset_cache()


def _page(settings=None):
    from wsdock.ui.pages.convert import ConvertPage
    page = ConvertPage(settings=settings or Settings())
    page._target.addItem("PDF", "pdf")
    return page


def _buttons(parent) -> dict[str, list]:
    from PySide6.QtWidgets import QPushButton
    out: dict[str, list] = {}
    for button in parent.findChildren(QPushButton):
        out.setdefault(button.text(), []).append(button)
    return out


def test_remove_file_button_keeps_the_original(app, data, tmp_path):
    source = tmp_path / "课堂笔记.docx"
    source.write_text("x", encoding="utf-8")
    page = _page()
    page._files = [source]
    page._state[source] = "wait"
    page._render_list()
    page._refresh_header()

    buttons = _buttons(page._list_box.parentWidget())
    assert buttons.get("×"), "文件行上应当有一个删除按钮"
    buttons["×"][0].click()

    assert page._files == []
    assert source.is_file(), "从列表移除不能删掉原文件"
    page.deleteLater()


def test_history_row_delete_only_drops_the_record(app, data, tmp_path):
    out = tmp_path / "out" / "a.pdf"
    out.parent.mkdir()
    out.write_bytes(b"%PDF")
    history.add(tmp_path / "a.docx", "pdf", outputs=[str(out)], engine="内置引擎")
    page = _page()
    page._history = history.load()
    page._render_history()
    assert len(page._history) == 1

    row_buttons = _buttons(page._history_box.parentWidget())
    row_buttons["×"][0].click()

    assert page._history == []
    assert history.load() == []
    assert out.is_file(), "删记录不能删输出文件"
    page.deleteLater()


def test_finished_conversion_is_recorded(app, data, tmp_path):
    source = tmp_path / "报告.docx"
    source.write_text("x", encoding="utf-8")
    page = _page()
    page._files = [source]
    page._state[source] = "wait"
    page._render_list()

    page._on_one({"source": source, "state": "done",
                  "outputs": [str(tmp_path / "报告.pdf")], "error": ""})
    assert len(page._history) == 1
    record = page._history[0]
    assert record["name"] == "报告.docx" and record["target"] == "PDF"
    assert record["state"] == "done"
    page.deleteLater()
