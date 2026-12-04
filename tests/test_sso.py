"""sso.renew_ams 的链路测试：不联网，全部用 stub 替换请求层。"""

from __future__ import annotations

import requests

from wsdock import sso


class _Resp:
    def __init__(self, status: int, headers: dict | None = None, text: str = "") -> None:
        self.status_code = status
        self.headers = headers or {}
        self.text = text


class _Stub:
    """只实现 _follow 用到的那几个接口。"""

    def __init__(self, replies: list[_Resp]) -> None:
        self.replies = list(replies)
        self.urls: list[str] = []
        self.cookies = requests.cookies.RequestsCookieJar()

    def get(self, url, **_kwargs):
        self.urls.append(url)
        return self.replies.pop(0)


def _ticket_page(token: str = "ST-1-abc") -> str:
    return ('<script>locationValue="https://ams.westlake.edu.cn/sso/login?ticket=%s";'
            "doSubmit()</script>" % token)


# --------------------------------------------------------------- _follow
def test_follow_upgrades_http_location_back_to_https():
    """后端把 Location 拼成 http 时不能拒跳，也不能真的降级。"""
    stub = _Stub([
        _Resp(301, {"Location": "http://ams.westlake.edu.cn/home/?ticket=ST-9-z"}),
        _Resp(200, {}, "<html></html>"),
    ])
    resp, url = sso._follow(stub, sso.ENTRY, 5)

    assert resp.status_code == 200
    assert url.startswith("https://ams.westlake.edu.cn/home/")
    assert stub.urls[1].startswith("https://")


def test_follow_refuses_to_leave_campus_domains():
    stub = _Stub([_Resp(302, {"Location": "https://evil.example.com/steal"})])
    resp, url = sso._follow(stub, sso.ENTRY, 5)

    assert resp.status_code == 302
    assert url == sso.ENTRY          # 停在原处，不跟着出去
    assert len(stub.urls) == 1


def test_follow_does_not_log_the_ticket_of_a_rejected_hop(caplog):
    """被拒的跳转里可能带 ?ticket=ST-…，日志只能记到路径。

    隐藏窗/续期链上的票根是一次性凭据；写进 dock.log 后，用户导出诊断
    日志就可能把它交给第三方。这里锁住「query 不进日志」。
    """
    stub = _Stub([_Resp(302, {
        "Location": "https://evil.example.com/steal?ticket=ST-123456-abcdefXYZ"})])

    with caplog.at_level("INFO", logger="wsdock.sso"):
        sso._follow(stub, sso.ENTRY, 5)

    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert "evil.example.com" in joined
    assert "ST-123456-abcdefXYZ" not in joined
    assert "ticket=" not in joined


# ------------------------------------------------------------- renew_ams
def test_renew_without_iam_session_is_a_noop(monkeypatch):
    monkeypatch.setattr(sso, "_iam_cookies", lambda: {})
    called: list[str] = []
    monkeypatch.setattr(sso, "_follow", lambda s, u, t: called.append(u) or (None, u))

    assert sso.renew_ams() == {}
    assert called == []


def test_renew_skips_one_time_reqid(monkeypatch):
    """REQID 是一次性握手 cookie，回放旧值会让 authenticate 页认为请求对不上。"""
    records = {"iam.westlake.edu.cn": [
        {"name": "usk", "value": "u-1"},
        {"name": "REQID", "value": "old"},
    ]}
    monkeypatch.setattr(sso.session_store, "load_cookie_records",
                        lambda include_expired=False: records)

    assert sso._iam_cookies() == {"usk": "u-1"}


def test_renew_returns_session_on_full_chain(monkeypatch):
    monkeypatch.setattr(sso, "_iam_cookies", lambda: {"usk": "u-1"})
    seen: list[str] = []

    def fake_follow(session, url, timeout):
        seen.append(url)
        if "cas/login" in url:
            return _Resp(200, {}, _ticket_page()), url
        session.cookies.set("SESSION", "s" * 36, domain="ams.westlake.edu.cn", path="/")
        return _Resp(200, {}, ""), url

    monkeypatch.setattr(sso, "_follow", fake_follow)
    monkeypatch.setattr(sso, "_works", lambda *a: True)

    cookies = sso.renew_ams()

    assert cookies == {"SESSION": "s" * 36}
    assert seen[0].startswith(sso.IAM_CAS)
    assert "ticket=ST-1-abc" in seen[1]


def test_renew_gives_up_when_cas_issues_no_ticket(monkeypatch):
    monkeypatch.setattr(sso, "_iam_cookies", lambda: {"usk": "u-1"})
    monkeypatch.setattr(sso, "_follow",
                        lambda s, u, t: (_Resp(200, {}, "请输入密码"), u))
    monkeypatch.setattr(sso, "_works", lambda *a: True)

    assert sso.renew_ams() == {}


def test_renew_gives_up_when_ticket_yields_no_session(monkeypatch):
    monkeypatch.setattr(sso, "_iam_cookies", lambda: {"usk": "u-1"})

    def fake_follow(session, url, timeout):
        if "cas/login" in url:
            return _Resp(200, {}, _ticket_page()), url
        return _Resp(200, {}, ""), url          # 没设任何 cookie

    monkeypatch.setattr(sso, "_follow", fake_follow)
    monkeypatch.setattr(sso, "_works", lambda *a: True)

    assert sso.renew_ams() == {}


def test_renew_rejects_session_that_fails_self_check(monkeypatch):
    """拿到 cookie 不等于能用——必须真的调通 home/index。"""
    monkeypatch.setattr(sso, "_iam_cookies", lambda: {"usk": "u-1"})

    def fake_follow(session, url, timeout):
        if "cas/login" in url:
            return _Resp(200, {}, _ticket_page()), url
        session.cookies.set("SESSION", "s" * 36, domain="ams.westlake.edu.cn", path="/")
        return _Resp(200, {}, ""), url

    monkeypatch.setattr(sso, "_follow", fake_follow)
    monkeypatch.setattr(sso, "_works", lambda *a: False)

    assert sso.renew_ams() == {}


def test_renew_survives_network_errors(monkeypatch):
    monkeypatch.setattr(sso, "_iam_cookies", lambda: {"usk": "u-1"})

    def boom(*_a, **_kw):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(sso, "_follow", boom)

    assert sso.renew_ams() == {}
