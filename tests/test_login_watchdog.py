"""登录窗「白屏自愈」的回归测试。

真实白屏要起 QWebEngine 才复现得出来，这里只测判定与动作：超时就重载一次，
重载后还超时就明说加载失败。用假 self 调未绑定方法，不建窗口、不联网。
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QUrl

from wsdock.ui import login

HINT = "登录页没能加载出来，请关闭本窗口再试一次。"


class _View:
    def __init__(self, url: str) -> None:
        self._url = QUrl(url)
        self.reloads = 0
        self.navigations: list[str] = []

    def url(self) -> QUrl:
        return self._url

    def reload(self) -> None:
        self.reloads += 1

    def setUrl(self, target) -> None:            # noqa: N802 - Qt 命名
        self.navigations.append(target.toString())


class _Status:
    def __init__(self) -> None:
        self.texts: list[str] = []

    def setText(self, text: str) -> None:        # noqa: N802 - Qt 命名
        self.texts.append(text)


class _Watchdog:
    def __init__(self) -> None:
        self.starts: list[int] = []

    def start(self, interval: int) -> None:
        self.starts.append(interval)


class _Window:
    """只带 _on_load_stalled 用到的那几个属性。"""

    def __init__(self, url: str = "https://canvas.westlake.edu.cn/") -> None:
        self.mode = "canvas"
        self._done = False
        self._loaded_once = False
        self._stall_retries = 0
        self.view = _View(url)
        self.status = _Status()
        self._watchdog = _Watchdog()

    def stall(self) -> None:
        login.LoginWindow._on_load_stalled(self)


def test_first_stall_reloads_the_same_page():
    window = _Window()

    window.stall()

    assert window.view.reloads == 1
    assert window.view.navigations == []          # 站内跳转中不能退回起点
    assert window._stall_retries == 1
    assert window._watchdog.starts == [15000]
    assert window.status.texts == []              # 还有一次机会，先不惊动用户


def test_second_stall_tells_the_user_instead_of_looping():
    window = _Window()

    window.stall()
    window.stall()

    assert window.view.reloads == 1               # 只重载一次，不无限刷
    assert window.status.texts == [HINT]


def test_stall_before_any_url_starts_from_the_entry_page():
    window = _Window(url="")

    window.stall()

    assert window.view.reloads == 0
    assert window.view.navigations == [login.CANVAS_START]


def test_loaded_page_is_left_alone():
    window = _Window()
    window._loaded_once = True

    window.stall()

    assert window.view.reloads == 0
    assert window._watchdog.starts == []
    assert window.status.texts == []


def test_finished_window_is_left_alone():
    window = _Window()
    window._done = True

    window.stall()

    assert window.view.reloads == 0
    assert window.status.texts == []


def test_hint_has_an_english_translation():
    from wsdock.ui.localize import _MORE

    assert _MORE.get(HINT), "状态栏中文提示必须有英文对照"
