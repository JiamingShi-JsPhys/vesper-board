"""写操作门：插件不能直接改任何东西。

流程固定三步：

1. 插件 `propose()` 一张卡片：做什么、对哪个对象、可撤销吗；
2. 界面把它展示给用户，用户点确认（或取消）；
3. 只有确认之后才执行插件给的回调，并把「谁、什么动作、结果」写进加密审计日志。

这层是硬门：插件拿不到别的执行路径，审计也不记录敏感载荷，只记动作码与结果。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .. import paths, vault

AUDIT_FILE = "audit.json"
AUDIT_KEEP = 500


def _audit_path() -> Path:
    d = paths.data_dir() / "hub"
    d.mkdir(parents=True, exist_ok=True)
    return d / AUDIT_FILE


def audit_log(limit: int = 50) -> list[dict]:
    data = vault.read_json("hub:audit", _audit_path(), [])
    items = data if isinstance(data, list) else []
    return items[-limit:][::-1]


def _append_audit(entry: dict) -> None:
    try:
        data = vault.read_json("hub:audit", _audit_path(), [])
        items = data if isinstance(data, list) else []
        items.append(entry)
        vault.write_json("hub:audit", _audit_path(), items[-AUDIT_KEEP:])
    except (OSError, vault.VaultError):
        # 审计写不进去也不能让用户确认过的操作卡死；下次写入会再试。
        import logging
        logging.getLogger("wsdock.hub").warning("审计日志写入失败（本次跳过）")


@dataclass
class ActionRequest:
    plugin_id: str
    code: str                 # 必须在清单 permissions.write 白名单里
    title: str
    detail: str = ""
    reversible: bool = True
    run: Callable[[], Any] | None = field(default=None, repr=False)


@dataclass
class ActionTicket:
    id: str
    request: ActionRequest
    created_at: float

    def public(self) -> dict:
        return {"id": self.id, "plugin": self.request.plugin_id,
                "code": self.request.code, "title": self.request.title,
                "detail": self.request.detail, "reversible": self.request.reversible}


class ActionGate:
    """一张卡片的生命周期：提出 → 确认/取消 → 执行。"""

    def __init__(self, clock=time.time) -> None:
        self.clock = clock
        self._pending: dict[str, ActionTicket] = {}

    def propose(self, request: ActionRequest) -> ActionTicket:
        if request.run is None:
            raise ValueError("写操作必须带一个执行回调")
        ticket = ActionTicket(id=uuid.uuid4().hex, request=request, created_at=self.clock())
        self._pending[ticket.id] = ticket
        _append_audit({"at": self.clock(), "event": "proposed",
                       "plugin": request.plugin_id, "code": request.code})
        return ticket

    def pending(self) -> list[dict]:
        return [t.public() for t in self._pending.values()]

    def cancel(self, ticket_id: str) -> None:
        ticket = self._pending.pop(ticket_id, None)
        if ticket:
            _append_audit({"at": self.clock(), "event": "cancelled",
                           "plugin": ticket.request.plugin_id,
                           "code": ticket.request.code})

    def confirm(self, ticket_id: str) -> Any:
        ticket = self._pending.pop(ticket_id, None)
        if ticket is None:
            raise KeyError("没有这张待确认的卡片（可能已取消或已执行）")
        run = ticket.request.run
        if run is None:
            raise KeyError("这张卡片没有执行回调")
        try:
            result = run()
        except Exception as exc:
            _append_audit({"at": self.clock(), "event": "failed",
                           "plugin": ticket.request.plugin_id,
                           "code": ticket.request.code, "error": type(exc).__name__})
            raise
        _append_audit({"at": self.clock(), "event": "confirmed",
                       "plugin": ticket.request.plugin_id,
                       "code": ticket.request.code})
        return result
