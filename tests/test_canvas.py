"""Offline tests for the Canvas client — no network, no real token."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

from wsdock.canvas import CanvasClient, CanvasError
from wsdock.models import Assignment


@pytest.fixture(autouse=True)
def _offline_dns(monkeypatch):
    """桩掉 DNS 解析本身，而不是桩掉 `_resolve_public`。

    以前是把 `_resolve_public` 整个换掉：于是「域名解析到内网」这条唯一的
    SSRF 防护在测试里根本不会执行，删掉它测试照样全绿。现在让真实函数跑，
    只是让所有域名解析到一个公网地址。
    """
    import socket

    real = socket.getaddrinfo

    def fake(host, port, *args, **kwargs):
        try:
            socket.inet_aton(host)          # IP 字面量：交给真实解析
        except OSError:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                     ("93.184.216.34", 0))]
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake)


def resp(status=200, json_data=None, headers=None, text=""):
    return SimpleNamespace(
        status_code=status,
        headers=headers or {},
        json=lambda: json_data,
        text=text,
    )


def test_next_link_parses_rel_next():
    header = ('<https://canvas.westlake.edu.cn/api/v1/courses?page=2>; rel="next", '
              '<https://canvas.westlake.edu.cn/api/v1/courses?page=1>; rel="current"')
    assert CanvasClient._next_link(header).endswith("page=2")
    assert CanvasClient._next_link('') is None


def test_next_link_ignores_host_extension_values():
    # 相对值拼在 base 后面会变成 https://canvas.example.edu@evil.example
    assert CanvasClient._next_link('<@evil.example/api?page=2>; rel="next"') is None
    assert CanvasClient._next_link(
        '<.evil.example\\@canvas.example.edu/x>; rel="next"') is None


def test_request_relative_path_cannot_extend_host(monkeypatch):
    client = CanvasClient("https://canvas.example.edu", "tok")
    seen = {}

    def fake_request(session_self, method, url, **kwargs):
        seen["url"] = url
        return resp(200, {})

    monkeypatch.setattr(requests.Session, "request", fake_request)
    client._request("GET", "@evil.example/api?page=2")

    assert seen["url"].startswith("https://canvas.example.edu/")
    assert "evil.example" not in seen["url"].split("://", 1)[1].split("/", 1)[0]


def test_assignments_include_submitted_and_sort_by_due():
    client = CanvasClient("https://canvas.example.edu", "tok")
    now = datetime.now(timezone.utc)

    courses = [{"id": 1, "name": "微积分 II"}, {"id": 2, "name": "线性代数"}]
    per_course = {
        1: [
            {"id": 11, "name": "已交的", "due_at": (now + timedelta(days=1)).isoformat(),
             "submission_types": ["online_upload"],
             "submission": {"workflow_state": "submitted", "submitted_at": now.isoformat()}},
            {"id": 12, "name": "要交的", "due_at": (now + timedelta(hours=5)).isoformat(),
             "submission_types": ["online_upload"], "submission": {"workflow_state": "unsubmitted"}},
            {"id": 13, "name": "太远的", "due_at": (now + timedelta(days=400)).isoformat(),
             "submission_types": ["online_upload"], "submission": {"workflow_state": "unsubmitted"}},
        ],
        2: [
            {"id": 21, "name": "没截止的", "due_at": None,
             "submission_types": ["online_text_entry"], "submission": {"workflow_state": "unsubmitted"}},
            {"id": 22, "name": "过期的", "due_at": (now - timedelta(days=2)).isoformat(),
             "submission_types": ["online_upload"], "submission": {"workflow_state": "unsubmitted"}},
        ],
    }

    with patch.object(CanvasClient, "courses", return_value=courses), \
         patch.object(CanvasClient, "_paginate", side_effect=lambda path, params=None: per_course[int(path.split("/")[4])]):
        items = client.assignments()

    titles = [a.title for a in items]
    assert titles == ["过期的", "要交的", "已交的", "没截止的"]
    submitted = [a for a in items if a.title == "已交的"][0]
    assert submitted.is_submitted is True
    assert submitted.submitted_at is not None
    assert all(isinstance(a, Assignment) for a in items)
    assert items[1].days_left is not None and 0.1 < items[1].days_left < 0.3


def test_submit_file_runs_three_step_flow(tmp_path):
    client = CanvasClient("https://canvas.example.edu", "tok")
    work = tmp_path / "作业.pdf"
    work.write_bytes(b"%PDF-1.4 fake")

    assignment = Assignment(
        id=99, course_id=7, course_name="物理", title="实验报告",
        due_at=None, html_url="", submitted=False, graded=False,
        submission_types=["online_upload"],
    )

    calls: list[tuple[str, str]] = []

    def fake_request(method, path, **kwargs):
        calls.append((method, path))
        if path.endswith("/files"):
            return resp(200, {"upload_url": "https://upload.example/abc",
                              "upload_params": {"key": "x", "policy": "y"}})
        if path.endswith("/submissions"):
            return resp(201, {"id": 4242, "workflow_state": "submitted"})
        raise AssertionError(f"unexpected {path}")

    uploaded = resp(200, {"id": 555})

    with patch.object(CanvasClient, "_request", side_effect=fake_request), \
         patch("requests.Session.post", return_value=uploaded) as post:
        result = client.submit_file(assignment, work)

    assert result["id"] == 4242
    # 学生没有课程文件写权限，建上传必须走作业提交专用接口
    assert calls[0][1].endswith("/api/v1/courses/7/assignments/99/submissions/self/files")
    assert calls[1][1].endswith("/api/v1/courses/7/assignments/99/submissions")
    assert post.call_args.args[0] == "https://upload.example/abc"


def test_submit_reports_canvas_error(tmp_path):
    client = CanvasClient("https://canvas.example.edu", "tok")
    work = tmp_path / "a.txt"
    work.write_text("x")
    assignment = Assignment(1, 1, "c", "t", None, "", False, False, ["online_upload"])

    with patch.object(CanvasClient, "_request", return_value=resp(422, {}, text="no link")):
        with pytest.raises(CanvasError):
            client.submit_file(assignment, work)


def test_401_becomes_readable_error():
    client = CanvasClient("https://canvas.example.edu", "bad")
    with patch.object(CanvasClient, "_request", return_value=resp(401, {"errors": []})):
        with pytest.raises(CanvasError, match="登录已失效"):
            client._get_json("/api/v1/courses")


# ----------------------------------------------------- 重定向与线程隔离
class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.headers: dict = {}
        self.calls: list[tuple] = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.responses.pop(0)


def _redirect(location: str):
    return resp(302, headers={"Location": location})


def test_request_follows_same_origin_https_redirect():
    client = CanvasClient("https://canvas.example.edu", "tok")
    client.session = FakeSession([
        _redirect("/api/v1/courses?page=2"),
        resp(200, {"ok": True}),
    ])

    out = client._request("GET", "/api/v1/courses")

    assert out.status_code == 200
    assert client.session.calls[0][2]["allow_redirects"] is False
    assert client.session.calls[1][1] == (
        "https://canvas.example.edu/api/v1/courses?page=2")


def test_request_refuses_http_downgrade_redirect():
    client = CanvasClient("https://canvas.example.edu", "tok")
    client.session = FakeSession([
        _redirect("http://canvas.example.edu/api/v1/courses"),
    ])

    with pytest.raises(CanvasError, match="不安全的重定向"):
        client._request("GET", "/api/v1/courses")


def test_request_refuses_cross_origin_redirect():
    client = CanvasClient("https://canvas.example.edu", "tok")
    client.session = FakeSession([
        _redirect("https://evil.example/collect"),
    ])

    with pytest.raises(CanvasError, match="不安全的重定向"):
        client._request("GET", "/api/v1/courses")


def test_request_refuses_redirect_on_write():
    client = CanvasClient("https://canvas.example.edu", "tok")
    client.session = FakeSession([
        _redirect("https://canvas.example.edu/login"),
    ])

    with pytest.raises(CanvasError, match="写入请求"):
        client._request("POST", "/api/v1/courses/1/assignments")


def test_pool_gets_its_own_session():
    client = CanvasClient("https://canvas.example.edu", "tok",
                          cookies={"_session": "abc"})

    clone = client._clone_session()
    assert clone is not client.session
    assert clone.headers.get("Authorization") == "Bearer tok"
    assert {c.name: c.value for c in clone.cookies} == {"_session": "abc"}
    clone.close()

    with client._pool_scope() as scoped:
        assert scoped is not client.session
        assert client._active_session() is scoped
    assert client._active_session() is client.session


def test_session_auth_adds_csrf_only_for_writes():
    client = CanvasClient("https://canvas.example.edu", cookies={"_canvas_session": "abc"})
    client.csrf = "csrf-123"
    captured = {}

    def fake_request(method, url, **kwargs):
        captured[method] = kwargs.get("headers", {})
        return SimpleNamespace(status_code=200, headers={}, json=lambda: [], text="")

    with patch.object(client.session, "request", side_effect=fake_request):
        client._request("GET", "/api/v1/courses")
        client._request("POST", "/api/v1/courses/1/files", json={"name": "a"})

    assert "X-CSRF-Token" not in captured["GET"]
    assert captured["POST"].get("X-CSRF-Token") == "csrf-123"


def test_csrf_is_read_from_cookie_when_meta_missing():
    """拿不到首页时必须退回 cookie 里的 CSRF。

    注意补丁要打在 `session.request` 上：`_ensure_csrf()` 走的是
    `_request()`（内部调 `session.request`），打 `session.get` 不会生效，
    测试会真的连 canvas.example.edu 并等完三次重试退避。
    """
    client = CanvasClient("https://canvas.example.edu", cookies={"_canvas_session": "abc"})
    client.session.cookies.set("_csrf_token", "%2Ffrom-cookie%3D",
                               domain="canvas.example.edu", path="/")
    calls = []

    def offline(method, url, **kwargs):
        calls.append(method)
        raise requests.ConnectionError("offline")

    with patch.object(client.session, "request", side_effect=offline), \
            patch("wsdock.canvas.time.sleep"):
        client._ensure_csrf()

    assert calls, "没有发出请求，这个用例根本没走到 fallback"
    assert len(calls) > 1, "GET 应当重试，说明走的是 _request 的重试链"
    # cookie 里是拼进 Set-Cookie 的百分号编码版本，必须解码后再放进请求头
    assert client.csrf == "/from-cookie="


def test_csrf_prefers_the_meta_tag_when_the_page_has_one():
    client = CanvasClient("https://canvas.example.edu", cookies={"_canvas_session": "abc"})
    client.session.cookies.set("_csrf_token", "from-cookie",
                               domain="canvas.example.edu", path="/")
    page = SimpleNamespace(status_code=200, headers={}, text=(
        '<html><head><meta name="csrf-token" content="from-meta"></head></html>'))

    with patch.object(client.session, "request", return_value=page):
        client._ensure_csrf()

    assert client.csrf == "from-meta"


def test_html_to_text_strips_markup():
    from wsdock.canvas import html_to_text
    html = "<p>交一份 <b>PDF</b>。</p><ul><li>页数 ≤ 5</li></ul><img src='x'>"
    text = html_to_text(html)
    assert "PDF" in text and "页数" in text and "≤ 5" in text
    assert "<" not in text


def test_extract_file_ids_dedupes_and_ignores_other_links():
    from wsdock.canvas import extract_file_ids
    html = ('<a href="/courses/1/files/42/download">a</a>'
            '<a href="/courses/1/files/42">b</a>'
            '<a href="/files/7">c</a><a href="/courses/1/modules">d</a>')
    assert extract_file_ids(html) == [42, 7]


def test_extract_file_ids_is_linear_in_the_number_of_links():
    """两万个链接必须毫秒级完成。

    去重若退回 `list` 的 `fid not in seen`，比较次数是平方级（2 万 → 2 亿次），
    在 UI 线程上要卡好几秒；作业描述来自服务器，长度可到 2 MB。
    """
    import time as _time

    from wsdock.canvas import extract_file_ids

    html = "".join('<a href="/files/%d">x</a>' % i for i in range(20000))
    started = _time.perf_counter()
    ids = extract_file_ids(html)
    elapsed = _time.perf_counter() - started
    assert len(ids) == 20000
    assert elapsed < 0.5, "去重退化成平方级了：%.2fs" % elapsed


def test_assignment_detail_resolves_attachments():
    client = CanvasClient("https://canvas.example.edu", "tok")
    assignment = Assignment(99, 7, "物理", "实验报告", None, "", False, False, ["online_upload"])

    def fake_get_json(path, params=None):
        if path.endswith("/assignments/99"):
            return {"description": '<p>交一份报告</p><a href="/courses/7/files/5">模板</a>'}
        if path == "/api/v1/files/5":
            return {"id": 5, "display_name": "template.pdf", "size": 2048,
                    "content-type": "application/pdf", "url": "https://files.example/5"}
        raise AssertionError("unexpected " + path)

    with patch.object(CanvasClient, "_get_json", side_effect=fake_get_json), \
            patch.object(CanvasClient, "_paginate", return_value=[]):
        detail = client.assignment_detail(assignment)

    assert "交一份报告" in detail.description
    assert len(detail.attachments) == 1
    assert detail.attachments[0].name == "template.pdf"
    assert detail.attachments[0].size_text == "2 KB"


def test_assignment_detail_reads_available_date():
    """作业详情要带上 Canvas 的 unlock_at / lock_at（Available from / until）。"""
    client = CanvasClient("https://canvas.example.edu", "tok")
    assignment = Assignment(99, 7, "物理", "实验报告", None, "", False, False, ["online_upload"])

    def fake_get_json(path, params=None):
        if path.endswith("/assignments/99"):
            return {"description": "", "unlock_at": "2026-12-20T08:30:00Z",
                    "lock_at": "2026-12-26T15:59:00Z",
                    "due_at": "2026-12-15T23:59:00Z"}
        raise AssertionError("unexpected " + path)

    with patch.object(CanvasClient, "_get_json", side_effect=fake_get_json), \
            patch.object(CanvasClient, "_paginate", return_value=[]):
        detail = client.assignment_detail(assignment)

    assert detail.assignment.available_at is not None
    assert detail.assignment.available_at.strftime("%Y-%m-%d %H:%M") == "2026-12-20 08:30"
    assert detail.assignment.available_until is not None
    assert detail.assignment.available_until > detail.assignment.available_at
    # 不要就地改调用方传进来的对象：列表里的快照可以继续用。
    assert assignment.available_at is None
    assert assignment.available_until is None


def test_assignments_parse_available_date():
    client = CanvasClient("https://canvas.example.edu", "tok")
    now = datetime.now(timezone.utc)
    courses = [{"id": 1, "name": "微积分 II"}]
    rows = [{
        "id": 11, "name": "限时开放", "due_at": (now + timedelta(days=1)).isoformat(),
        "unlock_at": (now + timedelta(days=2)).isoformat(),
        "lock_at": (now + timedelta(days=4)).isoformat(),
        "submission_types": ["online_upload"],
        "submission": {"workflow_state": "unsubmitted"},
    }]

    with patch.object(CanvasClient, "courses", return_value=courses), \
         patch.object(CanvasClient, "_paginate", return_value=rows):
        items = client.assignments()

    assert items[0].available_at is not None
    assert items[0].available_until is not None
    assert items[0].available_at > items[0].due_at
    assert items[0].available_until > items[0].available_at


def test_missing_file_is_skipped_not_fatal():
    client = CanvasClient("https://canvas.example.edu", "tok")
    assignment = Assignment(99, 7, "物理", "实验报告", None, "", False, False, ["online_upload"])

    def fake_get_json(path, params=None):
        if path.endswith("/assignments/99"):
            return {"description": '<a href="/courses/7/files/5">x</a>'}
        return {}

    with patch.object(CanvasClient, "_get_json", side_effect=fake_get_json), \
            patch.object(CanvasClient, "_paginate", return_value=[]):
        detail = client.assignment_detail(assignment)
    assert detail.attachments == []


# --------------------------------------------------------- 凭据不外发
#
# 这一组测试存在的理由：Canvas 的上传/下载地址可能指向对象存储的另一个域名，
# 那里只需要 URL 里的签名。带着 Bearer token 或会话 cookie 过去就是泄露。

def test_injected_cookies_are_bound_to_canvas_host():
    client = CanvasClient("https://canvas.westlake.edu.cn",
                          cookies={"_canvas_session": "abc", "_csrf_token": "def"})
    jar = list(client.session.cookies)
    assert jar, "cookie 应该被注入"
    # 空 domain 的 cookie 会被 http.cookiejar 发给任意主机
    assert all(cookie.domain == "canvas.westlake.edu.cn" for cookie in jar)


def test_request_refuses_cross_origin_absolute_url():
    client = CanvasClient("https://canvas.example.edu", "tok")
    with pytest.raises(CanvasError, match="Canvas 之外"):
        client._request("GET", "https://evil.example.net/api/v1/courses")


def test_upload_uses_credential_free_session(tmp_path):
    client = CanvasClient("https://canvas.example.edu", "TOPSECRET",
                          cookies={"_canvas_session": "SESS"})
    work = tmp_path / "报告.pdf"
    work.write_bytes(b"%PDF-1.4")
    assignment = Assignment(99, 7, "物理", "实验报告", None, "", False, False,
                            ["online_upload"])

    def fake_request(method, path, **kwargs):
        if path.endswith("/files"):
            return resp(200, {"upload_url": "https://bucket.example.net/abc",
                              "upload_params": {"key": "x"}})
        if path.endswith("/submissions"):
            return resp(201, {"id": 1})
        raise AssertionError(path)

    seen = {}

    def fake_post(session_self, url, **kwargs):
        seen["authorization"] = session_self.headers.get("Authorization")
        seen["cookies"] = list(session_self.cookies)
        return resp(200, {"id": 555})

    with patch.object(CanvasClient, "_request", side_effect=fake_request), \
         patch("wsdock.canvas.TransferSession.post", fake_post):
        client.submit_file(assignment, work)

    assert seen["authorization"] is None, "上传不应带 Bearer token"
    assert seen["cookies"] == [], "上传不应带 Canvas 会话 cookie"


def test_upload_to_canvas_local_storage_keeps_credentials(tmp_path):
    """本校 Canvas 用本地存储时，upload_url 就在 Canvas 自己身上。

    校内域名常解析到 10.x/172.x，按「公网地址」校验会把所有上传拒掉。
    同源上传必须带会话 cookie 与 CSRF，否则 /files/:id 不认。
    """
    client = CanvasClient("https://canvas.westlake.edu.cn",
                          cookies={"_canvas_session": "SESS"})
    work = tmp_path / "习题.pdf"
    work.write_bytes(b"%PDF-1.4")
    assignment = Assignment(99, 7, "物理", "习题", None, "", False, False,
                            ["online_upload"])

    def fake_request(method, path, **kwargs):
        if path == "/":
            return resp(200, text='<meta name="csrf-token" content="csrf-token">')
        if path.endswith("/files"):
            return resp(200, {
                "upload_url": "/files/123",
                "upload_params": {"authenticity_token": "upload-token"},
            })
        if path.endswith("/create_success"):
            return resp(200, {"id": 555})
        if path.endswith("/submissions"):
            return resp(201, {"id": 1})
        raise AssertionError(path)

    seen = {}

    def fake_post(session_self, url, **kwargs):
        seen["url"] = url
        seen["cookies"] = [(c.name, c.value) for c in session_self.cookies]
        seen["headers"] = dict(kwargs.get("headers") or {})
        seen["data"] = dict(kwargs.get("data") or {})
        seen["files"] = kwargs.get("files") or {}
        seen["authorization"] = session_self.headers.get("Authorization")
        return resp(302, headers={"Location": "/files/123/create_success"})

    with patch.object(CanvasClient, "_request", side_effect=fake_request), \
         patch("requests.Session.post", fake_post), \
         patch("wsdock.canvas._require_public_https",
               side_effect=AssertionError("同源上传不应做公网地址校验")):
        client.submit_file(assignment, work)

    assert seen["url"] == "https://canvas.westlake.edu.cn/files/123"
    assert ("_canvas_session", "SESS") in seen["cookies"]
    assert seen["authorization"] is None
    # CSRF 必须从首页真正取到（上面没有预置 client.csrf）
    assert seen["headers"].get("X-CSRF-Token") == "csrf-token"
    assert seen["data"]["authenticity_token"] == "upload-token"
    assert "file" in seen["files"]


def test_upload_rejects_userinfo_disguised_as_canvas(tmp_path):
    """反斜杠 + userinfo 会让 urlsplit 误以为 host 是 Canvas。

    requests 实际连的是 evil.example；这种地址必须在发出任何请求前拒绝。
    """
    client = CanvasClient("https://canvas.example.edu", "TOPSECRET")
    work = tmp_path / "a.txt"
    work.write_text("x")
    assignment = Assignment(1, 1, "c", "t", None, "", False, False, ["online_upload"])

    def fake_request(method, path, **kwargs):
        return resp(200, {
            "upload_url": "https://evil.example\\@canvas.example.edu/files/1",
            "upload_params": {},
        })

    with patch.object(CanvasClient, "_request", side_effect=fake_request), \
         patch("requests.Session.post",
               side_effect=AssertionError("不应向伪装地址发出请求")):
        with pytest.raises(CanvasError, match="用户名/密码"):
            client.submit_file(assignment, work)


def test_upload_to_lookalike_host_gets_no_credentials(tmp_path):
    """后缀相似的域名不是 Canvas，必须走无凭据通道。"""
    client = CanvasClient("https://canvas.example.edu", "TOPSECRET",
                          cookies={"_canvas_session": "SESS"})
    work = tmp_path / "a.txt"
    work.write_text("x")
    assignment = Assignment(1, 1, "c", "t", None, "", False, False, ["online_upload"])
    seen = {}

    def fake_request(method, path, **kwargs):
        if path.endswith("/files"):
            return resp(200, {
                "upload_url": "https://canvas.example.edu.evil.example/files/1",
                "upload_params": {},
            })
        if path.endswith("/submissions"):
            return resp(201, {"id": 1})
        raise AssertionError(path)

    def fake_post(session_self, url, **kwargs):
        seen["authorization"] = session_self.headers.get("Authorization")
        seen["cookies"] = list(session_self.cookies)
        return resp(200, {"id": 555})

    with patch.object(CanvasClient, "_request", side_effect=fake_request), \
         patch("wsdock.canvas.TransferSession.post", fake_post):
        client.submit_file(assignment, work)

    assert seen["authorization"] is None
    assert seen["cookies"] == []


def test_upload_401_reports_expired_canvas_login(tmp_path):
    client = CanvasClient("https://canvas.example.edu", "tok")
    work = tmp_path / "a.txt"
    work.write_text("x")
    assignment = Assignment(1, 1, "c", "t", None, "", False, False, ["online_upload"])

    def fake_request(method, path, **kwargs):
        return resp(200, {"upload_url": "/files/1", "upload_params": {}})

    with patch.object(CanvasClient, "_request", side_effect=fake_request), \
         patch("requests.Session.post", return_value=resp(401)):
        with pytest.raises(CanvasError, match="登录已失效"):
            client.submit_file(assignment, work)


def test_upload_redirect_to_login_reports_expired_session(tmp_path):
    client = CanvasClient("https://canvas.example.edu", "tok")
    work = tmp_path / "a.txt"
    work.write_text("x")
    assignment = Assignment(1, 1, "c", "t", None, "", False, False, ["online_upload"])

    def fake_request(method, path, **kwargs):
        return resp(200, {"upload_url": "/files/1", "upload_params": {}})

    with patch.object(CanvasClient, "_request", side_effect=fake_request), \
         patch("requests.Session.post",
               return_value=resp(302, headers={"Location": "/login"})):
        with pytest.raises(CanvasError, match="登录已失效"):
            client.submit_file(assignment, work)


def test_upload_rejects_external_location_callback(tmp_path):
    client = CanvasClient("https://canvas.example.edu", "tok")
    work = tmp_path / "a.txt"
    work.write_text("x")
    assignment = Assignment(1, 1, "c", "t", None, "", False, False, ["online_upload"])

    class Up:
        status_code = 302
        headers = {"Location": "https://evil.example.net/steal"}

        def json(self):
            raise ValueError

    def fake_request(method, path, **kwargs):
        return resp(200, {"upload_url": "https://bucket.example.net/abc",
                          "upload_params": {"key": "x"}})

    with patch.object(CanvasClient, "_request", side_effect=fake_request), \
         patch("wsdock.canvas.TransferSession.post", lambda *a, **k: Up()):
        with pytest.raises(CanvasError, match="外部回调地址"):
            client.submit_file(assignment, work)


def test_external_download_uses_credential_free_session(tmp_path):
    from wsdock.models import Attachment

    client = CanvasClient("https://canvas.example.edu", "TOPSECRET",
                          cookies={"_canvas_session": "SESS"})
    attachment = Attachment(id=3, name="讲义.pdf", size=5,
                            content_type="application/pdf",
                            url="https://files.example.net/讲义.pdf")
    seen = {}

    class FakeResp:
        status_code = 200

        def iter_content(self, chunk_size=65536):
            yield b"hello"

        def close(self):
            pass

    def fake_get(session_self, url, **kwargs):
        seen["authorization"] = session_self.headers.get("Authorization")
        seen["cookies"] = list(session_self.cookies)
        return FakeResp()

    with patch("wsdock.canvas.TransferSession.get", fake_get):
        target = client.download(attachment, tmp_path)

    assert target.read_bytes() == b"hello"
    assert seen["authorization"] is None
    assert seen["cookies"] == []


def test_safe_filename_handles_windows_quirks():
    from wsdock.canvas import _safe_filename

    assert _safe_filename("../../etc/passwd", "f") == "_.._etc_passwd"
    assert "/" not in _safe_filename(r"a/b\c.txt", "f")
    assert _safe_filename("CON.pdf", "f") == "_CON.pdf"
    assert _safe_filename("nul", "f") == "_nul"
    assert _safe_filename("a\x00b.txt", "f") == "a_b.txt"
    assert _safe_filename("..", "fallback") == "fallback"
    long_name = _safe_filename("x" * 400 + ".pdf", "f")
    assert len(long_name) <= 165 and long_name.endswith(".pdf")


def test_course_list_is_fetched_once_per_client():
    """assignments / grades / 公告共用同一份课程列表（审计 O3）。"""
    client = CanvasClient("https://canvas.example.edu", "tok")
    calls = []

    def fake_paginate(path, params=None):
        calls.append((path, params))
        return [{"id": 1, "name": "微积分",
                 "enrollments": [{"computed_current_score": 90}]}]

    client._paginate = fake_paginate          # type: ignore[assignment]
    assert client.courses() == client.courses()
    assert len(calls) == 1
    assert "total_scores" in calls[0][1]["include[]"]


def test_grades_reuse_the_cached_course_rows(monkeypatch):
    client = CanvasClient("https://canvas.example.edu", "tok")
    calls = []

    def fake_paginate(path, params=None):
        calls.append(path)
        return [{"id": 1, "name": "微积分",
                 "enrollments": [{"computed_current_score": 90}]}]

    client._paginate = fake_paginate          # type: ignore[assignment]
    monkeypatch.setattr(client, "_graded_items", lambda cid: [])
    grades = client.grades()
    assert len(calls) == 1                   # 只拉了课程列表，没有第二次 courses
    assert grades[0].current == 90


def test_external_download_rejects_http_redirect(tmp_path):
    from wsdock.models import Attachment

    client = CanvasClient("https://canvas.example.edu", "tok")
    attachment = Attachment(id=3, name="a.pdf", size=1,
                            url="https://files.example.net/a.pdf")

    class Redirect:
        status_code = 302
        headers = {"Location": "http://files.example.net/a.pdf"}

        def close(self):
            pass

    with patch("wsdock.canvas.TransferSession.get", lambda *a, **k: Redirect()):
        with pytest.raises(CanvasError, match="非 https"):
            client.download(attachment, tmp_path)


# ------------------------------------------------------------ 写请求与 SSRF
class _Resp:
    def __init__(self, status=200, headers=None):
        self.status_code = status
        self.headers = headers or {}

    def close(self):
        pass


def test_post_is_never_retried_on_5xx():
    client = CanvasClient("https://canvas.example.edu", "tok")
    session = FakeSession([_Resp(500), _Resp(200)])
    client.session = session

    out = client._request("POST", "/api/v1/courses/1/assignments")

    assert out.status_code == 500
    assert len(session.calls) == 1, "写请求不能自动重发"


def test_post_network_error_is_not_retried():
    client = CanvasClient("https://canvas.example.edu", "tok")
    calls = []

    def boom(method, url, **kwargs):
        calls.append(url)
        raise requests.ConnectionError("reset")

    client.session = SimpleNamespace(request=boom)
    with pytest.raises(CanvasError):
        client._request("POST", "/api/v1/submit")
    assert len(calls) == 1


def test_get_network_error_is_retried():
    client = CanvasClient("https://canvas.example.edu", "tok")
    calls = []

    def flaky(method, url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            raise requests.ConnectionError("reset")
        return _Resp(200)

    client.session = SimpleNamespace(request=flaky)
    with patch("wsdock.canvas.time.sleep"):
        assert client._request("GET", "/api/v1/courses").status_code == 200
    assert len(calls) == 2


def test_download_stops_at_declared_size_and_removes_partial_file(tmp_path):
    from wsdock.models import Attachment

    client = CanvasClient("https://canvas.example.edu", "tok")
    attachment = Attachment(id=3, name="big.bin", size=3,
                            url="https://files.example.net/big.bin")

    class Big:
        status_code = 200
        headers = {}

        def iter_content(self, chunk_size=65536):
            yield b"abcdefghij"

        def close(self):
            pass

    with patch("wsdock.canvas.TransferSession.get", lambda *a, **k: Big()):
        with pytest.raises(CanvasError, match="大小"):
            client.download(attachment, tmp_path)
    assert not (tmp_path / "big.bin").exists(), "失败时不能留下半截文件"
    # 真正的半截文件叫 big.bin.part；上面那条断言只证明「没改名成正式文件」。
    assert not (tmp_path / "big.bin.part").exists(), "半截的 .part 也必须删掉"


def test_download_rejects_domain_that_resolves_to_private_ip(monkeypatch):
    """附件服务器把域名解析到内网时必须拒绝（字面量之外的另一条路径）。"""
    import socket

    from wsdock.canvas import _resolve_public

    monkeypatch.setattr(
        socket, "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                          ("10.0.0.5", 0))])
    with pytest.raises(CanvasError, match="非公网"):
        _resolve_public("files.example.net", 443)


def test_download_rejects_mixed_public_and_private_records(monkeypatch):
    """一条 A 记录是公网、另一条是内网：不能「有一条公网就放行」。"""
    import socket

    from wsdock.canvas import _resolve_public

    monkeypatch.setattr(
        socket, "getaddrinfo",
        lambda *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0)),
        ])
    with pytest.raises(CanvasError, match="非公网"):
        _resolve_public("files.example.net", 443)


def test_download_accepts_standard_port_and_https():
    """只测「坏的被拒」会把实现写成 return False 也全绿，这里补正向对照。"""
    from wsdock.canvas import _require_public_https

    _require_public_https("https://files.example.net/a.bin")
    _require_public_https("https://files.example.net:443/a.bin")


def test_download_rejects_userinfo():
    from wsdock.canvas import _require_public_https

    with pytest.raises(CanvasError):
        _require_public_https("https://user:pass@files.example.net/a.bin")


def test_download_rejects_private_target():
    from wsdock.canvas import _require_public_https

    for url in ("https://127.0.0.1/a", "https://10.0.0.5/a",
                "https://169.254.169.254/latest/meta-data",
                "https://[::1]/a", "https://[::ffff:127.0.0.1]/a"):
        with pytest.raises(CanvasError, match="非公网"):
            _require_public_https(url)


def test_download_rejects_nonstandard_port():
    from wsdock.canvas import _require_public_https

    with pytest.raises(CanvasError, match="端口"):
        _require_public_https("https://files.example.net:8443/a")


def test_upload_target_must_be_public(tmp_path):
    client = CanvasClient("https://canvas.example.edu", "tok")
    work = tmp_path / "a.txt"
    work.write_text("x")
    assignment = Assignment(1, 1, "c", "t", None, "", False, False, ["online_upload"])

    def fake_request(method, path, **kwargs):
        return resp(200, {"upload_url": "https://127.0.0.1/steal",
                          "upload_params": {}})

    with patch.object(CanvasClient, "_request", side_effect=fake_request):
        with pytest.raises(CanvasError, match="非公网"):
            client.submit_file(assignment, work)


# ------------------------------------------------------------------ 提交回查
def _assignment():
    return Assignment(id=11, course_id=7, course_name="课", title="作业",
                      due_at=None, html_url="", submitted=False, graded=False,
                      submission_types=["online_upload"])


def test_resubmit_failure_does_not_reuse_an_older_submission(monkeypatch, tmp_path):
    """以前只要查到「有提交」就当成功：作业以前交过的话，一次失败的重新提交
    会被报成「已提交（N 个文件）」，而文件其实没挂上。"""
    client = CanvasClient("https://canvas.example.edu", "tok")
    work = tmp_path / "a.txt"
    work.write_text("x", encoding="utf-8")

    monkeypatch.setattr(client, "_upload_one", lambda a, p: 42)
    monkeypatch.setattr(client, "_request",
                        lambda *a, **k: (_ for _ in ()).throw(CanvasError("reset")))
    monkeypatch.setattr(client, "_submission_now", lambda a: {
        "submitted_at": "2020-01-01T00:00:00Z",
        "workflow_state": "submitted",
        "attachments": [{"id": 42}],
    })

    with pytest.raises(CanvasError, match="reset"):
        client.submit_files(_assignment(), [work])


def test_resubmit_reuses_a_fresh_submission(monkeypatch, tmp_path):
    client = CanvasClient("https://canvas.example.edu", "tok")
    work = tmp_path / "a.txt"
    work.write_text("x", encoding="utf-8")

    fresh = {
        "submitted_at": datetime.now(timezone.utc).isoformat(),
        "workflow_state": "submitted",
        "attachments": [{"id": 42}],
    }
    monkeypatch.setattr(client, "_upload_one", lambda a, p: 42)
    monkeypatch.setattr(client, "_request",
                        lambda *a, **k: (_ for _ in ()).throw(CanvasError("reset")))
    monkeypatch.setattr(client, "_submission_now", lambda a: fresh)

    assert client.submit_files(_assignment(), [work]) is fresh


def test_resubmit_must_contain_the_files_we_just_uploaded(monkeypatch, tmp_path):
    """状态是新的，但附件里没有本次上传的文件 —— 仍然不算成功。"""
    client = CanvasClient("https://canvas.example.edu", "tok")
    work = tmp_path / "a.txt"
    work.write_text("x", encoding="utf-8")

    monkeypatch.setattr(client, "_upload_one", lambda a, p: 42)
    monkeypatch.setattr(client, "_request",
                        lambda *a, **k: (_ for _ in ()).throw(CanvasError("reset")))
    monkeypatch.setattr(client, "_submission_now", lambda a: {
        "submitted_at": datetime.now(timezone.utc).isoformat(),
        "workflow_state": "submitted",
        "attachments": [{"id": 999}],
    })

    with pytest.raises(CanvasError, match="reset"):
        client.submit_files(_assignment(), [work])


# ------------------------------------------------------------------ 提交回查
def _assignment():
    return Assignment(id=11, course_id=7, course_name="课", title="作业",
                      due_at=None, html_url="", submitted=False, graded=False,
                      submission_types=["online_upload"])


def test_resubmit_failure_does_not_reuse_an_older_submission(monkeypatch, tmp_path):
    """以前只要查到「有提交」就当成功：作业以前交过的话，一次失败的重新提交
    会被报成「已提交（N 个文件）」，而文件其实没挂上。"""
    client = CanvasClient("https://canvas.example.edu", "tok")
    work = tmp_path / "a.txt"
    work.write_text("x", encoding="utf-8")

    monkeypatch.setattr(client, "_upload_one", lambda a, p: 42)
    monkeypatch.setattr(client, "_request",
                        lambda *a, **k: (_ for _ in ()).throw(CanvasError("reset")))
    monkeypatch.setattr(client, "_submission_now", lambda a: {
        "submitted_at": "2020-01-01T00:00:00Z",
        "workflow_state": "submitted",
        "attachments": [{"id": 42}],
    })

    with pytest.raises(CanvasError, match="reset"):
        client.submit_files(_assignment(), [work])


def test_resubmit_reuses_a_fresh_submission(monkeypatch, tmp_path):
    client = CanvasClient("https://canvas.example.edu", "tok")
    work = tmp_path / "a.txt"
    work.write_text("x", encoding="utf-8")

    fresh = {
        "submitted_at": datetime.now(timezone.utc).isoformat(),
        "workflow_state": "submitted",
        "attachments": [{"id": 42}],
    }
    monkeypatch.setattr(client, "_upload_one", lambda a, p: 42)
    monkeypatch.setattr(client, "_request",
                        lambda *a, **k: (_ for _ in ()).throw(CanvasError("reset")))
    monkeypatch.setattr(client, "_submission_now", lambda a: fresh)

    assert client.submit_files(_assignment(), [work]) is fresh


def test_resubmit_must_contain_the_files_we_just_uploaded(monkeypatch, tmp_path):
    """状态是新的，但附件里没有本次上传的文件 —— 仍然不算成功。"""
    client = CanvasClient("https://canvas.example.edu", "tok")
    work = tmp_path / "a.txt"
    work.write_text("x", encoding="utf-8")

    monkeypatch.setattr(client, "_upload_one", lambda a, p: 42)
    monkeypatch.setattr(client, "_request",
                        lambda *a, **k: (_ for _ in ()).throw(CanvasError("reset")))
    monkeypatch.setattr(client, "_submission_now", lambda a: {
        "submitted_at": datetime.now(timezone.utc).isoformat(),
        "workflow_state": "submitted",
        "attachments": [{"id": 999}],
    })

    with pytest.raises(CanvasError, match="reset"):
        client.submit_files(_assignment(), [work])
