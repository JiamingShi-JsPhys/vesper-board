"""插件看到的宿主 API —— 刻意做小，只给几件受控的事。

插件能做的每一件对外动作都会在这里过一遍权限检查：

* `get()` 只允许 GET，域名必须在清单 `permissions.network` / `permissions.auth` 里；
  只允许 443 端口、不允许 userinfo；重定向逐跳检查、只允许同一来源，
  插件拿不到原始 `requests.Response`。
* `session_for()` 返回的是**受限客户端**（只有 `get`），不是 `requests.Session`：
  插件看不到 cookie，也没有 `post/put/delete` 可以绕过 ActionGate。会话被钉在
  调用时那个主机上 —— 声明了 canvas 的插件不能拿同一个客户端去读 ams。
* `oidc_request()` 由宿主取令牌、加 Authorization、发请求，插件永远接触不到
  Access Token 或 `OidcAuth` 对象。它只开放 GET；任何写操作必须走 `propose()`。
  只有清单里写了 `oidc:<name>` 的插件才能调，普通主机声明不算数。
* `propose()` 是唯一的写入口，动作码必须在 `permissions.write` 里。

权限在构造时**快照**成不可变元组，之后 `api.manifest = ...` 之类的赋值会被
`__setattr__` 直接拒绝。`ActionGate` / `AuthBroker` 也不再是属性：`HostAPI` 只
保存几个窄能力函数，`dir()` 里没有任何宿主对象。

必须说清楚：inproc 插件与宿主同进程，Python 的反射、`gc`、`__closure__` 都能
绕过这里的任何封装。这里做的是**接口边界**（挡住照文档调用的越界、挡住顺手
改字段的扩权），不是恶意代码沙箱。只装可信插件；跑不可信第三方代码必须换成
独立进程 + 受限 IPC（设计文档 §12 的 Process Host）。
"""

from __future__ import annotations

import json as _json
import logging
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

import requests

from .. import net
from .actions import ActionGate, ActionRequest, ActionTicket
from .auth import AuthBroker, AuthError
from .manifest import PluginManifest, is_public_suffix
from .store import PluginStore

MAX_REDIRECTS = 4
MAX_BODY_BYTES = 2_000_000
REDIRECT_CODES = (301, 302, 303, 307, 308)
ALLOWED_PORTS = (None, 443)

log = logging.getLogger("wsdock.hub.api")


class PermissionDenied(PermissionError):
    """插件越界；消息会写进日志给用户看。"""


def split_host_pattern(pattern: str) -> tuple[str, bool]:
    """把清单里的一个主机写法拆成 ``(host, exact)``。

    ``example.com`` → ``("example.com", False)``（含子域）
    ``=canvas.example.com`` → ``("canvas.example.com", True)``（精确）
    """
    probe = (pattern or "").strip()
    exact = probe.startswith("=")
    if exact:
        probe = probe[1:]
    return probe.lower().strip("."), exact


def host_allowed(host: str, patterns: tuple[str, ...]) -> bool:
    """主机是否落在授权范围内。

    公共后缀（``cn`` / ``edu.cn``）永远不匹配 —— 包括写成 ``=edu.cn`` 的时候。
    旧清单里的 ``auth = ["cn"]`` 曾经可以直接拿到所有 .cn 站点的会话，
    解析期和运行期都必须拦住。
    """
    host = (host or "").lower().strip(".")
    if not host:
        return False
    for pattern in patterns:
        probe, exact = split_host_pattern(pattern)
        if not probe:
            continue
        if is_public_suffix(probe):
            # 精确写法也不放行：`=edu.cn` 没有任何正当用途，只会混淆审计。
            continue
        if host == probe:
            return True
        if not exact and host.endswith("." + probe):
            return True
    return False


def _parse_https(url: str):
    """校验一个绝对 URL：https、443、无 userinfo、主机合法。"""
    parsed = urlsplit(url)
    if parsed.scheme != "https":
        raise PermissionDenied("只允许 https：%s" % url)
    if parsed.username is not None or parsed.password is not None:
        raise PermissionDenied("URL 不允许携带用户名/密码：%s" % url)
    if not parsed.hostname:
        raise PermissionDenied("域名不合法：%s" % url)
    try:
        port = parsed.port
    except ValueError as exc:
        raise PermissionDenied("端口不合法：%s" % url) from exc
    if port not in ALLOWED_PORTS:
        raise PermissionDenied("只允许标准 https 端口（443）：%s" % url)
    return parsed


