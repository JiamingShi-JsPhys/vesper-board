"""插件运行时：把插件依赖的外部程序装到位。

`manifest.toml` 的 `[[requires]]` 只声明「要什么、从哪拿、装好后哪个文件
能用」；下载、校验、解压、探测都在这里。装在 `<data_dir>/runtime/<id>/`，
不写注册表、不请求管理员权限；卸载插件时留着也无害，下次装直接复用。

几条必须守住的线：

* **只走 https**。GitHub 的下载地址来自官方 API，不拼接用户输入。
* **先校验再解压**。摘要对不上就地删除，绝不解压一个可能被换过的包。
* **解压是攻击面**。压缩包来自网络：拒绝绝对路径、``..``、盘符、ADS 冒号、
  Windows 保留名与符号链接，并限制条目数和解压总量。
* **装好要能证明**。必须找到清单声明的 exe 并跑通 ``probe``，否则整目录
  回滚——「文件在」不等于「能用」，而用户看不出这两者的区别。
"""

from __future__ import annotations

import fnmatch
import hashlib
import html
import inspect
import json
import logging
import re
import shutil
import stat
import subprocess
import threading
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urljoin, urlsplit

import requests

from .. import net, paths
from ..convert.proc import run_capture
from ..version import APP_VERSION
from .manifest import Requirement

log = logging.getLogger("wsdock.hub.runtime")

BASE_NAME = "runtime"
MAX_DOWNLOAD = 600 * 1024 * 1024          # 单包上限：常见运行时包上百 MB，留足余量
MAX_EXTRACT = 3 * 1024 * 1024 * 1024      # 解压后可能膨胀到数百 MB
MAX_CHECKSUMS = 1024 * 1024               # 校验清单是纯文本，1 MB 给得很宽
MAX_ENTRIES = 20_000
MAX_REDIRECTS = 6
_CHUNK = 256 * 1024


def _supports_filter() -> bool:
    """``ZipFile.extract`` 是否支持 ``filter="data"``（3.12+ 的加固参数）。

    不看版本号：被打包方裁剪过的标准库可能报着 3.13 却没有这个参数（本机
    就遇到了），版本号不能当证据。直接看签名，能传才传——比 ``except
    TypeError`` 好，后者会把真正的解压错误一起吞掉。
    """
    try:
        params = inspect.signature(zipfile.ZipFile.extract).parameters
    except (TypeError, ValueError):
        return False
    return "filter" in params


_HAS_FILTER = _supports_filter()
_BAD_NAMES = frozenset({
    "con", "prn", "aux", "nul", "conin$", "conout$",
    *("com%d" % i for i in range(0, 10)),
    *("lpt%d" % i for i in range(0, 10)),
    # Win32 也认上标数字：`COM¹` 就是 `COM1`。
    *("com%s" % c for c in "¹²³"),
    *("lpt%s" % c for c in "¹²³"),
})
# 下载只认 GitHub 自己的主机：发布页给的链接、以及它 302 过去的对象存储。
# 后缀匹配必须带点，`evilgithub.com` 不会被当成 `github.com`。
_GITHUB_HOSTS = ("github.com", "githubusercontent.com")
# 同一个依赖同时只允许一个准备流程：两路下载会抢同一个 .cache/.staging，
# 一边的清理会把另一边正在写的文件删掉。
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


class PrepareError(RuntimeError):
    """准备运行时失败；消息直接展示给用户。"""


class Cancelled(Exception):
    """用户取消；调用方按「什么都没做」处理。"""


# ---------------------------------------------------------------- 位置与记录
def base_dir() -> Path:
    return paths.data_dir() / BASE_NAME


