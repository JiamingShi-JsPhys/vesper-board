"""Embedded login window: the school's SSO page runs in a real browser engine.

The password never touches our code — the user types it into the school's own
page, and all we keep is the resulting session cookies (Canvas and AMS both
authenticate with an HttpOnly session cookie), encrypted with DPAPI.
"""

from __future__ import annotations

import logging
import time
import weakref
from concurrent.futures import ThreadPoolExecutor

import requests
from PySide6.QtCore import QDateTime, QTimer, QUrl, Signal, Qt
from PySide6.QtGui import QFont
from PySide6.QtNetwork import QNetworkCookie
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from .. import paths
from .. import session as session_store
from ..i18n import t
from ..browser_cookies import read_cookies
from ..net import GuardedSession, in_domain, set_cookies
from . import theme

log = logging.getLogger("wsdock.perf")

CANVAS_START = "https://canvas.westlake.edu.cn/"
AMS_START = "https://ams.westlake.edu.cn/home/"

# 登录窗只允许在校内域名之间做主框架导航；弹窗、下载、http 一律拒绝。
LOGIN_DOMAINS = ("westlake.edu.cn",)

# IAM 每次登录握手都会重新发 REQID；把上一次的旧值回放进浏览器，会让
# authenticate 页面认为「请求对不上」，AMS 的静默续期就停在那里（日志里
# 两次「静默续期（ams）」都停在 idp/authCenter/authenticate）。这类一次性
# 握手 cookie 不回放，交给服务端重新发。
_SKIP_REPLAY = {("iam.westlake.edu.cn", "reqid")}

_LIVE_WINDOWS: "weakref.WeakSet[LoginWindow]" = weakref.WeakSet()


def _login_host_allowed(host: str) -> bool:
    host = (host or "").lower().strip(".")
    return any(host == d or host.endswith("." + d) for d in LOGIN_DOMAINS)


class _LoginPage(QWebEnginePage):
    """把登录窗的导航面收窄：学校域名、https、无弹窗、无下载。"""

    def __init__(self, profile, parent=None) -> None:
        super().__init__(profile, parent)
        self._recoveries = 0
        # 升级过的 http 目标：同一地址只升级一次，避免服务端反复下发 http 时死循环。
        self._upgraded: set[str] = set()

    def acceptNavigationRequest(self, url: QUrl, nav_type, is_main_frame):  # noqa: N802
        scheme = (url.scheme() or "").lower()
        if scheme == "about":
            # about:blank 是 SSO 页面常用的空 iframe；其余 about: 不放行。
            if (url.toString() or "").lower() in ("about:blank", "about:srcdoc"):
                return super().acceptNavigationRequest(url, nav_type, is_main_frame)
            log.warning("登录窗拒绝 about 导航：%s", url.toString())
            return False
        if scheme in ("data", "blob"):
            # data:/blob: 可以承载表单并往任意外部地址提交，登录窗不需要。
            log.warning("登录窗拒绝 %s 导航", scheme)
            return False
        if scheme == "http" and _login_host_allowed(url.host()):
            # AMS 的 CAS 回调落在 http://ams.westlake.edu.cn/home/（服务端在反向
            # 代理后面把 scheme 拼成了 http）。直接拒绝会让整个 AMS 登录链断在
            # 最后一步——「AMS 经常连不上」就是这么来的。这里把同一地址升到
            # https 再打开，query（ticket / state）原样保留，等于强制 HSTS。
            fixed = QUrl(url)
            fixed.setScheme("https")
            if fixed.port() == 80:
                fixed.setPort(-1)
            key = fixed.toString()
            if key not in self._upgraded:
                self._upgraded.add(key)
                log.info("登录窗把校内 http 跳转升级为 https：%s%s",
                         url.host(), url.path())
                QTimer.singleShot(0, lambda target=fixed: self.setUrl(target))
                return False
            log.warning("登录窗拒绝回落 http：%s%s", url.host(), url.path())
            return False
        if scheme != "https":
            # 只记协议、主机和路径：query 里可能带 ticket/state，不能进日志。
            log.warning("登录窗拒绝非 https 导航：%s://%s%s",
                        scheme or "(空)", url.host(), url.path())
            return False
        # 子框架同样限制在校内域：以前只查主框架，校外页面可以嵌一个
        # 伪装成 SSO 的 iframe，把用户输入引到别处。
        if not _login_host_allowed(url.host()):
            log.warning("登录窗拒绝跳转到校外域名：%s（main=%s）",
                        url.host(), is_main_frame)
            return False
        return super().acceptNavigationRequest(url, nav_type, is_main_frame)

    def createWindow(self, _window_type):  # noqa: N802
        """不弹新窗：需要跳转的链接让用户复制到系统浏览器。"""
        log.warning("登录窗拒绝新窗口")
        return None

    def certificateError(self, error) -> bool:  # noqa: N802
        log.warning("登录窗证书错误：%s", error.description())
        return False

    def renderProcessTerminated(self, status, exit_code):  # noqa: N802
        """渲染进程崩溃时自动重载一次，避免登录窗停在白屏。"""
        log.warning("登录页渲染进程退出：%s %s", status, exit_code)
        if self._recoveries >= 2:
            return
        self._recoveries += 1
        QTimer.singleShot(400, self.reload)


