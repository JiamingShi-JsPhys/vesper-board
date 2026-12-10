"""Catalog 的下载、校验与加密缓存。

缓存走宿主提供的 ``PluginStore``，插件自己不碰文件、不碰密钥。刷新失败时
保留上一次成功的数据；没有缓存才把错误抛给上层。
"""

from __future__ import annotations

import logging
import time

from .models import Catalog, CatalogError, parse_catalog, parse_resources

log = logging.getLogger("wsdock.hub.westlake_drawer")

# 平台接口（drawer.westlakehive.com）：resources 是主数据，subjects / note-sets
# 用来补学科名和 PDF。三个都是同一来源，失败一个就整体回落到旧静态站。
PLATFORM_RESOURCES = "https://drawer.westlakehive.com/api/v1/resources"
PLATFORM_SUBJECTS = "https://drawer.westlakehive.com/api/v1/subjects"
PLATFORM_NOTE_SETS = "https://drawer.westlakehive.com/api/v1/note-sets"

# 旧的静态站：数据停在 2026-12，平台接口不可达时兜底。
CATALOG_URL = "https://westlake-drawer.github.io/api/v1/catalog.json"
LEGACY_URL = "https://westlake-drawer.github.io/search-index.json"
CATALOG_URLS = (CATALOG_URL, LEGACY_URL)


CACHE_KEY = "catalog.v1"
SYNC_KEY = "catalog.sync"
DEFAULT_MAX_AGE = 6 * 3600

# HostAPI.get 默认最多读 2 MB；这里明确要求响应完整，截断的 JSON 不写缓存。
REQUEST_TIMEOUT = 10


class SyncError(RuntimeError):
    """没有可用缓存且下载失败。"""


def peek(api) -> Catalog | None:
    """只读缓存，不联网。"""
    try:
        raw = api.store_get(CACHE_KEY)
    except Exception as exc:            # 存储损坏/密钥不可用都按「没有缓存」
        log.warning("读取 Drawer 缓存失败：%s", type(exc).__name__)
        return None
    if not isinstance(raw, dict):
        return None
    try:
        return Catalog.from_dict(raw)
    except CatalogError as exc:
        log.warning("Drawer 缓存不合法，已忽略：%s", exc)
        return None


def status(api) -> dict:
    sync = api.store_get(SYNC_KEY) if api is not None else None
    if not isinstance(sync, dict):
        sync = {}
    cached = peek(api) is not None
    return {
        "cached": cached,
        "lastSuccess": sync.get("lastSuccess"),
        "lastAttempt": sync.get("lastAttempt"),
        "status": sync.get("status", "never"),
        "error": sync.get("error", ""),
        "source": sync.get("source", ""),
        "legacy": bool(sync.get("legacy")),
    }


def is_stale(api, max_age: float = DEFAULT_MAX_AGE) -> bool:
    sync = api.store_get(SYNC_KEY) if api is not None else None
    if not isinstance(sync, dict):
        return True
    try:
        last = float(sync.get("lastSuccess") or 0)
    except (TypeError, ValueError):
        last = None                        # 记录坏了：下面按过期处理
    if last is None:
        # 时间戳读不出来就当过期。方向不能反：当成新鲜会让坏掉的缓存永远不刷新。
        return True
    return (time.time() - last) > max_age


