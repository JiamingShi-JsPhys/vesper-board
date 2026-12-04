"""导出日志前的脱敏：凭据、Cookie、签名参数不能出现在明文里。"""

from __future__ import annotations

from wsdock.redact import redact_sensitive_data


def test_authorization_is_redacted():
    text = "GET /api\nAuthorization: Bearer eyJhbGciOi.abc.def\n"
    out = redact_sensitive_data(text)
    assert "eyJhbGciOi" not in out
    assert "[redacted]" in out


def test_cookie_lines_are_redacted():
    text = "Cookie: SESSION=abc123; csrftoken=xyz\nSet-Cookie: a=b\n"
    out = redact_sensitive_data(text)
    assert "abc123" not in out and "xyz" not in out
    assert out.count("[redacted]") >= 2


def test_query_signatures_are_redacted_but_other_params_survive():
    text = "https://canvas.example/files/1?token=secret&page=2&Signature=abc"
    out = redact_sensitive_data(text)
    assert "secret" not in out and "abc" not in out
    assert "page=2" in out


def test_token_shapes_are_redacted():
    # 拆开拼接，避免仓库里出现可被密钥扫描器命中的字面量
    fake_sk = "sk-" + "abcdefghijklmnop"
    fake_gh = "ghp_" + "abcdefghijklmnopqrstuvwxyz"
    out = redact_sensitive_data("key %s and %s" % (fake_sk, fake_gh))
    assert "sk-abc" not in out
    assert "ghp_abc" not in out


def test_cas_tickets_are_redacted():
    """CAS 票根（?ticket=ST-… 与裸 ST-…）是登录凭据，导出日志前必须抹掉。"""
    text = ("302 -> https://ams.westlake.edu.cn/sso/login?ticket=ST-200001-fakeTicketForTests0001 "
            "| Location: https://evil.example/x?ticket=ST-1-abcdefXYZ123")
    out = redact_sensitive_data(text)
    assert "ST-200001-fakeTicketForTests0001" not in out
    assert "ST-1-abcdefXYZ123" not in out
    assert "evil.example/x" in out          # 诊断需要的主机/路径要留着


def test_normal_text_is_untouched():
    text = "2026-12-03 13:30 数据刷新 1539 ms · AMS: 课表已更新"
    assert redact_sensitive_data(text) == text
