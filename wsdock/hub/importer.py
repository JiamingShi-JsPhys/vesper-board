"""导入用户自带的插件包（.zip）。

和 `catalog.install()` 的区别只有来源：那边从随包目录复制，这边从用户选的
压缩包解出来。落地路径、暂存位置、完整性登记完全共用同一条链路——包括
「暂存目录必须在 `plugins/` 之外」这条，否则半装的目录会被 `_scan()` 当成
已安装插件。

安全性按「压缩包是敌意输入」来写：

* 绝对路径、盘符、`..`、反斜杠、`:`（NTFS 备用流）、NUL、符号链接、加密条目
  一律拒；
* 解压总量、条目数、目录深度都有上限（防解压炸弹）；
* 每条路径先 `resolve()` 再确认还在暂存目录里（防符号链接穿越）；
* 清单解析不出就不落地，`commit()` 之前退出等于什么都没发生。
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import zipfile
import zlib
from dataclasses import dataclass, replace
from pathlib import Path

from . import integrity
from .loader import PluginManifest, user_plugin_dir
from .manifest import _ID_RE, ManifestError, load_file

log = logging.getLogger("wsdock.hub.import")

MAX_BYTES = 32 * 1024 * 1024          # 解压后总大小
MAX_ARCHIVE = 64 * 1024 * 1024        # 压缩包本身的体积上限
MAX_ENTRIES = 500                     # 文件数
MAX_DEPTH = 6                         # 目录层数
MANIFESTS = ("manifest.toml", "manifest.json", "plugin.toml")
_RESERVED = frozenset({
    "con", "prn", "aux", "nul", "conin$", "conout$",
    *("com%d" % i for i in range(0, 10)),
    *("lpt%d" % i for i in range(0, 10)),
    # Win32 也认上标数字：`COM¹` 就是 `COM1`。
    *("com%s" % c for c in "¹²³"),
    *("lpt%s" % c for c in "¹²³"),
})
# macOS 压缩出来的包会带这一层，和「唯一顶层目录」的判定互斥，先剔掉再算。
_JUNK_TOPS = frozenset({"__MACOSX"})
_JUNK_NAMES = frozenset({".DS_Store", "Thumbs.db", "desktop.ini"})
# zipfile 在读条目时可能抛的各种「包坏了」；全部归成用户能看懂的导入失败。
# ValueError 覆盖两件事：文件名标了 UTF-8 却不是合法 UTF-8（解码在
# `ZipFile()` 构造里就会炸），以及压缩参数越界。
_BAD_ARCHIVE = (zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError,
                NotImplementedError, EOFError, ValueError, zlib.error)


class PluginImportError(Exception):
    """导入失败；消息直接展示给用户。"""


def _drop(staging: Path | None) -> None:
    """删掉暂存目录；删不掉只记日志，别把真正的失败原因盖掉。"""
    if staging is None:
        return
    try:
        # `commit()` 成功时暂存已经被 rename 走了。不判存在的话，每次正常
        # 导入都会打一条「没清干净」的假警告，真出问题时就没人看日志了。
        if not staging.exists():
            return
        shutil.rmtree(staging, ignore_errors=False)
    except OSError as exc:
        log.warning("暂存目录没清干净：%s（%s）", staging, exc)


@dataclass
class Package:
    """解到暂存目录、还没落地的插件包。"""

    manifest: PluginManifest
    staging: Path

    def commit(self) -> PluginManifest:
        """改名到 `plugins/<id>/` 并登记完整性；失败会回滚。"""
        # 清单已经过 `manifest.parse` 校验，这里再挡一次：`commit()` 是公开
        # 方法，将来若有别的调用方（命令行、脚本）也不会拿 id 去拼出 `..`。
        if not _ID_RE.match(self.manifest.id or ""):
            raise PluginImportError("插件 id 不合法：%r" % self.manifest.id)
        target = user_plugin_dir() / self.manifest.id
        if target.exists():
            raise PluginImportError(
                "%s 已经装过了，先卸载再导入" % self.manifest.name)
        try:
            self.staging.rename(target)
        except OSError as exc:
            raise PluginImportError("装不进去：%s" % exc) from exc
        installed = replace(self.manifest, path=target)
        if not integrity.record(installed):
            # record() 返回 False 有好几种原因（包里有读不出的文件、清单读不
            # 回来、写盘失败）。文案只提磁盘会把人带偏，日志里留全一点。
            log.warning("完整性登记失败：id=%s path=%s", installed.id, target)
            _drop(target)
            raise PluginImportError("这个插件的完整性记录没能写下来，"
                                    "它不会被加载（详见日志）")
        return installed

    def discard(self) -> None:
        _drop(self.staging)


def _bad_name(name: str) -> str:
    """返回不合法的原因；合法时返回空串。"""
    if not name or name in (".", ".."):
        return "包里有空路径"
    if "\x00" in name:
        return "路径里有 NUL 字符"
    if "\\" in name:
        # 反斜杠在 zip 里是非法分隔符，两种解释都能穿越目录，直接拒。
        return "路径里有反斜杠：%s" % name
    if ":" in name:
        # `a.py:stream` 在 Windows 上会写成 NTFS 备用数据流：文件看得见、
        # 内容却藏在另一条流里，杀软和用户的资源管理器都看不全。
        return "路径里有冒号：%s" % name
    if name.startswith("/"):
        return "路径是绝对路径：%s" % name
    parts = name.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            return "路径里有 .. 或空段：%s" % name
        stem = part.split(".")[0].lower()
        if stem in _RESERVED:
            return "路径里有 Windows 保留名：%s" % name
        if part != part.rstrip(" ."):
            return "路径以空格或点结尾：%s" % name
    if len(parts) > MAX_DEPTH:
        return "目录层数超过 %d：%s" % (MAX_DEPTH, name)
    return ""


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0o170000
    return mode == 0o120000


def _messy(name: str) -> bool:
    """打包工具的残留文件，不参与「唯一顶层目录」的判断。"""
    parts = name.split("/")
    return parts[0] in _JUNK_TOPS or parts[-1] in _JUNK_NAMES


def _prefix(names: list[str]) -> str:
    """包内清单所在的那一层：`""` 或唯一顶层目录 `x/`。"""
    for name in names:
        if name in MANIFESTS:
            return ""
    useful = [name for name in names if not _messy(name)]
    tops = {name.split("/", 1)[0] for name in useful}
    if len(tops) == 1:
        top = next(iter(tops))
        if any(name == top + "/" + m for name in useful for m in MANIFESTS):
            return top + "/"
    raise PluginImportError(
        "包里找不到 %s（要么平铺在根上，要么放在唯一一层文件夹里）"
        % MANIFESTS[0])


def inspect(archive: Path) -> Package:
    """校验并解到暂存目录，返回待确认的包；调用方决定 commit 还是 discard。"""
    archive = Path(archive)
    if not archive.is_file():
        raise PluginImportError("找不到这个文件：%s" % archive.name)
    try:
        size = archive.stat().st_size
    except OSError as exc:
        raise PluginImportError("读不了这个文件：%s" % exc) from exc
    if size > MAX_ARCHIVE:
        raise PluginImportError("压缩包有 %d MB，超过上限 %d MB"
                                % (size // (1024 * 1024),
                                   MAX_ARCHIVE // (1024 * 1024)))
    try:
        zf = zipfile.ZipFile(archive)
    except (*_BAD_ARCHIVE, OSError) as exc:
        raise PluginImportError("这不是一个能读的 zip：%s" % exc) from exc

    staging: Path | None = None
    current = ""          # 出错时用来指认是哪个条目，别把整条路径抛给用户
    try:
        with zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            if not infos:
                raise PluginImportError("压缩包是空的")
            if len(infos) > MAX_ENTRIES:
                raise PluginImportError("包里有 %d 个文件，超过上限 %d"
                                        % (len(infos), MAX_ENTRIES))
            total = 0
            for info in infos:
                reason = _bad_name(info.filename)
                if reason:
                    raise PluginImportError(reason)
                if info.flag_bits & 0x1:
                    raise PluginImportError("包里有加密条目：%s" % info.filename)
                if _is_symlink(info):
                    raise PluginImportError("包里有符号链接：%s" % info.filename)
                total += max(0, info.file_size)
                if total > MAX_BYTES:
                    raise PluginImportError("解压后超过 %d MB，拒绝导入"
                                            % (MAX_BYTES // (1024 * 1024)))

            names = [i.filename for i in infos]
            prefix = _prefix(names)
            parent = user_plugin_dir().parent / ".importing"
            parent.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix="pkg-", dir=str(parent)))
            root = staging.resolve()
            for info in infos:
                rel = info.filename[len(prefix):]
                current = Path(rel).name
                target = (staging / rel).resolve()
                # resolve 之后必须还在暂存目录里：符号链接/`..` 都会在这里被挡住。
                if root != target and root not in target.parents:
                    raise PluginImportError(
                        "包里的路径跑出了目录：%s" % info.filename)
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 256)

            manifest_path = next(
                (staging / m for m in MANIFESTS if (staging / m).is_file()), None)
            if manifest_path is None:
                raise PluginImportError("解出来的包里没有 %s" % MANIFESTS[0])
            manifest = load_file(manifest_path)

        if manifest.kind == "inproc":
            entry = (manifest.entry or "plugin").replace(".", "/") + ".py"
            if not (staging / entry).is_file():
                raise PluginImportError("包里缺少入口文件 %s" % entry)
        if (user_plugin_dir() / manifest.id).exists():
            raise PluginImportError("%s 已经装过了，先卸载再导入" % manifest.name)
        return Package(manifest=manifest, staging=staging)
    except (ManifestError, TypeError, KeyError, AttributeError) as exc:
        # `views = 5` 这种形状错误在 list() 里抛的是 TypeError，不是
        # ManifestError；漏掉就会一路冒成界面上的 traceback。
        _drop(staging)
        raise PluginImportError("清单不合法：%s" % exc) from exc
    except _BAD_ARCHIVE as exc:
        # 截断的包、不支持的压缩算法、CRC 对不上都在这里；不归一的话
        # `zipfile` 的内部异常会一路冒到界面，变成一条看不懂的报错。
        _drop(staging)
        raise PluginImportError("解压失败：%s" % exc) from exc
    except OSError as exc:
        _drop(staging)
        # 只给 strerror 和条目名：完整路径会把用户名、暂存目录布局一起带上
        # 屏幕（还会被下一行的异常消息带进富文本弹窗）。
        detail = getattr(exc, "strerror", None) or exc
        where = "（%s）" % current if current else ""
        raise PluginImportError("解压失败：%s%s" % (detail, where)) from exc
    except BaseException:
        # PluginImportError 以及任何意外（含 KeyboardInterrupt）都保证不留垃圾。
        _drop(staging)
        raise


def discard_all() -> None:
    """清掉上次异常退出留下的暂存目录；启动时调用，别让它们越堆越多。"""
    parent = user_plugin_dir().parent / ".importing"
    if not parent.is_dir():
        return
    for child in parent.iterdir():
        if child.is_dir():
            _drop(child)
        else:
            try:
                os.remove(child)
            except OSError as exc:
                log.warning("清理导入残留失败：%s（%s）", child.name, exc)
