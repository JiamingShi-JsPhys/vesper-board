"""请求层：cookie 去重与域名绑定，以及「无凭据」的文件传输通道。

这里有三条必须守住的规则：

1. **cookie 必须带域名。** ``jar.update({name: value})`` 造出来的是 domain 为空的
   cookie，``http.cookiejar`` 会把它发给*任何*主机——请求一旦落到第三方域名，
   登录态就跟着出去了。所有注入都走 :func:`set_cookies`；发请求前
   ``_dedupe`` 还会把漏网的、没有域名的 cookie 直接丢掉。
2. **传输不带身份。** Canvas 的上传地址常常是对象存储的另一个域名（S3 等），
   那里只需要 URL 里自带的签名；绝不能附带 Bearer token 或会话 cookie。
   这类请求走 :class:`TransferSession`。
3. **跨域请求要走无凭据通道。** 判断用 :func:`same_origin`，按 scheme + 主机 +
   端口比较，不做后缀匹配。
"""

from __future__ import annotations

import ipaddress
import socket
import threading
from urllib.parse import urlsplit

import requests
from urllib3.exceptions import LocationParseError
from urllib3.util import parse_url

_DEDUPE_LOCK = threading.RLock()


# --------------------------------------------------------------- 地址安全
class UnsafeAddress(ValueError):
    """主机解析到的地址不允许访问：解析失败、没有记录，或落在私网/保留段。

    ``reason`` 与 ``host`` 分开存，是为了让各调用方拼自己那套文案
    （Canvas 说「下载地址…」，插件 API 说「拒绝访问…」），而不是在底层把
    一句话写死，套到哪儿都不合适。
    """

    def __init__(self, host: str, reason: str) -> None:
        super().__init__("%s：%s" % (reason, host))
        self.host = host
        self.reason = reason


