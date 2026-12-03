"""插件发现与加载。

两类目录：

* 内置：`wsdock/hub/builtin/<id>/manifest.toml`，随包分发（Canvas、课表等以后搬进来）；
* 用户：`<数据目录>/plugins/<id>/manifest.toml`，用户自己装。

加载失败只影响那一个插件：清单坏了报 ManifestError，代码抛异常记日志并跳过。
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from .. import paths
from .manifest import ManifestError, PluginManifest, find_manifest, load_file

log = logging.getLogger("wsdock.hub.loader")

BUILTIN_DIR = Path(__file__).resolve().parent / "builtin"


def user_plugin_dir() -> Path:
    d = paths.data_dir() / "plugins"
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass
class PluginEntry:
    manifest: PluginManifest
    module: ModuleType | None = None
    api: object | None = None
    error: str = ""


def _scan(folder: Path) -> list[PluginManifest]:
    out: list[PluginManifest] = []
    if not folder.is_dir():
        return out
    for child in sorted(folder.iterdir()):
        if not child.is_dir():
            continue
        manifest_path = find_manifest(child)
        if manifest_path is None:
            continue
        try:
            out.append(load_file(manifest_path))
        except ManifestError as exc:
            log.warning("跳过插件 %s：%s", child.name, exc)
    return out


def discover() -> list[PluginManifest]:
    """内置优先；同 id 时内置覆盖用户目录里的同名插件。"""
    seen: dict[str, PluginManifest] = {}
    for manifest in _scan(BUILTIN_DIR) + _scan(user_plugin_dir()):
        seen.setdefault(manifest.id, manifest)
    return list(seen.values())


def is_builtin(manifest: PluginManifest) -> bool:
    """随包分发的插件才默认启用；用户装进来的必须先明确开启。"""
    try:
        return (manifest.path is not None
                and Path(manifest.path).resolve().parent == BUILTIN_DIR.resolve())
    except OSError:
        return False


def load_module(manifest: PluginManifest) -> ModuleType:
    """把 inproc 插件 import 进来。"""
    if manifest.kind != "inproc":
        raise ManifestError("process 插件由进程宿主加载，不走这条路")
    entry = manifest.entry
    builtin = (manifest.path is not None
               and Path(manifest.path).resolve().parent == BUILTIN_DIR.resolve())
    if entry and "." in entry and builtin:
        # 只有随包插件可以 import 已安装模块；用户插件一律走文件路径，
        # 防止清单里写 `os` / `subprocess` 之类直接 import 宿主模块。
        return importlib.import_module(entry)
    # 用户插件：entry 是插件目录里的模块名（默认 plugin.py）
    folder = manifest.path or Path()
    module_name = entry or "plugin"
    file = folder / (module_name.replace(".", "/") + ".py")
    if not file.is_file():
        raise ManifestError("找不到入口文件 %s" % file)
    spec_name = "wsdock_plugin_" + manifest.id.replace(".", "_").replace("-", "_")
    spec = importlib.util.spec_from_file_location(spec_name, file)
    if spec is None or spec.loader is None:
        raise ManifestError("入口文件无法加载：%s" % file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec_name] = module
    spec.loader.exec_module(module)
    return module
