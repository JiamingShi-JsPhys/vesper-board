"""已安装插件文件的完整性锚定。

安装完成时把插件目录里每个文件的 SHA-256 写进宿主加密存储；每次加载前
重新计算并比对。同用户下的其他程序即使改写了 `plugin.py`，也会在加载前
被拒绝并标记出来。

内置插件随 EXE 分发，不走这套记录。
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from .. import paths, vault
from .manifest import PluginManifest

log = logging.getLogger("wsdock.hub.integrity")

_FILE = "integrity.json"
_AAD = "hub:integrity"


def _path() -> Path:
    folder = paths.data_dir() / "hub"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / _FILE


def _load() -> dict:
    data = vault.read_json(_AAD, _path(), {})
    return data if isinstance(data, dict) else {}


def _save(data: dict) -> None:
    try:
        vault.write_json(_AAD, _path(), data)
    except (OSError, vault.VaultError):
        log.warning("插件完整性记录写入失败")


def _digest_folder(folder: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in sorted(folder.rglob("*")):
        if not item.is_file():
            continue
        parts = item.relative_to(folder).parts
        if "__pycache__" in parts or item.suffix == ".pyc":
            continue
        try:
            out["/".join(parts)] = hashlib.sha256(item.read_bytes()).hexdigest()
        except OSError:
            return {}
    return out


def record(manifest: PluginManifest) -> bool:
    """安装完成后登记哈希；失败返回 False（不影响已复制的文件）。"""
    if manifest.path is None:
        return False
    digests = _digest_folder(Path(manifest.path))
    if not digests:
        return False
    data = _load()
    data[manifest.id] = digests
    _save(data)
    return True


def verify(manifest: PluginManifest) -> bool:
    """目录里每个文件都与安装时一致才返回 True。"""
    if manifest.path is None:
        return False
    expected = _load().get(manifest.id)
    if not isinstance(expected, dict) or not expected:
        return False
    return _digest_folder(Path(manifest.path)) == expected


def forget(plugin_id: str) -> None:
    data = _load()
    if data.pop(plugin_id, None) is not None:
        _save(data)
