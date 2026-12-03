"""插件清单：一个插件能做什么、能碰什么，全部写在这个文件里。

设计原则（照 VS Code 的 contributes / activationEvents 缩到最小）：

* 核心不认识任何业务字段，插件只声明「我要一个视图、一条命令、哪些权限」。
* 权限分三类，安装时逐条展示：网络域名、认证域、写动作码。
* 清单是数据，不是代码；解析失败只会让这一个插件不可用，不影响宿主。
"""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

API_VERSION = 1
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$")
_ACTION_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
VIEW_KINDS = ("list", "table", "cards", "timeline")
PLUGIN_KINDS = ("inproc", "process")


class ManifestError(ValueError):
    """清单不合法；消息直接展示给用户。"""


@dataclass(frozen=True)
class Permissions:
    network: tuple[str, ...] = ()
    auth: tuple[str, ...] = ()
    write: tuple[str, ...] = ()
    files: str = "none"          # none | read

    def as_dict(self) -> dict:
        return {"network": list(self.network), "auth": list(self.auth),
                "write": list(self.write), "files": self.files}


@dataclass(frozen=True)
class ViewContribution:
    id: str
    title: str
    icon: str = "dot"
    order: int = 100
    kind: str = "list"


@dataclass(frozen=True)
class CommandContribution:
    id: str
    title: str
    keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class PluginManifest:
    id: str
    name: str
    version: str
    api: int = API_VERSION
    kind: str = "inproc"
    entry: str = ""              # inproc: 模块名；process: 可执行文件
    description: str = ""
    activation: tuple[str, ...] = ("onStartup",)
    permissions: Permissions = field(default_factory=Permissions)
    views: tuple[ViewContribution, ...] = ()
    commands: tuple[CommandContribution, ...] = ()
    settings_schema: str = ""
    path: Path | None = None     # 插件目录，加载时才有

    # ---------------------------------------------------------------- 展示
    def permission_lines(self) -> list[str]:
        """安装确认页用的白话权限列表。"""
        out: list[str] = []
        for host in self.permissions.network:
            out.append("访问网络：%s" % host)
        for host in self.permissions.auth:
            if host.startswith("oidc:"):
                out.append("使用统一认证登录：%s" % host[5:])
            else:
                out.append("读取该校内域的登录会话：%s" % host)
        for code in self.permissions.write:
            out.append("执行写操作（每次都要你确认）：%s" % code)
        if self.permissions.files != "none":
            out.append("读取你选择的文件")
        return out


def _str_tuple(raw, key: str) -> tuple[str, ...]:
    value = raw.get(key, [])
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise ManifestError("%s 必须是字符串数组" % key)
    return tuple(x.strip() for x in value if x.strip())


def _check_hosts(hosts: tuple[str, ...], key: str) -> None:
    for host in hosts:
        probe = host[5:] if host.startswith("oidc:") else host
        if not _HOST_RE.match(probe.lower()):
            raise ManifestError("%s 里的域名不合法：%s" % (key, host))


def parse(raw: object, path: Path | None = None) -> PluginManifest:
    """把清单字典校验成 PluginManifest；出错抛 ManifestError。"""
    if not isinstance(raw, dict):
        raise ManifestError("清单必须是一个表")

    pid = str(raw.get("id") or "").strip()
    if not _ID_RE.match(pid):
        raise ManifestError("id 不合法：%r（小写字母数字，点/横线/下划线）" % pid)
    name = str(raw.get("name") or pid).strip()
    version = str(raw.get("version") or "0.0.0").strip()

    api = raw.get("api", API_VERSION)
    if not isinstance(api, int) or api != API_VERSION:
        raise ManifestError("api 版本 %r 不受支持（宿主是 %d）" % (api, API_VERSION))

    kind = str(raw.get("kind") or "inproc").strip()
    if kind not in PLUGIN_KINDS:
        raise ManifestError("kind 只能是 %s" % "/".join(PLUGIN_KINDS))

    entry = str(raw.get("entry") or "").strip()
    if kind == "process" and not entry:
        raise ManifestError("process 插件必须写 entry（可执行文件）")
    if kind == "inproc" and entry and not re.match(r"^[A-Za-z_][\w.]*$", entry):
        raise ManifestError("inproc 的 entry 必须是模块名")

    perms_raw = raw.get("permissions") or {}
    if not isinstance(perms_raw, dict):
        raise ManifestError("permissions 必须是表")
    files = str(perms_raw.get("files") or "none")
    if files not in ("none", "read"):
        raise ManifestError("permissions.files 只能是 none / read")
    permissions = Permissions(
        network=_str_tuple(perms_raw, "network"),
        auth=_str_tuple(perms_raw, "auth"),
        write=_str_tuple(perms_raw, "write"),
        files=files,
    )
    _check_hosts(permissions.network, "permissions.network")
    _check_hosts(permissions.auth, "permissions.auth")
    for code in permissions.write:
        if not _ACTION_RE.match(code):
            raise ManifestError("写动作码不合法：%s" % code)

    views = []
    seen_views = set()
    for item in raw.get("views") or []:
        if not isinstance(item, dict):
            raise ManifestError("views 里每一项都必须是表")
        vid = str(item.get("id") or "").strip()
        if not vid or vid in seen_views:
            raise ManifestError("视图 id 重复或为空：%r" % vid)
        seen_views.add(vid)
        kind_view = str(item.get("kind") or "list")
        if kind_view not in VIEW_KINDS:
            raise ManifestError("视图 %s 的 kind 不受支持：%s" % (vid, kind_view))
        try:
            order = int(item.get("order", 100))
        except (TypeError, ValueError):
            # 一个 order="abc" 的清单不能让整个插件中心崩掉。
            raise ManifestError("视图 %s 的 order 必须是整数" % vid) from None
        views.append(ViewContribution(
            id=vid,
            title=str(item.get("title") or vid),
            icon=str(item.get("icon") or "dot"),
            order=order,
            kind=kind_view,
        ))

    commands = []
    seen_cmd = set()
    for item in raw.get("commands") or []:
        if not isinstance(item, dict):
            raise ManifestError("commands 里每一项都必须是表")
        cid = str(item.get("id") or "").strip()
        if not cid or cid in seen_cmd:
            raise ManifestError("命令 id 重复或为空：%r" % cid)
        seen_cmd.add(cid)
        keys = item.get("keys") or []
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            raise ManifestError("命令 %s 的 keys 必须是字符串数组" % cid)
        commands.append(CommandContribution(
            id=cid, title=str(item.get("title") or cid),
            keys=tuple(k.strip().lower() for k in keys if k.strip()),
        ))

    return PluginManifest(
        id=pid,
        name=name,
        version=version,
        api=api,
        kind=kind,
        entry=entry,
        description=str(raw.get("description") or ""),
        activation=_str_tuple(raw, "activation") or ("onStartup",),
        permissions=permissions,
        views=tuple(views),
        commands=tuple(commands),
        settings_schema=str(raw.get("settings_schema") or ""),
        path=path,
    )


def load_file(path: Path) -> PluginManifest:
    """从 manifest.toml / manifest.json 读；两种都支持。"""
    try:
        if path.suffix.lower() == ".json":
            raw = json.loads(path.read_text(encoding="utf-8"))
        else:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ManifestError("读不了清单 %s：%s" % (path.name, exc)) from exc
    return parse(raw, path.parent)


def find_manifest(folder: Path) -> Path | None:
    for name in ("manifest.toml", "manifest.json", "plugin.toml"):
        candidate = folder / name
        if candidate.is_file():
            return candidate
    return None
