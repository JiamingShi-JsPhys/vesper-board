"""基础 URL 白名单：只认校内 https，且不携带 userinfo。"""

from __future__ import annotations

from wsdock.settings import DEFAULT_CANVAS, safe_base_url


def test_base_url_drops_userinfo():
    url = safe_base_url("https://user:pass@canvas.westlake.edu.cn/x", DEFAULT_CANVAS)
    assert url == "https://canvas.westlake.edu.cn"


def test_base_url_keeps_explicit_port():
    url = safe_base_url("https://canvas.westlake.edu.cn:8443/api", DEFAULT_CANVAS)
    assert url == "https://canvas.westlake.edu.cn:8443"


def test_base_url_rejects_lookalike_and_http():
    assert safe_base_url("https://canvas.westlake.edu.cn.evil.com", DEFAULT_CANVAS) == DEFAULT_CANVAS
    assert safe_base_url("http://canvas.westlake.edu.cn", DEFAULT_CANVAS) == DEFAULT_CANVAS
    assert safe_base_url("https://evil.example.com", DEFAULT_CANVAS) == DEFAULT_CANVAS
    assert safe_base_url("", DEFAULT_CANVAS) == DEFAULT_CANVAS


def test_release_url_is_whitelisted_to_this_repository():
    from wsdock.ui.updates import RELEASES_URL, safe_release_url

    good = "https://github.com/JiamingShi-JsPhys/vesper-board/releases/tag/v1.2.3"
    assert safe_release_url(good) == good
    assert safe_release_url("https://evil.example/phish") == RELEASES_URL
    assert safe_release_url("javascript:alert(1)") == RELEASES_URL
    assert safe_release_url(
        "https://github.com/JiamingShi-JsPhys/vesper-board/\n.evil") == RELEASES_URL
