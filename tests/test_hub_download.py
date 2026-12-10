"""插件文件下载：文件名、白名单、重定向与断流检测（全离线）。"""

from __future__ import annotations

import pytest

from wsdock.hub import download


class _Resp:
    def __init__(self, status: int = 200, headers: dict | None = None,
                 body: bytes = b"", location: str = "") -> None:
        self.status_code = status
        self.headers = dict(headers or {})
        if location:
            self.headers["Location"] = location
        self._body = body
        self.closed = False

    def iter_content(self, chunk_size: int = 65536):
        for index in range(0, len(self._body), chunk_size):
            yield self._body[index:index + chunk_size]

    def close(self) -> None:
        self.closed = True


class _Session:
    def __init__(self, routes: dict) -> None:
        self.routes = routes
        self.calls: list[str] = []

    def get(self, url, **_kwargs):
        self.calls.append(url)
        value = self.routes[url]
        if isinstance(value, Exception):
            raise value
        return value

    def close(self) -> None:
        pass


@pytest.fixture(autouse=True)
def _no_dns(monkeypatch):
    """离线：把「解析到公网」的检查换成空操作。"""
    monkeypatch.setattr(download.net, "require_public_host",
                        lambda host, port=443: None)


def test_suggested_name_strips_paths_and_reserved_words():
    assert download.suggested_name(
        "", "https://github.com/a/Calculus%20notes.pdf") == "Calculus notes.pdf"
    assert download.suggested_name("../../etc/passwd", "") == "passwd"
    assert download.suggested_name("con.pdf", "") == "_con.pdf"
    assert download.suggested_name("CON", "") == "_CON"
    assert download.suggested_name("a/b:c*.pdf", "") == "b_c_.pdf"
    assert download.suggested_name("", "") == "download"
    assert download.suggested_name("", "", default_ext=".pdf") == "download.pdf"
    assert download.suggested_name("x", "", default_ext=".pdf") == "x.pdf"
    assert download.suggested_name("x.pdf\u202ex", "") == "x.pdf_x"


def test_allowed_requires_a_declared_https_host():
    allowed = ("github.com",)
    assert download.allowed("https://github.com/a.pdf", allowed)
    assert download.allowed("https://release-assets.githubusercontent.com/a",
                            ("release-assets.githubusercontent.com",))
    assert not download.allowed("https://evil.example/a.pdf", allowed)
    assert not download.allowed("http://github.com/a.pdf", allowed)
    assert not download.allowed("https://github.com:8443/a.pdf", allowed)
    assert not download.allowed("https://user:pw@github.com/a.pdf", allowed)


def test_fetch_writes_the_file_and_reports_progress(tmp_path):
    body = b"%PDF-1.7\n" + b"x" * 5000
    session = _Session({"https://github.com/a.pdf": _Resp(
        200, {"Content-Type": "application/pdf",
              "Content-Length": str(len(body))}, body)})
    seen: list[tuple[int, int]] = []
    dest = tmp_path / "a.pdf"
    size = download.fetch("https://github.com/a.pdf", dest, ("github.com",),
                          on_progress=lambda done, total: seen.append((done, total)),
                          session=session)
    assert size == len(body)
    assert dest.read_bytes() == body
    assert seen and seen[-1] == (len(body), len(body))
    assert not (tmp_path / "a.pdf.part").exists()


def test_fetch_rejects_an_html_error_page(tmp_path):
    session = _Session({"https://github.com/a.pdf": _Resp(
        200, {"Content-Type": "text/html; charset=utf-8"}, b"<html>nope</html>")})
    with pytest.raises(download.DownloadError, match="网页"):
        download.fetch("https://github.com/a.pdf", tmp_path / "a.pdf",
                       ("github.com",), session=session)
    assert not (tmp_path / "a.pdf").exists()


def test_fetch_detects_a_truncated_body(tmp_path):
    """Content-Length 对不上就是断流：半截 PDF 不能当成功保存。"""
    body = b"%PDF-1.7\n" + b"x" * 200
    session = _Session({"https://github.com/a.pdf": _Resp(
        200, {"Content-Type": "application/pdf", "Content-Length": "999999"}, body)})
    dest = tmp_path / "a.pdf"
    with pytest.raises(download.DownloadError, match="不完整"):
        download.fetch("https://github.com/a.pdf", dest, ("github.com",),
                       session=session)
    assert not dest.exists()
    assert not (tmp_path / "a.pdf.part").exists()


def test_fetch_rejects_content_that_is_not_a_pdf(tmp_path):
    body = b"<html>not a pdf</html>"
    session = _Session({"https://github.com/a.pdf": _Resp(
        200, {"Content-Type": "application/octet-stream",
              "Content-Length": str(len(body))}, body)})
    with pytest.raises(download.DownloadError, match="不是 PDF"):
        download.fetch("https://github.com/a.pdf", tmp_path / "a.exe",
                       ("github.com",), expect="pdf", session=session)


