"""已安装插件文件的完整性锚定。

安装完成时把插件目录里每个文件的 SHA-256 写进宿主加密存储；每次加载前
重新计算并比对。同用户下的其他程序即使改写了 `plugin.py`，也会在加载前
被拒绝并标记出来。

内置插件随 EXE 分发，不走这套记录。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
from pathlib import Path

from .. import paths, vault
from .manifest import PluginManifest

log = logging.getLogger("wsdock.hub.integrity")

_FILE = "integrity.json"
_AAD = "hub:integrity"


def _path() -> Path:
    return paths.hub_dir() / _FILE


def _within(folder: Path, target: Path) -> bool:
    """target 是否真的在 folder 里面（防符号链接把删除引到别处）。"""
    try:
        base = folder.resolve()
        real = target.resolve()
        return os.path.commonpath([str(base), str(real)]) == str(base)
    except (OSError, ValueError):
        return False


def purge_bytecode(manifest: PluginManifest) -> int:
    """删掉插件目录里的 __pycache__ / *.pyc，返回删除的条目数。

    完整性校验只覆盖源码；Python 却会优先加载字节码。一个 UNCHECKED_HASH 的
    .pyc 可以在 plugin.py 一字未改、哈希仍然通过的情况下执行任意代码
    （审计已复现）。加载前清掉，加载时再禁止写入，才能让「哈希通过」等于
    「真正被执行的代码就是被哈希的那份」。
    """
    if manifest.path is None:
        return 0
    folder = Path(manifest.path)
    if not folder.is_dir():
        return 0
    removed = 0
    for cache in list(folder.rglob("__pycache__")):
        if not cache.is_dir() or not _within(folder, cache):
            continue
        try:
            shutil.rmtree(cache)
            removed += 1
        except OSError:
            log.warning("清理字节码目录失败：%s", cache)
    for item in list(folder.rglob("*.pyc")):
        if not item.is_file() or not _within(folder, item):
            continue
        try:
            item.unlink()
            removed += 1
        except OSError:
            log.warning("清理字节码文件失败：%s", item)
    return removed


def _has_bytecode(folder: Path) -> bool:
    """目录里是否存在会被 importlib 优先执行的字节码。

    `rglob` 默认不递归进符号链接目录，但 importlib 的 `get_code()` 是拿
    `cache_from_source()` 拼路径后**直接 open**，会顺着链接走进去。所以
    「指向插件目录之外的 __pycache__」必须按残留字节码处理 —— 不是「不是
    我们的，跳过」，而是「这个目录结构可疑，拒绝加载」。
    """
    if any(item.is_file() for item in folder.rglob("*.pyc")):
        return True
    for cache in folder.rglob("__pycache__"):
        if cache.is_dir() and not _within(folder, cache):
            log.warning("字节码目录指向插件目录之外，按残留字节码处理：%s", cache)
            return True
    return False


def _load() -> dict | None:
    """读完整性表；文件在但读不出来时返回 None（而不是空表）。

    返回空表会让 `record()` 用「只有新插件」的表覆盖掉整份记录，其他插件下次
    启动就全被判成「没有完整性记录」而拒绝加载——一次安装失败连带废掉全部插件。
    """
    path = _path()
    if not path.exists():
        return {}
    raw = vault.read_bytes(_AAD, path)
    if raw is None:
        log.warning("完整性记录读不出来，本次不覆盖它")
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        log.warning("完整性记录内容损坏，本次不覆盖它")
        return None
    return data if isinstance(data, dict) else None


def _save(data: dict) -> bool:
    try:
        vault.write_json(_AAD, _path(), data)
        return True
    except (OSError, vault.VaultError) as exc:
        # 以前这里吞掉异常、record() 照样返回 True：用户看到「安装成功」，
        # 下次启动却被判成「文件被篡改」。写不进去就得如实说。
        log.warning("插件完整性记录写入失败：%s: %s", type(exc).__name__, exc)
        return False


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
    purge_bytecode(manifest)
    digests = _digest_folder(Path(manifest.path))
    if not digests:
        return False
    data = _load()
    if data is None:
        return False
    data[manifest.id] = digests
    return _save(data)


def known(plugin_id: str) -> bool:
    """有没有这个插件的完整性记录（区分「没记录」和「哈希不一致」）。"""
    data = _load()
    return isinstance((data or {}).get(plugin_id), dict)


def has_bytecode(manifest: PluginManifest) -> bool:
    """目录里还有没有会被优先执行的字节码（供调用方给出准确原因）。"""
    if manifest.path is None:
        return False
    return _has_bytecode(Path(manifest.path))


def verify(manifest: PluginManifest) -> bool:
    """目录里每个文件都与安装时一致，且没有会抢先加载的字节码，才返回 True。"""
    if manifest.path is None:
        return False
    folder = Path(manifest.path)
    if _has_bytecode(folder):
        # 正常加载路径会先 purge；走到这里说明清不掉（权限/竞争），拒绝执行。
        return False
    expected = (_load() or {}).get(manifest.id)
    if not isinstance(expected, dict) or not expected:
        return False
    return _digest_folder(folder) == expected


def forget(plugin_id: str) -> None:
    data = _load()
    if data is None:
        # 读不出来就别写，否则会把别的插件的记录一起清掉。
        return
    if data.pop(plugin_id, None) is not None:
        _save(data)
