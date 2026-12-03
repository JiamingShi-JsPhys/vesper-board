"""导出诊断日志前的脱敏。

日志平时是 AES-GCM 加密落盘的；一旦导出成明文交给用户或反馈渠道，
就必须先抹掉凭据、Cookie、签名参数和常见令牌形态。
"""

from __future__ import annotations

import re

_RULES = (
    # Authorization: Bearer xxx / Basic xxx
    (re.compile(r"(?i)(authorization\s*[:=]\s*(?:bearer|basic)\s+)[^\s,;]+"),
     r"\1[redacted]"),
    # Cookie: / Set-Cookie: 整行
    (re.compile(r"(?i)\b(cookie|set-cookie)\s*:\s*[^\r\n]*"), r"\1: [redacted]"),
    # key=value / key: value 形式的令牌与 cookie
    (re.compile(
        r"(?i)\b(access_token|refresh_token|id_token|admin-token|csrf_token|"
        r"csrftoken|session|jsessionid|cookie)\b\s*[=:]\s*[^\s&;,'\"]+"),
     r"\1=[redacted]"),
    # URL query 里的签名 / 令牌
    (re.compile(r"(?i)([?&](?:signature|sig|token|session|code|key|secret|password)=)[^&\s]+"),
     r"\1[redacted]"),
    # 常见平台令牌前缀
    (re.compile(r"\b(?:sk-[A-Za-z0-9_-]{10,}|gh[pousr]_[A-Za-z0-9]{20,}|"
                r"AKIA[0-9A-Z]{16})\b"), "[redacted]"),
    # 裸 JWT（三段 base64url）：常见于 Authorization 之外的日志行
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
     "[redacted]"),
)


def redact_sensitive_data(text: str) -> str:
    """返回脱敏后的文本；不改变非敏感内容。"""
    if not text:
        return text
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return text
