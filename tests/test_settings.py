"""基础 URL 白名单：只认校内 https，且不携带 userinfo。"""

from __future__ import annotations

from wsdock.settings import DEFAULT_CANVAS, safe_base_url


def test_base_url_drops_userinfo():
    url = safe_base_url("https://user:pass@canvas.westlake.edu.cn/x", DEFAULT_CANVAS)
    assert url == "https://canvas.westlake.edu.cn"


def test_base_url_rejects_nonstandard_port():
    # Cookie 不按端口隔离：8443 可能是完全不同的服务，不能只凭域名放行。
    url = safe_base_url("https://canvas.westlake.edu.cn:8443/api", DEFAULT_CANVAS)
    assert url == DEFAULT_CANVAS
    assert safe_base_url("https://canvas.westlake.edu.cn:443/api",
                         DEFAULT_CANVAS) == "https://canvas.westlake.edu.cn"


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


def _load_with(tmp_path, monkeypatch, payload):
    from wsdock import paths, vault
    from wsdock.settings import Settings

    monkeypatch.setattr(paths, "settings_file", lambda: tmp_path / "settings.json")
    monkeypatch.setattr(vault, "read_json", lambda *a, **kw: payload)
    return Settings.load()


def test_load_coerces_broken_types_instead_of_crashing(tmp_path, monkeypatch):
    """settings.json 同账户可写；怪类型必须回退默认值，不能让 UI 崩。

    删掉 `Settings.load()` 里的 `_coerce()`，这里每一条都会以 TypeError /
    AttributeError 的形式炸出来。
    """
    s = _load_with(tmp_path, monkeypatch, {
        "poll_minutes": "abc",
        "opacity": "透明",
        "show_badge": 1,            # bool 是 int 的子类，不能放行
        "ball_x": "12",
        "course_colors": [],
        "read_notices": {"a": 1},
    })
    assert s.poll_minutes == 5
    assert s.opacity == 1.0
    assert s.show_badge is False
    assert s.ball_x is None
    assert s.course_colors == {}
    assert s.read_notices == []


def test_load_keeps_values_that_are_already_valid(tmp_path, monkeypatch):
    """收敛不能把合法值一起打回默认。"""
    s = _load_with(tmp_path, monkeypatch, {
        "poll_minutes": 30,
        "opacity": 0.85,
        "show_badge": True,
        "panel_w": 900,
        "language": "en",
        "ball_x": 120,
    })
    assert s.poll_minutes == 30
    assert s.opacity == 0.85
    assert s.show_badge is True
    assert s.panel_w == 900
    assert s.language == "en"
    assert s.ball_x == 120


def test_load_survives_non_object_json(tmp_path, monkeypatch):
    """顶层是数组/字符串时不能 AttributeError。"""
    assert _load_with(tmp_path, monkeypatch, ["oops"]).poll_minutes == 5
    assert _load_with(tmp_path, monkeypatch, "oops").poll_minutes == 5


def test_opacity_given_as_integer_is_accepted(tmp_path, monkeypatch):
    """JSON 没有 float/int 之分，`1` 对 opacity 应当是合法值。"""
    assert _load_with(tmp_path, monkeypatch, {"opacity": 1}).opacity == 1.0
