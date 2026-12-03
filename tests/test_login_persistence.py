"""登录成功后的落盘：可见登录和静默续期都必须更新单域会话文件。"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import main


class _Worker:
    def __init__(self) -> None:
        self.kicked = 0

    def kick(self) -> None:
        self.kicked += 1


class _Dock:
    def __init__(self) -> None:
        self.worker = _Worker()
        self.refreshing: list[bool] = []

    def _set_login_refreshing(self, value: bool) -> None:
        self.refreshing.append(value)


def test_canvas_login_payload_updates_session_file(monkeypatch):
    saved: dict[str, dict] = {}
    monkeypatch.setattr(main.session_store, "save_cookies",
                        lambda cookies: saved.setdefault("canvas", cookies))
    monkeypatch.setattr(main.session_store, "save_ams_cookies",
                        lambda cookies: saved.setdefault("ams", cookies))

    dock = _Dock()
    main.Dock._on_login_payload(dock, "canvas", {"cookies": {"_normandy_session": "x"}})

    assert saved == {"canvas": {"_normandy_session": "x"}}
    assert dock.worker.kicked == 1
    assert dock.refreshing == [False]


def test_ams_login_payload_updates_ams_file(monkeypatch):
    saved: dict[str, dict] = {}
    monkeypatch.setattr(main.session_store, "save_cookies",
                        lambda cookies: saved.setdefault("canvas", cookies))
    monkeypatch.setattr(main.session_store, "save_ams_cookies",
                        lambda cookies: saved.setdefault("ams", cookies))

    dock = _Dock()
    main.Dock._on_login_payload(dock, "ams", {"cookies": {"SESSION": "y"}})

    assert saved == {"ams": {"SESSION": "y"}}
    assert dock.worker.kicked == 1


def test_empty_payload_still_clears_refreshing(monkeypatch):
    monkeypatch.setattr(main.session_store, "save_cookies", lambda cookies: None)
    monkeypatch.setattr(main.session_store, "save_ams_cookies", lambda cookies: None)

    dock = _Dock()
    main.Dock._on_login_payload(dock, "canvas", {})

    assert dock.worker.kicked == 1
    assert dock.refreshing == [False]
