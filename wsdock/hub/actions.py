"""写操作门：插件不能直接改任何东西。

流程固定三步：

1. 插件 `propose()` 一张卡片：做什么、对哪个对象、可撤销吗；
2. 界面把它展示给用户，用户点确认（或取消）；
3. 只有确认之后才执行插件给的回调，并把「谁、什么动作、结果」写进加密审计日志。

两条关键约束：

* **展示对象与执行对象分离。** 返回给插件/界面的 `ActionTicket` 只含不可变的
  展示字段，没有回调；真正的回调留在 `ActionGate` 的内部记录里。插件即使
  `object.__setattr__` 改了票面，也改不了用户确认后要执行的东西。
* **过期与审计失败关闭。** 卡片默认 2 分钟有效；确认前先写一条「确认开始」的
  审计，审计写不进去就拒绝执行（高风险操作宁可失败，也不留下无记录的写入）。
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from .. import paths, vault

log = logging.getLogger("wsdock.hub")

AUDIT_FILE = "audit.json"
AUDIT_KEEP = 500
ACTION_TTL = 120.0          # 卡片 2 分钟不确认就作废
_AUDIT_LOCK = threading.RLock()


class ActionError(RuntimeError):
    """写操作门拒绝执行；消息可以直接展示给用户。"""


def _audit_path() -> Path:
    return paths.hub_dir() / AUDIT_FILE


def audit_log(limit: int = 50) -> list[dict]:
    with _AUDIT_LOCK:
        data = vault.read_json("hub:audit", _audit_path(), [])
    items = data if isinstance(data, list) else []
    if limit <= 0:
        return []                 # 以前 -0 == 0，切片退化成「返回全部」
    return items[-limit:][::-1]


def _append_audit(entry: dict, strict: bool = False) -> bool:
    """写一条审计；``strict`` 时失败会抛 ActionError。

    普通事件（提出/取消）写不进去只记日志；确认前的记录必须落盘，
    否则这次写入就是「用户确认过但没有任何凭据」的黑盒操作。
    """
    try:
        # 读-改-写必须串行：插件线程 propose 与 UI 线程 confirm 可能同时写。
        with _AUDIT_LOCK:
            data = vault.read_json("hub:audit", _audit_path(), [])
            items = data if isinstance(data, list) else []
            items.append(entry)
            vault.write_json("hub:audit", _audit_path(), items[-AUDIT_KEEP:])
        return True
    except (OSError, vault.VaultError) as exc:
        if strict:
            raise ActionError("审计日志不可写，已拒绝执行本次写操作") from exc
        log.warning(
            "审计日志写入失败（本次跳过）：event=%s plugin=%s code=%s：%s: %s",
            entry.get("event"), entry.get("plugin"), entry.get("code"),
            type(exc).__name__, exc)
        return False


@dataclass(frozen=True)
class ActionRequest:
    """宿主内部执行单：回调只存在这里，不会随票返回给插件。"""

    plugin_id: str
    code: str                 # 必须在清单 permissions.write 白名单里
    title: str
    detail: str = ""
    reversible: bool = True
    run: Callable[[], Any] | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class ActionTicket:
    """给插件/界面看的票面：只有展示字段，没有执行回调。"""

    id: str
    plugin_id: str
    code: str
    title: str
    detail: str
    reversible: bool
    created_at: float
    expires_at: float

    def public(self) -> dict:
        return {"id": self.id, "plugin": self.plugin_id, "code": self.code,
                "title": self.title, "detail": self.detail,
                "reversible": self.reversible,
                "created_at": self.created_at, "expires_at": self.expires_at}


@dataclass(frozen=True)
class _Pending:
    ticket: ActionTicket
    run: Callable[[], Any]


class ActionGate:
    """一张卡片的生命周期：提出 → 确认/取消 → 执行。"""

    def __init__(self, clock=time.time, ttl: float = ACTION_TTL,
                 notify: Callable[[dict], None] | None = None) -> None:
        self.clock = clock
        self.ttl = float(ttl)
        self._notify = notify
        self._pending: dict[str, _Pending] = {}
        # 插件线程 propose 与 UI 线程 confirm/pending 会同时读写 _pending。
        # 只靠 _AUDIT_LOCK 不够：它保护的是文件，不是这张字典。
        self._lock = threading.RLock()

    # ------------------------------------------------------------ 提出
    def propose(self, request: ActionRequest) -> ActionTicket:
        if not callable(request.run):
            raise ValueError("写操作必须带一个可执行的 run")
        now = self.clock()
        ticket = ActionTicket(
            id=uuid.uuid4().hex,
            plugin_id=request.plugin_id,
            code=request.code,
            title=request.title,
            detail=request.detail,
            reversible=bool(request.reversible),
            created_at=now,
            expires_at=now + self.ttl,
        )
        with self._lock:
            self._prune_locked()
            self._pending[ticket.id] = _Pending(ticket=ticket, run=request.run)
        _append_audit({"at": now, "event": "proposed",
                       "plugin": request.plugin_id, "code": request.code})
        if callable(self._notify):
            try:
                self._notify(ticket.public())
            except Exception as exc:   # 通知失败不能让插件的 propose 崩掉
                log.warning("写操作通知 UI 失败：ticket=%s plugin=%s code=%s：%s",
                            ticket.id, request.plugin_id, request.code, exc)
        # 返回一份独立副本：插件改这份票面的任何字段，都影响不到内部执行单。
        return replace(ticket)

    # ------------------------------------------------------------ 查询
    def pending(self) -> list[dict]:
        with self._lock:
            self._prune_locked()
            return [p.ticket.public() for p in self._pending.values()]

    def get(self, ticket_id: str) -> dict | None:
        with self._lock:
            pending = self._pending.get(ticket_id)
            if pending is None:
                return None
            if self._expired(pending.ticket):
                self._drop_locked(ticket_id, "expired")
                return None
            return pending.ticket.public()

    def _expired(self, ticket: ActionTicket) -> bool:
        return self.clock() >= ticket.expires_at

    def _expired_entry(self, ticket: ActionTicket) -> dict:
        return {"at": self.clock(), "event": "expired",
                "plugin": ticket.plugin_id, "code": ticket.code}

    def _prune_locked(self) -> None:
        """调用方必须已持有 _lock。"""
        for ticket_id in list(self._pending):
            pending = self._pending[ticket_id]
            if self._expired(pending.ticket):
                self._drop_locked(ticket_id, "expired")

    def _prune(self) -> None:
        with self._lock:
            self._prune_locked()

    def _drop_locked(self, ticket_id: str, event: str) -> None:
        pending = self._pending.pop(ticket_id, None)
        if pending is not None:
            _append_audit({"at": self.clock(), "event": event,
                           "plugin": pending.ticket.plugin_id,
                           "code": pending.ticket.code})

    def _drop(self, ticket_id: str, event: str) -> None:
        with self._lock:
            self._drop_locked(ticket_id, event)

    # ------------------------------------------------------------ 取消/确认
    def cancel(self, ticket_id: str) -> None:
        self._drop(ticket_id, "cancelled")

    def confirm(self, ticket_id: str) -> Any:
        # 取出必须原子：两个线程同时 confirm 同一张票，只有一个能拿到。
        with self._lock:
            pending = self._pending.pop(ticket_id, None)
        if pending is None:
            raise ActionError("没有这张待确认的卡片（可能已取消、已过期或已执行）")
        if self._expired(pending.ticket):
            _append_audit(self._expired_entry(pending.ticket))
            raise ActionError("这张卡片已过期，请让插件重新提出")
        # 先落审计再执行：审计不可写就不执行。
        _append_audit({"at": self.clock(), "event": "confirming",
                       "plugin": pending.ticket.plugin_id,
                       "code": pending.ticket.code}, strict=True)
        try:
            result = pending.run()
        except Exception as exc:
            _append_audit({"at": self.clock(), "event": "failed",
                           "plugin": pending.ticket.plugin_id,
                           "code": pending.ticket.code,
                           "error": type(exc).__name__})
            raise
        _append_audit({"at": self.clock(), "event": "confirmed",
                       "plugin": pending.ticket.plugin_id,
                       "code": pending.ticket.code})
        return result
