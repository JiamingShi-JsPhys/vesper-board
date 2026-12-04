"""插件清单：一个插件能做什么、能碰什么，全部写在这个文件里。

设计原则（照 VS Code 的 contributes / activationEvents 缩到最小）：

* 核心不认识任何业务字段，插件只声明「我要一个视图、一条命令、哪些权限」。
* 权限分三类，安装时逐条展示：网络域名、认证域、写动作码。
* 清单是数据，不是代码；解析失败只会让这一个插件不可用，不影响宿主。
"""

from __future__ import annotations

import ipaddress
import json
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

API_VERSION = 1
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
# 宿主自己的 hub 文件名，插件不能占用，否则 PluginStore 会覆盖审计/状态/完整性。
RESERVED_IDS = frozenset({"audit", "state", "integrity", "plugins"})
_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$")
_LABEL_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
_ACTION_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
VIEW_KINDS = ("list", "table", "cards", "timeline", "convert")
PLUGIN_KINDS = ("inproc", "process")

# 公共后缀（以及常见的「注册局级」后缀）。只写 `cn` / `edu.cn` 这类值会让
# 后缀匹配变成「整个 TLD 都授权给插件」——`auth = ["cn"]` 能拿到所有 .cn 站点
# 的会话（审计 P0：公共后缀击穿）。这里只列常见的；规则本身还要求至少两个标签。
PUBLIC_SUFFIXES = frozenset({
    "com", "net", "org", "edu", "gov", "mil", "int", "arpa",
    "io", "ai", "app", "dev", "cloud", "tech", "info", "biz", "xyz",
    "cn", "uk", "us", "jp", "kr", "de", "fr", "ru", "nl", "se", "no",
    "au", "ca", "ch", "it", "es", "pt", "pl", "cz", "at", "be", "dk",
    "fi", "ie", "il", "in", "sg", "hk", "mo", "tw", "br", "mx", "za",
    "edu.cn", "com.cn", "net.cn", "org.cn", "gov.cn", "ac.cn",
    "co.uk", "org.uk", "ac.uk", "gov.uk", "co.jp", "ne.jp", "or.jp",
    "co.kr", "or.kr", "com.hk", "edu.hk", "com.tw", "edu.tw",
    "com.au", "net.au", "org.au", "edu.au", "co.nz", "com.sg", "edu.sg",
    "co.in", "com.br", "co.za",
    # 动态 DNS / 托管平台的「注册局级」后缀：单个用户就能注册其下的名字，
    # 不能把整片后缀当成可信范围。
    "duckdns.org", "github.io", "vercel.app", "netlify.app", "pages.dev",
    "workers.dev", "herokuapp.com", "azurewebsites.net", "cloudfront.net",
    "s3.amazonaws.com", "blob.core.windows.net", "appspot.com",
})


# 二级共享后缀的前缀：`com.pl` / `ac.jp` / `co.il` 这类名字「谁都能注册」，
# 不是某个机构的域名。用「共享前缀 + 任意 ccTLD」的规则兜住黑名单漏网，
# 同时不会误伤 `firma.pl` 这种正常的两段域名（`firma` 不在表里）。
_SHARED_LABELS = frozenset({
    "com", "net", "org", "gov", "edu", "ac", "co", "or", "ne", "go",
    "gob", "mil", "sch", "ltd", "plc", "nom", "res", "firm", "store",
    "web", "arts", "rec", "info", "biz", "med", "gen", "id",
})


def is_public_suffix(value: str) -> bool:
    """`cn`、`edu.cn`、`co.uk`、`com.pl` 这类值不能作为可后缀匹配的授权范围。

    黑名单永远列不全（PSL 有几千条），所以再加一条形状规则：两段式、
    第一段是共享前缀、第二段是两字母国别码 —— 那基本就是注册局本身。
    两段都判断，`example.com` 这种真正的机构域名照常通过。
    """
    probe = (value or "").strip(".").lower()
    if probe in PUBLIC_SUFFIXES:
        return True
    labels = probe.split(".")
    if len(labels) == 1 and labels[0]:
        return True                    # 裸 TLD：`cn`
    if len(labels) == 2:
        head, tail = labels
        if head in _SHARED_LABELS and len(tail) == 2 and tail.isalpha():
            return True                # `com.pl` / `ac.jp` / `co.il`
    return False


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

    def hosts(self) -> tuple[str, ...]:
        """匿名 GET 能去的域：网络声明 + 认证域。

        ``oidc:`` 项不算网络授权 —— 它的语义是「宿主代取令牌」，不是「给插件
        一张该域的网络通行证」。以前两者混在一起，声明 OIDC 就能对该域发匿名
        GET，等于凭空多了一项没在安装页展示的权限。
        """
        return self.network + tuple(
            h for h in self.auth if not h.startswith("oidc:"))

    def oidc_providers(self) -> tuple[str, ...]:
        """``oidc:`` 项里的后端名。"""
        return tuple(h[5:] for h in self.auth if h.startswith("oidc:"))


