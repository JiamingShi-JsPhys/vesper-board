"""AI 调用的异常：消息可以直接展示给用户。"""

from __future__ import annotations


class AiError(RuntimeError):
    """调用失败；消息可以直接展示给用户。"""


class AiCancelled(AiError):
    """用户取消。"""
