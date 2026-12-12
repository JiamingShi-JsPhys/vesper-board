"""登录成功后的落盘：可见登录和静默续期都必须更新单域会话文件。"""

from __future__ import annotations

import os
import time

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


# ---------------------------------------------------------------- 续期策略
class _ReloginDock:
    def __init__(self) -> None:
        self._relogin_block_until = 0.0
        self._last_relogin = 0.0
        self.calls: list[tuple[str, str, bool]] = []

    def _silent_relogin(self, mode: str = "canvas", reason: str = "",
                        visible: bool = False) -> None:
        self.calls.append((mode, reason, visible))


def test_auth_expired_opens_the_side_that_expired():
    """谁过期就开谁的登录窗：AMS 过期时必须走 AMS 入口。

    以前这里写死 `"canvas"`：Canvas 靠还有效的 cookie 自动通过，IAM 的 usk
    和 AMS 的 SESSION 都没刷新，五分钟后 worker 又报 AMS 失效——用户看到的
    就是「登录窗反复弹」。开 AMS 窗才会重新走一遍 IAM，把两张票一起换掉。
    """
    dock = _ReloginDock()
    main.Dock._on_auth_expired(dock, "ams")

    assert dock.calls == [("ams", "ams", True)]


def test_auth_expired_canvas_still_opens_canvas():
    dock = _ReloginDock()
    main.Dock._on_auth_expired(dock, "canvas")

    assert dock.calls == [("canvas", "canvas", True)]


def test_auth_expired_skips_while_failure_cooldown():
    dock = _ReloginDock()
    dock._relogin_block_until = time.time() + 60

    main.Dock._on_auth_expired(dock, "ams")

    assert dock.calls == []


def test_auth_expired_throttles_back_to_back_attempts():
    dock = _ReloginDock()
    dock._last_relogin = time.time()

    main.Dock._on_auth_expired(dock, "canvas")

    assert dock.calls == []


def test_successful_login_clears_failure_cooldown(monkeypatch):
    monkeypatch.setattr(main.session_store, "save_cookies", lambda cookies: None)
    monkeypatch.setattr(main.session_store, "save_ams_cookies", lambda cookies: None)

    dock = _Dock()
    dock._relogin_block_until = time.time() + 600
    main.Dock._on_login_payload(dock, "canvas", {"cookies": {"x": "1"}})

    assert dock._relogin_block_until == 0.0


def test_reqid_is_never_replayed():
    """IAM 的 REQID 是一次性的，回放旧值会让 authenticate 页面停在登录页。"""
    from wsdock.ui.login import _replay_allowed

    assert not _replay_allowed(".iam.westlake.edu.cn", "REQID")
    assert _replay_allowed(".iam.westlake.edu.cn", "usk")
    assert _replay_allowed("ams.westlake.edu.cn", "SESSION")


def test_login_profile_is_built_once(monkeypatch, tmp_path):
    """同名 QWebEngineProfile 建第二个，页面就永远白屏（拿不到网络栈）。

    所以登录窗必须共用同一个 profile 实例：这里把 profile 类换成替身，
    数一数同一个名字到底建了几次。
    """
    from pathlib import Path

    from wsdock.ui import login

    created: list[str] = []

    class _Signal:
        def connect(self, *_args, **_kwargs):
            pass

    class _Store:
        cookieAdded = _Signal()

    class _FakeProfile:
        downloadRequested = _Signal()

        class HttpCacheType:
            MemoryHttpCache = "memory"

        class PersistentCookiesPolicy:
            NoPersistentCookies = "none"

        def __init__(self, name: str) -> None:
            created.append(name)
            self.name = name
            self.storage = ""

        def setPersistentStoragePath(self, storage) -> None:
            self.storage = str(storage)

        def setHttpCacheType(self, _mode) -> None:
            pass

        def setPersistentCookiesPolicy(self, _policy) -> None:
            pass

        def cookieStore(self):
            return _Store()

    monkeypatch.setattr(login, "QWebEngineProfile", _FakeProfile)
    monkeypatch.setattr(login, "_PROFILES", {})

    first = login._profile_for("wsdock-login", Path(tmp_path))
    second = login._profile_for("wsdock-login", Path(tmp_path))

    assert first is second
    assert created == ["wsdock-login"]
