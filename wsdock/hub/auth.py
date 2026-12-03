"""认证后端：宿主替插件拿会话，插件永远看不到密码、也拿不到能落盘的明文令牌。

两种后端：

* **校内 Cookie**（现在的 IAM SSO）：复用 `session_store` 里已加密的会话，
  按域名分发成一个只在内存里活的 `requests.Session`。
* **OIDC（Keycloak）**：给 BETA-SDC 这类统一认证平台用，Authorization Code + PKCE，
  令牌进加密存储、到期自动刷新；服务端授权检查走 client_credentials
  （凭据只从环境变量读，不进配置文件、不进日志）。
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import requests

from .. import session as session_store


class AuthError(RuntimeError):
    """认证失败；消息可以直接展示给用户。"""


_REDIRECT_CODES = (301, 302, 303, 307, 308)


def _reject_redirect(resp) -> None:
    if getattr(resp, "status_code", 0) in _REDIRECT_CODES:
        raise AuthError("认证服务返回重定向，已拒绝跟随")


# ------------------------------------------------------------------ Cookie
class CookieAuth:
    """把已登录的校内会话按域名分发给插件。"""

    def __init__(self, domains: tuple[str, ...]) -> None:
        self.domains = tuple(d.lower() for d in domains)

    def allows(self, host: str) -> bool:
        host = (host or "").lower()
        return any(host == d or host.endswith("." + d) for d in self.domains)

    def session(self) -> requests.Session:
        jar_map = session_store.load_cookie_map()
        session = requests.Session()
        session.trust_env = False
        for host, cookies in (jar_map or {}).items():
            if not self.allows(host):
                continue
            for name, value in (cookies or {}).items():
                if name and value is not None:
                    session.cookies.set(name, str(value), domain=host, path="/")
        if not session.cookies:
            # 老版本只存了 Canvas / AMS 两份；补上
            for cookie in (session_store.load_cookies(), session_store.load_ams_cookies()):
                for name, value in (cookie or {}).items():
                    if name and value is not None:
                        session.cookies.set(name, str(value), path="/")
        return session


# ------------------------------------------------------------------ OIDC
@dataclass
class OidcConfig:
    issuer: str                       # https://host/auth/realms/main
    client_id: str
    redirect_uri: str                 # 必须与 Keycloak 里登记的一致
    scopes: tuple[str, ...] = ("openid", "profile", "email")
    platform: str = ""                # 授权检查里的 platform-code


@dataclass
class OidcTokens:
    access_token: str
    refresh_token: str = ""
    expires_at: float = 0.0
    id_token: str = ""

    def expired(self, skew: float = 60.0) -> bool:
        return bool(self.expires_at) and time.time() + skew >= self.expires_at

    def as_dict(self) -> dict[str, Any]:
        return {"access_token": self.access_token, "refresh_token": self.refresh_token,
                "expires_at": self.expires_at, "id_token": self.id_token}


def pkce_pair() -> tuple[str, str]:
    """返回 (verifier, challenge)，S256。"""
    verifier = base64.urlsafe_b64encode(os.urandom(48)).rstrip(b"=").decode("ascii")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


class OidcAuth:
    """Keycloak 的 Authorization Code + PKCE 客户端。

    `store` 是一个带 get/set 的对象（通常是 PluginStore 的宿主级实例），
    令牌以加密形式落盘；没有 store 就只放内存。
    """

    def __init__(self, config: OidcConfig, store: Any = None,
                 http: Any = None, clock=time.time) -> None:
        self.config = config
        self.store = store
        self.http = http or requests
        self.clock = clock
        self._tokens: OidcTokens | None = None
        self._discovery: dict[str, Any] | None = None

    # ------------------------------------------------------------ 发现
    def _issuer_base(self) -> str:
        parsed = urlsplit(self.config.issuer)
        if parsed.scheme != "https" or not parsed.netloc:
            raise AuthError("OIDC issuer 必须是 https")
        return "%s://%s" % (parsed.scheme, parsed.netloc)

    def discovery(self) -> dict[str, Any]:
        if self._discovery is None:
            base = self._issuer_base()
            cached = self.store.get("oidc.discovery") if self.store else None
            if isinstance(cached, dict) and cached.get("exp", 0) > self.clock():
                self._discovery = cached.get("value") or {}
            else:
                url = base + "/.well-known/openid-configuration"
                try:
                    resp = self.http.get(url, timeout=15, allow_redirects=False)
                    _reject_redirect(resp)
                    resp.raise_for_status()
                    data = resp.json()
                except AuthError:
                    raise
                except Exception as exc:
                    raise AuthError("取 OIDC 配置失败：%s" % exc) from exc
                self._discovery = data
                if self.store:
                    self.store.set("oidc.discovery", {"value": data,
                                                      "exp": self.clock() + 3600})
        return self._discovery or {}

    def _endpoint(self, name: str) -> str:
        value = self.discovery().get(name)
        if not value:
            raise AuthError("OIDC 配置里没有 %s" % name)
        endpoint = urlsplit(str(value))
        issuer = urlsplit(self._issuer_base())
        if endpoint.scheme != "https" or endpoint.netloc != issuer.netloc:
            # discovery 文档是可以被替换的；不允许把令牌 POST 到别的域名。
            raise AuthError("OIDC endpoint 不在 issuer 同源下")
        return str(value)

    # ------------------------------------------------------------ 授权码
    def authorize_url(self, state: str | None = None) -> tuple[str, str, str]:
        """返回 (授权地址, state, verifier)。verifier 必须留在宿主内存里。"""
        state = state or secrets.token_urlsafe(16)
        verifier, challenge = pkce_pair()
        params = {
            "response_type": "code",
            "client_id": self.config.client_id,
            "redirect_uri": self.config.redirect_uri,
            "scope": " ".join(self.config.scopes),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        return self._endpoint("authorization_endpoint") + "?" + urlencode(params), state, verifier

    def exchange(self, code: str, verifier: str) -> OidcTokens:
        payload = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.config.redirect_uri,
            "client_id": self.config.client_id,
            "code_verifier": verifier,
        }
        return self._token_request(payload)

    def refresh(self) -> OidcTokens:
        current = self.tokens(allow_expired=True)
        if not current or not current.refresh_token:
            raise AuthError("没有可用的刷新令牌，请重新登录")
        return self._token_request({
            "grant_type": "refresh_token",
            "refresh_token": current.refresh_token,
            "client_id": self.config.client_id,
        })

    def _token_request(self, payload: dict[str, str]) -> OidcTokens:
        try:
            resp = self.http.post(self._endpoint("token_endpoint"), data=payload,
                                  timeout=20, allow_redirects=False)
            _reject_redirect(resp)
            if resp.status_code >= 400:
                raise AuthError("认证被拒绝（%s）" % resp.status_code)
            data = resp.json()
        except AuthError:
            raise
        except Exception as exc:
            raise AuthError("换取令牌失败：%s" % exc) from exc
        tokens = OidcTokens(
            access_token=str(data.get("access_token") or ""),
            refresh_token=str(data.get("refresh_token") or ""),
            expires_at=self.clock() + float(data.get("expires_in") or 0),
            id_token=str(data.get("id_token") or ""),
        )
        if not tokens.access_token:
            raise AuthError("认证服务没有返回 access_token")
        self._save(tokens)
        return tokens

    # ------------------------------------------------------------ 令牌
    def _save(self, tokens: OidcTokens) -> None:
        self._tokens = tokens
        if self.store:
            self.store.set("oidc.tokens", tokens.as_dict())

    def load(self) -> OidcTokens | None:
        if self._tokens is None and self.store:
            raw = self.store.get("oidc.tokens")
            if isinstance(raw, dict) and raw.get("access_token"):
                self._tokens = OidcTokens(**raw)
        return self._tokens

    def tokens(self, allow_expired: bool = False) -> OidcTokens | None:
        tokens = self.load()
        if tokens and tokens.expired() and not allow_expired:
            try:
                tokens = self.refresh()
            except AuthError:
                return None
        return tokens

    def access_token(self) -> str:
        tokens = self.tokens()
        if not tokens:
            raise AuthError("未登录或登录已过期")
        return tokens.access_token

    # ------------------------------------------------------------ 代插件请求
    def request(self, path: str, method: str = "GET", params: dict | None = None,
                json: Any = None, timeout: float = 20) -> Any:
        """宿主替插件发请求：令牌只在这里注入，插件拿不到任何令牌。

        只允许 issuer 同源下的 `/` 相对路径；不跟随重定向（避免跳到别处
        把 Authorization 带出去）；401 时清掉本地令牌。
        """
        method = (method or "GET").upper()
        if method not in ("GET", "POST"):
            raise AuthError("OIDC 只允许 GET / POST")
        if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
            raise AuthError("path 必须是以 / 开头的相对路径")
        issuer = urlsplit(self.config.issuer)
        url = "%s://%s%s" % (issuer.scheme or "https", issuer.netloc, path)
        headers = {"Authorization": "Bearer " + self.access_token()}
        try:
            if method == "GET":
                resp = self.http.get(url, params=params, headers=headers,
                                     timeout=timeout, allow_redirects=False)
            else:
                resp = self.http.post(url, params=params, json=json,
                                      headers=headers, timeout=timeout,
                                      allow_redirects=False)
        except AuthError:
            raise
        except Exception as exc:
            raise AuthError("OIDC 请求失败：%s" % exc) from exc

        if resp.status_code in (301, 302, 303, 307, 308):
            raise AuthError("OIDC 接口返回重定向，已拒绝跟随")
        if resp.status_code == 401:
            self._tokens = None
            if self.store:
                self.store.delete("oidc.tokens")
            raise AuthError("登录已过期")
        if resp.status_code >= 400:
            raise AuthError("OIDC 接口返回 %s" % resp.status_code)
        try:
            return resp.json()
        except ValueError as exc:
            raise AuthError("OIDC 接口返回的不是 JSON") from exc

    def logout(self) -> None:
        self._tokens = None
        if self.store:
            self.store.delete("oidc.tokens")

    # ------------------------------------------------------------ 用户与授权
    def _user_request(self, path: str) -> Any:
        # 统一认证平台的 /api/v1/me/* 与 issuer 同源
        base = self._issuer_base()
        target = base + path
        try:
            resp = self.http.get(target, timeout=20, allow_redirects=False, headers={
                "Authorization": "Bearer " + self.access_token(),
            })
            _reject_redirect(resp)
            if resp.status_code == 401:
                self._tokens = None
                raise AuthError("登录已过期")
            resp.raise_for_status()
            return resp.json()
        except AuthError:
            raise
        except Exception as exc:
            raise AuthError("读取账号信息失败：%s" % exc) from exc

    def profile(self) -> dict[str, Any]:
        return self._user_request("/api/v1/me/profile")

    def memberships(self) -> Any:
        return self._user_request("/api/v1/me/memberships")

    def check_permission(self, user_id: str, action: str,
                         resource: dict[str, str] | None = None) -> dict[str, Any]:
        """服务端授权检查。凭据只从环境变量读。"""
        client_id = os.environ.get("IAM_SERVICE_CLIENT_ID", "")
        client_secret = os.environ.get("IAM_SERVICE_CLIENT_SECRET", "")
        if not (client_id and client_secret):
            raise AuthError("未配置服务账号（IAM_SERVICE_CLIENT_ID / IAM_SERVICE_CLIENT_SECRET）")
        if not self.config.platform:
            raise AuthError("OIDC 配置里缺 platform 代码")
        try:
            token_resp = self.http.post(self._endpoint("token_endpoint"), data={
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": client_secret,
            }, timeout=20, allow_redirects=False)
            _reject_redirect(token_resp)
            token_resp.raise_for_status()
            service_token = token_resp.json().get("access_token", "")
        except AuthError:
            raise
        except Exception as exc:
            raise AuthError("取服务令牌失败：%s" % exc) from exc
        base = self._issuer_base()
        try:
            resp = self.http.post(base + "/api/v1/authorization/check", timeout=20, json={
                "user_id": user_id,
                "platform": self.config.platform,
                "resource": resource or {"type": "action", "id": action},
                "action": action,
            }, headers={"Authorization": "Bearer " + service_token},
                allow_redirects=False)
            _reject_redirect(resp)
            resp.raise_for_status()
            return resp.json()
        except AuthError:
            raise
        except Exception as exc:
            raise AuthError("授权检查失败：%s" % exc) from exc


# ------------------------------------------------------------------ Broker
class AuthBroker:
    """插件拿会话的唯一入口。"""

    def __init__(self, cookie: CookieAuth | None = None,
                 oidc: dict[str, OidcAuth] | None = None) -> None:
        self.cookie = cookie
        self.oidc = dict(oidc or {})

    def session_for(self, url: str) -> requests.Session:
        host = (urlsplit(url).hostname or "").lower()
        if self.cookie and self.cookie.allows(host):
            return self.cookie.session()
        raise AuthError("没有可用于 %s 的会话" % (host or url))

    def provider(self, name: str) -> OidcAuth:
        client = self.oidc.get(name)
        if client is None:
            raise AuthError("没有这个认证后端：%s" % name)
        return client

    def oidc_request(self, name: str, path: str, method: str = "GET",
                     params: dict | None = None, json: Any = None,
                     timeout: float = 20) -> Any:
        """插件只能走这条：宿主注入令牌、宿主发请求、插件只拿响应。"""
        return self.provider(name).request(
            path, method=method, params=params, json=json, timeout=timeout)
