"""AI 引擎选择与页面配置的持久化（vault 加密）。

Orca 式引擎**没有密钥可存**——认证在各自 CLI 的用户配置里。这里只有
「用哪个引擎」这一项；将来加引擎级选项（模型名、温度）也放同一文件。
"""

from __future__ import annotations

from pathlib import Path

from .. import paths, vault
from .engines import ENGINES

_ENGINE_IDS = frozenset(e["id"] for e in ENGINES)


def config_path() -> Path:
    return paths.data_dir() / "ai_config.json"


def load_config() -> dict:
    raw = vault.read_json("ai-config", config_path(), {})
    if not isinstance(raw, dict):
        raw = {}
    engine = str(raw.get("engine") or "")
    return {"engine": engine if engine in _ENGINE_IDS else ""}


def save_config(cfg: dict) -> None:
    vault.write_json("ai-config", config_path(),
                     {"engine": str(cfg.get("engine") or "")})