@dataclass(frozen=True)
class PluginResponse:
    """给插件的响应快照：没有原始 socket、没有 cookie、没有请求头。"""

    status: int
    url: str
    text: str
    content_type: str = ""
    truncated: bool = False        # 读到了上限，或连接中途断了
    problem: str = ""              # 非空时说明正文为什么不完整

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self) -> Any:
        return _json.loads(self.text)


def _read_limited(resp: requests.Response,
                  limit: int = MAX_BODY_BYTES) -> tuple[str, str]:
    """最多读 ``limit`` 字节，返回 ``(text, problem)``。

    ``problem`` 为空表示完整读到；否则是 ``"truncated"`` 或异常描述。
    以前先取 ``resp.text`` 再切片：一个几 GB 的响应会先撑爆内存，切片只是
    事后安慰。这里走 ``iter_content``，读满上限就停。
    """
    stream = getattr(resp, "iter_content", None)
    if not callable(stream):
        # 测试替身 / 极老的响应对象：退化成截断，不让调用方崩。
        try:
            return (resp.text or "")[:limit], "no-stream"
        except Exception as exc:            # noqa: BLE001 - 替身什么都可能抛
            return "", "%s: %s" % (type(exc).__name__, exc)

    buf = bytearray()
    problem = ""
    try:
        for chunk in stream(chunk_size=16_384):
            if not chunk:
                continue
            if isinstance(chunk, str):
                chunk = chunk.encode("utf-8", "replace")
            remaining = limit - len(buf)
            if remaining <= 0:
                problem = "truncated"
                break
            buf.extend(chunk[:remaining])
            if len(buf) >= limit:
                problem = "truncated"
                break
    except Exception as exc:                # 连接中途断掉也不能把异常抛给插件
        problem = "%s: %s" % (type(exc).__name__, exc)
        log.warning("读取响应正文中断：url=%s 已读=%d 字节：%s",
                    getattr(resp, "url", ""), len(buf), exc)

    encoding = getattr(resp, "encoding", None) or "utf-8"
    try:
        return bytes(buf).decode(encoding, "replace"), problem
    except LookupError:
        return bytes(buf).decode("utf-8", "replace"), problem


def _snapshot(resp: requests.Response) -> PluginResponse:
    text, problem = _read_limited(resp)
    return PluginResponse(
        status=int(resp.status_code),
        url=str(getattr(resp, "url", "") or ""),
        text=text,
        content_type=str(resp.headers.get("Content-Type") or ""),
        truncated=bool(problem),
        problem=problem,
    )


def _origin(parsed) -> tuple[str, str, int]:
    return (parsed.scheme, (parsed.hostname or "").lower(),
            443 if parsed.port is None else parsed.port)


# 第一方校内服务：这些域名本来就只解析到校园网地址（10.x），按公网校验会把
# 正常访问全部拒掉。名单写死在宿主里、按精确主机匹配——插件清单加不进来，
# 否则「声明一个自己的域名、再把 A 记录指到 192.168.1.1」就能绕过 SSRF 防护。
LAN_HOSTS = frozenset({"drawer.westlakehive.com"})


def _require_public_target(parsed) -> None:
    """目标必须解析到公网地址：白名单只约束「域名」，不约束它解析到哪儿。

    插件可以把 ``network`` 声明成自己的域名，再让那条 A 记录指向
    ``192.168.1.1`` / ``::1`` —— 只校验域名的话，宿主就成了内网探测器。
    ``=`` 精确写法也挡不住这件事，所以校验必须落在地址层。
    ``LAN_HOSTS`` 是宿主自己的例外名单，不来自清单。
    """
    host = (parsed.hostname or "").lower()
    if host in LAN_HOSTS:
        return
    try:
        net.require_public_host(host, 443)
    except net.UnsafeAddress as exc:
        raise PermissionDenied("拒绝访问 %s：%s" % (exc.host or host, exc.reason)) from exc


def _checked_get(session: requests.Session, url: str, *,
                 params: dict | None, headers: dict | None, timeout: float,
                 allowed: tuple[str, ...]) -> requests.Response:
    """GET + 手动跟重定向：每一跳都重新校验 https / 端口 / 域名 / 同源 / 地址。"""
    current, current_params = url, params
    for _ in range(MAX_REDIRECTS + 1):
        parsed = _parse_https(current)
        if not host_allowed(parsed.hostname or "", allowed):
            raise PermissionDenied("这个插件没有访问 %s 的权限" % parsed.hostname)
        _require_public_target(parsed)
        resp = session.get(current, params=current_params, headers=headers,
                           timeout=timeout, allow_redirects=False, stream=True)
        location = resp.headers.get("Location")
        if resp.status_code in REDIRECT_CODES and location:
            target = urljoin(current, location)
            try:
                target_parsed = _parse_https(target)
            except PermissionDenied:
                resp.close()
                raise
            if _origin(target_parsed) != _origin(parsed):
                resp.close()
                raise PermissionDenied(
                    "重定向到其他来源已拒绝：%s" % (target_parsed.hostname or ""))
            resp.close()
            current, current_params = target, None
            continue
        return resp
    raise PermissionDenied("重定向次数过多")