# ---------------------------------------------------------------- 外部程序
# 有些插件只是宿主界面的一份声明，真正的活在另一个程序里（转换页就是：宿主
# 负责队列和进度，`filee-cli` 负责转）。把「要什么、从哪拿、装好后哪个文件
# 能用」写进清单，安装插件时由宿主统一准备——插件自己不下载、不解压、不碰
# 路径，用户也就不会遇到「装完了还得自己去官网找 exe」。
_ALLOWED_PROVIDERS = ("github", "url")
_ALLOWED_PLATFORMS = ("win", "macos", "linux")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def current_platform() -> str:
    """清单里的平台名；和 `sys.platform` 的差异只在这一处转换。"""
    if sys.platform.startswith("win"):
        return "win"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


@dataclass(frozen=True)
class Requirement:
    """插件需要的外部程序：便携包形式，装到用户目录，不请求管理员权限。

    `exe` 是压缩包内的相对路径（可含 ``*``），安装时在解压结果里找它；
    找到后跑 ``probe``（默认 ``version``），有正常输出才算装好。
    """

    id: str
    name: str
    provider: str = "github"
    repo: str = ""            # github：owner/name
    asset: str = ""           # github：资源名 glob，如 Filee-*-win-Portable.zip
    checksums: str = ""       # github：SHA256 清单资源名的 glob
    url: str = ""             # url：直接下载地址（只接受 https）
    sha256: str = ""          # url：固定摘要
    exe: str = ""             # 压缩包内的可执行文件（相对路径，可带 *）
    probe: tuple[str, ...] = ("version",)
    platforms: tuple[str, ...] = _ALLOWED_PLATFORMS
    exclude: tuple[str, ...] = ()   # 资源名里要排除的 glob（如 *arm64*）
    owner: str = ""           # 声明它的插件 id；由 parse 填，用来防跨插件顶替

    def applies(self) -> bool:
        """当前平台要不要准备它；不适用时安装流程直接跳过。"""
        return current_platform() in self.platforms


def _relative_pattern(value, label: str) -> str:
    """压缩包内的路径：只允许相对写法，挡住 `..`、绝对路径和盘符。

    允许 ``*``：发布包把可执行文件放在哪一层由上游决定，清单写
    ``**/filee-cli.exe`` 比写死 ``cli/filee-cli.exe`` 更抗变化。
    """
    text = str(value or "").strip().replace("\\", "/")
    if not text:
        raise ManifestError("%s 不能为空（压缩包内的相对路径）" % label)
    if "\x00" in text or text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        raise ManifestError("%s 必须是压缩包内的相对路径：%s" % (label, value))
    if ":" in text:
        # NTFS 的备用数据流（`a.exe:payload`）在资源管理器里看不出来。
        raise ManifestError("%s 不能包含冒号：%s" % (label, value))
    if ".." in PurePosixPath(text).parts:
        raise ManifestError("%s 不能包含 ..：%s" % (label, value))
    return text


