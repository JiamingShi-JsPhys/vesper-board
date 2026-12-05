"""Authenticode 判定策略的测试。

真正的验签交给系统（`WinVerifyTrust`），这里只钉住「拿到返回码之后怎么判」：
认错一个码就可能放行被改过的安装包，或者把正常更新全部堵死。
"""

from __future__ import annotations

import pytest

from wsdock import update_trust


@pytest.mark.parametrize("status", [0])
def test_zero_means_signed_and_valid(status):
    assert update_trust.policy(status) == update_trust.OK


@pytest.mark.parametrize("status", [
    0x800B0100,   # TRUST_E_NOSIGNATURE
    0x800B0003,   # TRUST_E_SUBJECT_FORM_UNKNOWN（非 PE 文件也走这个）
    0x800B0001,   # TRUST_E_PROVIDER_UNKNOWN
])
def test_no_signature_is_not_a_rejection(status):
    assert update_trust.policy(status) == update_trust.UNSIGNED


@pytest.mark.parametrize("status", [
    0x80096010,   # TRUST_E_BAD_DIGEST：签名后被改过
    0x80096004,   # TRUST_E_CERT_SIGNATURE
    0x80096002,   # TRUST_E_NO_SIGNER_CERT
    0x80096005,   # TRUST_E_TIME_STAMP：时间戳无效，签名过期后就没法证明签发时间
    0x800B0004,   # TRUST_E_SUBJECT_NOT_TRUSTED
    0x800B0101,   # CERT_E_EXPIRED
    0x800B0109,   # CERT_E_UNTRUSTEDROOT
    0x800B010A,   # CERT_E_CHAINING
    0x800B010C,   # CERT_E_REVOKED
    0x800B0110,   # CERT_E_WRONG_USAGE
    0x800B0111,   # TRUST_E_EXPLICIT_DISTRUST：被显式放进「不信任列表」
    0x80092012,   # CRYPT_E_REVOKED
    0x80092026,   # CRYPT_E_SECURITY_SETTINGS
    0x80090006,   # NTE_BAD_SIGNATURE
])
def test_broken_signature_is_rejected(status):
    assert update_trust.policy(status) == update_trust.REJECT


@pytest.mark.parametrize("status", [
    0x80092013,   # CRYPT_E_REVOCATION_OFFLINE：离线拿不到 CRL
    0x800B010E,   # CERT_E_REVOCATION_FAILURE
])
def test_unverifiable_revocation_is_not_a_pass(status):
    """有签名、吊销状态查不到：不能当成「验过了」。"""
    assert update_trust.policy(status) == update_trust.UNVERIFIED


def test_unknown_codes_are_not_silently_treated_as_valid():
    assert update_trust.policy(0x80004005) == update_trust.UNKNOWN


def test_signed_int_from_ctypes_is_masked():
    """ctypes 的 LONG 会把 0x800B0100 变成负数，掩码之后才能对上。"""
    assert update_trust.policy(-0x7FF4FF00) == update_trust.UNSIGNED


def test_unsigned_builds_still_install_today(monkeypatch):
    """没有证书之前，未签名必须放行，否则更新一个都装不上。"""
    monkeypatch.setattr(update_trust, "REQUIRE_SIGNED", False)
    assert update_trust.allows_install(update_trust.UNSIGNED)


def test_require_signed_blocks_unsigned_builds(monkeypatch):
    monkeypatch.setattr(update_trust, "REQUIRE_SIGNED", True)
    assert not update_trust.allows_install(update_trust.UNSIGNED)
    assert not update_trust.allows_install(update_trust.UNVERIFIED)


def test_unverifiable_revocation_installs_while_there_is_no_certificate(monkeypatch):
    monkeypatch.setattr(update_trust, "REQUIRE_SIGNED", False)
    assert update_trust.allows_install(update_trust.UNVERIFIED)


def test_invalid_signature_always_blocks():
    assert not update_trust.allows_install(update_trust.REJECT)
    assert update_trust.allows_install(update_trust.OK)


def test_unknown_is_never_a_pass(monkeypatch):
    """「没验成」不是「验过了」：调用失败、返回码没认出来都不放行。

    调用方会退回「打开发布页」，用户手动装一次，代价远小于替一个没见过的
    错误背书。
    """
    monkeypatch.setattr(update_trust, "REQUIRE_SIGNED", False)
    assert not update_trust.allows_install(update_trust.UNKNOWN)
    monkeypatch.setattr(update_trust, "REQUIRE_SIGNED", True)
    assert not update_trust.allows_install(update_trust.UNKNOWN)


def test_platform_without_authenticode_is_not_a_failure(monkeypatch):
    """非 Windows 上没有 Authenticode，这不是「验不过」，不能拦住安装。

    安装包是 NSIS 生成的 exe，只有 Windows 会执行它；把「平台没有这套机制」
    和「有机制但验不过」混成一档，会让别的平台上的每个用例都红。
    """
    monkeypatch.setattr(update_trust, "REQUIRE_SIGNED", True)
    assert update_trust.allows_install(update_trust.NOT_APPLICABLE)


def test_inspect_on_a_plain_file_reports_unsigned(tmp_path):
    """非 PE 文件不是「被篡改」，不能因此拦住用户。"""
    import os

    target = tmp_path / "notes.txt"
    target.write_text("hello", encoding="utf-8")
    verdict = update_trust.inspect(target)
    if os.name == "nt":
        assert verdict == update_trust.UNSIGNED
    else:
        assert verdict == update_trust.NOT_APPLICABLE


def test_inspect_on_a_missing_file_is_unknown(tmp_path):
    import os

    if os.name != "nt":
        pytest.skip("非 Windows 上没有 Authenticode，inspect 直接返回 n/a")
    assert update_trust.inspect(tmp_path / "gone.exe") == update_trust.UNKNOWN
