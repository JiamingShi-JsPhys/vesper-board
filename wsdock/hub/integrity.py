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


def _is_link(path: Path) -> bool:
    """符号链接，或 Windows 上不需要管理员权限就能建的目录 junction。

    `is_symlink()` 对 junction 返回 False，只查它等于给「把读取引到别处」
    留了一条路。取不到 `isjunction`（标准库被裁剪）时按不是链接处理，
    后面的 `_within()` 仍会兜住指向目录之外的 junction。
    """
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(os.path, "isjunction", None)
        return bool(is_junction(path)) if is_junction is not None else False
    except OSError:
        # 查不动就当是链接：这里的所有判断都应该 fail-closed。
        return True


def _is_cache_name(name: str) -> bool:
    """是不是字节码缓存目录。

    用 casefold 而不是精确比较：Windows 与默认的 macOS 文件系统不区分
    大小写，importlib 去开 `__pycache__/x.pyc` 时，磁盘上的
    `__PyCache__/x.PYC` 一样会被打开；判定却按字符串走就漏了。
    """
    return name.casefold() == "__pycache__"


def _is_pyc_name(name: str) -> bool:
    return name.casefold().endswith(".pyc")


def _warn_walk_error(exc: OSError) -> None:
    log.warning("遍历插件目录出错，跳过了一部分：%s", exc)


def _reraise(exc: OSError) -> None:
    raise exc


def purge_bytecode(manifest: PluginManifest) -> int:
    """删掉插件目录里的 __pycache__ / *.pyc，返回删除的条目数。

    完整性校验只覆盖源码；Python 却会优先加载字节码。一个 UNCHECKED_HASH 的
    .pyc 可以在 plugin.py 一字未改、哈希仍然通过的情况下执行任意代码
    （审计已复现）。加载前清掉，加载时再禁止写入，才能让「哈希通过」等于
    「真正被执行的代码就是被哈希的那份」。

    遍历用 `os.walk` 而不是 `rglob`：`rglob` 会不会返回「指向目录的符号
    链接」随标准库版本而变（3.12 和 3.13 的实现就不一样），不能把「有没有
    残留字节码」押在这上面。
    """
    if manifest.path is None:
        return 0
    folder = Path(manifest.path)
    if not folder.is_dir() or _is_link(folder):
        # 插件目录本身是链接时，「在目录内」会以链接目标为基准：在这儿清理
        # 等于顺着攻击者指定的路径删别人的缓存。`_has_bytecode` 会拒绝这种
        # 插件，这里一个字节都不该动。
        return 0
    removed = 0
    for root, dirs, files in os.walk(folder, onerror=_warn_walk_error,
                                     followlinks=False):
        root_path = Path(root)
        for name in list(dirs):
            child = root_path / name
            if not _is_cache_name(name):
                # 不跟进去：walk 只认符号链接，Windows 的目录 junction 它照样
                # 会穿过去；指向目录之外的子目录同理。
                if _is_link(child) or not _within(folder, child):
                    dirs.remove(name)
                continue
            dirs.remove(name)  # 这棵子树马上整个处理掉，不必再走进去
            if _is_link(child):
                # 只摘链接本身，绝不 rmtree：那会顺着链接把目标目录清空。
                try:
                    child.unlink()
                    removed += 1
                except OSError:
                    # junction 在 Windows 上 unlink 会被拒；rmdir 只摘重解析点，
                    # 同样不会碰到目标目录。
                    try:
                        os.rmdir(child)
                        removed += 1
                    except OSError:
                        log.warning("清理字节码目录链接失败：%s", child)
                continue
            if not _within(folder, child):
                log.warning("字节码目录不在插件目录内，跳过：%s", child)
                continue
            try:
                shutil.rmtree(child)
                removed += 1
            except OSError:
                log.warning("清理字节码目录失败：%s", child)
        for name in files:
            if not _is_pyc_name(name):
                continue
            item = root_path / name
            if item.is_symlink():
                try:
                    item.unlink()
                    removed += 1
                except OSError:
                    log.warning("清理字节码文件链接失败：%s", item)
                continue
            if not _within(folder, item):
                continue
            try:
                item.unlink()
                removed += 1
            except OSError:
                log.warning("清理字节码文件失败：%s", item)
    return removed


def _has_bytecode(folder: Path) -> bool:
    """目录里是否存在会被 importlib 优先执行的字节码。

    importlib 的 `get_code()` 是拿 `cache_from_source()` 拼路径后**直接
    open**，会顺着符号链接走进去；而 `rglob` 对链接目录的处理各版本不一，
    「看不见」不等于「不会执行」。所以这里自己走目录树：`__pycache__`、
    `*.pyc` 一律按残留处理；符号链接 / junction / 指向目录之外的子目录
    按「结构可疑」拒绝加载。走不动就 fail-closed，别默认干净。
    """
    if not folder.is_dir():
        return False
    if _is_link(folder):
        # 插件目录本身是链接：哈希会以链接目标为准，卸载/清理也会跟过去。
        log.warning("插件目录本身是符号链接/junction，拒绝加载：%s", folder)
        return True
    try:
        for root, dirs, files in os.walk(folder, onerror=_reraise,
                                         followlinks=False):
            root_path = Path(root)
            for name in files:
                if _is_pyc_name(name):
                    return True
            for name in dirs:
                child = root_path / name
                if _is_cache_name(name):
                    log.warning("插件目录里有残留的字节码目录：%s", child)
                    return True
                if _is_link(child):
                    log.warning("插件目录里有符号链接/junction，按残留字节码处理：%s",
                                child)
                    return True
                if not _within(folder, child):
                    log.warning("插件目录里的子目录指向目录之外，按残留字节码处理：%s",
                                child)
                    return True
    except (OSError, RuntimeError) as exc:
        # 3.12 的 resolve() 遇链接环抛 RuntimeError（3.13 才统一成 OSError）。
        log.warning("扫描插件目录失败，按存在字节码处理：%s: %s", folder, exc)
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
        if any(_is_cache_name(part) for part in parts) or _is_pyc_name(item.name):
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
    if _has_bytecode(Path(manifest.path)):
        # 清不掉就别登记：登记完也过不了 verify，等于给用户一个「装好了却
        # 永远加载不起来」的插件，还看不出原因。
        log.warning("插件目录里还有清不掉的字节码或可疑链接，拒绝登记：%s",
                    manifest.id)
        return False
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