def record(req_id: str) -> dict:
    """已装记录；没有或读坏了都返回空字典（都等于「没准备好」）。"""
    path = base_dir() / req_id / "installed.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        # 「没装」和「装了但记录坏了」对调用方是同一个结论，但对排查不是：
        # 前者是常态，后者意味着用户目录被动过。
        log.warning("运行时记录读不出来（%s）：%s", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def executable(req_id: str, owner: str = "") -> Path | None:
    """已准备好的可执行文件；只查存在，不跑进程（调用方自己会探测）。

    记录里带了声明者时，只有这个声明者能把它交给宿主执行：同一个运行时
    目录可以被多个插件共享，但 A 插件不该能跑 B 插件装进来的二进制。
    ``owner`` 为空也一样拒绝（fail-closed）——调用方没报自己是谁，就不该
    被当成「谁都能用」。
    """
    data = record(req_id)
    recorded = str(data.get("owner") or "")
    # 记录里没有 owner 的是早期版本留下的目录：按「无人认领」处理，谁先
    # 声明谁接手（与 prepare 的规则一致）。不能因此把它判成「不可用」。
    if recorded and recorded != owner:
        log.warning("运行时 %s 的声明者是 %s，不是 %s，拒绝使用",
                    req_id, recorded, owner or "（未声明）")
        return None
    return _installed_path(req_id, data)


def _installed_path(req_id: str, data: dict | None = None) -> Path | None:
    """不管声明者，只看记录里的落盘文件还在不在（prepare 判占用时用）。"""
    data = record(req_id) if data is None else data
    rel = str(data.get("exe") or "")
    if not rel:
        return None
    root = (base_dir() / req_id).resolve()
    path = (root / PurePosixPath(rel)).resolve()
    # 记录文件在用户目录里，可能被改过；指向目录外的一律不认。
    if root != path and root not in path.parents:
        log.warning("运行时记录里的路径跑出了安装目录：%s", rel)
        return None
    try:
        return path if path.is_file() else None
    except OSError:
        return None


def version_of(req_id: str) -> str:
    """已准备的运行时版本串；没有就空串。"""
    return str(record(req_id).get("version") or "")


# ---------------------------------------------------------------- 主流程
def prepare(requirement: Requirement, on_progress=None,
            cancel=None) -> Path:
    """公开入口：同一个依赖串行准备。

    两路下载会抢同一个 `.cache` / `.staging`：一边的清理会把另一边正在写的
    文件删掉。这里用一把按 id 的锁挡掉重入，后到的一路直接得到可解释的错误。
    """
    lock = _lock_for(requirement.id)
    if not lock.acquire(blocking=False):
        raise PrepareError("%s 正在准备中，请等它完成再试。" % requirement.name)
    try:
        return _prepare(requirement, on_progress, cancel)
    finally:
        lock.release()


def _lock_for(req_id: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(req_id, threading.Lock())


def _check_cancel(cancel) -> None:
    """取消只在循环里生效；阶段之间补一次，别让用户等一个注定白等的步骤。"""
    if cancel is not None and cancel.is_set():
        raise Cancelled()


def _copy_tree(src: Path, dst: Path, cancel=None) -> None:
    """复制目录树，分块检查取消。

    `shutil.copytree` 是个黑盒：355 MB 的复制中途按取消要等它自己走完。
    走这条路的又恰恰是「改名被安全软件拦下」的机器（本机就是），所以这里
    自己走一遍，每 256 KB 看一眼取消。
    """
    for path in src.rglob("*"):
        rel = path.relative_to(src)
        target = dst / rel
        try:
            if path.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
        except OSError as exc:
            raise PrepareError("复制运行时失败：%s" % _short(exc)) from exc
        target.parent.mkdir(parents=True, exist_ok=True)
        with path.open("rb") as fsrc, target.open("wb") as fdst:
            while True:
                _check_cancel(cancel)
                block = fsrc.read(_CHUNK)
                if not block:
                    break
                fdst.write(block)
        try:
            shutil.copystat(path, target)
        except OSError:
            # 元数据（时间戳、只读位）复制不了不影响程序能不能跑。
            log.debug("复制 %s 的元数据失败", rel, exc_info=True)


def _prepare(requirement: Requirement, on_progress, cancel) -> Path:
    """下载、校验、解压、探测并登记；返回可执行文件的绝对路径。

    ``on_progress(done, total)`` 在下载过程中回调，``total`` 未知时为 0。
    失败抛 :class:`PrepareError`，用户取消抛 :class:`Cancelled`；两种情况
    都不会留下半个可用的目录。
    """
    if not requirement.applies():
        raise PrepareError("%s 没有提供当前系统的版本" % requirement.name)

    # 运行时目录按 id 全局共享。另一个插件已经在这里装过东西时，覆盖它等于
    # 让那个插件去执行这边的二进制。只有原目录已经失效（记录指向的文件没
    # 了）才允许接手，否则明确报错——总比悄悄替换强。
    existing = record(requirement.id)
    owner = str(existing.get("owner") or "")
    if owner and requirement.owner and owner != requirement.owner:
        # 这里要问的是「文件还在不在」，不能走带 owner 校验的入口：那条
        # 路径对其它插件一律返回 None，会把「已被占用」误判成「已失效」。
        if _installed_path(requirement.id, existing) is not None:
            raise PrepareError(
                "%s 已被插件 %s 占用（依赖 id 都是 %s）。请先卸载那个插件，"
                "或让两个插件改用不同的 id。"
                % (requirement.name, owner, requirement.id))
        log.warning("运行时 %s 的记录属于插件 %s，但文件已失效，允许重新准备",
                    requirement.id, owner)

    root = base_dir()
    target = root / requirement.id
    staging = root / ".staging" / requirement.id
    cache = root / ".cache"
    try:
        staging.parent.mkdir(parents=True, exist_ok=True)
        cache.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PrepareError("建不了运行时目录：%s" % _short(exc)) from exc
    shutil.rmtree(staging, ignore_errors=True)

    session = _session()
    guard = _guard_for(requirement)
    archive: Path | None = None
    backup: Path | None = None
    try:
        _check_cancel(cancel)
        url, expected, name = _resolve(session, requirement, guard)
        if not expected:
            # 自动下载并执行第三方程序，没有独立摘要就不该继续。发布者自己
            # 提供的 SHA256SUMS 至少能挡住传输损坏和「换包没换清单」；
            # 连清单都没有时，安装流程必须停下而不是降级成「裸奔」。
            raise PrepareError(
                "清单没有为 %s 提供校验摘要，为安全已停止。" % requirement.name)
        archive = cache / ("%s-%s" % (requirement.id, _safe_name(name)))
        source = _download(session, url, archive, guard, on_progress, cancel)
        actual = _sha256(archive, cancel)
        if actual != expected:
            raise PrepareError(
                "%s 的下载文件校验不通过（SHA256 不一致），已丢弃，请重试。"
                % requirement.name)
        _extract(archive, staging, cancel)
        exe = _find_exe(staging, requirement.exe)
        if exe is None:
            raise PrepareError("压缩包里没有找到 %s" % requirement.exe)
        _check_cancel(cancel)          # 探测要起进程，先看一眼有没有被取消
        version = _probe(exe, requirement.probe)
        if not version:
            raise PrepareError(
                "%s 的文件已经解压，但程序没有回应 %s，看起来不能用。"
                % (requirement.name, " ".join(requirement.probe)))
        rel = exe.relative_to(staging).as_posix()

        # 旧目录先挪成 .old 而不是直接删：改名失败或写记录失败时还能回滚。
        # Windows 上 rename 到已存在的目录会失败，所以必须先让开。
        had_old = target.exists()
        if had_old:
            backup = root / (requirement.id + ".old")
            shutil.rmtree(backup, ignore_errors=True)
            try:
                target.rename(backup)
            except OSError as exc:
                log.warning("旧的 %s 挪不开（%s），将原地覆盖", requirement.id, exc)
                backup = None
        _check_cancel(cancel)
        try:
            # 改名偶尔会被安全软件/跨卷卡住，这时改为复制——慢一点，但用户
            # 不会因为「目录没换成」而看到安装失败。
            try:
                staging.rename(target)
            except OSError as exc:
                log.warning("暂存目录改名失败（%s），改为复制", exc)
                _copy_tree(staging, target, cancel)
            final = target / PurePosixPath(rel)
            _write_record(target, {
                "id": requirement.id,
                "name": requirement.name,
                "owner": requirement.owner,
                "version": version,
                "exe": rel,
                "source": _clean_url(source),
                "installed_at": datetime.now().isoformat(timespec="seconds"),
            })
        except Exception:
            if backup is not None and backup.exists():
                shutil.rmtree(target, ignore_errors=True)
                try:
                    backup.rename(target)
                except OSError:
                    log.exception("%s 的新版本没装上，旧目录也回滚失败",
                                  requirement.id)
            elif not had_old:
                # 本来就没有旧版本，也没有可回滚的备份：把装了一半的目录
                # 删掉，不留一份「看起来装了」的残骸。
                shutil.rmtree(target, ignore_errors=True)
            raise
        if backup is not None:
            shutil.rmtree(backup, ignore_errors=True)
        log.info("运行时 %s %s 已就绪：%s", requirement.id, version, final)
        return final
    except (PrepareError, Cancelled):
        shutil.rmtree(staging, ignore_errors=True)
        raise
    except Exception as exc:                 # noqa: BLE001 - 统一成可展示的错误
        log.exception("准备运行时 %s 失败", requirement.id)
        shutil.rmtree(staging, ignore_errors=True)
        raise PrepareError("准备 %s 失败：%s"
                           % (requirement.name, _short(exc))) from exc
    finally:
        if archive is not None:
            try:
                archive.unlink()
            except OSError:
                pass
        # 成功路径上 staging 已经被 rename 走，这里是空操作；失败路径上由
        # 上面的 except 负责清理，这里再兜一次，避免留下 355 MB 残骸。
        shutil.rmtree(staging, ignore_errors=True)


# ---------------------------------------------------------------- 下载
def _session() -> requests.Session:
    session = requests.Session()
    session.headers.update({
        "User-Agent": "VesperBoard/%s" % APP_VERSION,
        "Accept": "application/vnd.github+json",
    })
    return session


def _guard_for(req: Requirement):
    """按来源选一套逐跳校验：GitHub 主机白名单，或「必须解析到公网」。"""
    return _guard_public if req.provider == "url" else _guard_github


def _guard_github(url: str) -> None:
    """GitHub 的请求只走 https，且主机必须是 GitHub 自己的。"""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().strip(".")
    if parts.scheme.lower() != "https":
        raise PrepareError("下载地址不是 https，已停止：%s" % _short(url))
    if not _in_hosts(host, _GITHUB_HOSTS):
        raise PrepareError(
            "下载地址指向了 GitHub 之外的主机（%s），已停止" % (host or "?"))


def _guard_public(url: str) -> None:
    """清单自带的地址：https + 解析结果必须是公网。

    直接复用 ``net.require_public_host``：域名可以指向 127.0.0.1 或
    192.168.x.x，只验 scheme 挡不住「让宿主替我去探内网」。
    """
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().strip(".")
    if parts.scheme.lower() != "https":
        raise PrepareError("下载地址不是 https，已停止：%s" % _short(url))
    try:
        port = parts.port or 443
    except ValueError as exc:
        raise PrepareError("下载地址的端口看不懂：%s" % _short(url)) from exc
    try:
        net.require_public_host(host, port)
    except net.UnsafeAddress as exc:
        raise PrepareError("%s（%s）" % (exc.reason, host or "?")) from exc


def _in_hosts(host: str, bases: tuple[str, ...]) -> bool:
    """``host`` 是否等于某个 base 或其子域；后缀匹配必须带点。"""
    return any(host == base or host.endswith("." + base) for base in bases)


def _open(session: requests.Session, url: str, guard,
          *, stream: bool = False, timeout=(10, 30)):
    """发一次 GET，自己跟重定向，每一跳都先过 ``guard``。

    ``requests`` 的 ``allow_redirects=True`` 会把 302 直接跟到底：中途跳去
    http 或任意第三方主机都不设防，等于把「只走 https + 白名单」的规则
    作废。这里逐跳校验，并把最终地址一并返回——写进 installed.json 便于
    事后追溯「这个包到底是从哪来的」。
    """
    for _hop in range(MAX_REDIRECTS + 1):
        guard(url)
        resp = session.get(url, stream=stream, timeout=timeout,
                           allow_redirects=False)
        if not resp.is_redirect:
            return resp, str(getattr(resp, "url", "") or url)
        location = resp.headers.get("Location") or ""
        try:
            resp.close()
        except Exception:                 # noqa: BLE001 - 关不掉不影响结论
            log.debug("关闭重定向响应失败", exc_info=True)
        if not location:
            return resp, url
        url = urljoin(url, location)
    raise PrepareError("下载地址重定向次数太多，已停止")


def _resolve(session: requests.Session, req: Requirement,
             guard) -> tuple[str, str, str]:
    """返回 (下载地址, 期望摘要, 资源名)。"""
    if req.provider == "url":
        return req.url, req.sha256, req.url.rsplit("/", 1)[-1]

    pairs = _github_pairs(session, req, guard)
    name = _pick(pairs, req.asset, req.exclude)
    if not name:
        raise PrepareError(
            "%s 的最新版本里没有匹配 %s 的文件" % (req.repo, req.asset))
    url = next(link for label, link in pairs if label == name)
    if req.sha256:
        # 清单里钉死的摘要优先。它会在上游升级版本时失效，而这正是
        # 「包换了」的信号——自动执行的东西不该悄悄跟着换。
        return url, req.sha256, name
    digest = ""
    if req.checksums:
        cname = _pick(pairs, req.checksums)
        if not cname:
            raise PrepareError(
                "发布页里没有校验清单（%s），为安全已停止" % req.checksums)
        digest = _checksum(session,
                           next(link for label, link in pairs if label == cname),
                           name, guard)
    return url, digest, name


def _github_pairs(session: requests.Session, req: Requirement,
                  guard) -> list[tuple[str, str]]:
    """发布资源列表：[(文件名, 下载地址)]。

    优先走 API，一次请求就能拿到全部信息和体积。但匿名 API 每小时只有 60 次，
    共享出口 IP 很容易被用完（真实遇到过整片 403），这时退回发布页：
    `releases/latest` 的重定向给出 tag，`expanded_assets` 片段给出资源列表，
    两个端点都不吃 API 限额。
    """
    try:
        return _github_pairs_api(session, req, guard)
    except PrepareError as exc:
        log.warning("GitHub API 不可用（%s），改用发布页", exc)
    return _github_pairs_html(session, req, guard)


def _github_pairs_api(session: requests.Session, req: Requirement,
                      guard) -> list[tuple[str, str]]:
    api = "https://api.github.com/repos/%s/releases/latest" % req.repo
    try:
        resp, _final = _open(session, api, guard, timeout=(10, 30))
    except requests.RequestException as exc:
        raise PrepareError("连不上 GitHub：%s" % _short(exc)) from exc
    if resp.status_code == 404:
        raise PrepareError("找不到 %s 的发布页（仓库名可能变了）" % req.repo)
    if resp.status_code == 403:
        raise PrepareError("API 限流")
    if resp.status_code != 200:
        raise PrepareError("GitHub 返回 HTTP %d" % resp.status_code)
    try:
        data = resp.json()
    except ValueError as exc:
        raise PrepareError("GitHub 返回的内容看不懂：%s" % _short(exc)) from exc
    return [(a["name"], a["browser_download_url"])
            for a in (data.get("assets") or [])
            if isinstance(a, dict) and a.get("name")
            and str(a.get("browser_download_url") or "").startswith("https://")]


def _github_pairs_html(session: requests.Session, req: Requirement,
                       guard) -> list[tuple[str, str]]:
    latest = "https://github.com/%s/releases/latest" % req.repo
    try:
        resp, final = _open(session, latest, guard, timeout=(10, 30))
    except requests.RequestException as exc:
        raise PrepareError("连不上 GitHub：%s" % _short(exc)) from exc
    if resp.status_code != 200:
        raise PrepareError(
            "打不开 %s 的发布页：HTTP %d" % (req.repo, resp.status_code))
    tag = re.search(r"/releases/tag/([^/?#]+)", final)
    if not tag:
        raise PrepareError("认不出 %s 的最新版本号" % req.repo)
    page = "https://github.com/%s/releases/expanded_assets/%s" % (
        req.repo, tag.group(1))
    try:
        resp, _final = _open(session, page, guard, timeout=(10, 30))
    except requests.RequestException as exc:
        raise PrepareError("读发布资源失败：%s" % _short(exc)) from exc
    if resp.status_code != 200:
        raise PrepareError("读发布资源失败：HTTP %d" % resp.status_code)
    pairs: list[tuple[str, str]] = []
    for link in re.findall(r'href="([^"]*releases/download/[^"]+)"',
                           resp.text or ""):
        link = html.unescape(link)
        if link.startswith("/"):
            link = "https://github.com" + link
        elif not link.startswith("https://github.com/"):
            continue
        pairs.append((unquote(link.rsplit("/", 1)[-1]), link))
    if not pairs:
        raise PrepareError("%s 的发布页里没有可下载的文件" % req.repo)
    return pairs


def _pick(pairs: list[tuple[str, str]], pattern: str,
          exclude: tuple[str, ...] = ()) -> str:
    """资源名按 glob 匹配，先剔掉 exclude，再在剩下的里面选。

    glob 没有否定条件：`Tool-*-win-Portable.zip` 也会命中带 `arm64` 的那个。
    清单可以用 ``exclude`` 明确排除（比如 ``*arm64*``），而不用靠名字长短
    去猜架构；没有 exclude 时仍按名字最短优先——命中多个会留日志，真选错
    时能一眼看出来。
    """
    hits: list[str] = []
    for label, _link in pairs:
        if not fnmatch.fnmatchcase(label, pattern):
            continue
        if any(fnmatch.fnmatchcase(label, bad) for bad in exclude):
            log.info("资源 %s 与 exclude 匹配，跳过", label)
            continue
        hits.append(label)
    hits.sort(key=lambda label: (len(label), label))
    if len(hits) > 1:
        log.info("资源名 %s 匹配到 %d 个，选用 %s", pattern, len(hits), hits[0])
    return hits[0] if hits else ""


def _checksum(session: requests.Session, url: str, name: str,
              guard) -> str:
    """从发布页的 SHA256 清单里取目标文件的摘要。"""
    try:
        resp, _final = _open(session, url, guard, stream=True,
                             timeout=(10, 30))
    except requests.RequestException as exc:
        raise PrepareError("校验清单下载失败：%s" % _short(exc)) from exc
    with resp:
        if resp.status_code != 200:
            raise PrepareError("校验清单下载失败：HTTP %d" % resp.status_code)
        # 清单是纯文本，正常只有几百字节。边读边限，而不是先 `resp.text`
        # 把服务端给多少读多少再截断——那等于没有上限。
        buf = bytearray()
        try:
            for chunk in resp.iter_content(_CHUNK):
                if not chunk:
                    continue
                buf.extend(chunk)
                if len(buf) > MAX_CHECKSUMS:
                    raise PrepareError("校验清单太大，已停止")
        except requests.RequestException as exc:
            raise PrepareError("校验清单下载失败：%s" % _short(exc)) from exc
    text = bytes(buf).decode("utf-8", "replace")
    for line in text.splitlines():
        parts = line.split()
        if (len(parts) >= 2 and parts[-1].lstrip("*") == name
                and re.match(r"^[0-9a-fA-F]{64}$", parts[0])):
            return parts[0].lower()
    raise PrepareError("校验清单里没有 %s 的摘要" % name)


def _download(session: requests.Session, url: str, dest: Path,
              guard, on_progress=None, cancel=None) -> str:
    """下载到 ``dest``；返回最终落地地址（跟随重定向之后）。"""
    part = dest.with_name(dest.name + ".part")
    try:
        try:
            resp, final = _open(session, url, guard, stream=True,
                                timeout=(10, 60))
        except requests.RequestException as exc:
            raise PrepareError("下载失败：%s" % _short(exc)) from exc
        with resp:
            if resp.status_code != 200:
                raise PrepareError("下载失败：HTTP %d" % resp.status_code)
            raw_total = resp.headers.get("Content-Length") or "0"
            try:
                total = int(raw_total)
            except (TypeError, ValueError):
                total = 0
            if total > MAX_DOWNLOAD:
                raise PrepareError(
                    "文件太大（%.0f MB），已停止" % (total / 1024 / 1024))
            if on_progress is not None:
                try:
                    on_progress(0, total)
                except Exception:       # noqa: BLE001 - 进度不能毁掉下载
                    log.warning("下载进度回调出错", exc_info=True)
            done = 0
            with part.open("wb") as fh:
                for chunk in resp.iter_content(_CHUNK):
                    if cancel is not None and cancel.is_set():
                        raise Cancelled()
                    if not chunk:
                        continue
                    done += len(chunk)
                    if done > MAX_DOWNLOAD:
                        raise PrepareError("下载内容超过上限，已停止")
                    fh.write(chunk)
                    if on_progress is not None:
                        try:
                            on_progress(done, total)
                        except Exception:   # noqa: BLE001 - 进度不能毁掉下载
                            log.warning("下载进度回调出错", exc_info=True)
        if total and done != total:
            raise PrepareError("下载不完整（%d/%d 字节）" % (done, total))
        part.replace(dest)
        return final
    finally:
        try:
            if part.exists():
                part.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------- 解压
def _extract(archive: Path, target: Path, cancel=None) -> None:
    """安全解压：先整体检查，再落盘。"""
    try:
        bundle = zipfile.ZipFile(archive)
    except (zipfile.BadZipFile, OSError) as exc:
        raise PrepareError("下载的文件不是有效的 zip：%s" % _short(exc)) from exc
    with bundle:
        infos = bundle.infolist()
        if len(infos) > MAX_ENTRIES:
            raise PrepareError("压缩包条目太多（%d），已停止" % len(infos))
        total = 0
        for info in infos:
            _safe_member(info.filename)
            if stat.S_ISLNK((info.external_attr >> 16) & 0xFFFF):
                raise PrepareError("压缩包里含符号链接：%s" % info.filename)
            total += info.file_size
            if total > MAX_EXTRACT:
                raise PrepareError("解压后体积超过上限，已停止")
        target.mkdir(parents=True, exist_ok=True)
        for info in infos:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            # `filter="data"` 是 3.12+ 的第二道闸（再拦一次绝对路径、设备
            # 文件、链接）；能不能传由 `_HAS_FILTER` 探测签名决定，别用
            # try/except TypeError——那会把真正的解压错误一起吞掉。
            if _HAS_FILTER:
                bundle.extract(info, target, filter="data")
            else:
                bundle.extract(info, target)


def _safe_member(name: str) -> None:
    """一个条目名是否允许落盘；不允许就整包拒绝（不做「跳过它继续」）。"""
    text = str(name or "").replace("\\", "/")
    if not text:
        raise PrepareError("压缩包里有空文件名")
    if "\x00" in text:
        raise PrepareError("压缩包里的文件名含 NUL")
    pure = PurePosixPath(text)
    if pure.is_absolute() or ".." in pure.parts or re.match(r"^[A-Za-z]:", text):
        raise PrepareError("压缩包里有不安全的路径：%s" % text)
    for part in pure.parts:
        if ":" in part:                     # ADS：`a.txt:stream`
            raise PrepareError("压缩包里的文件名含冒号：%s" % text)
        # 与 hub/importer 的判定保持一致：`CON.txt`、`Com1.log` 在 Windows
        # 上同样打不开，只判整段会漏掉它们。
        if part.split(".")[0].lower() in _BAD_NAMES:
            raise PrepareError("压缩包里有 Windows 保留名：%s" % text)


def _find_exe(root: Path, pattern: str) -> Path | None:
    """按清单里的相对 glob 找可执行文件，取层级最浅的一个。"""
    want = pattern.replace("\\", "/")
    hits: list[Path] = []
    for path in root.rglob("*"):
        try:
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
        except OSError:
            continue
        if (fnmatch.fnmatchcase(rel, want)
                or fnmatch.fnmatchcase(rel, "**/" + want)
                or ("/" not in want and fnmatch.fnmatchcase(path.name, want))):
            hits.append(path)
    if not hits:
        return None
    hits.sort(key=lambda p: (len(p.relative_to(root).parts), str(p).lower()))
    return hits[0]


# ---------------------------------------------------------------- 探测与记录
def _probe(exe: Path, args: tuple[str, ...]) -> str:
    try:
        proc = run_capture([str(exe), *args], 20.0)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("探测 %s 失败：%s", exe, exc)
        return ""
    if proc.returncode != 0:
        log.warning("探测 %s 失败：退出码 %s，stderr=%r",
                    exe, proc.returncode, (proc.stderr or b"")[:200])
        return ""
    text = (proc.stdout or b"").decode("utf-8", "replace").strip()
    text = text or (proc.stderr or b"").decode("utf-8", "replace").strip()
    if not text or len(text) > 120:
        log.warning("探测 %s 失败：输出不像版本号（%d 字符）", exe, len(text))
        return ""
    return text


def _write_record(target: Path, data: dict) -> None:
    tmp = target / "installed.json.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    tmp.replace(target / "installed.json")


def _sha256(path: Path, cancel=None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            digest.update(block)
    return digest.hexdigest()


def _safe_name(value: str) -> str:
    """资源名只用来拼缓存文件名：抹掉路径分隔符和可疑字符。"""
    text = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or ""))
    return text[:80] or "download"


def _clean_url(url: str) -> str:
    """记录用的地址：去掉查询串。

    GitHub 的资源会被 302 到对象存储，那一跳的地址里带着有时效的签名
    （`?sig=...&jwt=...`）。记下来既没有追溯价值，又等于把一份临时凭据
    抄进用户目录；只留 scheme + 主机 + 路径就够看出「包到底从哪来」。
    """
    parts = urlsplit(str(url or ""))
    if not parts.scheme or not parts.netloc:
        return _short(url)
    return "%s://%s%s" % (parts.scheme, parts.netloc, parts.path)


def _short(value) -> str:
    text = str(value).strip().replace("\n", " ")
    return text[:160] + "…" if len(text) > 160 else text
