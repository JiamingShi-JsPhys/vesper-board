"""插件注册表：谁开着、有哪些视图和命令、怎么取数据。

启用状态存在加密文件里（`hub:state`），卸载插件不会丢用户选择；
插件连续出错时由调用方决定要不要自动禁用。
"""

from __future__ import annotations

import logging
from typing import Any

from .. import paths, vault
from . import integrity
from .actions import ActionGate
from .api import HostAPI
from .auth import AuthBroker
from .loader import PluginEntry, discover, is_builtin, load_module
from .manifest import PluginManifest

log = logging.getLogger("wsdock.hub.registry")


def _state_path():
    return paths.hub_dir() / "state.json"


class HubRegistry:
    def __init__(self, broker: AuthBroker, gate: ActionGate,
                 toast: Any = None) -> None:
        self.broker = broker
        self.gate = gate
        self.toast = toast
        self._entries: dict[str, PluginEntry] = {}
        self._scanned = False
        self._state: dict[str, Any] = self._load_state()

    # ------------------------------------------------------------ 状态
    def _load_state(self) -> dict[str, Any]:
        data = vault.read_json("hub:state", _state_path(), {})
        return data if isinstance(data, dict) else {}

    def _save_state(self) -> bool:
        try:
            vault.write_json("hub:state", _state_path(), self._state)
            return True
        except (OSError, vault.VaultError) as exc:
            # 主密钥坏了时插件状态只读，不能因此让插件中心整页崩掉；
            # 但调用方必须知道没落盘，否则「停用」会在重启后失效。
            log.warning("插件状态保存失败：%s: %s", type(exc).__name__, exc)
            return False

    def is_enabled(self, plugin_id: str, default: bool = False) -> bool:
        """默认关闭：只有用户明确开启过的插件才加载。

        随包分发的内置插件在 `refresh()` 里传 `default=True`。
        inproc 插件与宿主同进程，不存在真正的沙箱，新装插件必须让用户
        看过权限说明并主动开启（审计：默认关闭）。
        """
        entry = self._state.get(plugin_id)
        if isinstance(entry, dict) and "enabled" in entry:
            return bool(entry["enabled"])
        return bool(default)

    def set_enabled(self, plugin_id: str, enabled: bool) -> bool:
        """改启用状态；写不进磁盘就回滚内存并返回 False。"""
        previous = self._state.get(plugin_id)
        self._state[plugin_id] = {"enabled": bool(enabled)}
        if self._save_state():
            return True
        if previous is None:
            self._state.pop(plugin_id, None)
        else:
            self._state[plugin_id] = previous
        return False

    def forget(self, plugin_id: str) -> None:
        """卸载之后忘掉这个插件的启用状态；重装时按默认（关闭）来处理。"""
        if self._state.pop(plugin_id, None) is not None:
            self._save_state()

    # ------------------------------------------------------------ 加载
    def refresh(self) -> list[PluginManifest]:
        """重新扫目录并加载所有启用的 inproc 插件。"""
        found = discover()
        # 整表替换，而不是先 clear 再逐个填：后台线程可能正在 read_view，
        # 那样会撞上一个「插件突然不存在」的瞬间，用户看到的是加载失败。
        entries: dict[str, PluginEntry] = {}
        for manifest in found:
            entry = PluginEntry(manifest=manifest)
            entries[manifest.id] = entry
            if not self.is_enabled(manifest.id, default=is_builtin(manifest)):
                continue
            if manifest.kind != "inproc":
                # process 宿主还没实现；别让插件以为它会被加载。
                entry.error = "process 插件暂不支持：需要独立进程宿主"
                log.warning("插件 %s：%s", manifest.id, entry.error)
                continue
            try:
                if not is_builtin(manifest):
                    # 先清掉字节码缓存：.pyc 不在哈希记录里，旧的 UNCHECKED_HASH
                    # 字节码可以让「源码一字未改」的插件执行任意代码。
                    integrity.purge_bytecode(manifest)
                    # 三种失败原因分开报：都写成「疑似被篡改」会让用户去查杀毒
                    # 软件，而真正的原因可能是磁盘满或记录丢失。
                    if integrity.has_bytecode(manifest):
                        entry.error = ("插件目录里有清不掉的字节码缓存"
                                       "（可能指向目录之外），已拒绝加载")
                    elif not integrity.known(manifest.id):
                        entry.error = ("没有这个插件的完整性记录"
                                       "（不是从安装界面装的，或记录已丢失）")
                    elif not integrity.verify(manifest):
                        entry.error = "插件文件与安装记录不一致，已拒绝加载"
                    if entry.error:
                        log.warning("插件 %s：%s", manifest.id, entry.error)
                        continue
                module = load_module(manifest)
                api = HostAPI(manifest, self.broker, self.gate)
                activate = getattr(module, "activate", None)
                if callable(activate):
                    activate(api)
                entry.module = module
                entry.api = api
            except Exception as exc:      # 单个插件坏掉不能拖垮宿主
                entry.error = "%s: %s" % (type(exc).__name__, exc)
                log.warning("插件 %s 加载失败：%s", manifest.id, entry.error)
        self._entries = entries
        self._scanned = True
        return found

    # ------------------------------------------------------------ 查询
    def manifests(self) -> list[PluginManifest]:
        if not self._scanned:
            self.refresh()
        return [e.manifest for e in self._entries.values()]

    def entries(self) -> list[PluginEntry]:
        if not self._scanned:
            self.refresh()
        return list(self._entries.values())

    def views(self) -> list[dict[str, Any]]:
        out = []
        for entry in self.entries():
            if entry.module is None:
                continue
            for view in entry.manifest.views:
                out.append({
                    "plugin": entry.manifest.id,
                    "plugin_name": entry.manifest.name,
                    "id": view.id,
                    "title": view.title,
                    "icon": view.icon,
                    "order": view.order,
                    "kind": view.kind,
                })
        return sorted(out, key=lambda v: (v["order"], v["plugin"], v["id"]))

    def commands(self) -> list[dict[str, Any]]:
        out = []
        for entry in self.entries():
            if entry.module is None:
                continue
            for command in entry.manifest.commands:
                out.append({
                    "plugin": entry.manifest.id,
                    "id": command.id,
                    "title": command.title,
                    "keys": list(command.keys),
                })
        return out

    # ------------------------------------------------------------ 执行
    def read_view(self, plugin_id: str, view_id: str) -> dict[str, Any]:
        entry = self._entries.get(plugin_id)
        if entry is None or entry.module is None:
            raise KeyError("插件没加载：%s" % plugin_id)
        reader = getattr(entry.module, "read_view", None)
        if not callable(reader):
            raise KeyError("插件 %s 没有实现 read_view" % plugin_id)
        result = reader(view_id)
        if not isinstance(result, dict):
            raise TypeError("read_view 必须返回 dict")
        return result

    def run_command(self, plugin_id: str, command_id: str) -> Any:
        entry = self._entries.get(plugin_id)
        if entry is None or entry.module is None:
            raise KeyError("插件没加载：%s" % plugin_id)
        runner = getattr(entry.module, "run_command", None)
        if not callable(runner):
            raise KeyError("插件 %s 没有实现 run_command" % plugin_id)
        return runner(command_id)
