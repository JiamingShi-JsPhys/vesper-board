"""AI 助手的服务层：学校模型（默认）、本机 CLI 引擎、会话历史。

**默认引擎是学校模型**：Westlake HPC 的模型网关
（``https://hpc-api.westlake.edu.cn/v1``，OpenAI 兼容，模型
deepseek-flash / glm-flash / Qwen），认证用学校统一发放的 NewAPI
令牌——令牌由学校自动发放（浏览器打开 ``hpc.westlake.edu.cn/newapi-auto-key``
即可拿到），应用只做引导、粘贴一次并存进 vault；用户永远不去申请
任何商业 API key。

本机 CLI 引擎（codex/claude/qwen…）保留为可选：像 Orca 一样驱动
本机已登录的命令行代理，同样零密钥。

安全边界：密钥/令牌只进 vault（AES-256-GCM）与 Authorization 头，
日志里只有 host 和模型名；AI 输出按不可信数据对待。
"""

from __future__ import annotations

from .client import AiError, chat, ping, trim_messages
from .config import load_config, save_config, school_key, school_model
from .engines import ENGINES, found, run, version_of, work_dir
from .errors import AiCancelled, AiError
from .history import (MAX_MESSAGES, MAX_SESSIONS, append_message,
                      load_sessions, new_session, remove_session)

SCHOOL_BASE = "https://hpc-api.westlake.edu.cn/v1"
SCHOOL_KEY_PAGE = "https://hpc.westlake.edu.cn/newapi-auto-key"
# 官方模型目录（hpc.westlake.edu.cn/#/ai-campus 的 OpenCode 配置）：
# 全部支持 tools 与图片输入；context 为官方标称上下文上限。
SCHOOL_MODELS = (
    {"id": "deepseek-flash", "name": "Westlake DeepSeek V4.1 Flash",
     "context": 1_048_576, "output": 384_000},
    {"id": "glm-flash", "name": "Westlake GLM 5.3-Flash",
     "context": 1_048_576, "output": 131_072},
    {"id": "Qwen", "name": "Westlake Qwen 3.8 Flash-Next",
     "context": 262_144, "output": 131_072},
)
SCHOOL_MODEL = SCHOOL_MODELS[0]["id"]

__all__ = ["AiError", "AiCancelled", "chat", "ping", "trim_messages",
           "load_config", "save_config", "school_key", "school_model",
           "ENGINES", "found", "run", "version_of", "work_dir",
           "SCHOOL_BASE", "SCHOOL_MODELS", "SCHOOL_MODEL",
           "SCHOOL_KEY_PAGE", "MAX_SESSIONS", "MAX_MESSAGES",
           "load_sessions", "new_session", "append_message",
           "remove_session"]
