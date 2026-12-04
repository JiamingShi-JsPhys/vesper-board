"""随包的可安装插件目录（本地市场）。

`hub/builtin/` 是装好即用的内置插件；`hub/catalog/` 放的是「可选插件」：
不加载、不出现在侧栏，用户在插件中心点「＋」才复制到用户插件目录并登记
完整性记录。目录随安装包分发，所以离线也能装。

**所有插件源码都放在 `hub/catalog/<id>/` 下**，不要再往别处新增插件目录；
插件中心「检查更新」就是重新扫这个目录，比较版本后给出可更新列表。
目录里不要放 `__init__.py`：同级的 `catalog.py` 是模块，一旦这里的目录变成
常规包，`from . import catalog` 会优先导入目录，导致整个插件市场的代码消失。
"""

from __future__ import annotations

import logging
import os
import shutil
import stat
from dataclasses import replace
from pathlib import Path
from typing import Iterable

from ..version import version_tuple
from . import integrity
from .loader import PluginManifest, _scan, is_builtin, user_plugin_dir
from .manifest import _ID_RE

log = logging.getLogger("wsdock.hub.catalog")

CATALOG_DIR = Path(__file__).resolve().parent / "catalog"

# FILE_ATTRIBUTE_REPARSE_POINT：junction / 挂载点也带这一位。
_REPARSE_POINT = 0x400


def _is_link(path: Path) -> bool:
    """符号链接，或 Windows 的 junction / 挂载点。"""
    try:
        info = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & _REPARSE_POINT)


def _unlink_link(path: Path) -> None:
    """摘掉一个重解析点，但不跟进去。

    目录符号链接和 junction 只能用 `os.rmdir`（删的是链接本身）；文件级
    重解析点（文件符号链接、某些云盘的占位文件）用 `rmdir` 会 `ENOTDIR`，
    于是整棵插件目录留在原地——先试 `rmdir` 再退回 `unlink`。
    """
    try:
        os.rmdir(path)
        return
    except OSError:
        pass
    try:
        os.unlink(path)
    except OSError:
        log.warning("摘不掉插件目录里的链接：%s", path, exc_info=True)


def _remove_tree(path: Path) -> None:
    """递归删除，但绝不穿过链接。

    `shutil.rmtree` 会把 `plugins/<id>` 里嵌套的 junction 当成普通目录走进去，
    连带删掉一个和插件毫无关系的目录。这里遇到重解析点只摘链接本身。
    """
    if _is_link(path):
        _unlink_link(path)
        return
    try:
        entries = list(os.scandir(path))
    except FileNotFoundError:
        return
    except OSError:
        log.warning("列不出插件目录的内容：%s", path, exc_info=True)
        return
    for entry in entries:
        child = Path(entry.path)
        if _is_link(child):
            _unlink_link(child)
        elif entry.is_dir(follow_symlinks=False):
            _remove_tree(child)
        else:
            try:
                os.unlink(child)
            except OSError:
                # 只读文件（或被杀软占着）先去掉只读位再试一次。
                try:
                    os.chmod(child, stat.S_IWRITE)
                    os.unlink(child)
                except OSError:
                    log.warning("删不掉插件目录里的文件：%s", child)
    try:
        os.rmdir(path)
    except OSError:
        try:
            os.chmod(path, stat.S_IWRITE)
            os.rmdir(path)
        except OSError:
            log.warning("删不掉插件目录：%s", path)


def _safe_rmtree(path: Path, root: Path) -> bool:
    """只删 `root` 里面的路径；越界拒绝，链接只摘不跟。返回是否真的删过。

    两道闸：
    1. 词法上必须在 `root` 之内（`abspath` 先归一化 `..`，`normcase` 抹平大小写）；
    2. 从 `root` 到目标的**每一层**都不能是重解析点——名字还在里面、实际已经
       跳到别处的路径，删下去和越界没有区别。
    `path` 自己是链接不算越界：那正是要摘掉的东西。
    """
    path = Path(path)
    root = Path(root)
    try:
        target = Path(os.path.normcase(os.path.abspath(path)))
        base = Path(os.path.normcase(os.path.abspath(root)))
    except OSError:
        return False
    if target == base or base not in target.parents:
        log.warning("拒绝删除插件目录之外的路径：%s", path)
        return False
    if _is_link(root):
        # `plugins/` 本身被换成 junction 时，名字看起来还在里面，实际删的是
        # 链接那一头。这种情况一律不动手，让用户看到「删不掉」。
        log.warning("插件根目录是个链接，拒绝删除：%s", root)
        return False
    for parent in target.parents:
        if parent == base:
            break
        if _is_link(parent):
            log.warning("路径中间有链接，拒绝删除：%s（%s）", path, parent)
            return False
    if os.path.lexists(path):
        _remove_tree(path)
        return not os.path.lexists(path)
    return False


