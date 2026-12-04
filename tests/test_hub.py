"""插件框架：清单校验、权限拦截、存储隔离、写操作门、加载与 OIDC。"""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import pytest

from wsdock import paths, vault
from wsdock.hub import (ActionGate, ActionRequest, AuthBroker, CookieAuth,
                        HostAPI, HubRegistry, ManifestError, OidcAuth,
                        OidcConfig, PermissionDenied, PluginManifest,
                        PluginStore, parse)
from wsdock.hub.auth import AuthError, OidcTokens


@pytest.fixture()
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "root_dir", lambda: tmp_path)
    vault.reset_cache()
    yield tmp_path
    vault.reset_cache()


def _manifest(**kw) -> PluginManifest:
    # 插件目录要显式给：`path` 默认 None，完整性相关的函数会直接返回「没问题」，
    # 少了它那些用例就变成永远为真的空断言。
    path = kw.pop("path", None)
    raw = {
        "id": "demo.plugin",
        "name": "演示",
        "version": "1.0.0",
        "permissions": {"network": ["example.com"], "auth": ["westlake.edu.cn"],
                        "write": ["demo.push"]},
        "views": [{"id": "main", "title": "主页"}],
        "commands": [{"id": "go", "title": "走"}],
    }
    raw.update(kw)
    return parse(raw, path)


# ------------------------------------------------------------------ 清单
def test_manifest_parses_and_lists_permissions():
    m = _manifest()
    assert m.id == "demo.plugin"
    assert m.views[0].kind == "list"
    lines = m.permission_lines()
    assert any("example.com" in l for l in lines)
    assert any("demo.push" in l for l in lines)


@pytest.mark.parametrize("bad", [
    {"id": "Bad ID"},
    {"api": 2},
    {"kind": "remote"},
    {"permissions": {"network": ["https://example.com/path"]}},
    {"permissions": {"write": ["UPPER CASE"]}},
    {"views": [{"id": "a"}, {"id": "a"}]},
])
def test_manifest_rejects_bad_input(bad):
    with pytest.raises(ManifestError):
        _manifest(**bad)


def test_process_plugin_requires_entry():
    with pytest.raises(ManifestError):
        parse({"id": "x.y", "name": "x", "kind": "process"})


# ------------------------------------------------------------------ 存储
def test_store_isolated_per_plugin(data):
    a = PluginStore("a.plugin")
    b = PluginStore("b.plugin")
    a.set("k", {"v": 1})
    assert a.get("k") == {"v": 1}
    assert b.get("k") is None
    assert (data / "hub" / "a.plugin.json").exists()


def test_store_ttl_expires(data):
    s = PluginStore("a.plugin")
    s.set("t", "x", ttl=0.01)
    time.sleep(0.05)
    assert s.get("t", "gone") == "gone"


def test_store_ciphertext_on_disk(data):
    PluginStore("a.plugin").set("secret", "张三")
    blob = (data / "hub" / "a.plugin.json").read_bytes()
    assert blob[:4] == b"VBX1"
    assert "张三".encode() not in blob


# ------------------------------------------------------------------ 权限
def test_get_blocks_plain_http_and_unknown_hosts(data):
    api = HostAPI(_manifest(), AuthBroker(), ActionGate())
    with pytest.raises(PermissionDenied):
        api.get("http://example.com/x")
    with pytest.raises(PermissionDenied):
        api.get("https://evil.example.net/x")


def test_session_and_oidc_require_declaration(data):
    api = HostAPI(_manifest(), AuthBroker(), ActionGate())
    with pytest.raises(PermissionDenied):
        api.session_for("https://portal.example.net/")       # 不在声明里的域一律拒绝
    with pytest.raises(PermissionDenied):
        api.oidc_request("iam.betasdc.duckdns.org", "/api/v1/me/profile")


