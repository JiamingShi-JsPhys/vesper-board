"""插件托管页：后台读取视图、渲染，以及过期结果不覆盖新页面。"""

from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    instance = QApplication.instance() or QApplication([])
    yield instance


class _Registry:
    """最小插件注册表：只有视图与纯数据读取。"""

    def __init__(self) -> None:
        self.delays = {"slow": 0.35, "fast": 0.0}

    def views(self) -> list[dict]:
        return [{"plugin": "slow", "id": "main", "kind": "list"},
                {"plugin": "fast", "id": "main", "kind": "list"}]

    def read_view(self, plugin_id: str, view_id: str) -> dict:
        time.sleep(self.delays.get(plugin_id, 0.0))
        return {"items": [{"title": plugin_id, "subtitle": "demo"}]}

    def manifests(self) -> list:
        return []

    def is_enabled(self, plugin_id: str, default: bool = True) -> bool:
        return True


class _NoViews(_Registry):
    def views(self) -> list[dict]:
        return []


def _pump(app, ready, timeout: float = 3.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if ready():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture()
def page(app):
    from wsdock.ui import theme
    from wsdock.ui.shell import PluginHostPage

    theme.apply_mode("dark")
    widget = PluginHostPage(_Registry())
    widget.resize(720, 480)
    yield widget
    widget.cancel_load()
    widget.close()
    widget.deleteLater()


def test_load_plugin_returns_before_the_view_is_ready(app, page):
    hits: list[tuple[str, bool]] = []
    page.load_finished.connect(lambda pid, ok: hits.append((pid, ok)))

    assert page.load_plugin("slow", "Slow") is True
    # 调用当场不该阻塞：数据还在后台线程里。
    assert page._items == []
    assert _pump(app, lambda: bool(hits))
    assert hits == [("slow", True)]
    assert page._items == [{"title": "slow", "subtitle": "demo"}]


def test_stale_result_does_not_overwrite_the_new_plugin(app, page):
    hits: list[tuple[str, bool]] = []
    page.load_finished.connect(lambda pid, ok: hits.append((pid, ok)))

    page.load_plugin("slow", "Slow")
    page.load_plugin("fast", "Fast")

    assert _pump(app, lambda: ("fast", True) in hits)
    # 慢插件随后才回来，但 generation 已经变了，不能把 fast 页盖掉。
    time.sleep(0.45)
    app.processEvents()
    assert page._plugin_id == "fast"
    assert [item["title"] for item in page._items] == ["fast"]
    assert ("slow", True) not in hits


def test_plugin_without_views_renders_immediately(app):
    from wsdock.ui import theme
    from wsdock.ui.shell import PluginHostPage

    theme.apply_mode("dark")
    widget = PluginHostPage(_NoViews())
    try:
        assert widget.load_plugin("empty", "Empty") is False
        assert widget._plugin_id == "empty"
    finally:
        widget.close()
        widget.deleteLater()


class _BrokenPayload(_Registry):
    """read_view 返回结构不对：宿主必须自己兜住，不能把界面卡在等待里。"""

    def views(self) -> list[dict]:
        return [{"plugin": "broken", "id": "main", "kind": "list"}]

    def read_view(self, plugin_id: str, view_id: str) -> dict:
        return {"items": 5}


def test_render_failure_still_finishes_the_load(app):
    from wsdock.ui import theme
    from wsdock.ui.shell import PluginHostPage

    theme.apply_mode("dark")
    page = PluginHostPage(_BrokenPayload())
    page.resize(720, 480)
    hits: list[tuple[str, bool]] = []
    page.load_finished.connect(lambda pid, ok: hits.append((pid, ok)))
    try:
        page.load_plugin("broken", "Broken")
        # 渲染抛异常时也要发 load_finished，否则遮罩会一直转下去。
        assert _pump(app, lambda: bool(hits))
        assert hits == [("broken", False)]
        assert page._plugin_id == "broken"
        assert page._pending_key is None
    finally:
        page.close()
        page.deleteLater()


def test_same_plugin_is_not_read_twice(app, page):
    assert page.load_plugin("slow", "Slow") is True
    first = list(page._tasks)
    assert page.load_plugin("slow", "Slow") is True

    assert page._tasks == first          # 没有第二个线程
    assert len(first) == 1
    _pump(app, lambda: page._pending_key is None)


def test_cancel_drops_the_pending_result(app, page):
    hits: list[tuple[str, bool]] = []
    page.load_finished.connect(lambda pid, ok: hits.append((pid, ok)))

    page.load_plugin("slow", "Slow")
    page.cancel_load()

    time.sleep(0.45)
    app.processEvents()
    assert hits == []
    assert page._items == []             # 页面没被过期的结果改写


def test_show_timeout_explains_instead_of_spinning(app, page):
    page.show_timeout("slow", "Slow")

    assert page._plugin_id == "slow"
    assert page.title.text() == "Slow"
    assert page._items == []


class _FacetRegistry(_Registry):
    """两级筛选 + 一条合法下载、一条越界下载。"""

    def views(self) -> list[dict]:
        return [{"plugin": "facets", "id": "main", "kind": "list"}]

    def manifests(self) -> list:
        class _Perm:
            network = ("github.com",)
            auth = ()

        class _Manifest:
            id = "facets"
            permissions = _Perm()

        return [_Manifest()]

    def read_view(self, plugin_id: str, view_id: str) -> dict:
        return {
            "items": [
                {"title": "Calculus", "subtitle": "数学",
                 "facets": {"subject": "math", "course": "calculus"},
                 "detail": {"downloads": [
                     {"label": "PDF v1", "url": "https://github.com/a.pdf",
                      "name": "a.pdf"}]}},
                {"title": "Quantum", "subtitle": "物理",
                 "facets": {"subject": "physics", "course": "qm"},
                 "detail": {"downloads": [
                     {"label": "bad", "url": "https://evil.example/x.pdf"}]}},
            ],
            "facets": [
                {"id": "subject", "label": "学科", "options": [
                    {"value": "math", "label": "数学"},
                    {"value": "physics", "label": "物理"}]},
                {"id": "course", "label": "所属课程", "depends": ["subject"],
                 "options": [
                     {"value": "calculus", "label": "Calculus"},
                     {"value": "qm", "label": "Quantum Mechanics"}]},
            ],
        }


def _facet_page(app):
    from wsdock.ui import theme
    from wsdock.ui.shell import PluginHostPage

    theme.apply_mode("dark")
    page = PluginHostPage(_FacetRegistry())
    page.resize(900, 520)
    page.load_plugin("facets", "Facets")
    assert _pump(app, lambda: len(page._items) == 2)
    return page


def _download_buttons(page) -> list[str]:
    from PySide6.QtWidgets import QApplication, QPushButton

    app = QApplication.instance()
    if app is not None:
        app.processEvents()      # 旧按钮走 deleteLater，要等事件循环才消失
    return [button.text() for button in page.detail_content.findChildren(QPushButton)
            if button.isVisibleTo(page.detail_content)]


def test_dependent_facet_narrows_the_next_level(app):
    page = _facet_page(app)
    try:
        subject = page._combos["subject"]
        course = page._combos["course"]
        assert course.count() == 3            # 全部 + 两门课

        subject.setCurrentIndex(subject.findData("math"))
        page._apply_filter()

        # 选了数学，课程下拉只剩数学的课，当前值不在了就回到「全部」。
        assert [course.itemData(index) for index in range(course.count())] == [
            "", "calculus"]
        assert [item["title"] for item in page._filtered] == ["Calculus"]
    finally:
        page.cancel_load()
        page.close()
        page.deleteLater()


def test_download_buttons_only_show_for_declared_hosts(app):
    page = _facet_page(app)
    try:
        calculus = next(item for item in page._items if item["title"] == "Calculus")
        page._render_detail(calculus)
        assert "下载" in _download_buttons(page)

        quantum = next(item for item in page._items if item["title"] == "Quantum")
        page._render_detail(quantum)
        assert "下载" not in _download_buttons(page)
    finally:
        page.cancel_load()
        page.close()
        page.deleteLater()


class _Settings:
    def __init__(self) -> None:
        self.plugin_tour_seen = False
        self.saved = 0

    def save(self) -> None:
        self.saved += 1


def test_tour_shows_once_and_is_remembered(app):
    from wsdock.ui import theme
    from wsdock.ui.shell import PluginHostPage

    theme.apply_mode("dark")
    settings = _Settings()
    page = PluginHostPage(_FacetRegistry(), settings=settings)
    page.resize(900, 520)
    page.load_plugin("facets", "Facets")
    assert _pump(app, lambda: len(page._items) == 2)
    try:
        page._show_tour()
        assert page._tour is not None
        assert page._tour._index == 0
        page._tour._go(1)
        assert page._tour._index == 1
        page._tour._finish()
        app.processEvents()
        assert page._tour is None
        assert settings.plugin_tour_seen is True
        assert settings.saved == 1

        page._show_tour()                 # 看过了，不再自动弹
        assert page._tour is None
        page._show_tour(force=True)       # 「用法」按钮还能再看
        assert page._tour is not None
        page._close_tour()
        assert settings.saved == 1        # 已经记过，不重复写盘
    finally:
        page.cancel_load()
        page.close()
        page.deleteLater()


def test_tab_markdown_drops_a_leading_title():
    """概览/README 开头的 H1 与卡片标题重复时只留正文。"""
    from wsdock.ui.shell import PluginHostPage

    strip = PluginHostPage._tab_markdown
    assert strip("# General Chemistry\n\nCourse notes", "General Chemistry") \
        == "Course notes"
    assert strip("## General Chemistry\n\ntext", "General Chemistry") == "text"
    assert strip("General Chemistry\n=====\n\ntext", "General Chemistry") == "text"
    # 讲的是别的东西就保留，别把正文里的正常标题吃掉
    assert strip("# Weekly log\n\ntext", "General Chemistry") \
        == "# Weekly log\n\ntext"
    assert strip("", "General Chemistry") == ""


def test_plugin_docs_do_not_load_local_resources(app, monkeypatch):
    """README 里的 file:// 图片与链接不能读本机文件，也不能交给系统打开。"""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices

    from wsdock.ui.shell import _PluginBrowser, _without_images

    dirty = ("![x](file:///C:/Windows/win.ini)\n\n"
             '<img src="file:///C:/Windows/win.ini">\n\n'
             "[ok](https://github.com/x)")
    clean = _without_images(dirty)
    assert "file://" not in clean

    browser = _PluginBrowser()
    assert browser.loadResource(0, QUrl("file:///C:/Windows/win.ini")) is None
    browser.setMarkdown(clean)
    assert "<img" not in browser.document().toHtml().lower()

    opened = []
    monkeypatch.setattr(
        QDesktopServices, "openUrl",
        lambda url: opened.append(url.toString()) or True)
    assert _PluginBrowser.open_link(QUrl("file:///C:/Windows/win.ini")) is False
    assert _PluginBrowser.open_link(QUrl("javascript:alert(1)")) is False
    assert _PluginBrowser.open_link(QUrl("https://github.com/x")) is True
    assert opened == ["https://github.com/x"]


def test_repository_tabs_share_the_identity_card(app):
    """仓库文件并入身份卡：详情里只应有一张卡，里面的 README 不再重复标题。"""
    from PySide6.QtWidgets import QTextBrowser

    from wsdock.ui import theme
    from wsdock.ui.shell import PluginHostPage

    theme.apply_mode("dark")
    page = PluginHostPage(_Registry())
    page.resize(720, 560)
    page._render_payload("slow", "Demo", {
        "items": [{
            "title": "General Chemistry",
            "subtitle": "Undated · JiamingShi-JsPhys",
            "detail": {
                "description": "Chemical thermodynamics, electrochemistry.",
                "tabs": [{"label": "概览",
                          "markdown": "# General Chemistry\n\nCourse notes."}],
            },
        }],
    })
    try:
        page._select(page._items[0], page._cards[id(page._items[0])])
        assert page.detail_body.count() == 2      # 一张卡 + 底部 stretch
        card = page.detail_body.itemAt(0).widget()
        browser = card.findChild(QTextBrowser)
        assert browser is not None
        assert browser.toPlainText().strip() == "Course notes."
    finally:
        page.cancel_load()
        page.close()
        page.deleteLater()