def available(installed_ids: set[str] | None = None) -> list[PluginManifest]:
    """目录里还没装的插件。

    不传 `installed_ids` 就自己扫一遍用户插件目录——「可安装」的定义是
    「目录里有、用户目录里没有」，让默认行为直接说真话，别让调用方忘了过滤。
    """
    if installed_ids is None:
        installed_ids = {m.id for m in _scan(user_plugin_dir())}
    return [m for m in _scan(CATALOG_DIR) if m.id not in installed_ids]


def updates(
    installed: Iterable[PluginManifest],
) -> list[tuple[PluginManifest, PluginManifest]]:
    """目录里比已装版本新的插件，返回 `(已装, 目录里)` 对。

    「更新」只认版本号：目录里的代码改了却没改 `version`，就不算更新
    —— 内容哈希是安装时才算的，没有基线可比。插件发版必须升版本号。
    """
    current = {m.id: m for m in installed if m.id}
    found: list[tuple[PluginManifest, PluginManifest]] = []
    for candidate in _scan(CATALOG_DIR):
        old = current.get(candidate.id)
        if old is None or is_builtin(old):
            # 内置插件随安装包走，不在用户插件目录里，没法用一次复制替换；
            # 同名时也不能把「随包」当成「已装了个旧版」。
            continue
        if version_tuple(candidate.version) > version_tuple(old.version):
            found.append((old, candidate))
    found.sort(key=lambda pair: pair[1].name)
    return found


def _source_inside_catalog(source: Path) -> bool:
    """目录里的插件源必须真的在 `CATALOG_DIR` 下，别被构造出来的 path 带走。"""
    try:
        base = CATALOG_DIR.resolve()
        real = source.resolve()
        return real.parent == base
    except OSError:
        return False


def install(manifest: PluginManifest) -> PluginManifest:
    """把目录里的插件复制到用户插件目录并登记完整性。

    失败时保证不留半装状态（先写暂存目录再改名），完整性记录写不进去就整目录
    回滚 —— 否则下次启动会被判成「没有完整性记录」而拒绝加载。
    """
    # `parse()` 已经按同一份正则校验过 id；这里再拦一道，是因为 id 会直接拼进
    # 目标路径，万一以后有人手工构造 manifest 传进来，`..` 就能把复制写到目录外。
    if not _ID_RE.match(manifest.id or ""):
        raise OSError("插件 id 不合法")
    # 不能用 `manifest.path or ""` 兜底：`Path("")` 就是当前工作目录，
    # is_dir() 恒真，会把启动目录整棵复制进插件目录。
    if manifest.path is None:
        raise OSError("插件源目录不存在")
    source = Path(manifest.path)
    if not source.is_dir():
        raise OSError("插件源目录不存在")
    target = user_plugin_dir() / manifest.id
    if target.exists():
        raise FileExistsError("%s 已经装过了" % manifest.name)
    # 暂存目录必须放在 `plugins/` 之外：`_scan()` 会遍历 plugins 下的任意子目录，
    # 放在里面的半装目录会被当成「已安装的插件」——卡片消失、又没有卸载按钮。
    staging = user_plugin_dir().parent / ".installing" / manifest.id
    _safe_rmtree(staging, user_plugin_dir().parent)
    try:
        staging.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, staging)
        staging.rename(target)
    except OSError:
        _safe_rmtree(staging, user_plugin_dir().parent)
        raise
    installed = replace(manifest, path=target)
    if not integrity.record(installed):
        _safe_rmtree(target, user_plugin_dir())
        raise OSError("完整性记录写不进磁盘，插件不会被加载")
    return installed


def _restore(target: Path, backup: Path, scratch: Path) -> bool:
    """把备份改名回 `target`；成功返回 True。

    全部用改名，不先删：删到一半失败会把新旧两份一起丢掉。新目录先挪到
    `scratch`（随后再删），旧目录才改得回来。
    """
    if not backup.exists():
        # 没有备份就谈不上「回滚成功」：调用方据此决定要不要说「已还原」。
        return False
    try:
        if target.exists():
            _safe_rmtree(scratch, user_plugin_dir().parent)
            target.rename(scratch)
        backup.rename(target)
    except OSError:
        log.exception("回滚 %s 失败，旧版本备份留在 %s", target.name, backup)
        return False
    _safe_rmtree(scratch, user_plugin_dir().parent)
    return True