def _fetch_platform(api) -> Catalog:
    """平台接口：resources 必达，subjects / note-sets 缺了只少字段。"""
    resp = api.get(PLATFORM_RESOURCES, timeout=REQUEST_TIMEOUT)
    if not resp.ok:
        raise CatalogError("HTTP %d" % resp.status)
    if resp.truncated:
        raise CatalogError("响应超过上限或中途断开")
    try:
        resources = resp.json()
    except ValueError as exc:
        raise CatalogError("不是 JSON") from exc

    def optional(url):
        try:
            extra = api.get(url, timeout=REQUEST_TIMEOUT)
        except Exception:           # noqa: BLE001 - 缺了就当没有
            return None
        if not extra.ok or extra.truncated:
            return None
        try:
            return extra.json()
        except ValueError:
            return None

    cat = parse_resources(resources, source_url=PLATFORM_RESOURCES,
                           subjects=optional(PLATFORM_SUBJECTS),
                           note_sets=optional(PLATFORM_NOTE_SETS))
    if not cat.entries:
        # 上游返回了一个「能解析但没东西」的列表：这会把旧缓存覆盖成空目录，
        # 之后 6 小时界面都是空的。当成这次同步失败，继续用旧数据。
        raise CatalogError("资源列表里没有可用条目")
    return cat


def _fetch_static(api) -> Catalog:
    errors: list[str] = []
    for url in CATALOG_URLS:
        try:
            resp = api.get(url, timeout=REQUEST_TIMEOUT)
        except Exception as exc:        # 权限/网络/DNS 都归入「这次不可用」
            errors.append("%s: %s" % (type(exc).__name__, exc))
            continue
        if not resp.ok:
            errors.append("%s: HTTP %d" % (url, resp.status))
            continue
        if resp.truncated:
            errors.append("%s: 响应超过上限或中途断开" % url)
            continue
        try:
            data = resp.json()
        except ValueError:
            errors.append("%s: 不是 JSON" % url)
            continue
        try:
            legacy = url == LEGACY_URL
            return parse_catalog(data, source_url=url, legacy=legacy)
        except CatalogError as exc:
            errors.append("%s: %s" % (url, exc))
    raise CatalogError("；".join(errors) or "没有可用的静态数据源")


def _fetch(api) -> Catalog:
    errors: list[str] = []
    try:
        return _fetch_platform(api)
    except Exception as exc:        # noqa: BLE001 - 平台不可用就回落
        log.info("Drawer 平台接口不可用，回落到静态站：%s", exc)
        errors.append("%s: %s" % (PLATFORM_RESOURCES, exc))
    try:
        return _fetch_static(api)
    except Exception as exc:        # noqa: BLE001
        errors.append(str(exc))
    raise SyncError("；".join(errors) or "没有可用的 Drawer 数据源")


def _remember(api, catalog: Catalog, ok: bool, error: str = "") -> None:
    now = int(time.time())
    previous = api.store_get(SYNC_KEY)
    last_success = previous.get("lastSuccess") if isinstance(previous, dict) else None
    try:
        api.store_set(SYNC_KEY, {
            "lastAttempt": now,
            "lastSuccess": now if ok else last_success,
            "status": "success" if ok else "failed",
            "error": error[:500],
            "source": catalog.source_url if catalog is not None else "",
            "legacy": bool(catalog.legacy) if catalog is not None else False,
        })
    except Exception:
        log.warning("写入 Drawer 同步状态失败", exc_info=True)


def sync(api) -> Catalog:
    """强制下载；成功才覆盖缓存。"""
    try:
        catalog = _fetch(api)
    except SyncError as exc:
        _remember(api, peek(api) or Catalog(), False, str(exc))
        raise
    try:
        api.store_set(CACHE_KEY, catalog.to_dict())
    except Exception as exc:
        _remember(api, catalog, False, "缓存写入失败：%s" % exc)
        raise SyncError("缓存写入失败：%s" % exc) from exc
    _remember(api, catalog, True)
    api.log("Drawer 已同步：%d 条资料，来源 %s"
            % (len(catalog.entries), catalog.source_url))
    return catalog


def load(api, max_age: float = DEFAULT_MAX_AGE) -> Catalog:
    """优先缓存；缓存过期才尝试刷新，刷新失败仍返回旧缓存。"""
    cached = peek(api)
    if cached is not None and not is_stale(api, max_age):
        return cached
    try:
        return sync(api)
    except SyncError:
        if cached is not None:
            log.info("Drawer 刷新失败，继续使用旧缓存")
            return cached
        raise
