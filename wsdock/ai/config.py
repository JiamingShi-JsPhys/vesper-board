"""AI 配置的持久化（vault 加密）：引擎选择、学校令牌、各引擎的杂项。

默认引擎是学校模型（``school``），令牌由学校 NewAPI 网关自动发放——
用户在浏览器里打开发钥页复制一次，粘进应用后存进 vault，之后不再
操心。本机 CLI 引擎（codex/claude/qwen…）不存任何东西：认证在它们
自己的用户配置里。

结构：
    {"engine": "school",
     "school": {"key": "sk-…", "model": "deepseek-flash"},
     "system_prompt": "",
     "models": {pid: model},          # CLI 引擎预留
     "keys":   {pid: key}}            # CLI 引擎预留
"""

from __future__ import annotations

from pathlib import Path

from .. import paths, vault
from .engines import CLI_COMMAND_MAP

_ENGINE_IDS = frozenset({"school"} | set(CLI_COMMAND_MAP))


def config_path() -> Path:
    return paths.data_dir() / "ai_config.json"


def load_config() -> dict:
    raw = vault.read_json("ai-config", config_path(), {})
    if not isinstance(raw, dict):
        raw = {}
    engine = str(raw.get("engine") or "")
    school_raw = raw.get("school")
    school_raw = school_raw if isinstance(school_raw, dict) else {}
    models = raw.get("models")
    keys = raw.get("keys")
    cfg = {"engine": engine if engine in _ENGINE_IDS else "school",
           "school": {"key": str(school_raw.get("key") or "").strip(),
                      "model": str(school_raw.get("model") or "").strip()},
           "models": (models if isinstance(models, dict) else {}),
           "keys": (keys if isinstance(keys, dict) else {}),
           "system_prompt": str(raw.get("system_prompt") or "")[:2000]}
    return cfg


def save_config(cfg: dict) -> None:
    vault.write_json("ai-config", config_path(), {
        "engine": str(cfg.get("engine") or "school"),
        "school": dict(cfg.get("school") or {}),
        "models": dict(cfg.get("models") or {}),
        "keys": dict(cfg.get("keys") or {}),
        "system_prompt": str(cfg.get("system_prompt") or ""),
    })


def school_key(cfg: dict) -> str:
    return str((cfg.get("school") or {}).get("key", "")).strip()


def school_model(cfg: dict) -> str:
    custom = str((cfg.get("school") or {}).get("model", "")).strip()
    return custom or "deepseek-flash"