def public_ip(value: str) -> bool:
    """地址是否属于公网单播（拒绝回环/私网/链路本地/保留/组播/未指定）。"""
    try:
        # 带 zone id 的链路本地地址（fe80::1%eth0）先剥掉后缀再判断。
        ip = ipaddress.ip_address(str(value).split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped       # ::ffff:127.0.0.1 也要按 IPv4 判断
    return not (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_multicast or ip.is_reserved or ip.is_unspecified)


def resolve_public(host: str, port: int = 443) -> tuple[str, ...]:
    """解析主机并要求**所有** A/AAAA 记录都是公网地址。

    这挡的是「把一个域名指到内网」的客户端 SSRF：只校验白名单里的域名是不够
    的——攻击者可以把自己的域名解析到 192.168.1.1 或 ::1，让宿主替它探内网。

    返回已校验的地址元组。仍然存在 DNS rebinding 的时间窗（校验与连接各解析
    一次）；要彻底消除，得把连接固定到已校验的 IP 上并自己做 TLS SNI——那属于
    独立进程下载器的范围。这里先挡住所有静态指向。
    """
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UnsafeAddress(host, "无法解析") from exc
    if not infos:
        raise UnsafeAddress(host, "没有可用 IP")
    addresses = []
    for info in infos:
        address = str(info[4][0])
        if not public_ip(address):
            raise UnsafeAddress(host, "指向非公网地址，已拒绝")
        addresses.append(address)
    return tuple(addresses)


def require_public_host(host: str, port: int = 443) -> None:
    """``host`` 是域名就先解析、是 IP 字面量就直接判；不安全则抛 UnsafeAddress。"""
    try:
        ipaddress.ip_address((host or "").split("%", 1)[0])
    except ValueError:
        resolve_public(host, port)
        return
    if not public_ip(host):
        raise UnsafeAddress(host, "指向非公网地址，已拒绝")


def origin(url: str) -> tuple[str, str, int | None]:
    """(scheme, host, port)；缺省端口按 scheme 补上。

    **必须用 urllib3 的解析器**：``urlsplit()`` 和 requests 实际使用的解析器
    对反斜杠的处理不同。``https://evil.example\\@canvas.edu/x`` 在 urlsplit
    里 host 是 ``canvas.edu``（反斜杠被当成 userinfo 的一部分），requests 却
    连到 ``evil.example``——同源判断若用 urlsplit，带凭据的请求就会发错主机。

    解析失败（端口畸形、IPv6 括号不闭合等）返回空主机；调用方按「不同来源」
    fail-closed 处理，而不是让 ValueError 冒到刷新流程里。
    """
    try:
        parts = parse_url(url)
    except (LocationParseError, ValueError):
        try:
            scheme = (urlsplit(url).scheme or "").lower()
        except ValueError:
            scheme = ""
        return scheme, "", None
    scheme = (parts.scheme or "").lower()
    host = (parts.host or "").lower()
    # Canvas 地址从不带 userinfo；带 userinfo 的 URL 在不同解析器之间最容易
    # 出现「host 看起来是 A、实际连的是 B」，直接判为不同来源。
    if parts.auth is not None:
        return scheme, "", None
    port = parts.port
    if port is None:
        port = 443 if scheme == "https" else 80 if scheme == "http" else None
    return scheme, host, port


def same_origin(left: str, right: str) -> bool:
    """两个 URL 是否同一个来源（同 scheme、同主机、同端口）。"""
    return origin(left) == origin(right)


def in_domain(domain: str, base: str) -> bool:
    """``domain`` 是否就是 ``base`` 或它的子域。

    必须是后缀匹配，不能用 ``"x" in domain``——那样
    ``westlake.edu.cn.evil.com`` 也会被判成校内域。
    """
    d = (domain or "").strip().lstrip(".").lower()
    b = (base or "").strip().lstrip(".").lower()
    if not d or not b:
        return False
    return d == b or d.endswith("." + b)


def set_cookies(jar, base_url: str, cookies: dict) -> None:
    """把 ``name -> value`` 注入 cookie jar，并绑定到 base_url 的主机。

    不给 domain 的 cookie 会被发往任意主机，所以这里必须显式写死。
    """
    host = (urlsplit(base_url).hostname or "").lower()
    if not host:
        return
    for name, value in cookies.items():
        if name is None or value is None:
            continue
        jar.set(str(name), str(value), domain=host, path="/", secure=True)


def snapshot_cookies(jar, host_suffix: str = "") -> list[dict]:
    """把 jar 里的 cookie 连同属性一起导出，供加密落盘后回放。

    ``requests`` 的 Cookie 对象把 HttpOnly / SameSite 放在 ``_rest`` 里；
    不取出来，静默续期回放到 QtWebEngine 时就会丢掉这些属性。
    """
    out: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for cookie in jar:
        domain = (cookie.domain or "").lstrip(".").lower()
        if host_suffix and not in_domain(domain, host_suffix):
            continue
        key = (cookie.name, cookie.path or "/", domain)
        if key in seen:
            continue
        seen.add(key)
        rest = {str(k).lower(): v for k, v in (getattr(cookie, "_rest", None) or {}).items()}
        same_site = rest.get("samesite")
        if same_site is not None:
            same_site = str(same_site).strip('"') or None
        expires = cookie.expires
        out.append({
            "name": cookie.name,
            "value": cookie.value,
            "domain": cookie.domain or domain,
            "path": cookie.path or "/",
            "secure": bool(cookie.secure),
            "http_only": "httponly" in rest,
            "same_site": same_site,
            "expires": int(expires) if isinstance(expires, (int, float)) else None,
        })
    return out


class TransferSession(requests.Session):
    """不带身份的文件传输通道：没有 Authorization，也没有 cookie。

    只用于「Canvas 给了一个外部上传/下载地址」这种场景。对象存储靠 URL 里的
    签名校验，多带一份 Canvas 令牌只会多一次泄露机会。

    ``trust_env = False``：不读 ``HTTP(S)_PROXY``，也不让 ``~/.netrc`` 自动
    附上该主机的 basic 认证——传输通道要么干净，要么不用。
    """

    def __init__(self, user_agent: str = "") -> None:
        super().__init__()
        self.trust_env = False
        if user_agent:
            self.headers["User-Agent"] = user_agent
        self.headers["Accept"] = "*/*"


def cookie_value(jar, name: str, default: str = "") -> str:
    """从 jar 里取第一个同名 cookie 的值（绕开 CookieConflictError）。"""
    for cookie in jar:
        if cookie.name == name:
            return cookie.value
    return default


def _beats(new, old) -> bool:
    """同 name+path 时谁留下：有 domain 的优先，其次后写入的优先。

    注入发生在客户端构造时，服务器 Set-Cookie 发生在之后，所以「后写优先」
    在正常时序下就是服务器下发的那份胜出。
    """
    if bool(new.domain) != bool(old.domain):
        return bool(new.domain)
    return True


def _dedupe(jar) -> None:
    """同名同路径只留一份，并且丢掉所有没有域名的 cookie。

    没有域名的 cookie 会被 ``http.cookiejar`` 发给任意主机——这是最危险的一种。
    正常路径上 ``set_cookies`` 都会绑定域名，这里兜底。
    """
    with _DEDUPE_LOCK:
        cookies = list(jar)
        if not cookies:
            return

        keep: dict[tuple[str, str], object] = {}
        for cookie in cookies:
            if not cookie.domain:
                continue
            key = (cookie.name, cookie.path or "/")
            current = keep.get(key)
            if current is None or _beats(cookie, current):
                keep[key] = cookie

        if len(keep) == len(cookies):
            return

        wanted = {id(cookie) for cookie in keep.values()}
        jar.clear()
        for cookie in cookies:
            if id(cookie) in wanted:
                jar.set_cookie(cookie)


class GuardedSession(requests.Session):
    def prepare_request(self, request):  # noqa: D102 - requests 内部钩子
        _dedupe(self.cookies)
        return super().prepare_request(request)