class PluginSession:
    """已登录会话的受限客户端：只有 `get()`。

    原始 `requests.Session` 和授权范围都放进闭包，不作为实例属性保存；
    插件既拿不到 cookie，也没法改 `_allowed` 给自己扩权。

    注意：这仍然不是进程级隔离 —— 同进程里的恶意代码可以通过反射拿到闭包里的
    对象。它挡住的是「照文档调用 API」和「顺手改一个字段」的越界。
    """

    __slots__ = ("_base", "_get_impl", "_close_impl", "_frozen")

    def __init__(self, allowed: tuple[str, ...], session: requests.Session,
                 base_url: str) -> None:
        object.__setattr__(self, "_base", base_url)
        object.__setattr__(self, "_frozen", False)
        scope = tuple(allowed)          # 闭包里的副本，不是可写属性

        def _get_impl(url: str, params: dict | None,
                      headers: dict | None, timeout: float) -> PluginResponse:
            resp = _checked_get(session, url, params=params, headers=headers,
                                timeout=timeout, allowed=scope)
            try:
                return _snapshot(resp)
            finally:
                resp.close()

        def _close_impl() -> None:
            try:
                session.close()
            except Exception:               # noqa: BLE001 - 关闭失败没有补救动作
                pass

        self._get_impl = _get_impl
        self._close_impl = _close_impl
        object.__setattr__(self, "_frozen", True)

    def __setattr__(self, name: str, value: Any) -> None:
        if getattr(self, "_frozen", False):
            raise AttributeError("PluginSession 在构造后不可修改：%s" % name)
        object.__setattr__(self, name, value)

    def get(self, url_or_path: str, params: dict | None = None,
            headers: dict | None = None, timeout: float = 15) -> PluginResponse:
        url = (urljoin(self._base, url_or_path)
               if "://" not in str(url_or_path) else str(url_or_path))
        return self._get_impl(url, params, headers, timeout)

    def close(self) -> None:
        self._close_impl()


