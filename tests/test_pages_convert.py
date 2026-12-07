"""转换页的删除按钮与历史记录：只动列表/记录，不动磁盘文件。"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from wsdock import paths, vault
from wsdock.convert import history
from wsdock.settings import Settings


class _FakeWorker:
    """替代 QThread 的最小 worker：只带批次元数据，测试里不会真的起线程。"""

    mode = "doc"
    target = "pdf"
    engine_label = "内置引擎"
    batch_id = "testbatch01"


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
    return ConvertPage(settings=settings or Settings())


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
    page._modes["doc"].files = [source]
    page._modes["doc"].state[source] = "wait"
    page._render_list()
    page._refresh_header()

    buttons = _buttons(page._list_box.parentWidget())
    assert buttons.get("×"), "文件行上应当有一个删除按钮"
    buttons["×"][0].click()

    assert page._modes["doc"].files == []
    assert source.is_file(), "从列表移除不能删掉原文件"
    page.deleteLater()


def test_history_row_delete_only_drops_the_record(app, data, tmp_path):
    out = tmp_path / "out" / "a.pdf"
    out.parent.mkdir()
    out.write_bytes(b"%PDF")
    history.add(tmp_path / "a.docx", "pdf", outputs=[str(out)], engine="内置引擎")
    page = _page()
    page._history = history.load()
    page._history_open = True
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
    page._modes["doc"].files = [source]
    page._modes["doc"].state[source] = "wait"
    page._render_list()

    # v7 的历史在批量结束时统一落账：_on_one 只更新行状态，
    # 批次（batch_id）由页面在开始时生成、结束时逐条写入。
    page._on_one({"source": source, "state": "done",
                  "outputs": [str(tmp_path / "报告.pdf")], "error": ""})
    assert page._pending["doc"], "完成的结果应当先攒在批次里"
    page._commit_history(_FakeWorker())
    assert len(page._history) == 1
    record = page._history[0]
    assert record["name"] == "报告.docx" and record["target"] == "PDF"
    assert record["state"] == "done"
    assert record["batch_id"] == "testbatch01"
    page.deleteLater()


def test_mode_tabs_emit_mode_keys(app, data):
    """点模式页签必须发出**模式键**（doc/proc/tex），不是标签文本。

    发标签时 `_switch_mode` 里 `mode not in self._modes` 会静默失配，
    表现就是「点文本/TeX 没有反应」（v7 首版的真实事故）。
    """
    page = _page()
    values = dict(page._mode_tabs._values)
    assert values == {0: "doc", 1: "proc", 2: "tex"}
    fired: list[str] = []
    page._mode_tabs.changed.connect(fired.append)
    for index, value in values.items():
        page._mode_tabs._group.button(index).click()
        assert fired[-1] == value
        assert page._mode == value


def test_preview_renders_with_persisted_queue(app, data, tmp_path):
    """启动时队列非空（settings 里存着上次列表）也要能渲染预览。

    真实事故：_render_preview_now 用了未导入的 escape，空队列时提前
    return 掩盖了它，持久化队列非空的用户启动即崩。
    """
    from wsdock.convert import ooxml

    src = tmp_path / "报告.docx"
    ooxml.write_docx(src, [ooxml.Block("p", "内容")])
    page = _page()
    state = page._modes["doc"]
    state.files = [src]
    state.target = "pdf"
    page._render_preview_now()          # 不应抛任何异常
    assert page._preview_label.text().startswith("将生成 1 个文件")
    page._detail_open = True
    page._render_preview_now()          # 详情展开路径同样要走一遍
    assert page._detail_box.count() > 0
