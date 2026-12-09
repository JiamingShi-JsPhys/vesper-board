"""AI 助手的服务层：本机 agent CLI 引擎、引擎选择、会话历史。

设计对齐 Orca：**完全不碰 API key**。认证在各自 CLI 的用户配置里，
本包只负责找到它们、起进程、收文本；子进程走 convert.proc 的环境
白名单与不弹窗约束。会话历史走 vault（聊天里是作业和私人文字）。
"""

from __future__ import annotations

from .config import load_config, save_config
from .engines import ENGINES, found, run, version_of, work_dir
from .errors import AiCancelled, AiError
from .history import (MAX_MESSAGES, MAX_SESSIONS, append_message,
                      load_sessions, new_session, remove_session)

__all__ = ["AiError", "AiCancelled", "ENGINES", "found", "run",
           "version_of", "work_dir", "load_config", "save_config",
           "MAX_SESSIONS", "MAX_MESSAGES", "load_sessions",
           "new_session", "append_message", "remove_session"]
