"""更新检查与连通性测试。

从旧 `settings_page.py` 里抽出来的复用组件；旧设置页与 `panel.py` 已删除。
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

from PySide6.QtCore import QThread, Signal

from .. import paths, security, session as session_store, update_sign
from ..ams import AmsClient, AmsError
from ..canvas import CanvasClient, CanvasError
from ..version import VERSION

log = logging.getLogger("wsdock.updates")

RELEASES_URL = "https://github.com/JiamingShi-JsPhys/vesper-board/releases"
RELEASES_PREFIX = "https://github.com/JiamingShi-JsPhys/vesper-board/"
UPDATE_API = "https://api.github.com/repos/JiamingShi-JsPhys/vesper-board/releases/latest"
RELEASE_TAG_API = ("https://api.github.com/repos/JiamingShi-JsPhys/"
                   "vesper-board/releases/tags/")
# 安装包直链会 302 到 objects.githubusercontent.com。只放行 GitHub 自己的
# 下载域，防止被篡改的 API 响应把用户带到任意主机。
DOWNLOAD_HOSTS = frozenset({"github.com", "objects.githubusercontent.com",
                            "release-assets.githubusercontent.com"})
# 版本查询只该落在 GitHub 自己的两个域上（外加只读镜像，见 `_UpdateCheck`）。
API_HOSTS = frozenset({"api.github.com", "github.com"})
VERSION_HOSTS = API_HOSTS | frozenset({"raw.githubusercontent.com",
                                       "cdn.jsdelivr.net"})
MAX_UPDATE_BYTES = 400 * 1024 * 1024
# `SHA256SUMS.txt` 只有几十行；给足余量，但绝不整段读进内存。
MAX_SUMS_BYTES = 64 * 1024
MAX_REDIRECTS = 5
_SHA256_LINE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")


def safe_release_url(url: str) -> str:
    """更新检查返回的下载地址只认本仓库的 GitHub 前缀。

    version.json 由远端提供，jsDelivr 缓存或仓库被接管时可能把用户导到
    钓鱼页；拿不到可信地址就退回固定的 releases 页。
    """
    value = str(url or "").strip()
    if value.startswith(RELEASES_PREFIX) and not any(ch in value for ch in "\r\n\t "):
        return value
    return RELEASES_URL


@dataclass(frozen=True)
class UpdateAsset:
    """一个可下载的发布资产；sha256 为空表示发布方没给校验值。

    `tag` 是这个资产所属的发布标签（带 `v` 或不带，按 API 实际返回的写）。
    下载前要拿它和文件名一起把地址钉死，否则旧发布的同名安装包同样能过校验。
    """

    name: str
    url: str
    size: int
    sha256: str
    tag: str = ""


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    html_url: str
    asset: UpdateAsset | None


def _parse(url: str):
    """https + 无 userinfo + 只认 443 的解析结果；不合规返回 None。

    `urlsplit` 遇到 `https://[::1` 这类畸形 IPv6 会抛 ValueError，输入来自
    远端 JSON，不能让它把线程带崩。端口也要钉死：`https://github.com:8443`
    会连到同一台机器的另一个服务，证书校验照样通过。
    """
    try:
        parsed = urlsplit(str(url or ""))
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return None
    if port not in (None, 443):
        return None
    return parsed


def _trusted_asset_url(url: str, tag: str = "", name: str = "") -> bool:
    """只认本仓库 `releases/download/<tag>/<name>` 这一种形状。

    光看前缀不够：`.../releases/download/v1.0.1/VesperBoard-1.0.1-setup.exe`
    同样在仓库路径下，而 v1.0.1 那份 `SHA256SUMS.txt` 与 `.sig` 是当年真签过
    的，两者自洽，验签一定过。能改写 API 响应的人就能把用户「升级」回一个
    旧版本（降级重放）。所以 tag 与文件名都是必填的边界，不是可选的提示。
    """
    parsed = _parse(url)
    if parsed is None or parsed.hostname != "github.com":
        return False
    prefix = "/JiamingShi-JsPhys/vesper-board/releases/download/"
    if not parsed.path.startswith(prefix):
        return False
    parts = parsed.path[len(prefix):].split("/")
    if len(parts) != 2 or not all(parts):
        return False
    url_tag, url_name = parts
    if tag and url_tag != tag:
        return False
    if name and url_name != name:
        return False
    return True


def _trusted_redirect_url(url: str) -> bool:
    parsed = _parse(url)
    return parsed is not None and parsed.hostname in DOWNLOAD_HOSTS


def _host_safe(url: str, allowed: frozenset[str]) -> bool:
    parsed = _parse(url)
    return parsed is not None and parsed.hostname in allowed


def _session():
    """所有更新请求共用的会话：**不读环境里的代理与自定义 CA**。

    `requests` 默认 `trust_env=True`，会吃 `HTTPS_PROXY` 与
    `REQUESTS_CA_BUNDLE`：系统里只要有人塞了代理或装了自己的根证书，
    API 响应、校验值、安装包就能一起被改写，「sha256 对上了」也就没有意义。
    `wsdock/net.py` 处理凭据请求时同样是关掉的。

    代价：必须走公司代理才能上网的机器拿不到自动更新，会退回浏览器下载页
    （浏览器自己认系统代理，用户仍然能手动升）。
    """
    import requests

    session = requests.Session()
    session.trust_env = False
    session.headers["User-Agent"] = "VesperBoard/" + VERSION
    return session


def _get(session, url: str, *, timeout, allowed: frozenset[str],
         headers: dict | None = None, stream: bool = False,
         method: str = "GET"):
    """自己跟跳转，每一跳都校验落点。

    `requests` 跟着 302 走时只在最后给出 `resp.url`，中间任何一跳的
    `Location` 都可以带 userinfo 或换主机；这里逐跳检查，出错直接抛
    ValueError，调用方统一当成「下载失败」。
    """
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        if not _host_safe(current, allowed):
            raise ValueError("地址不在允许的域里")
        if method == "GET":
            resp = session.get(current, timeout=timeout, headers=headers,
                               stream=stream, allow_redirects=False)
        else:
            resp = session.request(method, current, timeout=timeout,
                                   headers=headers, stream=stream,
                                   allow_redirects=False)
        if resp.status_code not in (301, 302, 303, 307, 308):
            return resp
        location = resp.headers.get("Location") or ""
        resp.close()
        if not location:
            raise ValueError("跳转响应里没有 Location")
        current = urljoin(current, location)
    raise ValueError("跳转次数太多")


def _read_capped(resp, limit: int) -> bytes:
    """按上限读响应体：校验值文件也被篡改时，别让它塞满内存。"""
    chunks = []
    total = 0
    for chunk in resp.iter_content(8192):
        if not chunk:
            continue
        total += len(chunk)
        if total > limit:
            raise ValueError("响应体超过大小上限")
        chunks.append(chunk)
    return b"".join(chunks)


def _head_size(session, url: str) -> int:
    """用 HEAD 拿安装包字节数；拿不到就返回 0（调用方拒绝自动下载）。

    下载完成后要核对「写了多少字节 == 发布方报了多少字节」，所以大小不是
    可有可无的展示信息，而是校验的一部分。GitHub 的资产地址会 302 到
    objects.githubusercontent.com，`_get` 会逐跳校验落点。
    """
    try:
        with _get(session, url, timeout=10, allowed=DOWNLOAD_HOSTS,
                  stream=True, method="HEAD") as resp:
            if resp.status_code != 200 or not _trusted_redirect_url(resp.url):
                return 0
            return int(resp.headers.get("Content-Length") or 0)
    except Exception:                     # noqa: BLE001 - 大小拿不到就换下一种写法
        log.debug("读取安装包大小失败：%s", url, exc_info=True)
        return 0


def _digest_hex(value: str) -> str:
    raw = str(value or "").strip().lower()
    if raw.startswith("sha256:"):
        raw = raw[7:]
    return raw if re.fullmatch(r"[0-9a-f]{64}", raw) else ""


def _parse_checksums(text: str, name: str) -> str:
    for line in str(text or "").splitlines():
        match = _SHA256_LINE.match(line.strip())
        if match and match.group(2) == name:
            return match.group(1).lower()
    return ""


def _pick_windows_asset(assets: list, version: str) -> dict | None:
    """只挑名字完全对得上的安装包，不挑免安装 zip。

    zip 需要替换正在运行的目录，没法做可靠回滚。名字必须**完全**等于
    `VesperBoard-<version>-setup.exe`：留一个「只有它一个就选它」的兜底，
    等于允许发布里塞一个别的版本的安装包。
    """
    version = str(version or "").lstrip("vV").lower()
    preferred = "vesperboard-%s-setup.exe" % version
    for item in assets:
        if not isinstance(item, dict):
            continue
        if str(item.get("name") or "").lower() == preferred:
            return item
    return None


def _sums_digest(session, assets: list, name: str, tag: str,
                 require_signature: bool) -> tuple[str, str]:
    """从发布的 `SHA256SUMS.txt` 里取 `name` 的 sha256，返回 (值, 错误)。

    `require_signature` 为真时必须验过同目录的 `SHA256SUMS.txt.sig`：清单和
    签名一起被换掉也过不了验签，这是「这份字节是谁发的」唯一的证据。

    `tag` 参与地址校验：清单必须来自**这一个**发布。否则把地址指向旧版本
    的清单，旧清单和旧签名自洽，验签通过的是当年那批字节。
    """
    sums = next((item for item in assets
                 if isinstance(item, dict)
                 and str(item.get("name") or "") == "SHA256SUMS.txt"), None)
    if sums is None:
        return "", "发布里没有校验值清单（SHA256SUMS.txt）"
    sums_url = str(sums.get("browser_download_url") or "")
    if not _trusted_asset_url(sums_url, tag, "SHA256SUMS.txt"):
        return "", "校验值文件的地址不可信"
    try:
        with _get(session, sums_url, timeout=8, allowed=DOWNLOAD_HOSTS,
                  stream=True) as resp:
            if resp.status_code != 200:
                return "", "校验值文件读取失败（HTTP %d）" % resp.status_code
            payload = _read_capped(resp, MAX_SUMS_BYTES)
    except Exception as exc:              # noqa: BLE001 - 网络问题要说清楚
        return "", "校验值文件读取失败：%s" % exc
    if require_signature:
        signature = b""
        try:
            with _get(session, sums_url + ".sig", timeout=8,
                      allowed=DOWNLOAD_HOSTS, stream=True) as resp:
                if resp.status_code == 200:
                    signature = update_sign.signature_from_text(
                        _read_capped(resp, 1024).decode("ascii", "ignore"))
        except Exception:                 # noqa: BLE001 - 缺签名由下面统一判
            signature = b""
        if not update_sign.verify(payload, signature):
            return "", "更新包的签名校验不通过，已停止自动安装"
    digest = _parse_checksums(payload.decode("utf-8", "replace"), name)
    if not digest:
        return "", "校验值清单里没有 %s 的 sha256" % name
    return digest, ""


class _ReleaseAssets(QThread):
    """按版本 tag 去 GitHub 查安装包地址与 sha256。

    `_UpdateCheck` 只负责「有没有新版本」；这一步只在用户确认安装后才跑，
    避免每次检查更新都多打一次 API（国内还常常限流）。
    """

    done = Signal(bool, object, str)      # ok, ReleaseInfo | None, error

    def __init__(self, tag: str, parent=None) -> None:
        super().__init__(parent)
        self._tag = str(tag or "").lstrip("vV")
        self._cancelled = False

    def cancel(self) -> None:
        """退出时用：只拦住下一次请求，卡在 socket 上的那次等超时。"""
        self._cancelled = True

    def run(self) -> None:                # noqa: D102 - QThread entry
        # 线程里逃出去的异常没有人接：调用方的按钮会永远停在「正在准备下载…」。
        # 这一层兜住，保证无论走哪条分支都恰好发一次 done。
        try:
            self._lookup()
        except Exception as exc:          # noqa: BLE001 - 兜底，保证一定有回调
            log.exception("查询发布资产时出错")
            self.done.emit(False, None, "读取发布信息时出错：%s" % exc)

    def _lookup(self) -> None:
        session = _session()
        version = self._tag
        if not re.fullmatch(r"[0-9A-Za-z._-]+", version or ""):
            self.done.emit(False, None, "版本号不合法")
            return
        headers = {"Accept": "application/vnd.github+json"}
        # 仓库里的 tag 带 `v`，version.json 里通常不带；两个都试一次，
        # 免得一次版本号格式差异就让自动安装永远停在「读取失败」。
        # `matched` 记下真正命中的那个写法，后面所有地址都按它钉死。
        data = None
        matched = ""
        last_status = 0
        for candidate in ("v" + version, version):
            if self._cancelled:
                self.done.emit(False, None, "已取消")
                return
            try:
                resp = _get(session, RELEASE_TAG_API + quote(candidate), timeout=10,
                            headers=headers, allowed=API_HOSTS)
            except Exception as exc:      # noqa: BLE001
                self._lookup_direct(session, version,
                                    "发布信息读取失败：%s" % exc)
                return
            last_status = resp.status_code
            if resp.status_code == 200:
                data = resp.json() if resp.content else {}
                matched = candidate
                break
        if data is None:
            # 403 多半是未认证 API 的限流（每个 IP 每小时 60 次，国内还常被
            # 直接挡掉）。资产名字由版本号就能推出来，改走 releases/download。
            self._lookup_direct(session, version,
                                "发布信息读取失败（HTTP %d）" % last_status)
            return
        if not isinstance(data, dict):
            self.done.emit(False, None, "发布信息格式不对")
            return
        # API 是按 tag 路径查的，返回的 tag_name 却来自响应体：被改写过的
        # 响应可以塞另一份发布的 assets 进来，必须自己核对一次。
        reported = str(data.get("tag_name") or "")
        if reported and reported != matched:
            self.done.emit(False, None, "发布信息里的版本标签与请求的不一致")
            return
        assets = data.get("assets") or []
        if not isinstance(assets, list):
            self.done.emit(False, None, "发布信息格式不对")
            return
        chosen = _pick_windows_asset(assets, version)
        if chosen is None:
            # 没有名字对得上的安装包（或只有 zip）：不自动装，给下载页。
            self.done.emit(True, ReleaseInfo(version, safe_release_url(
                data.get("html_url") or RELEASES_URL), None), "")
            return
        name = str(chosen.get("name") or "")
        url = str(chosen.get("browser_download_url") or "")
        size = int(chosen.get("size") or 0)
        digest = _digest_hex(chosen.get("digest") or "")
        if update_sign.enabled():
            # 有信任根：以离线签名的清单为准，API 给的 digest 只用来交叉核对
            # ——API 响应和清单一起被改写时，两条来源对不上就能发现。
            signed, error = _sums_digest(session, assets, name, matched, True)
            if error:
                self.done.emit(False, None, error)
                return
            if digest and digest != signed:
                self.done.emit(False, None, "GitHub 与签名清单给出的校验值不一致")
                return
            digest = signed
        elif not digest:
            # 老资产的 digest 字段可能为空，退回同一发布里的 SHA256SUMS.txt。
            digest, error = _sums_digest(session, assets, name, matched, False)
            if error:
                self.done.emit(False, None, error)
                return
        if not _trusted_asset_url(url, matched, name):
            self.done.emit(False, None, "发布方给出的下载地址不可信")
            return
        # 大小未知（0）不拦：真正的完整性由签名清单里的 sha256 保证，
        # 大小只是额外的合理性检查。某些网络里 HEAD 会被中间设备吃掉，
        # 那时因为「读不到大小」拒绝安装，等于把能装的更新挡在门外。
        if size < 0 or size > MAX_UPDATE_BYTES:
            self.done.emit(False, None, "安装包大小异常，已拒绝自动下载")
            return
        self.done.emit(True, ReleaseInfo(
            version, safe_release_url(data.get("html_url") or RELEASES_URL),
            UpdateAsset(name=name, url=url, size=size, sha256=digest,
                        tag=matched)), "")

    def _lookup_direct(self, session, version: str, api_error: str) -> None:
        """API 用不了时，按固定命名直接摸发布里的文件。

        安装包、清单、签名三个名字都能从版本号推出来，而签名能证明「这批
        字节是维护者发的」——不需要 API 的资产列表。`releases/download/...`
        不限流，国内也通常能直连。清单和签名仍然要过验签与 tag 钉死，
        所以这条退路不会降低安全性，只是少了一次 API 查询。
        """
        name = "VesperBoard-%s-setup.exe" % version
        last = api_error
        for tag in ("v" + version, version):
            url = "%sreleases/download/%s/%s" % (
                RELEASES_PREFIX, quote(tag), quote(name))
            sums_url = "%sreleases/download/%s/SHA256SUMS.txt" % (
                RELEASES_PREFIX, quote(tag))
            digest, error = _sums_digest(
                session,
                [{"name": "SHA256SUMS.txt",
                  "browser_download_url": sums_url}],
                name, tag, update_sign.enabled())
            if error:
                last = error
                log.debug("直连回退：%s 的清单不可用（%s）", tag, error)
                continue
            size = _head_size(session, url)
            if size < 0 or size > MAX_UPDATE_BYTES:
                last = "安装包大小异常，已拒绝自动下载"
                log.debug("直连回退：%s 的大小异常（%s）", url, size)
                continue
            if not size:
                log.debug("直连回退：%s 没给出 Content-Length，按 sha256 校验", url)
            self.done.emit(True, ReleaseInfo(
                version, RELEASES_URL,
                UpdateAsset(name=name, url=url, size=size, sha256=digest,
                            tag=tag)), "")
            return
        self.done.emit(False, None, last)


class _DownloadUpdate(QThread):
    """流式下载安装包，边下边算 sha256；校验不过就删掉，绝不执行。"""

    progress = Signal(int, int)
    done = Signal(bool, str)              # ok, path | error

    def __init__(self, asset: UpdateAsset, target: Path, parent=None) -> None:
        super().__init__(parent)
        self._asset = asset
        self._target = Path(target)
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def _fail(self, part: Path, message: str) -> None:
        try:
            part.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            # 删不掉（被占用/杀软扫描）也别把异常再抛回线程：下次下载用
            # "wb" 打开同一个 .part 会直接截断重写。
            log.warning("没能删掉未完成的安装包：%s", part)
        self.done.emit(False, message)

    def run(self) -> None:                # noqa: D102 - QThread entry
        # `import requests` 也在兜底之内：依赖缺失或环境坏掉时，线程不该
        # 一声不响地死掉，否则进度框永远停在 0%。
        try:
            self._download()
        except Exception as exc:          # noqa: BLE001 - 兜底，保证一定有回调
            log.exception("下载安装包时出错")
            self.done.emit(False, "下载失败：%s" % exc)

    def _download(self) -> None:
        asset = self._asset
        if not asset.sha256:
            self.done.emit(False, "发布方没有提供 sha256 校验值，已拒绝自动安装")
            return
        if not _trusted_asset_url(asset.url, asset.tag, asset.name):
            self.done.emit(False, "下载地址不可信")
            return
        part = self._target.with_name(self._target.name + ".part")
        try:
            self._target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.done.emit(False, "下载目录不可写：%s" % exc)
            return
        digest = hashlib.sha256()
        written = 0
        error = ""
        session = _session()
        try:
            with _get(session, asset.url, timeout=(10, 60), stream=True,
                      allowed=DOWNLOAD_HOSTS) as resp:
                if resp.status_code != 200:
                    self.done.emit(False, "下载失败（HTTP %d）" % resp.status_code)
                    return
                if not _trusted_redirect_url(resp.url):
                    self.done.emit(False, "下载被重定向到不可信的主机")
                    return
                total = int(resp.headers.get("Content-Length") or 0)
                if total > MAX_UPDATE_BYTES:
                    self.done.emit(False, "安装包超过大小上限，已拒绝下载")
                    return
                if not total:
                    total = asset.size
                with open(part, "wb") as handle:
                    for chunk in resp.iter_content(128 * 1024):
                        if self._cancelled:
                            error = "已取消"
                            break
                        if not chunk:
                            continue
                        written += len(chunk)
                        if written > MAX_UPDATE_BYTES:
                            error = "安装包超过大小上限，已停止下载"
                            break
                        digest.update(chunk)
                        handle.write(chunk)
                        self.progress.emit(written, total)
                    else:
                        # 循环没被 break 打断。取消也可能发生在「响应体为空、
                        # 一次都没进循环」时，这里补一次判断。
                        if self._cancelled:
                            error = "已取消"
                        else:
                            handle.flush()
                            os.fsync(handle.fileno())
        except Exception as exc:
            error = "下载失败：%s" % exc
        if error:
            # 必须在 `with` 之外删：Windows 上删一个还开着的文件会失败，
            # 留下的 .part 可能几百 MB，而且下次下载还会撞上它。
            self._fail(part, error)
            return
        # 发布方没报大小时（asset.size == 0）跳过这一步：sha256 才是判据，
        # 写少一个字节也会在下一个检查里被抓住。
        if asset.size and written != asset.size:
            self._fail(part, "下载不完整（%d / %d 字节）" % (written, asset.size))
            return
        if digest.hexdigest().lower() != asset.sha256:
            self._fail(part, "安装包校验失败（sha256 不一致），已删除")
            return
        try:
            os.replace(part, self._target)
        except OSError as exc:
            self._fail(part, "保存安装包失败：%s" % exc)
            return
        self.done.emit(True, str(self._target))



class _UpdateCheck(QThread):
    """点「检查更新」时查一次版本号（不后台常驻）。

    国内网络下 api.github.com 经常 403/限流，所以按这个顺序试：
    1. raw.githubusercontent 上的 version.json（发版时写入，最权威）
    2. jsDelivr 镜像
    3. github.com/releases/latest 的 302 跳转（Location 里带 tag，不限流）
    4. releases.atom 的条目标题
    5. GitHub API 只做最后兜底
    """

    done = Signal(bool, str, str)      # ok, version, url

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._cancelled = False

    def cancel(self) -> None:
        """退出时用：拦住后面的候选端点，不再一个接一个等超时。"""
        self._cancelled = True

    ENDPOINTS = (
        "https://raw.githubusercontent.com/JiamingShi-JsPhys/vesper-board/main/version.json",
        "https://cdn.jsdelivr.net/gh/JiamingShi-JsPhys/vesper-board@main/version.json",
    )
    LATEST_URL = "https://github.com/JiamingShi-JsPhys/vesper-board/releases/latest"
    ATOM_URL = "https://github.com/JiamingShi-JsPhys/vesper-board/releases.atom"

    def run(self) -> None:             # noqa: D102 - QThread entry
        session = _session()
        for url in self.ENDPOINTS:
            if self._cancelled:
                return
            try:
                resp = _get(session, url, timeout=6, allowed=VERSION_HOSTS)
                if resp.status_code != 200:
                    continue
                data = resp.json() if resp.content else {}
                tag = str(data.get("version") or "").lstrip("vV")
                if tag:
                    self.done.emit(True, tag, str(data.get("url") or RELEASES_URL))
                    return
            except Exception:             # noqa: BLE001 - 挨个兜底换下一个源
                # 四个候选端点全失败时界面只会说「检查失败」；留下 debug 级
                # 的堆栈，排查时不必再猜是哪个源、错在哪一步。
                log.debug("版本源 %s 读取失败", url, exc_info=True)
                continue
        # releases/latest 会 302 到 /releases/tag/vX.Y.Z
        if self._cancelled:
            return
        try:
            # 这一跳要的是 `Location` 本身，所以不能交给 `_get` 跟到底。
            resp = session.get(self.LATEST_URL, timeout=8, allow_redirects=False)
            try:
                loc = resp.headers.get("Location") or ""
                # GitHub 换成相对跳转时同样成立：先按当前地址归一化再校验主机。
                target = urljoin(self.LATEST_URL, loc) if loc else ""
                m = (re.search(r"/tag/([^/?#]+)", target)
                     if target and _host_safe(target, VERSION_HOSTS) else None)
            finally:
                resp.close()
            if m:
                self.done.emit(True, m.group(1).lstrip("vV"), RELEASES_URL)
                return
        except Exception:                 # noqa: BLE001
            log.debug("releases/latest 跳转读取失败", exc_info=True)
        if self._cancelled:
            return
        try:
            resp = _get(session, self.ATOM_URL, timeout=8, allowed=VERSION_HOSTS)
            m = re.search(r"<entry>.*?<title>([^<]+)</title>", resp.text or "", re.S)
            if m:
                nums = re.search(r"\d+\.\d+(?:\.\d+)?", m.group(1))
                if nums:
                    self.done.emit(True, nums.group(0), RELEASES_URL)
                    return
        except Exception:                 # noqa: BLE001
            log.debug("releases.atom 读取失败", exc_info=True)
        if self._cancelled:
            return
        try:
            resp = _get(session, UPDATE_API, timeout=6, allowed=API_HOSTS,
                        headers={"Accept": "application/vnd.github+json"})
            data = resp.json() if resp.content else {}
            tag = str(data.get("tag_name") or "").lstrip("vV")
            url = str(data.get("html_url") or RELEASES_URL)
            self.done.emit(bool(tag), tag, url)
        except Exception:                 # noqa: BLE001
            log.debug("GitHub API 兜底失败", exc_info=True)
            self.done.emit(False, "", RELEASES_URL)


class _ConnectionCheck(QThread):
    """「测试」按钮的连通性检查：网络请求全部在后台线程里跑。"""

    done = Signal(bool, bool, str, str)    # canvas_ok, ams_ok, canvas_text, ams_text

    def __init__(self, settings, parent=None) -> None:
        super().__init__(parent)
        self._settings = settings

    def run(self) -> None:             # noqa: D102 - QThread entry
        ok_canvas, canvas_text = check_canvas(self._settings)
        ok_ams, ams_text = check_ams(self._settings)
        self.done.emit(ok_canvas, ok_ams, canvas_text, ams_text)


def check_canvas(settings) -> tuple[bool, str]:
    cookies = session_store.load_cookies()
    token = security.load_secret(paths.canvas_token_file())
    if not cookies and not token:
        return False, "Canvas：未登录"
    try:
        client = CanvasClient(settings.canvas_url,
                              token="" if cookies else token,
                              cookies=cookies or None, timeout=10)
        me = client.whoami()
        return True, "Canvas：%s" % (me.get("name") or me.get("login_id") or "正常")
    except CanvasError as exc:
        return False, "Canvas：%s" % exc


def check_ams(settings) -> tuple[bool, str]:
    cookies = session_store.load_ams_cookies()
    if not cookies:
        return False, "AMS：未登录"
    try:
        client = AmsClient(settings.ams_url, cookies=cookies, timeout=10)
        today, _tomorrow, _meta = client.lessons_today()
        return True, "AMS：今天 %d 节" % len(today)
    except AmsError as exc:
        return False, "AMS：%s" % exc
