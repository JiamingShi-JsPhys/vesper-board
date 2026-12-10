"""插件视图里的文件下载：把 ``detail.downloads`` 的地址落到用户选的路径。

插件自己碰不到文件系统，下载必须由宿主代劳。这里的规则和 Canvas 附件下载
一致，只是地址来源换成了插件视图：

* 只接受 https、标准 443、不带 userinfo 的地址；
* 主机必须落在插件清单声明的 ``permissions.network`` 里（含子域规则）；
* 重定向逐跳校验：只有从 GitHub 出发的 302 才能跳到 GitHub 自己的资源主机；
* 目标不能解析到私网（``LAN_HOSTS`` 里的第一方校内服务除外）；
* 只接受 2xx；3xx/204 这类没有正文的响应一律当失败，不会写空文件；
* 临时文件用 ``mkstemp`` 建在目标目录里，``os.replace`` 原子替换；
* 声明了 PDF 时无条件验 ``%PDF-``；没有 ``Content-Length`` 时再验尾部
  ``%%EOF``——断流留下的半截 PDF 看起来像下载成功，实际打不开。
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import SplitResult, unquote, urljoin, urlsplit

import requests

from .. import net
from .api import LAN_HOSTS, host_allowed

log = logging.getLogger("wsdock.hub.download")

MAX_BYTES = 256 * 1024 * 1024
TIMEOUT = (10, 60)
CHUNK = 65536
MAX_REDIRECTS = 4
REDIRECT_CODES = (301, 302, 303, 307, 308)
USER_AGENT = "VesperBoard-Downloader/1.0"

# GitHub release 的 302 会跳到签名资源主机。只有起始主机是 GitHub 时才允许
# 跨域到这几个域名——否则「插件自己的域名 302 到 GitHub」也会被放行。
GITHUB_HOSTS = frozenset({"github.com", "www.github.com"})
ASSET_HOSTS = frozenset({
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
})

_RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?$", re.I)
_BAD_NAME = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069"
    r"<>:\"/\\|?*]")


class DownloadError(RuntimeError):
    """下载失败；消息可以直接给用户看。"""


def _parse(url: str) -> SplitResult:
    try:
        parsed = urlsplit(str(url or "").strip())
    except ValueError as exc:          # 畸形 IPv6 / 端口
        raise DownloadError("地址不合法") from exc
    if parsed.scheme != "https":
        raise DownloadError("只允许 https 地址")
    if parsed.username is not None or parsed.password is not None:
        raise DownloadError("地址不允许携带用户名/密码")
    try:
        port = parsed.port
    except ValueError as exc:
        raise DownloadError("地址端口不合法") from exc
    if port not in (None, 443):
        raise DownloadError("只允许标准 https 端口（443）")
    if not parsed.hostname:
        raise DownloadError("地址缺少主机名")
    return parsed


def allowed(url: str, allowed_hosts: tuple[str, ...]) -> bool:
    """视图给的地址能不能下载：协议/端口合法，且主机在清单白名单里。"""
    try:
        parsed = _parse(url)
    except DownloadError:
        return False
    return host_allowed(parsed.hostname or "", allowed_hosts)


def _check_public(parsed) -> None:
    host = (parsed.hostname or "").lower()
    if host in LAN_HOSTS:            # 第一方校内服务，解析到 10.x 是设计如此
        return
    try:
        net.require_public_host(host, 443)
    except net.UnsafeAddress as exc:
        raise DownloadError("下载地址指向非公网地址，已拒绝") from exc


def suggested_name(name: str, url: str, default_ext: str = "") -> str:
    """从插件给的 name / URL 推一个安全的文件名（只是对话框的默认值）。"""
    raw = str(name or "").strip()
    if not raw:
        raw = unquote(urlsplit(str(url or "")).path.rsplit("/", 1)[-1])
    raw = raw.replace("\\", "/").rsplit("/", 1)[-1]
    raw = _BAD_NAME.sub("_", raw).strip(" .")
    if not raw:
        raw = "download"
    stem, dot, ext = raw.partition(".")
    if _RESERVED.match(stem):
        raw = "_" + raw
        stem, dot, ext = raw.partition(".")
    if default_ext and not raw.lower().endswith(default_ext.lower()):
        raw += default_ext
    if len(raw) > 120:
        head, dot, tail = raw.rpartition(".")
        if dot and 0 < len(tail) <= 8:
            raw = head[:120 - len(tail) - 1] + "." + tail
        else:
            raw = raw[:120]
    return raw


def _open_stream(session: requests.Session, url: str):
    """手动跟重定向：每一跳都重新校验协议、端口、地址和来源。"""
    current = url
    first = (urlsplit(url).hostname or "").lower()
    for _ in range(MAX_REDIRECTS + 1):
        parsed = _parse(current)
        _check_public(parsed)
        headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
        try:
            resp = session.get(current, stream=True, allow_redirects=False,
                               timeout=TIMEOUT, headers=headers)
        except requests.RequestException as exc:
            raise DownloadError("连接失败：%s" % type(exc).__name__) from exc
        location = resp.headers.get("Location")
        if resp.status_code in REDIRECT_CODES:
            if not location:
                resp.close()
                raise DownloadError("重定向缺少目标地址")
            target = urljoin(current, location)
            target_parsed = _parse(target)          # 非 https 直接拒绝
            target_host = (target_parsed.hostname or "").lower()
            same = target_host == (parsed.hostname or "").lower()
            # 跨域只放行「GitHub → GitHub 资源主机」这一种；插件的自有域名
            # 就算被 302 到 release-assets 也不跟。
            if not same and not (first in GITHUB_HOSTS and target_host in ASSET_HOSTS):
                resp.close()
                raise DownloadError("重定向到其他站点，已拒绝：%s" % target_host)
            resp.close()
            current = target
            continue
        return resp
    raise DownloadError("重定向次数过多")


def fetch(url: str, dest: Path, allowed_hosts: tuple[str, ...],
          *, fallback: str = "", expect: str = "", on_progress=None,
          cancelled=None, session: requests.Session | None = None) -> int:
    """把 ``url`` 下载到 ``dest``，返回字节数。

    主地址失败时再试 ``fallback``；两个都不行才抛错，错误里带上各自的原因。
    ``expect="pdf"`` 时校验 ``%PDF-`` 头（没声明长度时再验 ``%%EOF`` 尾）。
    ``on_progress(done, total)`` 的 ``total`` 未知时为 0；``cancelled`` 是一个
    无参可调用对象，返回 True 时尽快停下并清掉半截文件。
    """
    if not allowed(url, allowed_hosts):
        raise DownloadError("这个插件没有下载该地址的权限")

    own_session = session is None
    client = session or requests.Session()
    try:
        client.trust_env = False      # 不吃系统代理，和插件 api.get 保持一致
    except Exception:                 # noqa: BLE001 - 只读属性就跳过
        pass
    try:
        errors: list[str] = []
        for index, candidate in enumerate((url, fallback)):
            if not candidate:
                if index == 0:
                    raise DownloadError("没有可用的下载地址")
                break
            if not allowed(candidate, allowed_hosts):
                if index == 0:
                    raise DownloadError("这个插件没有下载该地址的权限")
                errors.append("备用地址：不在权限范围内")
                continue
            try:
                return _fetch_one(candidate, Path(dest), client, expect,
                                  on_progress, cancelled)
            except DownloadError as exc:
                if cancelled is not None and cancelled():
                    raise
                errors.append("%s：%s" % ("主地址" if index == 0 else "备用地址", exc))
                log.warning("下载地址不可用（%s），尝试下一个", exc)
        raise DownloadError("；".join(errors) or "没有可用的下载地址")
    finally:
        if own_session:
            try:
                client.close()
            except Exception:           # noqa: BLE001
                pass


def _fetch_one(url: str, target: Path, client,
               expect: str, on_progress, cancelled) -> int:
    target.parent.mkdir(parents=True, exist_ok=True)
    resp = None
    try:
        resp = _open_stream(client, url)
        if not (200 <= resp.status_code < 300):
            raise DownloadError("下载失败：HTTP %d" % resp.status_code)
        if resp.status_code == 204:
            raise DownloadError("下载失败：服务器没有返回内容")
        ctype = str(resp.headers.get("Content-Type") or "").lower()
        if ctype.startswith("text/html"):
            raise DownloadError("服务器返回的是网页，不是文件")

        declared = 0
        try:
            declared = int(resp.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            declared = 0
        if declared > MAX_BYTES:
            raise DownloadError("文件超过 %d MB，已拒绝下载" % (MAX_BYTES // 1024 // 1024))

        # mkstemp：名字带随机后缀、O_EXCL 创建，别让本机别的进程预置一个
        # 叫 x.pdf.part 的符号链接把写入引到别处。
        fd, tmp_name = tempfile.mkstemp(
            prefix=target.name + ".", suffix=".part", dir=str(target.parent))
        tmp = Path(tmp_name)
        written = 0
        try:
            with os.fdopen(fd, "wb") as fh:
                for chunk in resp.iter_content(chunk_size=CHUNK):
                    if cancelled is not None and cancelled():
                        raise DownloadError("已取消")
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > MAX_BYTES:
                        raise DownloadError("文件超过允许的大小，已中止下载")
                    fh.write(chunk)
                    if on_progress is not None:
                        try:
                            on_progress(written, declared)
                        except Exception:       # noqa: BLE001 - 进度回调不该弄挂下载
                            pass
            if declared and written != declared:
                raise DownloadError(
                    "下载不完整：收到 %d / %d 字节" % (written, declared))
            if written == 0:
                raise DownloadError("下载失败：服务器没有返回内容")
            if expect == "pdf":
                with tmp.open("rb") as fh:
                    if not fh.read(5).startswith(b"%PDF-"):
                        raise DownloadError("下载到的内容不是 PDF")
                    if not declared:
                        # 没声明长度：退到文件尾找 %%EOF，50 KB 足够覆盖
                        # 增量更新留下的尾巴。
                        fh.seek(0, os.SEEK_END)
                        size = fh.tell()
                        fh.seek(max(0, size - 51200))
                        if b"%%EOF" not in fh.read():
                            raise DownloadError("下载不完整：文件尾部缺少结束标记")
            os.replace(tmp, target)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        return written
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception:               # noqa: BLE001 - 关闭失败不该盖住真正的错
                pass