def _replay_allowed(record_domain: str, name: str) -> bool:
    """这条快照要不要回放进浏览器（一次性的握手 cookie 不回放）。"""
    key = (record_domain.lstrip(".").lower(), name.lower())
    return key not in _SKIP_REPLAY


# 一个进程里同名 profile 只能有一个：Chromium 把「名字 + 存储目录」当成一把
# 独占锁。再建一个同名的 QWebEngineProfile，第二个页面拿不到网络栈——URL 会
# 变，但 loadFinished 永远不来，界面上就是一片白（实测第二次点登录必白屏）。
_PROFILES: "dict[str, QWebEngineProfile]" = {}


def _deny_download(item) -> None:
    """登录窗不需要下载任何东西；拒绝掉，避免被页面诱导落盘。"""
    try:
        log.warning("登录窗拒绝下载：%s", item.url().host())
        item.cancel()
    except RuntimeError:
        pass


def _relay_cookie(profile, cookie) -> None:
    """profile 是共享的，cookie 要按 profile 分发给还活着的窗口。"""
    for window in list(_LIVE_WINDOWS):
        try:
            if window.profile is profile:
                window._on_cookie(cookie)
        except RuntimeError:                 # 窗口已经被 Qt 回收
            continue


def _profile_for(name: str, storage) -> QWebEngineProfile:
    profile = _PROFILES.get(name)
    if profile is not None:
        return profile
    profile = QWebEngineProfile(name)
    profile.setPersistentStoragePath(str(storage))
    # 页面缓存只放内存：磁盘上不留 Canvas / AMS 的页面内容
    profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.MemoryHttpCache)
    # 只放内存：Chromium 的 cookie 库是明文的，落盘等于把账号钥匙摊在磁盘上。
    # 登录时我们用 cookieAdded 实时抓下来，再经 DPAPI 存进 canvas/ams_session.bin。
    profile.setPersistentCookiesPolicy(
        QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies)
    profile.cookieStore().cookieAdded.connect(
        lambda cookie, p=profile: _relay_cookie(p, cookie))
    profile.downloadRequested.connect(_deny_download)
    _PROFILES[name] = profile
    return profile


def _retire_previous() -> None:
    """同一时刻只留一个登录窗：旧窗还在跑同一个 SSO 流程，会和新窗抢会话。"""
    for window in list(_LIVE_WINDOWS):
        try:
            window.reject()
        except RuntimeError:
            continue


def clear_web_sessions() -> None:
    """登出时清掉登录用的 profile 里的 cookie 与页面缓存。"""
    for profile in list(_PROFILES.values()):
        try:
            profile.cookieStore().deleteAllCookies()
            profile.clearHttpCache()
        except RuntimeError:                 # 已经被 Qt 回收
            continue


def _log(message: str) -> None:
    """Diagnostics for the login flow — counts and hosts only, never values."""
    from .. import vault

    vault.append_log("[login] " + message)
