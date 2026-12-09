"""AI 助手：页面由宿主实现（wsdock/ui/pages/ai_chat.py）。

与转换插件同一分工——插件只声明视图，引擎调用与线程都在宿主的
受控代码里；这里的 read_view 仅在注册表要求时兜底。
"""

from __future__ import annotations


def read_view(view_id: str) -> dict:
    if view_id != "chat":
        raise KeyError(view_id)
    return {"kind": "chat"}
