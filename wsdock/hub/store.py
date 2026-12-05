"""按插件隔离的加密存储。

每个插件一个文件：`<数据目录>/hub/<plugin_id>.json`，里面是 AES-256-GCM 密文，
AAD 绑定插件 id —— 把 A 插件的缓存改名成 B 插件读不出来。

键值都带可选的 TTL，过期当不存在；读不出来就当空，永不因为缓存坏了让插件崩掉。
"""

from __future__ import annotations

import threading
import time
from typing import Any

from .. import paths, vault


# 宿主自己的文件名（audit.json / state.json / integrity.json）。
# 插件数据也落在 hub/ 下，用这些 id 会直接覆盖审计、启用状态和完整性记录。
RESERVED_IDS = frozenset({"audit", "state", "integrity", "plugins"})


class PluginStore:
    """一个插件命名空间下的键值存储。"""

    def __init__(self, plugin_id: str) -> None:
        if plugin_id in RESERVED_IDS:
            raise ValueError("插件 id %r 与宿主数据文件冲突，请换一个" % plugin_id)
        self.plugin_id = plugin_id
        self.path = paths.hub_dir() / (plugin_id + ".json")
        self._cache: dict[str, Any] | None = None
        # 重入锁：`set()` 先拿锁，再经 `_load()` 拿同一把锁。插件视图现在在
        # 后台线程里读，惰性加载也必须进锁，否则两个线程同时首次加载，后读
        # 完的那个会把另一个刚写进去的键覆盖掉。
        self._lock = threading.RLock()

    # ---------------------------------------------------------------- 内部
    def _load(self) -> dict[str, Any]:
        with self._lock:
            if self._cache is None:
                data = vault.read_json("hub:" + self.plugin_id, self.path, {})
                self._cache = data if isinstance(data, dict) else {}
            return self._cache

    def _flush(self) -> None:
        try:
            vault.write_json("hub:" + self.plugin_id, self.path, self._load())
        except (OSError, vault.VaultError):
            # 只影响持久化，内存里的值仍然可用；下次写入会再试。
            import logging
            logging.getLogger("wsdock.hub").warning(
                "插件缓存写入失败：%s", self.plugin_id)

    # ---------------------------------------------------------------- 公开
    def get(self, key: str, default: Any = None) -> Any:
        item = self._load().get(key)
        if not isinstance(item, dict) or "v" not in item:
            return default
        expire = item.get("e")
        if expire is not None:
            try:
                expired = time.time() > float(expire)
            except (TypeError, ValueError):
                return default          # 损坏的 TTL 当作过期，别让插件崩
            if expired:
                return default
        return item["v"]

    def set(self, key: str, value: Any, ttl: float | None = None) -> None:
        with self._lock:
            self._load()[key] = {"v": value,
                                 "e": None if ttl is None else time.time() + ttl}
            self._flush()

    def delete(self, key: str) -> None:
        with self._lock:
            self._load().pop(key, None)
            self._flush()

    def keys(self) -> list[str]:
        return list(self._load().keys())

    def clear(self) -> None:
        with self._lock:
            self._cache = {}
            try:
                self.path.unlink()
            except OSError:
                pass