def _recover(plugin_id: str, target: Path, work: Path) -> None:
    """收拾上一次更新中断留下的现场。

    两次改名之间被杀，会留下「`target` 不在、`.backup` 在」这种状态：那是
    唯一一份还能用的插件。必须先改名回去，再清暂存；顺序反了就会把唯一
    能恢复的版本删掉，用户只能卸载重装。
    """
    staging = work / (plugin_id + ".update")
    backup = work / (plugin_id + ".backup")
    if backup.exists() and not target.exists():
        try:
            backup.rename(target)
            log.warning("插件 %s 上次更新中断，已还原旧版本", plugin_id)
        except OSError:
            log.exception("插件 %s 上次更新留下的备份还原不了", plugin_id)
    if target.exists():
        _safe_rmtree(staging, user_plugin_dir().parent)
        _safe_rmtree(backup, user_plugin_dir().parent)


def update(installed: PluginManifest, candidate: PluginManifest) -> PluginManifest:
    """用目录里的新版本替换已装插件；任何一步失败都回到旧目录。

    已经加载的插件不会在这里重载：调用方负责提示用户重启。热替换模块会留下
    旧插件启动的线程/定时器，比「重启后生效」危险得多。
    """
    if installed.id != candidate.id or not _ID_RE.match(installed.id or ""):
        raise OSError("插件 id 不一致")
    if candidate.path is None or not _source_inside_catalog(Path(candidate.path)):
        raise OSError("插件源目录不在随包目录里")
    source = Path(candidate.path)
    if not source.is_dir():
        raise OSError("插件源目录不存在")
    if version_tuple(candidate.version) <= version_tuple(installed.version):
        raise OSError("目录里的版本并不比已装的新")

    target = user_plugin_dir() / installed.id
    if target.resolve().parent != user_plugin_dir().resolve():
        raise OSError("插件目录不在用户插件目录里")

    # 备份与暂存都放 `.installing/`：`_scan()` 会跳过点开头的目录，
    # 更新到一半被杀不会多出一张「已安装」卡片。
    work = user_plugin_dir().parent / ".installing"
    staging = work / (installed.id + ".update")
    backup = work / (installed.id + ".backup")
    _recover(installed.id, target, work)
    if not target.is_dir():
        raise OSError("插件还没有安装，不能更新")

    updated = replace(candidate, path=target)
    moved_old = False
    try:
        work.mkdir(parents=True, exist_ok=True)
        # 上一次失败可能留下半个暂存目录，`copytree` 遇到已存在的目标会直接抛错。
        _safe_rmtree(staging, user_plugin_dir().parent)
        shutil.copytree(source, staging)
        try:
            target.rename(backup)
        except OSError as exc:
            # WinError 5/32：有程序正拿着目录里的文件（杀软扫描、被占用的
            # .pyc）。原样抛出去只有「拒绝访问」，用户看不出该做什么。
            if getattr(exc, "winerror", None) in (5, 32) or exc.errno in (13, 16):
                raise OSError("插件目录正被占用，关掉正在使用它的程序后再试") from exc
            raise
        moved_old = True
        staging.rename(target)
    except OSError:
        _safe_rmtree(staging, user_plugin_dir().parent)
        if moved_old:
            _restore(target, backup, staging)
        raise

    try:
        recorded = integrity.record(updated)
    except Exception:                 # noqa: BLE001 - 登记失败也必须走回滚
        log.exception("插件 %s 更新后登记完整性时出错", installed.id)
        recorded = False
    if not recorded:
        # 目录已经换新、完整性记录却写不进去：不恢复旧目录的话，下次启动会
        # 因为「哈希对不上/没有记录」拒绝加载，用户看到的是插件被更新弄坏了。
        if _restore(target, backup, staging):
            raise OSError("完整性记录写不进磁盘，已回滚到旧版本")
        raise OSError("完整性记录写不进磁盘，旧版本也没能还原，请卸载后重装")

    _safe_rmtree(backup, user_plugin_dir().parent)
    log.info("插件 %s 已从 %s 更新到 %s", installed.id,
             installed.version, candidate.version)
    return updated
