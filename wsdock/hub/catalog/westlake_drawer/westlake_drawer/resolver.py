"""资源解析：ID / URL → Entry，以及只允许打开 Drawer 站内链接。"""

from __future__ import annotations

from urllib.parse import urlsplit

from .models import BASE_URL, Catalog, Entry, absolute_url


def by_id(catalog: Catalog, resource_id: str) -> Entry | None:
    key = (resource_id or "").strip()
    if not key:
        return None
    for entry in catalog.entries:
        if entry.id == key:
            return entry
    # 允许用 URL / path 查询：调用方不应依赖 ID 的拼法。
    for entry in catalog.entries:
        if entry.url == key or entry.path == key:
            return entry
    return None


def by_url(catalog: Catalog, url: str) -> Entry | None:
    absolute = absolute_url(url) if url.startswith("/") else ""
    if not absolute:
        return None
    for entry in catalog.entries:
        if entry.absolute_url == absolute:
            return entry
    return None


def resolve(catalog: Catalog, value: str) -> Entry | None:
    return by_id(catalog, value) or by_url(catalog, value)


def external_url(value: str) -> str:
    """把条目的站内路径变成可点击的绝对地址；站外/畸形链接返回空串。

    UI 只应在拿到非空字符串时把它交给浏览器。
    """
    url = absolute_url(value)
    if not url:
        return ""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != "westlake-drawer.github.io":
        return ""
    return url


def is_drawer_url(url: str) -> bool:
    parsed = urlsplit(url or "")
    return (parsed.scheme == "https"
            and parsed.netloc == urlsplit(BASE_URL).netloc
            and bool(parsed.path))
