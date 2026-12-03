"""插件看到的宿主 API —— 刻意做小，只给几件受控的事。

插件能做的每一件对外动作都会在这里过一遍权限检查：

* `get()` 只允许 GET，域名必须在清单 `permissions.network` / `permissions.auth` 里；
  重定向逐跳检查、只允许同一主机，插件拿不到原始 `requests.Response`。
* `session_for()` 返回的是**受限客户端**（只有 `get`），不是 `requests.Session`：
  插件看不到 cookie，也没有 `post/put/delete` 可以绕过 ActionGate。
* `oidc_request()` 由宿主取令牌、加 Authorization、发请求，插件永远接触不到
  Access Token 或 `OidcAuth` 对象。
* `propose()` 是唯一的写入口，动作码必须在 `permissions.write` 里。

插件永远拿不到：vault 主密钥、原始令牌、原始会话、任意文件系统、任意 UI 控件。
inproc 插件本身仍与宿主同进程，这不是安全沙箱；只装可信插件。
"""

from __future__ import annotations

import json as _json
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests

from .actions import ActionGate, ActionRequest, ActionTicket
from .auth import AuthBroker, AuthError
from .manifest import PluginManifest
from .store import PluginStore

MAX_REDIRECTS = 4
MAX_BODY_CHARS = 2_000_000
REDIRECT_CODES = (301, 302, 303, 307, 308)


class PermissionDenied(PermissionError):
    """插件越界；消息会写进日志给用户看。"""


def host_allowed(host: str, patterns: tuple[str, ...]) -> bool:
    host = (host or "").lower().strip(".")
    for pattern in patterns:
        probe = pattern[5:] if pattern.startswith("oidc:") else pattern
        probe = probe.lower().strip(".")
        if probe and (host == probe or host.endswith("." + probe)):
            return True
    return False


@dataclass(frozen=True)
class PluginResponse:
    """给插件的响应快照：没有原始 socket、没有 cookie、没有请求头。"""

    status: int
    url: str
    text: str
    content_type: str = ""

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self) -> Any:
        return _json.loads(self.text)


def _snapshot(resp: requests.Response) -> PluginResponse:
    try:
        text = resp.text or ""
    except Exception:                       # 编码坏了也不能把异常抛给插件
        text = ""
    return PluginResponse(
        status=int(resp.status_code),
        url=str(getattr(resp, "url", "") or ""),
        text=text[:MAX_BODY_CHARS],
        content_type=str(resp.headers.get("Content-Type") or ""),
    )


def _checked_get(session: requests.Session, url: str, *,
                 params: dict | None, headers: dict | None, timeout: float,
                 allowed: tuple[str, ...]) -> requests.Response:
    """GET + 手动跟重定向：每一跳都重新校验 https / 域名，且只跟同主机。"""
    current, current_params = url, params
    for _ in range(MAX_REDIRECTS + 1):
        parsed = urlsplit(current)
        if parsed.scheme != "https":
            raise PermissionDenied("只允许 https：%s" % current)
        if not parsed.hostname:
            raise PermissionDenied("域名不合法：%s" % current)
        if not host_allowed(parsed.hostname, allowed):
            raise PermissionDenied("这个插件没有访问 %s 的权限" % parsed.hostname)
        resp = session.get(current, params=current_params, headers=headers,
                           timeout=timeout, allow_redirects=False)
        location = resp.headers.get("Location")
        if resp.status_code in REDIRECT_CODES and location:
            target = urljoin(current, location)
            target_host = (urlsplit(target).hostname or "").lower()
            if target_host != (parsed.hostname or "").lower():
                resp.close()
                raise PermissionDenied("重定向到其他域名已拒绝：%s" % target_host)
            resp.close()
            current, current_params = target, None
            continue
        return resp
    raise PermissionDenied("重定向次数过多")


class PluginSession:
    """已登录会话的受限包装：只有 `get()`。

    原始 `requests.Session` 放在名字改写过的属性里，不提供任何访问器；
    插件拿不到 cookie，也不能用 `post/put/delete` 绕过写操作门。
    """

    def __init__(self, allowed: tuple[str, ...], session: requests.Session,
                 base_url: str) -> None:
        self._allowed = tuple(allowed)
        self.__raw = session
        self._base = base_url

    def get(self, url_or_path: str, params: dict | None = None,
            headers: dict | None = None, timeout: float = 15) -> PluginResponse:
        url = (urljoin(self._base, url_or_path)
               if "://" not in str(url_or_path) else str(url_or_path))
        resp = _checked_get(self.__raw, url, params=params, headers=headers,
                            timeout=timeout, allowed=self._allowed)
        try:
            return _snapshot(resp)
        finally:
            resp.close()

    def close(self) -> None:
        try:
            self.__raw.close()
        except Exception:
            pass