class HostAPI:
    """传给单个插件的全部能力。

    权限在构造时快照成不可变元组；`manifest` 是只读属性。插件改不了自己的
    授权范围，也拿不到 `ActionGate` / `AuthBroker` / 原始 `Session` 的具名属性。
    """

    __slots__ = ("_locked", "_manifest", "_plugin_id", "_hosts", "_auth_hosts",
                 "_oidc_names", "_write_codes", "_session_for_impl",
                 "_propose_impl", "_oidc_impl", "store", "toasts")

    def __init__(self, manifest: PluginManifest, broker: AuthBroker,
                 gate: ActionGate, store: PluginStore | None = None) -> None:
        object.__setattr__(self, "_locked", False)

        perms = manifest.permissions
        auth = tuple(perms.auth)
        auth_hosts = tuple(h for h in auth if not h.startswith("oidc:"))
        oidc_names = tuple(h[5:] for h in auth if h.startswith("oidc:"))
        network = tuple(perms.network)

        object.__setattr__(self, "_manifest", manifest)
        object.__setattr__(self, "_plugin_id", manifest.id)
        object.__setattr__(self, "_auth_hosts", auth_hosts)
        object.__setattr__(self, "_hosts", network + auth_hosts)
        object.__setattr__(self, "_oidc_names", oidc_names)
        object.__setattr__(self, "_write_codes", frozenset(perms.write))

        # 只注入窄能力，不把宿主对象挂成属性。即使插件想办法枚举到这些函数，
        # 能做的事也不会超过 HostAPI 的公开方法。
        def _session_for_impl(url: str) -> requests.Session:
            return broker.session_for(url)

        def _propose_impl(request: ActionRequest) -> ActionTicket:
            return gate.propose(request)

        def _oidc_impl(name: str, path: str, params: dict | None,
                       timeout: float) -> Any:
            return broker.oidc_request(name, path, method="GET",
                                       params=params, json=None, timeout=timeout)

        object.__setattr__(self, "_session_for_impl", _session_for_impl)
        object.__setattr__(self, "_propose_impl", _propose_impl)
        object.__setattr__(self, "_oidc_impl", _oidc_impl)

        object.__setattr__(self, "store", store if store is not None
                           else PluginStore(manifest.id))
        object.__setattr__(self, "toasts", [])
        object.__setattr__(self, "_locked", True)

    def __setattr__(self, name: str, value: Any) -> None:
        if getattr(self, "_locked", False):
            raise AttributeError(
                "HostAPI 的权限范围在构造后就固定了，不能改 %r" % name)
        object.__setattr__(self, name, value)

    def __delattr__(self, name: str) -> None:
        raise AttributeError("HostAPI 的字段不能删除：%r" % name)

    def __getattr__(self, name: str):
        # 老插件如果还在用 api.broker / api.gate，给一句明确的错，而不是
        # AttributeError 里夹着一堆内部状态。用 AttributeError 是为了让
        # hasattr()/getattr(..., default) 维持正常语义。
        if name in ("broker", "gate", "session", "_raw"):
            raise AttributeError(
                "插件 API 不暴露宿主内部对象 %r；请使用 get()/session_for()/"
                "oidc_request()/propose()" % name)
        raise AttributeError(name)

    @property
    def manifest(self) -> PluginManifest:
        """只读；构造后不能替换。"""
        return self._manifest

    # ------------------------------------------------------------ 网络
    def allows_host(self, url_or_host: str) -> bool:
        host = (urlsplit(url_or_host).hostname
                if "://" in url_or_host else url_or_host)
        return host_allowed(host or "", self._hosts)

    def get(self, url: str, params: dict | None = None,
            headers: dict | None = None, timeout: float = 15) -> PluginResponse:
        """匿名 GET：域名必须在白名单里，重定向逐跳校验。"""
        _parse_https(url)
        if not host_allowed(urlsplit(url).hostname or "", self._hosts):
            raise PermissionDenied(
                "这个插件没有访问 %s 的权限" % urlsplit(url).hostname)
        session = requests.Session()
        session.trust_env = False                 # 不读代理环境变量
        try:
            resp = _checked_get(session, url, params=params, headers=headers,
                                timeout=timeout, allowed=self._hosts)
            try:
                return _snapshot(resp)
            finally:
                resp.close()
        finally:
            session.close()

    def session_for(self, url: str) -> PluginSession:
        """拿一份已登录会话的受限客户端（只对清单 auth 里声明过的域）。"""
        parsed = _parse_https(url)
        host = (parsed.hostname or "").lower()
        if not host_allowed(host, self._auth_hosts):
            raise PermissionDenied("这个插件没有 %s 的认证权限" % host)
        try:
            raw = self._session_for_impl(url)
        except AuthError as exc:
            raise PermissionDenied(str(exc)) from exc
        # 会话钉在刚授权的这个主机上：清单同时声明了 canvas 和 ams 的插件，
        # 也必须分别调用 session_for()，不能拿 canvas 的客户端去读 ams。
        return PluginSession(("=" + host,), raw, url)

    def oidc_request(self, name: str, path: str, method: str = "GET",
                     params: dict | None = None, json: Any = None,
                     timeout: float = 15) -> Any:
        """宿主代为请求 OIDC 后端；插件只拿响应，不接触任何令牌。

        插件侧**只开放 GET**。POST 可能代表创建/修改/提交，不能因为「走的是
        OIDC 通道」就绕过 `permissions.write` 和 ActionGate；需要写就 `propose()`。
        只有清单里声明了 ``oidc:<name>`` 才放行。
        """
        if str(method or "GET").upper() != "GET":
            raise PermissionDenied(
                "插件不能直接发 OIDC %s 请求；写操作请走 propose()" % method)
        if json is not None:
            # 以前这个参数收下就丢，插件以为带了 body，实际发的是空 GET。
            raise PermissionDenied("oidc_request 只支持无 body 的 GET；写操作请走 propose()")
        if not host_allowed(name, self._oidc_names):
            raise PermissionDenied("这个插件没有声明 oidc:%s" % name)
        try:
            return self._oidc_impl(name, path, params, timeout)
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
                run: Callable[[], Any] | None = None,
                reversible: bool = True) -> ActionTicket:
        if code not in self._write_codes:
            raise PermissionDenied("这个插件没有声明写动作 %s" % code)
        if not callable(run):
            raise ValueError("propose 需要一个可调用的执行函数")
        return self._propose_impl(ActionRequest(
            plugin_id=self._plugin_id, code=code, title=title,
            detail=detail, reversible=reversible, run=run))

    # ------------------------------------------------------------ 杂项
    def toast(self, text: str) -> None:
        # 只入队；宿主界面按需消费。不把 UI 回调挂在 API 上——那会泄一个
        # 指向整个主窗口的引用。
        if len(self.toasts) < 20:
            self.toasts.append(str(text)[:500])

    def log(self, message: str) -> None:
        logging.getLogger("wsdock.hub." + self._plugin_id).info("%s", message)