def _requirements(raw: dict, owner: str = "") -> tuple[Requirement, ...]:
    value = raw.get("requires", [])
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ManifestError("requires 必须是数组（[[requires]]）")
    out: list[Requirement] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            raise ManifestError("requires 里每一项都必须是表")
        rid = str(item.get("id") or "").strip()
        if not _ID_RE.match(rid):
            raise ManifestError("requires 的 id 不合法：%r" % rid)
        # Windows 会忽略路径末尾的点和空格：`filee.` 和 `filee` 是同一个目录。
        # 允许这种 id 等于允许一个插件覆盖另一个插件的运行时。
        if rid != rid.rstrip(" ."):
            raise ManifestError("requires 的 id 不能以点或空格结尾：%r" % rid)
        if rid in seen:
            raise ManifestError("requires 的 id 重复：%s" % rid)
        seen.add(rid)

        provider = str(item.get("provider") or "github").strip().lower()
        if provider not in _ALLOWED_PROVIDERS:
            raise ManifestError("requires.%s 的 provider 只能是 %s"
                                % (rid, "/".join(_ALLOWED_PROVIDERS)))
        repo = str(item.get("repo") or "").strip()
        asset = str(item.get("asset") or "").strip()
        checksums = str(item.get("checksums") or "").strip()
        url = str(item.get("url") or "").strip()
        if provider == "github":
            if not _REPO_RE.match(repo):
                raise ManifestError(
                    "requires.%s 的 repo 必须是 owner/name：%r" % (rid, repo))
            if not asset:
                raise ManifestError(
                    "requires.%s 缺少 asset（要下载哪个文件）" % rid)
        else:
            parts = urlsplit(url)
            if parts.scheme != "https" or not parts.hostname:
                raise ManifestError(
                    "requires.%s 的 url 必须是 https 地址" % rid)

        exe = _relative_pattern(item.get("exe"), "requires.%s.exe" % rid)
        probe = _str_tuple(item, "probe") or ("version",)
        for arg in probe:
            if len(arg) > 200 or "\x00" in arg:
                raise ManifestError("requires.%s 的 probe 参数不合法" % rid)

        platforms = _str_tuple(item, "platforms") or _ALLOWED_PLATFORMS
        for name in platforms:
            if name not in _ALLOWED_PLATFORMS:
                raise ManifestError(
                    "requires.%s 的平台不受支持：%s" % (rid, name))

        exclude = _str_tuple(item, "exclude")
        for pattern in exclude:
            if len(pattern) > 200 or "\x00" in pattern or "/" in pattern:
                raise ManifestError(
                    "requires.%s 的 exclude 只能是文件名模式：%r"
                    % (rid, pattern))

        sha = str(item.get("sha256") or "").strip().lower()
        if sha and not _SHA256_RE.match(sha):
            raise ManifestError(
                "requires.%s 的 sha256 必须是 64 位十六进制" % rid)

        out.append(Requirement(
            id=rid,
            name=str(item.get("name") or rid).strip(),
            provider=provider,
            repo=repo,
            asset=asset,
            checksums=checksums,
            url=url,
            sha256=sha,
            exe=exe,
            probe=probe,
            platforms=platforms,
            exclude=exclude,
            owner=owner,
        ))
    return tuple(out)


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
    requires: tuple[Requirement, ...] = ()
    views: tuple[ViewContribution, ...] = ()
    commands: tuple[CommandContribution, ...] = ()
    settings_schema: str = ""
    path: Path | None = None     # 插件目录，加载时才有

    # ---------------------------------------------------------------- 展示
    def permission_lines(self) -> list[str]:
        """安装确认页用的白话权限列表。"""
        out: list[str] = []
        for host in self.permissions.network:
            out.append("访问网络：%s" % host.lstrip("="))
        for host in self.permissions.auth:
            if host.startswith("oidc:"):
                out.append("使用统一认证登录：%s" % host[5:])
            else:
                out.append("读取该校内域的登录会话：%s" % host.lstrip("="))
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
        exact = probe.startswith("=")
        if exact:
            probe = probe[1:]
        probe = probe.lower().strip(".")
        if not _HOST_RE.match(probe):
            raise ManifestError("%s 里的域名不合法：%s" % (key, host))
        labels = probe.split(".")
        if len(labels) < 2 or any(not _LABEL_RE.match(label) for label in labels):
            raise ManifestError("%s 必须是完整域名（至少两段）：%s" % (key, host))
        # 精确写法也不放行公共后缀：`=edu.cn` 没有正当用途，只会让审计困惑。
        if is_public_suffix(probe):
            raise ManifestError(
                "%s 不能授权公共后缀 %s（会覆盖整片域名）；请写具体域名，"
                "需要精确匹配时用 =%s" % (key, probe, probe))
        # 清单里不接受 IP 字面量：否则 127.0.0.1 / 169.254.169.254 就成了
        # 「域名白名单」，直接把插件变成 SSRF 跳板。除了十进制点分，还要挡
        # 0x7f.1 / 2130706433 这类 libc 会解析成 IPv4 的写法。
        if _looks_like_ip(probe):
            raise ManifestError("%s 不接受 IP 地址：%s" % (key, host))


def _looks_like_ip(probe: str) -> bool:
    """十进制点分、十六进制、纯整数等所有能被解析成 IP 的写法。"""
    try:
        ipaddress.ip_address(probe)
        return True
    except ValueError:
        pass
    labels = probe.split(".")
    # 0x7f.0.0.1 / 0177.0.0.1 / 2130706433 / 0x7f.1
    prefixes = ("0x", "0o", "0b")
    for label in labels:
        low = label.lower()
        if low.startswith(prefixes):
            return True
        if low.isdigit():
            continue
        return False
    return bool(labels) and all(labels)


def parse(raw: object, path: Path | None = None) -> PluginManifest:
    """把清单字典校验成 PluginManifest；出错抛 ManifestError。"""
    if not isinstance(raw, dict):
        raise ManifestError("清单必须是一个表")

    pid = str(raw.get("id") or "").strip()
    if not _ID_RE.match(pid):
        raise ManifestError("id 不合法：%r（小写字母数字，点/横线/下划线）" % pid)
    if pid != pid.rstrip(" ."):
        # Windows 会忽略路径末尾的点和空格：`abc.` 和 `abc` 是同一个插件目录，
        # 两个插件会互相覆盖。和 requires.id 用同一条规则。
        raise ManifestError("id 不能以点或空格结尾：%r" % pid)
    if pid in RESERVED_IDS:
        # 插件数据落在 hub/<id>.json，和宿主的 audit/state/integrity 同目录。
        # 允许这些 id 等于允许插件覆盖审计日志和完整性记录。
        raise ManifestError("id %r 是宿主保留名，请换一个（建议反向域名）" % pid)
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
        requires=_requirements(raw, pid),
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