def _as_text(value) -> str:
    if isinstance(value, str):
        return value
    try:
        return bytes(value).decode("utf-8", "ignore")
    except Exception:
        return str(value)


def _same_site_name(policy) -> str | None:
    name = getattr(policy, "name", "")
    return {"None_": "None", "Lax": "Lax", "Strict": "Strict"}.get(name)


def _same_site_policy(text):
    from PySide6.QtNetwork import QNetworkCookie

    table = {
        "none": getattr(QNetworkCookie.SameSite, "None_", None),
        "lax": QNetworkCookie.SameSite.Lax,
        "strict": QNetworkCookie.SameSite.Strict,
    }
    return table.get(str(text or "").lower()) or QNetworkCookie.SameSite.Default


def _cookie_record(host: str, cookie) -> dict:
    """把 QNetworkCookie 的完整属性留下来，回放时才能重建同一个 cookie。"""
    try:
        expiration = cookie.expirationDate()
        expires = (None if cookie.isSessionCookie() or not expiration.isValid()
                   else int(expiration.toSecsSinceEpoch()))
    except Exception:
        expires = None
    try:
        http_only = bool(cookie.isHttpOnly())
    except Exception:
        http_only = False
    return {
        "name": _as_text(cookie.name()),
        "value": _as_text(cookie.value()),
        "domain": _as_text(cookie.domain()) or host,
        "path": _as_text(cookie.path()) or "/",
        "secure": bool(cookie.isSecure()),
        "http_only": http_only,
        "same_site": _same_site_name(cookie.sameSitePolicy()),
        "expires": expires,
    }


