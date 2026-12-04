"""离线签名校验的单元测试：只管密码学，不碰网络。"""

from __future__ import annotations

import base64

import pytest

from wsdock import update_sign


def _keypair():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    raw = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return key, base64.b64encode(raw).decode()


def test_shipped_public_key_is_a_32_byte_ed25519_key():
    """发版用的公钥必须是合法的 32 字节裸公钥，否则整个签名链形同虚设。"""
    assert update_sign.enabled()
    assert len(base64.b64decode(update_sign.UPDATE_PUBKEY)) == 32


def test_signature_text_tolerates_line_breaks():
    raw = bytes(range(64))
    text = base64.b64encode(raw).decode()
    wrapped = text[:40] + "\n" + text[40:] + "\n"
    assert update_sign.signature_from_text(wrapped) == raw


@pytest.mark.parametrize("text", ["", "  ", "not base64!!",
                                  base64.b64encode(b"x").decode()])
def test_signature_text_rejects_wrong_shapes(text):
    assert update_sign.signature_from_text(text) == b""


def test_verify_accepts_the_matching_key(monkeypatch):
    key, pub = _keypair()
    monkeypatch.setattr(update_sign, "UPDATE_PUBKEY", pub)
    payload = b"6f2c  VesperBoard-1.1.0-beta.8-setup.exe\n"
    assert update_sign.verify(payload, key.sign(payload))


def test_verify_rejects_another_payload(monkeypatch):
    key, pub = _keypair()
    monkeypatch.setattr(update_sign, "UPDATE_PUBKEY", pub)
    signature = key.sign(b"original")
    assert not update_sign.verify(b"tampered", signature)


def test_verify_rejects_a_foreign_key(monkeypatch):
    _trusted, pub = _keypair()
    attacker, _ = _keypair()
    monkeypatch.setattr(update_sign, "UPDATE_PUBKEY", pub)
    payload = b"checksums"
    assert not update_sign.verify(payload, attacker.sign(payload))


def test_verify_refuses_when_the_trust_root_is_missing(monkeypatch):
    """没配公钥时必须返回 False：不能因为「没配置」就默认放行。"""
    key, _pub = _keypair()
    monkeypatch.setattr(update_sign, "UPDATE_PUBKEY", "")
    assert not update_sign.verify(b"x", key.sign(b"x"))
