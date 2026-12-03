"""悬浮球的图像缓存：paintEvent 不再每帧读盘 + 平滑缩放（审计 O1）。"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtGui import QColor, QPixmap


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def ball(app):
    from wsdock.ui.ball import Ball
    widget = Ball()
    yield widget
    widget.deleteLater()


def _pix(side: int = 64) -> QPixmap:
    pix = QPixmap(side, side)
    pix.fill(QColor(255, 0, 0))
    return pix


def test_aux_pixmap_scaled_once_per_size(ball):
    ball._aux["icon"] = _pix()
    first = ball._aux_scaled("icon", 32)
    second = ball._aux_scaled("icon", 32)
    assert first is not None
    assert first is second
    assert len(ball._scaled) == 1
    # 换尺寸才会重新缩放
    ball._aux_scaled("icon", 48)
    assert len(ball._scaled) == 2


def test_missing_aux_is_none(ball):
    ball._aux["emblem"] = None
    assert ball._aux_scaled("emblem", 32) is None


def test_skin_image_scaled_once(ball):
    # 伪造一张立绘，避免依赖 assets 目录里实际有什么
    ball._images["idle"] = _pix(512)
    first = ball._skin_scaled("idle", 92)
    second = ball._skin_scaled("idle", 92)
    assert first is not None
    assert first is second
