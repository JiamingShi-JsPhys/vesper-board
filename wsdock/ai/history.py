"""会话历史：vault 加密的 ``ai_sessions.json``。

聊天里是作业和私人文字，比转换历史敏感——这里**不**适用
convert_history 的明文例外，整个文件走 vault。上限：30 个会话、每会话
200 条消息，新的在前；删会话只删会话，别的一概不碰。

结构：
    [{"id": "hex12", "title": "前 20 字", "created": "MM-DD HH:MM",
      "refs": {engine: 会话id}（可选，CLI 引擎 resume 用）,
      "messages": [{"role": "user|assistant", "content": str,
                    "ts": "MM-DD HH:MM", "model": str(仅 assistant)}]}]
"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime
from pathlib import Path

from .. import paths, vault

MAX_SESSIONS = 30
MAX_MESSAGES = 200

_LOCK = threading.Lock()


def path() -> Path:
    return paths.data_dir() / "ai_sessions.json"


def _now() -> str:
    return datetime.now().strftime("%m-%d %H:%M")


def _clean_message(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    role = str(raw.get("role") or "")
    if role not in ("user", "assistant", "system"):
        return None
    content = str(raw.get("content") or "")
    if not content:
        return None
    return {"role": role, "content": content[:20000],
            "ts": str(raw.get("ts") or "")[:16],
            "model": str(raw.get("model") or "")[:60]}


def _clean_session(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    messages = [m for m in (_clean_message(item)
                            for item in raw.get("messages") or [])
                if m][-MAX_MESSAGES:]
    title = str(raw.get("title") or "").strip()[:40] or "新会话"
    session = {"id": str(raw.get("id") or uuid.uuid4().hex[:12]),
               "title": title,
               "created": str(raw.get("created") or "")[:16] or _now(),
               "messages": messages}
    # refs 是各 CLI 引擎的会话 id（claude session_id / codex thread_id），
    # 下一轮靠它 resume——清洗时丢掉就等于每次启动都开新会话。
    refs = raw.get("refs")
    if isinstance(refs, dict) and refs:
        session["refs"] = {str(k): str(v)[:200] for k, v in refs.items() if v}
    return session


def load_sessions() -> list[dict]:
    raw = vault.read_json("ai-sessions", path(), [])
    if not isinstance(raw, list):
        return []
    sessions = [s for s in (_clean_session(item) for item in raw) if s]
    return sessions[:MAX_SESSIONS]


def save_sessions(sessions: list[dict]) -> None:
    """裁剪后写盘。写失败不抛：历史写不进去不影响对话本身。（vault 对
    解不开的旧密文会拒绝覆盖并抛 VaultError，一样按「写不进去」处理。）"""
    trimmed = []
    for session in sessions[:MAX_SESSIONS]:
        trimmed.append({**session,
                        "messages": session.get("messages", [])[-MAX_MESSAGES:]})
    try:
        with _LOCK:
            vault.write_json("ai-sessions", path(), trimmed)
    except (OSError, vault.VaultError):
        pass


def new_session(sessions: list[dict], title: str = "") -> tuple[list, dict]:
    """新建会话并置顶；超上限把最旧的挤掉。返回 (新列表, 新会话)。"""
    session = {"id": uuid.uuid4().hex[:12], "title": title.strip()[:40]
               or "新会话", "created": _now(), "messages": []}
    updated = [session] + list(sessions)
    if len(updated) > MAX_SESSIONS:
        updated = updated[:MAX_SESSIONS]
    save_sessions(updated)
    return updated, session


def append_message(sessions: list[dict], session_id: str, role: str,
                   content: str, model: str = "") -> list[dict]:
    """往会话追加一条消息；首条用户消息自动成为会话标题。"""
    updated = []
    for session in sessions:
        if session.get("id") != session_id:
            updated.append(session)
            continue
        messages = list(session.get("messages", []))
        entry = {"role": role, "content": content[:20000], "ts": _now(),
                 "model": model if role == "assistant" else ""}
        messages.append(entry)
        session = {**session, "messages": messages[-MAX_MESSAGES:]}
        if role == "user" and session.get("title", "新会话") == "新会话":
            session = {**session, "title": content.strip()[:20] or "新会话"}
        updated.append(session)
    save_sessions(updated)
    return updated


def remove_session(sessions: list[dict], session_id: str) -> list[dict]:
    """删掉一个会话（连消息一起——删会话本来就是删内容的决定）。"""
    updated = [s for s in sessions if s.get("id") != session_id]
    save_sessions(updated)
    return updated