class LoginWindow(QDialog):
    """mode 'canvas' or 'ams' — both end with a cookie jar in `payload`."""

    succeeded = Signal(str, object)    # mode, {"cookies": {...}}
    cancelled = Signal(str)
    # 每走一步（URL 变化 / 页面加载完）发一次：静默续期用它判断
    # 「还在跳转」还是「停在登录页不动了」，而不是一刀切几秒后掐掉。
    progress = Signal()
    # Canvas 续上了、AMS 那一段却超时：调用方要提示用户重新登录。
    incomplete = Signal()

    def __init__(self, mode: str, parent=None, seed: bool = True):
        _t0 = time.perf_counter()
        super().__init__(parent)
        self.mode = mode
        self._done = False
        self._last_url = ""
        self._last_verify = 0.0
        self._phase = mode
        self._ams_pass = False
        self._canvas_cookies: dict[str, str] = {}
        self._seen: set[tuple[str, str]] = set()
        self._last_seen: frozenset = frozenset()
        self._ams_cookies: dict[str, str] = {}
        self._all_cookies: dict[str, dict[str, str]] = {}
        self._all_records: dict[str, list[dict]] = {}
        # 会话校验曾经在 UI 线程里同步跑（timeout=6），登录期间每 4 秒卡一次。
        # 现在丢给后台线程，QTimer 只负责轮询结果。
        self._verify_pool = ThreadPoolExecutor(max_workers=1,
                                               thread_name_prefix="login-verify")
        self._verify_future = None
        self._verify_cookies: dict[str, str] = {}
        self._verify_timer = QTimer(self)
        self._verify_timer.setSingleShot(True)
        self._verify_timer.timeout.connect(self._poll_verify)

        self.setWindowTitle("登录 Canvas · Vesper Board" if mode == "canvas"
                            else "登录 AMS · Vesper Board")
        # 先把上一扇登录窗关掉再建 profile：两个窗跑同一条 SSO 链只会互相抢
        # 会话，而且旧窗里的 profile 一旦还活着，同名的新 profile 就建不出来。
        _retire_previous()
        _LIVE_WINDOWS.add(self)
        # 悬浮球和面板都是置顶窗口；登录窗如果只是普通对话框，会被压在它们下面，
        # 学校的输入框正好被挡住。让它自己也置顶，并在 showEvent 里提到最前。
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.resize(1020, 780)
        self.setStyleSheet("QDialog { background: __CARD__; }")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QWidget()
        header.setFixedHeight(54)
        header.setStyleSheet("background: __CARD__; border-bottom: 1px solid __INK14__;")
        head_row = QHBoxLayout(header)
        head_row.setContentsMargins(18, 0, 14, 0)
        title = QLabel("用学校统一身份认证登录"
                       + ("（Canvas）" if mode == "canvas" else "（AMS 课表）"))
        title.setFont(theme.font(10, QFont.Weight.DemiBold))
        title.setStyleSheet("color: __TEXT__;")
        head_row.addWidget(title, 1)
        close_btn = QPushButton("取消")
        close_btn.setFont(theme.font(8))
        close_btn.setFixedHeight(26)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(
            "QPushButton { color: __TEXT__; background: __INK10__;"
            " border: 1px solid __INK24__; border-radius: 13px; padding: 0 14px; }"
            "QPushButton:hover { background: __INK18__; }"
        )
        close_btn.clicked.connect(self.reject)
        head_row.addWidget(close_btn)
        root.addWidget(header)

        if seed:
            # 种子窗用 web-profile 根目录，和历史目录保持一致
            self.profile = _profile_for("wsdock-login", paths.web_profile_dir())
        else:
            # 「一次性」窗（自检 / 静默续期）放独立子目录：天然没有旧 cookie，
            # 也不会把上一轮的登录状态带回来。
            name = "wsdock-login-active"
            self.profile = _profile_for(
                name, paths.web_profile_dir() / name)
        self._cookie_store = self.profile.cookieStore()
        if seed:
            self._seed_cookies()

        self.page = _LoginPage(self.profile, self)
        self.view = QWebEngineView(self)
        self.view.setPage(self.page)
        root.addWidget(self.view, 1)

        footer = QWidget()
        footer.setFixedHeight(40)
        footer.setStyleSheet("background: __CARD__; border-top: 1px solid __INK14__;")
        foot_row = QHBoxLayout(footer)
        foot_row.setContentsMargins(18, 0, 14, 0)
        self.status = QLabel(
            "等待登录…密码不会离开这个窗口；如果登录页有「记住我」，"
            "勾选它可以延长免登录时间。")
        self.status.setFont(theme.font(7.5))
        self.status.setStyleSheet("color: __MUTED__;")
        foot_row.addWidget(self.status, 1)
        manual = QPushButton("我已完成登录")
        manual.setFont(theme.font(8))
        manual.setFixedHeight(24)
        manual.clicked.connect(self._check)
        manual.setStyleSheet(
            "QPushButton { color: white; background: __ACCENT__;"
            " border: none; border-radius: 12px; padding: 0 14px; }"
            "QPushButton:hover { background: %s; }" % theme.accent_hover()
        )
        foot_row.addWidget(manual)
        root.addWidget(footer)

        self.view.loadFinished.connect(self._on_loaded)
        self.view.urlChanged.connect(self._on_url_changed)
        self._timer = QTimer(self)
        self._timer.setInterval(1200)
        self._timer.timeout.connect(self._check)
        self._timer.start()

        # 白屏兜底：正常 0.5～2 秒就 loadFinished，十几秒还没动静说明渲染或
        # 网络栈没起来。与其让用户盯着一片白，不如自己重载一次。
        self._loaded_once = False
        self._stall_retries = 0
        self._watchdog = QTimer(self)
        self._watchdog.setSingleShot(True)
        self._watchdog.timeout.connect(self._on_load_stalled)
        self._watchdog.start(12000)

        QTimer.singleShot(800, self._cookie_store.loadAllCookies)
        log.info("登录窗构建 %.0f ms", (time.perf_counter() - _t0) * 1000)
        self._t_open = time.perf_counter()
        # 关键：导航放进事件循环。否则 SSO 还在时会在构造函数里同步登录完成，
        # 此时调用方还没来得及 connect，成功的信号就丢了。
        start_url = CANVAS_START if mode == "canvas" else AMS_START
        # 清 cookie 是异步的，给它一点时间再导航
        QTimer.singleShot(0, lambda: self.view.setUrl(QUrl(start_url)))

    # ------------------------------------------------------------------ state
    def showEvent(self, event) -> None:
        super().showEvent(event)
        # 静默续期用的是 WA_DontShowOnScreen 的隐藏窗，不能抢焦点
        if self.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
            return
        self.raise_()
        self.activateWindow()

    def _seed_cookies(self) -> None:
        """内存 profile 没有磁盘 cookie，静默续期会变成要求重新登录。

        这里把 DPAPI 里存着的会话注入进去：页面带着有效 cookie 打开，
        多数情况下直接就是已登录状态，用户不用再输密码。
        """
        maps = session_store.load_cookie_records()
        if not maps:                       # 老版本只有单域的两份
            legacy = {
                "canvas.westlake.edu.cn": session_store.load_cookies(),
                "ams.westlake.edu.cn": session_store.load_ams_cookies(),
            }
            maps = {
                host: [{"name": name, "value": value, "domain": host,
                        "path": "/", "secure": True, "http_only": False,
                        "same_site": None, "expires": None}
                       for name, value in jar.items()]
                for host, jar in legacy.items() if jar
            }
        for host, records in maps.items():
            # 只回放校内域：存过的 map 可能是被旧版本（或伪造页面）写坏的
            if not in_domain(str(host), "westlake.edu.cn"):
                continue
            for record in records or []:
                name = str(record.get("name") or "")
                value = str(record.get("value") or "")
                if not name or value == "":
                    continue
                record_domain = str(record.get("domain") or host)
                if not in_domain(record_domain, "westlake.edu.cn"):
                    continue          # 快照被改坏时也别往浏览器里塞外域 cookie
                if not _replay_allowed(record_domain, name):
                    continue          # 一次性的 IAM 握手 cookie，回放旧的只会帮倒忙
                cookie = QNetworkCookie(name.encode("utf-8"), value.encode("utf-8"))
                cookie.setDomain(record_domain)
                cookie.setPath(str(record.get("path") or "/"))
                cookie.setSecure(bool(record.get("secure", True)))
                try:
                    cookie.setHttpOnly(bool(record.get("http_only", False)))
                except Exception:
                    pass
                same_site = record.get("same_site")
                if same_site:
                    try:
                        cookie.setSameSitePolicy(_same_site_policy(same_site))
                    except Exception:
                        pass
                expires = record.get("expires")
                if isinstance(expires, (int, float)) and expires:
                    try:
                        cookie.setExpirationDate(
                            QDateTime.fromSecsSinceEpoch(int(expires)))
                    except Exception:
                        pass
                self._cookie_store.setCookie(cookie)

    def _on_cookie(self, cookie) -> None:
        domain = _as_text(cookie.domain()).lstrip(".").lower()
        name = _as_text(cookie.name())
        self._seen.add((domain, name))
        value = _as_text(cookie.value())
        if in_domain(domain, "canvas.westlake.edu.cn"):
            self._canvas_cookies[name] = value
        elif in_domain(domain, "ams.westlake.edu.cn"):
            self._ams_cookies[name] = value
        if in_domain(domain, "westlake.edu.cn"):
            self._all_cookies.setdefault(domain, {})[name] = value
            self._remember_cookie(domain, cookie)

    def _remember_cookie(self, host: str, cookie) -> None:
        """同名同路径只留最新一条，属性一起留下。"""
        record = _cookie_record(host, cookie)
        if not record["name"]:
            return
        bucket = self._all_records.setdefault(host, [])
        for index, old in enumerate(bucket):
            if old.get("name") == record["name"] and \
                    (old.get("path") or "/") == record["path"]:
                bucket[index] = record
                return
        bucket.append(record)

    def _on_url_changed(self, _url) -> None:
        self.progress.emit()
        self._check()

    def _on_loaded(self, ok: bool) -> None:
        self._loaded_once = True
        self._watchdog.stop()
        log.info("登录页加载完成 %.0f ms（ok=%s）",
                 (time.perf_counter() - getattr(self, "_t_open", time.perf_counter())) * 1000, ok)
        self.progress.emit()
        self._check()

    def _on_load_stalled(self) -> None:
        """十几秒都没有 loadFinished：页面停在白屏。重载一次，再不行就直说。"""
        if self._done or self._loaded_once:
            return
        if self._stall_retries < 1:
            self._stall_retries += 1
            log.warning("登录页 12 秒没有加载完成，重新加载一次")
            current = self.view.url()
            if current.isValid() and not current.isEmpty():
                self.view.reload()
            else:
                self.view.setUrl(
                    QUrl(CANVAS_START if self.mode == "canvas" else AMS_START))
            self._watchdog.start(15000)
            return
        log.warning("登录页重载后仍然没有加载完成，提示用户重试")
        self.status.setText("登录页没能加载出来，请关闭本窗口再试一次。")

    def _check(self) -> None:
        try:
            self._check_inner()
        except Exception as exc:  # never let a widget callback die silently
            _log(f"检查异常: {type(exc).__name__}: {exc}")

    def _check_inner(self) -> None:
        if self._done:
            return
        url = self.view.url()
        if url.toString() != self._last_url:
            self._last_url = url.toString()
            _log(f"{self.mode} 页面: {url.host()}{url.path()}")
        if self._phase == "canvas":
            self._check_canvas(url)
        else:
            self._check_ams(url)

    # ----------------------------------------------------------------- canvas
    def _check_canvas(self, url: QUrl) -> None:
        if not in_domain(url.host(), "canvas.westlake.edu.cn"):
            return
        if "login" in url.path():
            return
        self._cookie_store.loadAllCookies()
        found = {**read_cookies("canvas.westlake.edu.cn"), **self._canvas_cookies}
        if not any("session" in k.lower() for k in found):
            self.status.setText("还在等待 Canvas 登录完成…")
            return
        self._throttled(lambda: self._verify_canvas(found))

    def _verify_canvas(self, cookies: dict[str, str]) -> None:
        self._start_verify("canvas", cookies)

    def _start_verify(self, mode: str, cookies: dict[str, str]) -> None:
        if self._verify_future is not None and not self._verify_future.done():
            return
        self._verify_cookies = dict(cookies)
        try:
            self._verify_future = self._verify_pool.submit(
                _verify_sync, mode, dict(cookies))
        except RuntimeError:              # 窗口已经关掉、线程池已 shutdown
            return
        self._verify_timer.start(200)

    def _poll_verify(self) -> None:
        future = self._verify_future
        if future is None or self._done:
            return
        if not future.done():
            self._verify_timer.start(200)
            return
        self._verify_future = None
        try:
            mode, ok, _name = future.result()
        except Exception as exc:          # 后台线程里的意外只记日志，不碰界面
            _log(f"会话校验异常: {type(exc).__name__}: {exc}")
            return
        self._on_verify_done(mode, ok)

    def _on_verify_done(self, mode: str, ok: bool) -> None:
        cookies = self._verify_cookies
        if mode == "canvas":
            _log(f"canvas 验证: {len(cookies)} 个 cookie, 结果 {ok}")
            if not ok:
                self.status.setText("会话已拿到但尚未登录成功，请在这个窗口里完成登录…")
                return
            self._finish("canvas", {"cookies": cookies},
                         f"canvas 登录成功，保存 {len(cookies)} 个 cookie")
        else:
            _log(f"ams 验证: {len(cookies)} 个 cookie, 身份已识别={ok}")
            if not ok:
                self.status.setText("已到 AMS，但会话还没生效，完成登录后会自动继续…")
                return
            self._finish("ams", {"cookies": cookies},
                         f"ams 登录成功，保存 {len(cookies)} 个 cookie")

    @staticmethod
    def _canvas_session_works(cookies: dict[str, str]) -> bool:
        base = "https://canvas.westlake.edu.cn"
        # 用 GuardedSession + 绑定域名的 cookie：裸 requests.get(cookies=dict)
        # 造出的是无域名 cookie，跟随重定向时会被发到链上的任意主机。
        session = GuardedSession()
        session.headers.update({
            "Accept": "application/json",
            "User-Agent": "VesperBoard/1.0",
        })
        set_cookies(session.cookies, base, cookies)
        try:
            resp = session.get(base + "/api/v1/users/self", timeout=6,
                               allow_redirects=False)
            return resp.status_code == 200 and bool(resp.json().get("id"))
        except (requests.RequestException, ValueError):
            return False
        finally:
            session.close()

    # -------------------------------------------------------------------- ams
    def _check_ams(self, url: QUrl) -> None:
        if not in_domain(url.host(), "ams.westlake.edu.cn"):
            return
        if not url.path().startswith("/home"):
            return
        self._cookie_store.loadAllCookies()
        found = {**read_cookies("ams.westlake.edu.cn"), **self._ams_cookies}
        if not found.get("SESSION"):
            self.status.setText("还在等待 AMS 登录完成…")
            return
        self._throttled(lambda: self._verify_ams(found))

    def _verify_ams(self, cookies: dict[str, str]) -> None:
        self._start_verify("ams", cookies)

    @staticmethod
    def _ams_person_name(cookies: dict[str, str]) -> str:
        base = "https://ams.westlake.edu.cn"
        session = GuardedSession()
        session.headers.update({
            "Accept": "application/json",
            "User-Agent": "VesperBoard/1.0",
        })
        set_cookies(session.cookies, base, cookies)
        try:
            resp = session.get(
                base + "/portal-service/api/v1/home/index",
                params={"identity": "STUDENT"}, timeout=6, allow_redirects=False,
            )
            data = resp.json()
            if isinstance(data, dict) and data.get("code") == 0:
                return str((data.get("data") or {}).get("personName") or "")
        except (requests.RequestException, ValueError):
            pass
        finally:
            session.close()
        return ""

    # ---------------------------------------------------------------- helpers
    def _throttled(self, action) -> None:
        if time.monotonic() - self._last_verify < 4:
            return
        self._last_verify = time.monotonic()
        action()

    def _finish(self, mode: str, payload: dict, message: str) -> None:
        _log(message)
        if self._all_records:
            session_store.save_cookie_map(self._all_records)
        elif self._all_cookies:
            session_store.save_cookie_map(self._all_cookies)
        self.succeeded.emit(mode, payload)

        # 同一个统一身份认证账号：Canvas 登进去之后顺手把 AMS 也带上
        if mode == "canvas" and not self._ams_pass:
            self._ams_pass = True
            self._phase = "ams"
            self._last_verify = 0.0
            self.status.setText(t("login.next_ams"))
            self._cookie_store.loadAllCookies()
            self.view.setUrl(QUrl(AMS_START))
            # AMS 的 SSO 链（AMS → CAS → 认证中心 → 回 AMS）比 Canvas 长得多，
            # 实测加载能到 40 秒；10 秒会把「还在跳转」误判成「复用失败」。
            # 校验成功会立刻结束，这个只是兜底上限。
            QTimer.singleShot(60000, self._finish_ams_pass)
            return

        self._done = True
        self._timer.stop()
        self._stop_verify()
        self.accept()

    def _stop_verify(self) -> None:
        self._verify_timer.stop()
        self._verify_future = None
        try:
            self._verify_pool.shutdown(wait=False)
        except RuntimeError:
            pass

    def _finish_ams_pass(self) -> None:
        """AMS 这一段最多等 60 秒；没等到就保留 Canvas 的结果。"""
        if self._done:
            return
        _log("ams 复用登录超时，先只保存 Canvas")
        self.incomplete.emit()
        self._done = True
        self._timer.stop()
        self._stop_verify()
        self.accept()

    def reject(self) -> None:
        if not self._done:
            self.cancelled.emit(self.mode)
        self._done = True
        self._timer.stop()
        self._stop_verify()
        super().reject()


def _verify_sync(mode: str, cookies: dict[str, str]):
    """后台线程里跑的会话校验；绝不碰任何 QWidget。"""
    if mode == "canvas":
        return mode, LoginWindow._canvas_session_works(cookies), ""
    name = LoginWindow._ams_person_name(cookies)
    return mode, bool(name), name