class HostAPI:
    """传给单个插件的全部能力。"""

    def __init__(self, manifest: PluginManifest, broker: AuthBroker,
                 gate: ActionGate, store: PluginStore | None = None,
                 toast: Any = None) -> None:
        self.manifest = manifest
        self.broker = broker
        self.gate = gate
        self.store = store or PluginStore(manifest.id)
        self._toast = toast
        self.toasts: list[str] = []

    # ------------------------------------------------------------ 网络
    def allows_host(self, url_or_host: str) -> bool:
        host = urlsplit(url_or_host).hostname if "://" in url_or_host else url_or_host
        allowed = tuple(self.manifest.permissions.network) + tuple(self.manifest.permissions.auth)
        return host_allowed(host or "", allowed)

    def _require_https(self, url: str) -> None:
        parsed = urlsplit(url)
        if parsed.scheme != "https":
            raise PermissionDenied("只允许 https：%s" % url)
        if not parsed.hostname:
            raise PermissionDenied("域名不合法：%s" % url)

    def get(self, url: str, params: dict | None = None,
            headers: dict | None = None, timeout: float = 15) -> PluginResponse:
        """匿名 GET：域名必须在白名单里，重定向逐跳校验。"""
        self._require_https(url)
        if not self.allows_host(url):
            raise PermissionDenied("这个插件没有访问 %s 的权限" % urlsplit(url).hostname)
        allowed = (tuple(self.manifest.permissions.network)
                   + tuple(self.manifest.permissions.auth))
        session = requests.Session()
        session.trust_env = False                 # 不读代理环境变量
        try:
            resp = _checked_get(session, url, params=params, headers=headers,
                                timeout=timeout, allowed=allowed)
            try:
                return _snapshot(resp)
            finally:
                resp.close()
        finally:
            session.close()

    def session_for(self, url: str) -> PluginSession:
        """拿一份已登录会话的受限客户端（只对清单 auth 里声明过的域）。"""
        host = (urlsplit(url).hostname or "").lower()
        if not host_allowed(host, tuple(self.manifest.permissions.auth)):
            raise PermissionDenied("这个插件没有 %s 的认证权限" % host)
        try:
            raw = self.broker.session_for(url)
        except AuthError as exc:
            raise PermissionDenied(str(exc)) from exc
        return PluginSession(tuple(self.manifest.permissions.auth), raw, url)

    def oidc_request(self, name: str, path: str, method: str = "GET",
                     params: dict | None = None, json: Any = None,
                     timeout: float = 15) -> Any:
        """宿主代为请求 OIDC 后端；插件只拿响应，不接触任何令牌。"""
        if not host_allowed(name, tuple(self.manifest.permissions.auth)):
            raise PermissionDenied("这个插件没有声明 oidc:%s" % name)
        try:
            return self.broker.oidc_request(name, path, method=method,
                                            params=params, json=json,
                                            timeout=timeout)
        except AuthError as exc:
            raise PermissionDenied(str(exc)) from exc

    # ------------------------------------------------------------ 存储
    def store_get(self, key: str, default: Any = None) -> Any:
        return self.store.get(key, default)

    def store_set(self, key: str, value: Any, ttl: float | None = None) -> None:
        self.store.set(key, value, ttl)

    def store_delete(self, key: str) -> None:
        self.store.delete(key)

    # ------------------------------------------------------------ 写操作
    def propose(self, code: str, title: str, detail: str = "",
                run: Any = None, reversible: bool = True) -> ActionTicket:
        if code not in self.manifest.permissions.write:
            raise PermissionDenied("这个插件没有声明写动作 %s" % code)
        if run is None:
            raise ValueError("propose 需要执行回调")
        return self.gate.propose(ActionRequest(
            plugin_id=self.manifest.id, code=code, title=title,
            detail=detail, reversible=reversible, run=run))

    # ------------------------------------------------------------ 杂项
    def toast(self, text: str) -> None:
        self.toasts.append(text)
        if callable(self._toast):
            self._toast(text)

    def log(self, message: str) -> None:
        import logging

        logging.getLogger("wsdock.hub." + self.manifest.id).info("%s", message)
