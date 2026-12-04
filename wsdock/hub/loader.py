"""插件发现与加载。

两类目录：

* 内置：`wsdock/hub/builtin/<id>/manifest.toml`，随包分发（Canvas、课表等以后搬进来）；
* 用户：`<数据目录>/plugins/<id>/manifest.toml`，用户自己装。

加载失败只影响那一个插件：清单坏了报 ManifestError，代码抛异常记日志并跳过。
"""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from .. import paths
from . import integrity
from .manifest import ManifestError, PluginManifest, find_manifest, load_file

log = logging.getLogger("wsdock.hub.loader")

BUILTIN_DIR = Path(__file__).resolve().parent / "builtin"


@contextlib.contextmanager
def _no_bytecode():
    """加载用户插件期间禁止写 .pyc：否则源码哈希管不到实际执行的字节码。"""
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        yield
    finally:
        sys.dont_write_bytecode = previous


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
        # `.installing` 是装到一半的暂存目录，点开头的目录也不该被当成插件；
        # 老版本把暂存放进 plugins/ 里，这里顺手把残留挡掉。
        if child.name.startswith(".") or child.name.endswith(".installing"):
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


def _is_builtin_path(path) -> bool:
    """清单里的目录是否就在随包目录下（解析符号链接后再比）。

    `is_builtin()` 与 `load_module()` 原本各写了一遍这个判断——一处判断
    「默认是否启用」，一处决定「能不能 import 已安装模块」。两处必须同步；
    只改一处就会出现「默认启用的插件被当成用户插件按文件加载」。
    """
    return (path is not None
            and Path(path).resolve().parent == BUILTIN_DIR.resolve())


def is_builtin(manifest: PluginManifest) -> bool:
    """随包分发的插件才默认启用；用户装进来的必须先明确开启。"""
    try:
        return _is_builtin_path(manifest.path)
    except OSError:
        return False


def load_module(manifest: PluginManifest) -> ModuleType:
    """把 inproc 插件 import 进来。"""
    if manifest.kind != "inproc":
        raise ManifestError("process 插件由进程宿主加载，不走这条路")
    entry = manifest.entry
    builtin = _is_builtin_path(manifest.path)
    if entry and "." in entry and builtin:
        # 只有随包插件可以 import 已安装模块；用户插件一律走文件路径，
        # 防止清单里写 `os` / `subprocess` 之类直接 import 宿主模块。
        return importlib.import_module(entry)
    # 用户插件：entry 是插件目录里的模块名（默认 plugin.py），也可以指向
    # 一个带 __init__.py 的子包。子包方式让多文件插件用相对 import，
    # 不必把全部代码塞进一个 plugin.py。
    folder = manifest.path or Path()
    module_name = entry or "plugin"
    spec_name = "wsdock_plugin_" + manifest.id.replace(".", "_").replace("-", "_")
    # 清掉旧的 __pycache__，并在 exec 期间禁止写字节码：Python 会优先加载
    # 一个 UNCHECKED_HASH 的 .pyc，那样一致性校验就只校验了一份没被执行的源码。
    integrity.purge_bytecode(manifest)
    if integrity.has_bytecode(manifest):
        # 清不掉就不能往下走：`exec` 会顺着 importlib 的路径查找读走那份字节码。
        # registry 调用前已经查过一次，这里补的是「清理失败」和「校验之后又被
        # 塞进来」这两种情况。
        raise ManifestError("插件目录里还有清不掉的字节码缓存，拒绝执行")
    base = folder / module_name.replace(".", "/")
    file = base.with_suffix(".py") if base.suffix != ".py" else base
    package = base / "__init__.py"
    if package.is_file():
        spec = importlib.util.spec_from_file_location(
            spec_name, package, submodule_search_locations=[str(base)])
    elif file.is_file():
        spec = importlib.util.spec_from_file_location(spec_name, file)
    else:
        raise ManifestError("找不到入口文件 %s（或 %s）" % (file, package))
    if spec is None or spec.loader is None:
        raise ManifestError("入口文件无法加载：%s" % base)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec_name] = module
    with _no_bytecode():
        spec.loader.exec_module(module)
    return module
