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
