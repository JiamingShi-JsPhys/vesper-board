"""插件框架：清单校验、权限拦截、存储隔离、写操作门、加载与 OIDC。"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from wsdock import paths, vault
from wsdock.hub import (ActionGate, ActionRequest, AuthBroker, CookieAuth,
                        HostAPI, HubRegistry, ManifestError, OidcAuth,
                        OidcConfig, PermissionDenied, PluginManifest,
                        PluginStore, parse)
from wsdock.hub.auth import OidcTokens


@pytest.fixture()
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "root_dir", lambda: tmp_path)
    vault.reset_cache()
    yield tmp_path
    vault.reset_cache()


def _manifest(**kw) -> PluginManifest:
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
    return parse(raw)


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

    def get(self, url, params=None, headers=None, timeout=15, allow_redirects=True):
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


def test_action_audit_is_encrypted(data):
    from wsdock.hub.actions import _audit_path

    gate = ActionGate()
    ticket = gate.propose(ActionRequest("demo.plugin", "demo.push", "提交", run=lambda: 1))
    gate.confirm(ticket.id)
    blob = _audit_path().read_bytes()
    assert blob[:4] == b"VBX1"
    assert b"demo.push" not in blob


# ------------------------------------------------------------------ 加载
def test_builtin_plugin_registers_and_reads(data):
    reg = HubRegistry(AuthBroker(), ActionGate())
    ids = [m.id for m in reg.manifests()]
    assert "vesper.clock" in ids
    views = reg.views()
    assert any(v["id"] == "today" for v in views)
    payload = reg.read_view("vesper.clock", "today")
    assert payload["kind"] == "list" and payload["items"]


def test_disabled_plugin_is_not_loaded(data):
    reg = HubRegistry(AuthBroker(), ActionGate())
    reg.refresh()
    reg.set_enabled("vesper.clock", False)
    reg.refresh()
    assert all(v["plugin"] != "vesper.clock" for v in reg.views())
    reg.set_enabled("vesper.clock", True)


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