def test_redirect_to_another_site_is_rejected(tmp_path):
    session = _Session({"https://github.com/a.pdf": _Resp(
        302, location="https://evil.example/a.pdf")})
    with pytest.raises(download.DownloadError, match="重定向"):
        download.fetch("https://github.com/a.pdf", tmp_path / "a.pdf",
                       ("github.com",), session=session)


def test_redirect_to_github_release_assets_is_allowed(tmp_path):
    body = b"%PDF-1.7\n" + b"y" * 100
    origin = "https://github.com/a.pdf"
    asset = "https://release-assets.githubusercontent.com/a.pdf"
    session = _Session({
        origin: _Resp(302, location=asset),
        asset: _Resp(200, {"Content-Type": "application/octet-stream",
                           "Content-Length": str(len(body))}, body),
    })
    dest = tmp_path / "a.pdf"
    assert download.fetch(origin, dest, ("github.com",), session=session) == len(body)
    assert session.calls == [origin, asset]


def test_fetch_falls_back_to_the_second_url(tmp_path):
    """站内镜像挂了就用 GitHub 原文；两个都挂时错误里要能看出分别是什么。"""
    body = b"%PDF-1.7\n" + b"f" * 300
    primary = "https://drawer.westlakehive.com/api/v1/pdfs/abc"
    fallback = "https://github.com/a.pdf"
    session = _Session({
        primary: _Resp(500),
        fallback: _Resp(200, {"Content-Type": "application/octet-stream",
                              "Content-Length": str(len(body))}, body),
    })
    dest = tmp_path / "a.pdf"
    size = download.fetch(primary, dest, ("drawer.westlakehive.com", "github.com"),
                          fallback=fallback, session=session)
    assert size == len(body)
    assert dest.read_bytes() == body
    assert session.calls == [primary, fallback]

    broken = _Session({primary: _Resp(500), fallback: _Resp(502)})
    with pytest.raises(download.DownloadError) as info:
        download.fetch(primary, tmp_path / "b.pdf",
                       ("drawer.westlakehive.com", "github.com"),
                       fallback=fallback, session=broken)
    assert "主地址" in str(info.value) and "备用地址" in str(info.value)


def test_non_2xx_and_empty_responses_are_failures(tmp_path):
    """3xx/204/0 字节不能当成功：以前会留下一个空文件。"""
    dest = tmp_path / "a.pdf"
    for status in (204, 300, 304):
        session = _Session({"https://github.com/a.pdf": _Resp(status)})
        with pytest.raises(download.DownloadError):
            download.fetch("https://github.com/a.pdf", dest, ("github.com",),
                           session=session)
        assert not dest.exists()

    empty = _Session({"https://github.com/a.pdf": _Resp(
        200, {"Content-Type": "application/pdf", "Content-Length": "0"}, b"")})
    with pytest.raises(download.DownloadError, match="没有返回内容"):
        download.fetch("https://github.com/a.pdf", dest, ("github.com",),
                       session=empty)
    assert not dest.exists()


def test_assets_redirect_is_only_allowed_from_github(tmp_path):
    """插件自己的域名 302 到 GitHub 资产域也要拒掉——不然白名单就形同虚设。"""
    origin = "https://drawer.westlakehive.com/api/v1/pdfs/abc"
    asset = "https://release-assets.githubusercontent.com/a.pdf"
    session = _Session({origin: _Resp(302, location=asset)})
    with pytest.raises(download.DownloadError, match="重定向"):
        download.fetch(origin, tmp_path / "a.pdf",
                       ("drawer.westlakehive.com",), session=session)


def test_pdf_without_length_needs_the_eof_marker(tmp_path):
    """没有 Content-Length 时，靠文件尾的 %%EOF 判断是不是完整 PDF。"""
    body = b"%PDF-1.7\n" + b"x" * 200
    session = _Session({"https://github.com/a.pdf": _Resp(
        200, {"Content-Type": "application/pdf"}, body)})
    with pytest.raises(download.DownloadError, match="结束标记"):
        download.fetch("https://github.com/a.pdf", tmp_path / "a.pdf",
                       ("github.com",), expect="pdf", session=session)

    good = body + b"\n%%EOF\n"
    ok_session = _Session({"https://github.com/a.pdf": _Resp(
        200, {"Content-Type": "application/pdf"}, good)})
    dest = tmp_path / "b.pdf"
    assert download.fetch("https://github.com/a.pdf", dest, ("github.com",),
                          expect="pdf", session=ok_session) == len(good)


def test_cancel_stops_and_removes_the_partial_file(tmp_path):
    body = b"%PDF-1.7\n" + b"z" * 100000

    class _Slow(_Session):
        def __init__(self):
            super().__init__({"https://github.com/a.pdf": _Resp(
                200, {"Content-Type": "application/pdf",
                      "Content-Length": str(len(body))}, body)})

    dest = tmp_path / "a.pdf"
    with pytest.raises(download.DownloadError, match="取消"):
        download.fetch("https://github.com/a.pdf", dest, ("github.com",),
                       cancelled=lambda: True, session=_Slow())
    assert not dest.exists()
