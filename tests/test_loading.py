"""加载遮罩：模糊快照、转圈定时器、尺寸跟随与收起。"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    instance = QApplication.instance() or QApplication([])
    yield instance


@pytest.fixture()
def overlay(app):
    from PySide6.QtWidgets import QWidget
    from wsdock.ui import theme
    from wsdock.ui.loading import LoadingOverlay

    theme.apply_mode("dark")
    page = QWidget()
    page.resize(520, 340)
    page.show()
    app.processEvents()
    widget = LoadingOverlay(page)
    yield page, widget
    widget.hide_over()
    page.close()
    page.deleteLater()


def test_show_over_takes_blurred_snapshot_and_starts_spinner(app, overlay):
    page, widget = overlay

    widget.show_over(page, "加载中")
    app.processEvents()

    assert widget.running is True
    assert widget.has_snapshot is True
    assert widget._spinner._timer.isActive() is True
    assert widget.size() == page.size()


def test_hide_over_stops_spinner(app, overlay):
    page, widget = overlay

    widget.show_over(page, "加载中")
    app.processEvents()
    widget.hide_over()

    assert widget.running is False
    assert widget._spinner._timer.isActive() is False


def test_overlay_follows_parent_resize(app, overlay):
    page, widget = overlay

    widget.show_over(page, "加载中")
    app.processEvents()
    page.resize(700, 460)
    app.processEvents()

    assert widget.size() == page.size()


def test_blur_flattens_high_dpi_snapshot(app):
    """200% 缩放下 grab() 给的是物理像素，铺底前必须先摊平成 1:1。

    否则带 DPR 的位图按逻辑像素绘制，只盖住左上角一块，模糊出来的「当前
    页面」会缺一大半。
    """
    from PySide6.QtGui import QColor, QPixmap
    from wsdock.ui.loading import _blur

    shot = QPixmap(200, 200)
    shot.fill(QColor(200, 30, 40))
    shot.setDevicePixelRatio(2.0)

    class _Page:
        def grab(self):
            return shot

    blurred = _blur(_Page())

    assert blurred.devicePixelRatio() == 1.0
    assert blurred.size().width() == 100
    assert blurred.size().height() == 100
    center = QColor(blurred.toImage().pixel(50, 50))
    assert center.red() > 150          # 中心来自页面内容，而不是空的渐变底
