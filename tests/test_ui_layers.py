"""悬浮球与附属气泡的窗口层级。

球可以切「置顶 / 普通 / 贴桌面」；气泡、悬停条、toast 必须跟着走，
不能球已经在普通层、气泡还带着 HWND_TOPMOST 压住用户正在用的窗口。
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

import main


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class _Settings:
    def __init__(self) -> None:
        self.window_level = "top"
        self.saved = 0

    def save(self) -> None:
        self.saved += 1


class _Popup:
    def __init__(self) -> None:
        self.level = None

    def set_ball_level(self, level: str) -> None:
        self.level = level


class _Dock:
    def __init__(self) -> None:
        self.settings = _Settings()
        self.ball = object()
        self.tip = _Popup()
        self.toast = _Popup()
        self.bubble = _Popup()

    @staticmethod
    def _set_native_level(widget, level: str) -> None:
        pass


def test_apply_level_propagates_to_every_popup():
    dock = _Dock()
    main.Dock._apply_level(dock, "normal", persist=False)

    assert dock.settings.window_level == "normal"
    assert (dock.tip.level, dock.toast.level, dock.bubble.level) == ("normal",) * 3


def test_invalid_level_falls_back_to_top():
    dock = _Dock()
    main.Dock._apply_level(dock, "somewhere", persist=False)

    assert dock.settings.window_level == "top"
    assert dock.bubble.level == "top"


def test_desktop_level_marks_popups(app):
    toast = main.Toast()
    toast.set_ball_level("desktop")

    assert toast._ball_level == "desktop"
    assert not toast.isVisible()


def test_desktop_popup_never_shows(app, monkeypatch):
    toast = main.Toast()
    calls = []
    monkeypatch.setattr(main, "set_native_level", lambda w, l: calls.append(l))
    monkeypatch.setattr(toast, "show", lambda: calls.append("show"))

    toast.set_ball_level("desktop")
    toast.present()

    assert "show" not in calls


def test_normal_popup_goes_above_the_ball(app, monkeypatch):
    toast = main.Toast()
    anchor = main.Toast()          # 只当作一个带 HWND 的邻居
    calls = []
    monkeypatch.setattr(main, "set_native_level", lambda w, l: calls.append(("level", l)))
    monkeypatch.setattr(main, "place_above", lambda w, a: calls.append(("above", a is anchor)))
    toast.set_anchor(anchor)
    toast.set_ball_level("normal")

    toast.present()

    assert ("level", "normal") in calls
    assert ("above", True) in calls
