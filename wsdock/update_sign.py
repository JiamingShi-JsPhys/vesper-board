"""更新包的离线签名校验（Ed25519）。

为什么光有 sha256 不够：设备上算出来的哈希只能证明「下载到的字节 == GitHub
刚刚告诉我的字节」。`requests` 会读系统代理与自定义 CA，API 响应和校验值
任何一环被接管，攻击者就能同时改字节和哈希，用户看到「校验通过」。真正能
证明「这是维护者发的」的只有签名：私钥不在任何联网机器上，公钥随程序分发。

签的是 `SHA256SUMS.txt` 的**原始字节**，`SHA256SUMS.txt.sig` 里放裸签名
（64 字节）的 base64。应用先验签，再从验过的清单里取安装包的 sha256——
清单和签名一起被换掉也过不了验签。

私钥默认在 `~/.vesper-board/update-signing-key.pem`，不进仓库；
发版用 `python scripts/sign_release.py sign dist/installer` 生成 `.sig`。

`UPDATE_PUBKEY` 为空等于「这台机器还没配信任根」，调用方会退回只校验
sha256 的老路径（并记一条警告）。换钥等于换信任根：旧版本会拒绝新签名，
所以别随手重新生成。
"""

from __future__ import annotations

import base64
import binascii
import logging

log = logging.getLogger("wsdock.update_sign")

# 32 字节 Ed25519 公钥的 base64（1.1.0-beta.8 起启用；1.3.3 换钥：
# 原私钥在另一台发版机上，本机拿不到，经用户确认换信任根。1.3.2 及
# 更早版本的「应用内检查更新」会拒绝新签名，需手动装一次 1.3.3）。
UPDATE_PUBKEY = "bqKMTguLVWT67uVcIG5sGzro6UUJqW5htXspGPMNs5g="

_SIGNATURE_BYTES = 64


def enabled() -> bool:
    """这台机器是否配了信任根。没配就只能退到 https + sha256。"""
    return bool(UPDATE_PUBKEY.strip())


def _raw_key(text: str) -> bytes | None:
    try:
        raw = base64.b64decode(str(text or "").strip(), validate=True)
    except (binascii.Error, ValueError):
        return None
    return raw if len(raw) == 32 else None


def signature_from_text(text: str) -> bytes:
    """把 `.sig` 文件的内容解成裸签名；格式不对返回空字节串。

    base64 里允许换行和首尾空白（有的编辑器会自动折行），其余一律当坏包。
    """
    compact = "".join(str(text or "").split())
    if not compact:
        return b""
    try:
        raw = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError):
        return b""
    return raw if len(raw) == _SIGNATURE_BYTES else b""


def verify(payload: bytes, signature: bytes) -> bool:
    """签名是否由 `UPDATE_PUBKEY` 对应的私钥对 `payload` 生成。

    任何异常都返回 False：验签是实现安全边界的地方，不能有「出错就当通过」。
    """
    key = _raw_key(UPDATE_PUBKEY)
    if key is None or len(signature) != _SIGNATURE_BYTES:
        return False
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PublicKey,
        )
    except Exception:                     # noqa: BLE001 - 依赖缺失不能放行
        log.exception("没有可用的 Ed25519 实现，更新签名无法校验")
        return False
    try:
        Ed25519PublicKey.from_public_bytes(key).verify(signature, payload)
        return True
    except InvalidSignature:
        return False
    except Exception:                     # noqa: BLE001 - 结构异常同样拒绝
        log.exception("校验更新签名时出错")
        return False
