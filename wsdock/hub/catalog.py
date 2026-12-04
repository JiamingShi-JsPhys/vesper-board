"""随包的可安装插件目录（本地市场）。

`hub/builtin/` 是装好即用的内置插件；`hub/catalog/` 放的是「可选插件」：
不加载、不出现在侧栏，用户在插件中心点「＋」才复制到用户插件目录并登记
完整性记录。目录随安装包分发，所以离线也能装。
"""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

from . import integrity
from .loader import PluginManifest, _scan, user_plugin_dir
from .manifest import _ID_RE

CATALOG_DIR = Path(__file__).resolve().parent / "catalog"


def available(installed_ids: set[str] | None = None) -> list[PluginManifest]:
    """目录里还没装的插件。

    不传 `installed_ids` 就自己扫一遍用户插件目录——「可安装」的定义是
    「目录里有、用户目录里没有」，让默认行为直接说真话，别让调用方忘了过滤。
    """
    if installed_ids is None:
        installed_ids = {m.id for m in _scan(user_plugin_dir())}
    return [m for m in _scan(CATALOG_DIR) if m.id not in installed_ids]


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
    shutil.rmtree(staging, ignore_errors=True)
    try:
        staging.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, staging)
        staging.rename(target)
    except OSError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    installed = replace(manifest, path=target)
    if not integrity.record(installed):
        shutil.rmtree(target, ignore_errors=True)
        raise OSError("完整性记录写不进磁盘，插件不会被加载")
    return installed