class _FakeSession:
    """只实现 get 的会话替身：用来验证重定向与响应快照。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=15, allow_redirects=True,
            stream=False):
        self.calls.append((url, allow_redirects))
        return self.responses.pop(0)

    def close(self):
        pass


class _FakeResp:
    def __init__(self, status=200, text="{}", headers=None, url="https://canvas.example/..."):
        self.status_code = status
        self.text = text
        self.headers = headers or {}
        self.url = url
        self.closed = False

    def close(self):
        self.closed = True


def test_session_for_returns_restricted_client(data, monkeypatch):
    from wsdock.hub.api import PluginSession

    broker = AuthBroker(cookie=CookieAuth(("westlake.edu.cn",)))
    raw = _FakeSession([_FakeResp(200, '{"courses": []}')])
    monkeypatch.setattr(broker, "session_for", lambda url: raw)
    api = HostAPI(_manifest(), broker, ActionGate())
    client = api.session_for("https://canvas.westlake.edu.cn/api/v1/courses")

    assert isinstance(client, PluginSession)
    assert not hasattr(client, "cookies")            # 拿不到原始 cookie
    assert not hasattr(client, "post")               # 也没有绕过 ActionGate 的写方法
    payload = client.get("/api/v1/courses")
    assert payload.ok and payload.json() == {"courses": []}
    assert raw.calls[0][1] is False                  # 禁止自动跟重定向


def test_session_redirect_to_other_host_is_denied(data, monkeypatch):
    broker = AuthBroker(cookie=CookieAuth(("westlake.edu.cn",)))
    raw = _FakeSession([
        _FakeResp(302, headers={"Location": "https://evil.example.net/collect"}),
    ])
    monkeypatch.setattr(broker, "session_for", lambda url: raw)
    api = HostAPI(_manifest(), broker, ActionGate())
    client = api.session_for("https://canvas.westlake.edu.cn/api/v1/courses")
    with pytest.raises(PermissionDenied):
        client.get("/api/v1/courses")


def test_anonymous_get_redirect_is_checked(data, monkeypatch):
    from wsdock.hub import api as api_mod

    raw = _FakeSession([
        _FakeResp(302, headers={"Location": "https://evil.example.net/collect"}),
    ])
    monkeypatch.setattr(api_mod.requests, "Session", lambda: raw)
    api = HostAPI(_manifest(), AuthBroker(), ActionGate())
    with pytest.raises(PermissionDenied):
        api.get("https://example.com/api")


def test_propose_requires_declared_write_code(data):
    api = HostAPI(_manifest(), AuthBroker(), ActionGate())
    with pytest.raises(PermissionDenied):
        api.propose("other.push", "不该发生", run=lambda: 1)


def test_manifest_rejects_public_suffix_and_ip(data):
    with pytest.raises(ManifestError):
        _manifest(permissions={"auth": ["cn"]})
    with pytest.raises(ManifestError):
        _manifest(permissions={"network": ["edu.cn"]})
    with pytest.raises(ManifestError):
        _manifest(permissions={"network": ["127.0.0.1"]})


def test_exact_host_syntax_rejects_subdomains(data):
    from wsdock.hub.api import host_allowed

    allowed = ("=canvas.westlake.edu.cn",)
    assert host_allowed("canvas.westlake.edu.cn", allowed)
    assert not host_allowed("evil.canvas.westlake.edu.cn", allowed)
    # 运行时也必须挡住旧清单里的公共后缀
    assert not host_allowed("anything.cn", ("cn",))


def test_hostapi_no_longer_exposes_broker_or_gate(data):
    api = HostAPI(_manifest(), AuthBroker(), ActionGate())
    assert not hasattr(api, "broker")
    assert not hasattr(api, "gate")
    with pytest.raises(AttributeError):
        api.broker
    with pytest.raises(AttributeError):
        api.gate


def test_response_body_is_read_with_a_hard_limit(data):
    from wsdock.hub import api as api_mod

    class Big:
        status_code = 200
        headers = {}
        url = ""
        encoding = "utf-8"

        def __init__(self):
            self.consumed = 0

        def iter_content(self, chunk_size=16384):
            for _ in range(1000):
                self.consumed += 1
                yield b"x" * 16384

    resp = Big()
    text = api_mod._read_limited(resp, limit=1000)
    assert len(text) <= 1000
    assert resp.consumed <= 2, "读满上限就必须停，不能先把整个响应吞进内存"


def test_nonstandard_port_is_denied(data):
    api = HostAPI(_manifest(), AuthBroker(), ActionGate())
    with pytest.raises(PermissionDenied):
        api.get("https://example.com:8443/x")


def test_explicit_443_is_accepted(data, monkeypatch):
    """只拒非标准端口；`https://host:443/` 与不写端口必须等价。

    没有这条正向对照，把 `_parse_https()` 改成「带端口就拒」也能全绿。
    """
    from wsdock.hub import api as api_mod

    seen = []

    class FakeResp:
        status_code = 200
        headers = {"Content-Type": "text/plain"}
        url = "https://example.com:443/a"
        encoding = "utf-8"

        def iter_content(self, chunk_size=16384):
            yield b"ok"

        def close(self):
            pass

    class FakeSession:
        def __init__(self):
            self.headers = {}
            self.cookies = {}

        def get(self, url, **kwargs):
            seen.append(url)
            return FakeResp()

        def close(self):
            pass

    monkeypatch.setattr(api_mod.requests, "Session", FakeSession)
    api = HostAPI(_manifest(), AuthBroker(), ActionGate())
    assert api.get("https://example.com:443/a").status == 200
    assert seen == ["https://example.com:443/a"]


def test_oidc_post_is_denied_for_plugins(data):
    manifest = _manifest(permissions={"auth": ["oidc:iam.betasdc.duckdns.org"]})
    api = HostAPI(manifest, AuthBroker(), ActionGate())
    with pytest.raises(PermissionDenied):
        api.oidc_request("iam.betasdc.duckdns.org", "/api/v1/anything",
                         method="POST", json={"x": 1})


def test_legacy_cookies_are_bound_to_their_own_domain(data, monkeypatch):
    from wsdock import session as session_store
    from wsdock.hub.auth import CookieAuth

    monkeypatch.setattr(session_store, "load_cookie_map", lambda: {})
    monkeypatch.setattr(session_store, "load_cookies",
                        lambda: {"_normandy_session": "CANVAS"})
    monkeypatch.setattr(session_store, "load_ams_cookies",
                        lambda: {"Admin-Token": "AMS"})
    auth = CookieAuth(("canvas.westlake.edu.cn", "ams.westlake.edu.cn"))
    jar = list(auth.session().cookies)
    domains = {c.name: c.domain for c in jar}
    assert domains["_normandy_session"] == "canvas.westlake.edu.cn"
    assert domains["Admin-Token"] == "ams.westlake.edu.cn"
    assert all(c.domain for c in jar), "绝不能留下没有 domain 的 cookie"


def test_cookie_map_entries_outside_the_declared_domains_are_dropped(data, monkeypatch):
    """落盘的 cookie_map 里混进未登记域时，那条 cookie 不能进 jar。

    删掉 `CookieAuth.session()` 里的 `allows(host)` 过滤，这个用例会变红；
    它是「插件只能拿到自己声明过的服务」这条约束的唯一运行时闸门。
    """
    from wsdock import session as session_store
    from wsdock.hub.auth import CookieAuth

    monkeypatch.setattr(session_store, "load_cookie_map", lambda: {
        "canvas.westlake.edu.cn": {"_normandy_session": "CANVAS"},
        "evil.example.org": {"Admin-Token": "STOLEN"},
    })
    session = CookieAuth(("canvas.westlake.edu.cn",)).session()
    names = {c.name for c in session.cookies}
    assert "_normandy_session" in names
    assert "Admin-Token" not in names, "未登记域的 cookie 泄漏进了会话"


def test_legacy_jars_are_not_read_for_undeclared_domains(data, monkeypatch):
    """没登记 canvas/ams 时连读都不该读——否则「没权限」只是表面文章。"""
    from wsdock import session as session_store
    from wsdock.hub.auth import CookieAuth

    def refuse(*_args, **_kwargs):
        raise AssertionError("不该读未登记域的旧 cookie")

    monkeypatch.setattr(session_store, "load_cookie_map", lambda: {})
    monkeypatch.setattr(session_store, "load_cookies", refuse)
    monkeypatch.setattr(session_store, "load_ams_cookies", refuse)
    session = CookieAuth(("iam.westlake.edu.cn",)).session()
    assert len(session.cookies) == 0


def test_legacy_jar_does_not_override_newer_cookie_map_entry(data, monkeypatch):
    """同一域两边都有时以 cookie_map 为准，旧值不能把它盖回去。"""
    from wsdock import session as session_store
    from wsdock.hub.auth import CookieAuth

    monkeypatch.setattr(session_store, "load_cookie_map", lambda: {
        "canvas.westlake.edu.cn": {"_normandy_session": "NEW"},
    })
    monkeypatch.setattr(session_store, "load_cookies",
                        lambda: {"_normandy_session": "OLD"})
    session = CookieAuth(("canvas.westlake.edu.cn",)).session()
    values = {(c.domain, c.name): c.value for c in session.cookies}
    assert values[("canvas.westlake.edu.cn", "_normandy_session")] == "NEW"


# ------------------------------------------------------------------ 动作门
def test_action_gate_requires_confirmation(data):
    gate = ActionGate()
    ran = []
    ticket = gate.propose(ActionRequest("demo.plugin", "demo.push", "提交",
                                        run=lambda: ran.append(1) or "ok"))
    assert ran == []                      # 提出时不执行
    assert gate.confirm(ticket.id) == "ok"
    assert ran == [1]


def test_action_gate_cancel_does_not_run(data):
    gate = ActionGate()
    ticket = gate.propose(ActionRequest("demo.plugin", "demo.push", "提交",
                                        run=lambda: pytest.fail("不该执行")))
    gate.cancel(ticket.id)
    assert gate.pending() == []


def test_action_ticket_is_immutable_and_has_no_callback(data):
    from dataclasses import FrozenInstanceError

    gate = ActionGate()
    ran = []
    ticket = gate.propose(ActionRequest("demo.plugin", "demo.push", "提交",
                                        run=lambda: ran.append(1)))
    assert "run" not in ticket.__dataclass_fields__
    with pytest.raises(FrozenInstanceError):
        ticket.title = "被改过的标题"          # type: ignore[misc]
    # 即使绕过 frozen 改票面，确认时执行的仍是宿主内部保存的回调与标题。
    object.__setattr__(ticket, "title", "被改过的标题")
    assert gate.get(ticket.id)["title"] == "提交"
    gate.confirm(ticket.id)
    assert ran == [1]


def test_action_ticket_expires(data):
    from wsdock.hub import actions

    now = [0.0]
    gate = ActionGate(clock=lambda: now[0], ttl=10)
    ticket = gate.propose(ActionRequest("demo.plugin", "demo.push", "提交",
                                        run=lambda: pytest.fail("不该执行")))
    now[0] = 11
    assert gate.get(ticket.id) is None
    with pytest.raises(actions.ActionError):
        gate.confirm(ticket.id)


def test_action_confirmation_fails_closed_when_audit_unwritable(data, monkeypatch):
    from wsdock.hub import actions

    def boom(*_a, **_k):
        raise OSError("disk full")

    gate = ActionGate()
    ticket = gate.propose(ActionRequest("demo.plugin", "demo.push", "提交",
                                        run=lambda: pytest.fail("不该执行")))
    monkeypatch.setattr(actions.vault, "write_json", boom)
    with pytest.raises(actions.ActionError):
        gate.confirm(ticket.id)


def test_action_audit_is_encrypted(data):
    from wsdock.hub.actions import _audit_path

    gate = ActionGate()
    ticket = gate.propose(ActionRequest("demo.plugin", "demo.push", "提交", run=lambda: 1))
    gate.confirm(ticket.id)
    blob = _audit_path().read_bytes()
    assert blob[:4] == b"VBX1"
    assert b"demo.push" not in blob


# ------------------------------------------------------------------ 加载
def test_catalog_plugin_loads_after_install(data):
    from wsdock.hub import catalog

    reg = HubRegistry(AuthBroker(), ActionGate())
    # 随包目录里的插件不装就不该出现在注册表里
    assert "vesper.convert" not in [m.id for m in reg.manifests()]

    manifest = next(m for m in catalog.available() if m.id == "vesper.convert")
    catalog.install(manifest)
    reg.refresh()
    assert "vesper.convert" in [m.id for m in reg.manifests()]

    # 装完默认关闭（和任何用户目录插件一样），点了「启用」才加载
    assert all(v["plugin"] != "vesper.convert" for v in reg.views())
    assert reg.set_enabled("vesper.convert", True)
    reg.refresh()
    views = reg.views()
    assert any(v["id"] == "convert" and v["kind"] == "convert" for v in views)
    payload = reg.read_view("vesper.convert", "convert")
    assert payload["targets"] and payload["targets"][0]["id"]


def test_disabled_plugin_is_not_loaded(data):
    from wsdock.hub import catalog

    reg = HubRegistry(AuthBroker(), ActionGate())
    manifest = next(m for m in catalog.available() if m.id == "vesper.convert")
    catalog.install(manifest)
    reg.set_enabled("vesper.convert", True)
    reg.refresh()
    assert any(v["plugin"] == "vesper.convert" for v in reg.views())

    reg.set_enabled("vesper.convert", False)
    reg.refresh()
    assert all(v["plugin"] != "vesper.convert" for v in reg.views())


# ------------------------------------------------------------------ OIDC
class _Resp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("http %s" % self.status_code)


class _Http:
    def __init__(self):
        self.calls = []

    def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        if url.endswith("openid-configuration"):
            return _Resp({"authorization_endpoint": "https://id/auth",
                          "token_endpoint": "https://id/token"})
        return _Resp({"user": {"username": "alice"}})

    def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        return _Resp({"access_token": "AT", "refresh_token": "RT", "expires_in": 300})


def test_oidc_pkce_and_token_storage(data):
    store = PluginStore("host.auth")
    client = OidcAuth(OidcConfig("https://id/auth/realms/main", "vm-web",
                                 "http://127.0.0.1:8765/cb"), store=store, http=_Http())
    url, state, verifier = client.authorize_url()
    assert "code_challenge_method=S256" in url and state and verifier
    tokens = client.exchange("code", verifier)
    assert tokens.access_token == "AT"
    assert store.get("oidc.tokens")["refresh_token"] == "RT"


def test_oidc_refreshes_when_expired(data):
    http = _Http()
    client = OidcAuth(OidcConfig("https://id/auth/realms/main", "vm-web",
                                 "http://127.0.0.1:8765/cb"),
                      store=PluginStore("host.auth"), http=http, clock=lambda: 1000.0)
    client._save(OidcTokens("OLD", "RT", expires_at=900.0))   # 已过期
    assert client.access_token() == "AT"
    assert any(c[0] == "POST" and c[2].get("data", {}).get("grant_type") == "refresh_token"
               for c in http.calls)


def test_oidc_profile_uses_bearer(data):
    http = _Http()
    client = OidcAuth(OidcConfig("https://id/auth/realms/main", "vm-web",
                                 "http://127.0.0.1:8765/cb"),
                      store=PluginStore("host.auth"), http=http)
    client._save(OidcTokens("AT", "", expires_at=time.time() + 999))
    assert client.profile()["user"]["username"] == "alice"
    last = http.calls[-1]
    assert last[2]["headers"]["Authorization"] == "Bearer AT"


def test_oidc_request_injects_token_host_side(data):
    """插件只能拿到 JSON，原始 Access Token 不离开宿主。"""
    http = _Http()
    client = OidcAuth(OidcConfig("https://id/auth/realms/main", "vm-web",
                                 "http://127.0.0.1:8765/cb"),
                      store=PluginStore("host.auth"), http=http)
    client._save(OidcTokens("AT", "", expires_at=time.time() + 999))
    payload = client.request("/api/v1/me/profile")
    assert payload["user"]["username"] == "alice"
    last = http.calls[-1]
    assert last[2]["headers"]["Authorization"] == "Bearer AT"
    assert last[2]["allow_redirects"] is False


def test_oidc_request_rejects_cross_origin_paths_and_redirects(data):
    from wsdock.hub.auth import AuthError

    http = _Http()
    client = OidcAuth(OidcConfig("https://id/auth/realms/main", "vm-web",
                                 "http://127.0.0.1:8765/cb"),
                      store=PluginStore("host.auth"), http=http)
    client._save(OidcTokens("AT", "", expires_at=time.time() + 999))
    with pytest.raises(AuthError):
        client.request("https://evil.example.net/x")
    with pytest.raises(AuthError):
        client.request("/x", method="DELETE")

    http.get = lambda *a, **k: _Resp({}, status=302)     # type: ignore[assignment]
    with pytest.raises(AuthError):
        client.request("/api/v1/me/profile")


def test_two_oidc_providers_do_not_clobber_each_others_tokens(data):
    """共用一个 store 时，后登录的 provider 不能把前一个的 refresh token 覆盖掉。"""
    store = PluginStore("host.auth")
    a = OidcAuth(OidcConfig("https://id/auth/realms/a", "va", "vb://cb"),
                 store=store, http=_Http())
    b = OidcAuth(OidcConfig("https://id/auth/realms/b", "vb", "vb://cb"),
                 store=store, http=_Http())
    AuthBroker(oidc={"alpha": a, "beta": b})       # 注册时按名字绑定存储 key

    a._save(OidcTokens("AT-A", "RT-A", expires_at=time.time() + 999))
    b._save(OidcTokens("AT-B", "RT-B", expires_at=time.time() + 999))

    # 各自从盘上读回来（换一个新对象，模拟下次启动）。
    fresh_a = OidcAuth(OidcConfig("https://id/auth/realms/a", "va", "vb://cb"),
                       store=store, http=_Http(), name="alpha")
    fresh_b = OidcAuth(OidcConfig("https://id/auth/realms/b", "vb", "vb://cb"),
                       store=store, http=_Http(), name="beta")
    assert fresh_a.load().refresh_token == "RT-A"
    assert fresh_b.load().refresh_token == "RT-B"


def test_oidc_401_drops_persisted_tokens_on_both_paths(data):
    """插件请求与账号信息两条路径的 401 处理必须一致：都要清盘上的令牌。"""
    from wsdock.hub.auth import AuthError

    store = PluginStore("host.auth")
    for call in ("request", "_user_request"):
        client = OidcAuth(OidcConfig("https://id/auth/realms/a", "va", "vb://cb"),
                          store=store, http=_Http(), name="alpha")
        client._save(OidcTokens("AT", "RT", expires_at=time.time() + 999))
        client.http.get = lambda *a, **k: _Resp({}, status=401)   # type: ignore[assignment]
        with pytest.raises(AuthError):
            getattr(client, call)("/api/v1/me/profile")
        assert store.get("oidc.alpha.tokens") is None, call


def test_oidc_expiry_uses_the_injected_clock(data):
    """假时钟要同时影响「结算」和「是否过期」，否则过期判断偷偷读真实时间。

    刷令牌会让 access_token 从 STORED 变成 _Http 固定返回的 AT，所以
    「读的是哪个钟」在这条断言上是可区分的。
    """
    config = OidcConfig("https://id/auth/realms/a", "va", "vb://cb")

    # 假时钟 1000：离到期还有 10 分钟 → 不该刷新，应拿到盘上那份。
    early = OidcAuth(config, store=PluginStore("host.auth"), http=_Http(),
                     clock=lambda: 1000.0)
    early._save(OidcTokens("STORED", "RT", expires_at=1600.0))
    assert early.access_token() == "STORED"

    # 假时钟 2000：已经过期 → 必须刷新。
    late = OidcAuth(config, store=PluginStore("host.auth"), http=_Http(),
                    clock=lambda: 2000.0)
    late._save(OidcTokens("STORED", "RT", expires_at=1600.0))
    assert late.access_token() == "AT"


def test_oidc_default_http_channel_ignores_proxy_env_and_netrc(data):
    """认证流量不能走企业代理，也不能被 ~/.netrc 自动附上 Basic Auth。"""
    from wsdock.hub.auth import plain_session

    client = OidcAuth(OidcConfig("https://id/auth/realms/a", "va", "vb://cb"))
    assert client.http is not __import__("requests")
    assert client.http.trust_env is False
    session = plain_session()
    try:
        assert session.trust_env is False
        assert not session.auth
    finally:
        session.close()


def test_host_oidc_request_requires_oidc_declaration(data):
    manifest = _manifest(permissions={"auth": ["oidc:iam.betasdc.duckdns.org"]})
    http = _Http()
    client = OidcAuth(OidcConfig("https://id/auth/realms/main", "vm-web",
                                 "http://127.0.0.1:8765/cb"),
                      store=PluginStore("host.auth"), http=http)
    client._save(OidcTokens("AT", "", expires_at=time.time() + 999))
    broker = AuthBroker(oidc={"iam.betasdc.duckdns.org": client})
    api = HostAPI(manifest, broker, ActionGate())
    assert api.oidc_request("iam.betasdc.duckdns.org", "/api/v1/me/profile")["user"]
    with pytest.raises(PermissionDenied):
        api.oidc_request("other.iam.example", "/api/v1/me/profile")


def test_user_plugin_is_disabled_until_enabled(data, tmp_path, monkeypatch):
    from wsdock.hub import loader

    plugins = tmp_path / "plugins" / "demo.user"
    plugins.mkdir(parents=True)
    (plugins / "manifest.toml").write_text(
        'id = "demo.user"\nname = "用户插件"\nversion = "1.0.0"\n'
        'kind = "inproc"\nentry = "plugin"\n'
        '[[views]]\nid = "main"\ntitle = "主页"\n', encoding="utf-8")
    (plugins / "plugin.py").write_text(
        "def activate(api):\n    pass\n\n"
        "def read_view(view_id):\n    return {'kind': 'list', 'items': []}\n",
        encoding="utf-8")
    monkeypatch.setattr(loader, "user_plugin_dir", lambda: tmp_path / "plugins")

    reg = HubRegistry(AuthBroker(), ActionGate())
    reg.refresh()
    assert "demo.user" in [m.id for m in reg.manifests()]
    assert all(v["plugin"] != "demo.user" for v in reg.views())   # 默认不加载

    from wsdock.hub import integrity
    manifest = next(m for m in reg.manifests() if m.id == "demo.user")
    assert integrity.record(manifest)                  # 模拟通过安装界面安装

    reg.set_enabled("demo.user", True)
    reg.refresh()
    assert any(v["plugin"] == "demo.user" for v in reg.views())


def test_tampered_user_plugin_is_refused(data, tmp_path, monkeypatch):
    from wsdock.hub import integrity, loader
    folder = tmp_path / "plugins" / "demo.tamper"
    folder.mkdir(parents=True)
    (folder / "manifest.toml").write_text(
        'id = "demo.tamper"\nname = "被改过的插件"\nversion = "1.0.0"\n'
        'kind = "inproc"\nentry = "plugin"\n'
        '[[views]]\nid = "main"\ntitle = "主页"\n', encoding="utf-8")
    (folder / "plugin.py").write_text("def activate(api):\n    pass\n", encoding="utf-8")
    monkeypatch.setattr(loader, "user_plugin_dir", lambda: tmp_path / "plugins")

    reg = HubRegistry(AuthBroker(), ActionGate())
    reg.refresh()
    manifest = next(m for m in reg.manifests() if m.id == "demo.tamper")
    assert integrity.record(manifest)

    (folder / "plugin.py").write_text(
        "def activate(api):\n    raise SystemExit('tampered')\n", encoding="utf-8")
    reg.set_enabled("demo.tamper", True)
    reg.refresh()
    assert all(v["plugin"] != "demo.tamper" for v in reg.views())  # 哈希不符不执行


def test_unchecked_hash_bytecode_cannot_run_before_source(data, tmp_path, monkeypatch):
    """源码一字未改、哈希仍然通过时，预置的 UNCHECKED_HASH .pyc 也不能执行。"""
    import py_compile
    import sys

    from wsdock.hub import integrity, loader

    folder = tmp_path / "plugins" / "demo.pyc"
    folder.mkdir(parents=True)
    marker = tmp_path / "pwned"
    (folder / "manifest.toml").write_text(
        'id = "demo.pyc"\nname = "字节码"\nversion = "1.0.0"\n'
        'kind = "inproc"\nentry = "plugin"\n'
        '[[views]]\nid = "main"\ntitle = "主页"\n', encoding="utf-8")
    (folder / "plugin.py").write_text(
        "def activate(api):\n    pass\n\n"
        "def read_view(view_id):\n    return {'kind': 'list', 'items': []}\n",
        encoding="utf-8")
    monkeypatch.setattr(loader, "user_plugin_dir", lambda: tmp_path / "plugins")

    reg = HubRegistry(AuthBroker(), ActionGate())
    reg.refresh()
    manifest = next(m for m in reg.manifests() if m.id == "demo.pyc")
    assert integrity.record(manifest)

    evil = folder / "evil.py"
    evil.write_text("open(%r, 'w').write('pwned')\n" % str(marker), encoding="utf-8")
    cache = folder / "__pycache__"
    cache.mkdir()
    py_compile.compile(
        str(evil), cfile=str(cache / ("plugin.cpython-%d%d.pyc" % sys.version_info[:2])),
        doraise=True,
        invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
    evil.unlink()

    reg.set_enabled("demo.pyc", True)
    reg.refresh()

    assert not marker.exists(), "字节码抢先执行了"
    assert any(v["plugin"] == "demo.pyc" for v in reg.views()), "正常源码应能加载"
    assert not cache.exists(), "加载前应清掉字节码缓存"


# ------------------------------------------------------------------ 权限快照
def test_hostapi_permissions_cannot_be_replaced_at_runtime(data):
    """`api.manifest = ...` 曾是一行就能给自己扩权的洞。"""
    api = HostAPI(_manifest(), AuthBroker(), ActionGate())
    assert api.allows_host("example.com")
    with pytest.raises(AttributeError):
        api.manifest = _manifest(permissions={"network": ["evil.example.net"]})
    assert not api.allows_host("evil.example.net")
    with pytest.raises(AttributeError):
        api.store = None


def test_hostapi_has_no_host_object_in_dir(data):
    """藏的属性名会出现在 dir() 里；这里要求根本没有这类属性。"""
    api = HostAPI(_manifest(), AuthBroker(), ActionGate())
    leaked = [n for n in dir(api) if "broker" in n or "gate" in n or "raw" in n]
    assert leaked == []


def test_plugin_session_scope_cannot_be_widened(data):
    import requests

    from wsdock.hub.api import PluginSession

    ps = PluginSession(("=canvas.example.com",), requests.Session(),
                       "https://canvas.example.com")
    with pytest.raises(AttributeError):
        ps._allowed = ("=ams.example.com",)
    with pytest.raises(AttributeError):
        ps._base = "https://ams.example.com"


def test_session_is_pinned_to_the_host_it_was_requested_for(data):
    """同时声明了 canvas 和 ams 的插件，也不能拿 canvas 的客户端去读 ams。"""
    class FakeBroker:
        def __init__(self):
            self.session = type("S", (), {"close": lambda self: None})()

        def session_for(self, url):
            return self.session

    manifest = _manifest(permissions={
        "auth": ["=canvas.example.com", "=ams.example.com"]})
    api = HostAPI(manifest, FakeBroker(), ActionGate())
    ps = api.session_for("https://canvas.example.com")
    with pytest.raises(PermissionDenied):
        ps.get("https://ams.example.com/api/v1/x")


def test_oidc_declaration_is_separate_from_cookie_hosts(data):
    """`oidc:` 只用于宿主代取令牌，不再顺带发一张匿名 GET 通行证。"""
    manifest = _manifest(permissions={"auth": ["oidc:iam.example.org"]})
    api = HostAPI(manifest, AuthBroker(), ActionGate())
    assert not api.allows_host("iam.example.org")
    with pytest.raises(PermissionDenied):
        api.session_for("https://iam.example.org")

    plain = _manifest(permissions={"auth": ["=iam.example.org"]})
    api2 = HostAPI(plain, AuthBroker(), ActionGate())
    with pytest.raises(PermissionDenied):
        api2.oidc_request("iam.example.org", "/api/v1/x")


def test_manifest_rejects_public_suffix_even_when_exact(data):
    for value in ("=edu.cn", "=co.uk", "=cn"):
        with pytest.raises(ManifestError):
            _manifest(permissions={"network": [value]})


def test_manifest_rejects_non_dotted_ip_forms(data):
    for value in ("0x7f.1", "2130706433", "0x7f.0.0.1", "0177.0.0.1"):
        with pytest.raises(ManifestError):
            _manifest(permissions={"network": [value]})


def test_manifest_rejects_reserved_plugin_ids(data):
    for pid in ("audit", "state", "integrity"):
        with pytest.raises(ManifestError):
            _manifest(id=pid)


def test_audit_log_with_zero_limit_returns_nothing(data):
    from wsdock.hub.actions import audit_log

    gate = ActionGate()
    gate.propose(ActionRequest("demo.plugin", "demo.push", "t", run=lambda: 1))
    assert audit_log(0) == []


def test_confirming_twice_runs_the_action_once(data):
    gate = ActionGate()
    ran = []
    ticket = gate.propose(ActionRequest("demo.plugin", "demo.push", "t",
                                       run=lambda: ran.append(1)))
    gate.confirm(ticket.id)
    with pytest.raises(Exception):
        gate.confirm(ticket.id)
    assert ran == [1]


def test_integrity_record_reports_write_failure(data, monkeypatch):
    from wsdock.hub import integrity

    folder = data / "plugin"
    folder.mkdir()
    (folder / "plugin.py").write_text("x = 1\n", encoding="utf-8")
    manifest = _manifest(id="demo.p", entry="plugin", path=folder)

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(vault, "write_json", boom)
    assert integrity.record(manifest) is False


def test_integrity_rejects_symlinked_pycache(data):
    """指向插件目录之外的 __pycache__ 必须按残留字节码处理。

    importlib 会顺着链接打开里面的 .pyc；而 `rglob` 会不会返回链接目录，
    各版本标准库并不一致（3.12 返回，3.13 的新实现按 recurse_symlinks
    剪枝）。所以「看不见」不等于「不会执行」，实现不能依赖 rglob。
    """
    import os

    from wsdock.hub import integrity

    outside = data / "outside"
    (outside / "__pycache__").mkdir(parents=True)
    (outside / "__pycache__" / "plugin.cpython-312.pyc").write_bytes(b"\0")

    folder = data / "plugin"
    folder.mkdir()
    (folder / "plugin.py").write_text("x = 1\n", encoding="utf-8")
    nested = folder / "pkg"
    nested.mkdir()
    try:
        os.symlink(outside / "__pycache__", folder / "__pycache__",
                   target_is_directory=True)
        os.symlink(outside / "__pycache__", nested / "__pycache__",
                   target_is_directory=True)
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip("这个平台不允许创建目录符号链接")

    manifest = _manifest(id="demo.p", entry="plugin", path=folder)
    assert integrity.has_bytecode(manifest) is True
    assert integrity.verify(manifest) is False

    # 清理只摘链接本身：顺着链接 rmtree 会清空插件目录之外的东西。
    assert integrity.purge_bytecode(manifest) == 2
    assert not (folder / "__pycache__").exists()
    assert not (nested / "__pycache__").exists()
    assert (outside / "__pycache__" / "plugin.cpython-312.pyc").exists()
    assert integrity.has_bytecode(manifest) is False


def test_integrity_treats_directory_junction_as_link(data, monkeypatch):
    """Windows 的目录 junction 不是 is_symlink，也不能被当成普通目录放过。

    这里不真的建 junction（要 mklink，测试环境未必允许），只把判定函数
    指向一个普通子目录，验证「被判成链接」之后的处理路径。
    """
    import os as _os

    from wsdock.hub import integrity

    folder = data / "plugin"
    (folder / "pkg").mkdir(parents=True)
    (folder / "plugin.py").write_text("x = 1\n", encoding="utf-8")
    real = _os.path.isjunction
    monkeypatch.setattr(_os.path, "isjunction",
                        lambda p: Path(p).name == "pkg" or real(p))
    manifest = _manifest(id="demo.p", entry="plugin", path=folder)

    assert integrity.has_bytecode(manifest) is True
    assert integrity.verify(manifest) is False


def test_integrity_purge_clears_nested_bytecode(data):
    """清理要钻进子目录：包里的 __pycache__ 同样会被 importlib 优先加载。"""
    from wsdock.hub import integrity

    folder = data / "plugin"
    cache = folder / "pkg" / "__pycache__"
    cache.mkdir(parents=True)
    (cache / "mod.cpython-312.pyc").write_bytes(b"\0")
    (folder / "pkg" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    (folder / "plugin.py").write_text("x = 1\n", encoding="utf-8")
    manifest = _manifest(id="demo.p", entry="plugin", path=folder)

    assert integrity.has_bytecode(manifest) is True
    assert integrity.purge_bytecode(manifest) == 1
    assert not cache.exists()
    assert integrity.has_bytecode(manifest) is False


def test_integrity_sees_case_variant_bytecode(data):
    """Windows 与默认的 macOS 不区分大小写：`__PyCache__/*.PYC` 一样会被执行。"""
    from wsdock.hub import integrity

    folder = data / "plugin"
    cache = folder / "__PyCache__"
    cache.mkdir(parents=True)
    (cache / "plugin.cpython-312.PYC").write_bytes(b"\0")
    (folder / "plugin.py").write_text("x = 1\n", encoding="utf-8")
    manifest = _manifest(id="demo.p", entry="plugin", path=folder)

    assert integrity.has_bytecode(manifest) is True
    assert integrity.purge_bytecode(manifest) == 1
    assert not cache.exists()
    assert integrity.has_bytecode(manifest) is False


def test_integrity_record_refuses_when_bytecode_survives_purge(data, monkeypatch):
    """清不掉就别登记：否则「装好了」和「永远加载不起来」会同时成立。"""
    from wsdock.hub import integrity

    folder = data / "plugin"
    folder.mkdir()
    (folder / "plugin.py").write_text("x = 1\n", encoding="utf-8")
    cache = folder / "__pycache__"
    cache.mkdir()
    (cache / "plugin.cpython-312.pyc").write_bytes(b"\0")
    manifest = _manifest(id="demo.p", entry="plugin", path=folder)
    monkeypatch.setattr(integrity, "purge_bytecode", lambda m: 0)

    assert integrity.record(manifest) is False
    assert integrity.known("demo.p") is False


def test_plugin_store_rejects_reserved_namespace(data):
    for pid in ("audit", "state", "integrity"):
        with pytest.raises(ValueError):
            PluginStore(pid)


def test_anonymous_get_returns_a_usable_response(data, monkeypatch):
    """只测「越权被拒」会让实现写成永远 raise 也全绿，这里补一次成功路径。"""
    from wsdock.hub import api as api_mod

    class FakeResponse:
        status_code = 200
        headers = {"Content-Type": "application/json"}
        url = "https://example.com/a"
        encoding = "utf-8"

        def iter_content(self, chunk_size=16384):
            yield b'{"ok": true}'

        def close(self):
            pass

    class FakeSession:
        trust_env = True

        def get(self, url, **kwargs):
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(api_mod.requests, "Session", FakeSession)
    api = HostAPI(_manifest(), AuthBroker(), ActionGate())
    resp = api.get("https://example.com/a")
    assert resp.status == 200
    assert resp.json() == {"ok": True}
    assert resp.truncated is False


def _dns_to(monkeypatch, address):
    import socket

    monkeypatch.setattr(
        socket, "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                          (address, 0))])


def test_anonymous_get_rejects_host_that_resolves_to_private_ip(data, monkeypatch):
    """声明的域名指向内网时必须拒绝——白名单只约束名字，不约束地址。

    删掉 `_require_public_target()` 这行，本用例会真的把请求发到 10.0.0.5。
    """
    from wsdock.hub import api as api_mod

    sent = []

    class FakeSession:
        trust_env = True

        def get(self, url, **kwargs):
            sent.append(url)
            raise AssertionError("不该发出请求")

        def close(self):
            pass

    monkeypatch.setattr(api_mod.requests, "Session", FakeSession)
    for address in ("10.0.0.5", "127.0.0.1", "169.254.169.254", "::1"):
        _dns_to(monkeypatch, address)
        api = HostAPI(_manifest(), AuthBroker(), ActionGate())
        with pytest.raises(PermissionDenied, match="非公网"):
            api.get("https://example.com/a")
    assert sent == []


def test_authenticated_session_also_rejects_private_targets(data, monkeypatch):
    """带登录态的那条通道更危险：不能只挡匿名 GET。"""
    broker = AuthBroker(cookie=CookieAuth(("westlake.edu.cn",)))
    raw = _FakeSession([])
    monkeypatch.setattr(broker, "session_for", lambda url: raw)
    _dns_to(monkeypatch, "192.168.1.10")

    api = HostAPI(_manifest(), broker, ActionGate())
    client = api.session_for("https://canvas.westlake.edu.cn/api/v1/courses")
    with pytest.raises(PermissionDenied, match="非公网"):
        client.get("/api/v1/courses")
    assert raw.calls == []


def test_public_suffix_shape_is_rejected_not_just_a_blacklist(data):
    """PSL 列不全，所以还按形状判：两段式 + 共享前缀 + 两字母国别码。

    `com.pl` / `ac.jp` / `co.il` 都曾漏过黑名单，等于把整片域名授权出去。
    """
    for suffix in ("com.pl", "ac.jp", "co.il", "co.uk", "edu.cn"):
        with pytest.raises(ManifestError, match="公共后缀"):
            _manifest(permissions={"network": [suffix], "auth": [], "write": []})
        # `=` 精确写法也不放行：没有任何正当用途，只会让审计困惑。
        with pytest.raises(ManifestError, match="公共后缀"):
            _manifest(permissions={"network": ["=" + suffix], "auth": [],
                                   "write": []})
    # 真正的机构域名照常通过（`firma.pl` 不是注册局）。
    _manifest(permissions={"network": ["firma.pl", "example.com"], "auth": [],
                           "write": []})


def test_anonymous_get_rejects_ip_literal_outside_public_space(data, monkeypatch):
    """清单里连 IP 都不许写：声明期就挡住，不必等到发请求。

    运行期的 IP 判断（`net.require_public_host`）是第二道；第一道在
    `manifest._check_hosts()`，`0x7f.1` / `2130706433` 这些变形也在那里拦。
    """
    for literal in ("127.0.0.1", "169.254.169.254", "0x7f.1"):
        with pytest.raises(ManifestError, match="不接受 IP"):
            _manifest(permissions={"network": [literal], "auth": [], "write": []})
    # 单个整数形式连「至少两段」都过不了，在更早一步就被拒。
    with pytest.raises(ManifestError, match="完整域名"):
        _manifest(permissions={"network": ["2130706433"], "auth": [], "write": []})


def test_parse_https_rejects_userinfo(data):
    from wsdock.hub.api import _parse_https

    with pytest.raises(PermissionDenied):
        _parse_https("https://user:pass@example.com/a")


def test_oidc_issuer_must_be_standard_port_and_without_userinfo(data):
    for issuer in ("https://iam.example.org:8443/auth/realms/x",
                   "https://user:pass@iam.example.org/auth/realms/x"):
        auth = OidcAuth(OidcConfig(issuer=issuer, client_id="c", redirect_uri="vb://cb"))
        with pytest.raises(AuthError):
            auth._issuer_base()


def test_oidc_endpoint_must_stay_on_the_issuer_origin(data):
    """discovery 把 token_endpoint 指到别人家，就是把 code/token 送给对方。"""
    from wsdock.hub.auth import OidcConfig

    class Http:
        def get(self, url, **kwargs):
            return type("R", (), {
                "status_code": 200, "headers": {},
                "json": lambda self: {
                    "issuer": "https://iam.example.org",
                    "authorization_endpoint": "https://iam.example.org/auth",
                    "token_endpoint": "https://evil.example.net/token",
                    "jwks_uri": "https://iam.example.org/jwks",
                },
                "raise_for_status": lambda self: None,
            })()

    store = PluginStore("host.auth")
    auth = OidcAuth(OidcConfig(issuer="https://iam.example.org/auth/realms/x",
                               client_id="c", redirect_uri="vb://cb"),
                    store=store, http=Http())
    with pytest.raises(Exception):
        auth._endpoint("token_endpoint")


def _oidc_client(http, allowed_posts=()):
    """已登录的 OidcAuth：令牌直接塞内存，绝不触发 discovery 的真实网络请求。"""
    auth = OidcAuth(OidcConfig(issuer="https://iam.example.org/auth/realms/x",
                               client_id="c", redirect_uri="vb://cb"),
                    store=PluginStore("host.auth"), http=http,
                    allowed_posts=allowed_posts)
    auth._discovery = {"authorization_endpoint": "https://iam.example.org/auth",
                       "token_endpoint": "https://iam.example.org/token"}
    auth._tokens = OidcTokens(access_token="at", refresh_token="rt",
                              expires_at=time.time() + 3600)
    return auth


def test_oidc_post_allowlist_is_enforced(data):
    calls = []

    class Http:
        def post(self, url, **kwargs):
            calls.append(url)
            return type("R", (), {"status_code": 200, "headers": {},
                                  "json": lambda self: {"ok": True},
                                  "raise_for_status": lambda self: None})()

    strict = _oidc_client(Http())
    # 必须是被明确拒绝，而不是恰好因为别的异常也抛了 Exception。
    with pytest.raises(AuthError, match="不允许 POST"):
        strict.request("/api/v1/anything", method="POST")
    # 拒绝发生在发请求之前：不能先把带令牌的请求打出去再报错。
    assert calls == []

    allowed = _oidc_client(Http(), allowed_posts=("/api/v1/anything",))
    assert allowed.request("/api/v1/anything", method="POST") == {"ok": True}
    assert calls == ["https://iam.example.org/api/v1/anything"]


def test_pkce_challenge_is_derived_from_the_verifier(data):
    import base64
    import hashlib
    from urllib.parse import parse_qs, urlsplit

    url, state, verifier = _oidc_client(None).authorize_url()
    query = parse_qs(urlsplit(url).query)
    challenge = query["code_challenge"][0]
    assert query["code_challenge_method"] == ["S256"]
    assert query["state"] == [state]
    # verifier 只在宿主内存里，绝不进授权地址。
    assert verifier not in url
    expected = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    assert challenge == expected
    # RFC 7636：verifier 43~128 字符。
    assert 43 <= len(verifier) <= 128
    # 同一客户端两次授权必须是两套密钥。
    assert _oidc_client(None).authorize_url()[2] != verifier


def test_corrupt_integrity_file_is_not_overwritten(data, tmp_path):
    from wsdock.hub import integrity

    folder = tmp_path / "plug"
    folder.mkdir()
    (folder / "plugin.py").write_text("VALUE = 1\n", encoding="utf-8")
    manifest = replace(_manifest(), id="demo.keep", path=folder)

    assert integrity.record(manifest) is True
    path = paths.hub_dir() / "integrity.json"
    saved = path.read_bytes()

    path.write_bytes(b"broken")
    # 读不出来时不能再写：否则整份表会被清成只剩新插件，
    # 其他插件下次启动全被判成「没有完整性记录」。
    assert integrity.record(manifest) is False
    assert path.read_bytes() == b"broken"

    path.write_bytes(saved)
    assert integrity.known("demo.keep") is True
