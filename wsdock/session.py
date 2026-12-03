"""Browser-obtained sessions: stored encrypted, restored into a requests session.

Two things can be kept:
  * a Canvas cookie jar (from the embedded login window)
  * an AMS `Admin-Token` JWT

Both are written through DPAPI, so the file is useless off this machine.

The cookie snapshot keeps the *whole* record (domain / path / Secure /
HttpOnly / SameSite / expiry), not just name -> value.  When the app is
closed and reopened, the hidden login window replays that snapshot into
QtWebEngine; losing the attributes used to turn a domain-wide IAM cookie
into a host-only one and break the silent SSO.
"""

from __future__ import annotations

import json
import threading
import time

from . import paths, security

COOKIE_MAP_VERSION = 2

# cookies.bin 是读-改-写：worker 的 Canvas/AMS 写回与登录窗保存可能并发，
# 不加锁会互相覆盖，表现为登录态丢一半。
_MAP_LOCK = threading.RLock()


# --------------------------------------------------------------- records
def _record(host: str, name: str, value: str, **extra) -> dict:
    return {
        "name": str(name),
        "value": str(value),
        "domain": str(extra.get("domain") or host),
        "path": str(extra.get("path") or "/"),
        "secure": bool(extra.get("secure", True)),
        "http_only": bool(extra.get("http_only", False)),
        "same_site": extra.get("same_site") or None,
        "expires": extra.get("expires"),
    }


def _normalize(host: str, jar) -> list[dict]:
    """Accepts the old ``{name: value}`` shape and the new record list."""
    records: list[dict] = []
    if isinstance(jar, dict):
        for name, value in jar.items():
            if name is None or value is None:
                continue
            records.append(_record(host, name, value, domain=host))
        return records
    if isinstance(jar, (list, tuple)):
        for item in jar:
            if not isinstance(item, dict):
                continue
            name, value = item.get("name"), item.get("value")
            if name is None or value is None:
                continue
            records.append(_record(
                host, name, value,
                domain=item.get("domain") or host,
                path=item.get("path") or "/",
                secure=item.get("secure", True),
                http_only=item.get("http_only", False),
                same_site=item.get("same_site"),
                expires=item.get("expires"),
            ))
    return records


def _normalize_hosts(hosts) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for host, jar in (hosts or {}).items():
        host = str(host or "").strip()
        if not host:
            continue
        records = _normalize(host, jar)
        if records:
            out[host] = records
    return out


def _expired(record: dict) -> bool:
    expires = record.get("expires")
    if not isinstance(expires, (int, float)):
        return False
    return float(expires) <= time.time()


# ------------------------------------------------------------------ write
def save_cookie_map(hosts: dict, merge: bool = True) -> None:
    """按域名保存登录窗拿到的全部 westlake cookie。

    默认与已有快照合并：静默续期只走了 Canvas 时，不能把 AMS / IAM 那份
    顺手删掉。登出用 :func:`clear_cookie_map`。

    静默续期要靠统一身份认证那层（.iam.westlake.edu.cn）的会话来免密，
    只存 canvas/ams 两个域是不够的。
    """
    with _MAP_LOCK:
        _save_cookie_map_locked(hosts, merge)


def _save_cookie_map_locked(hosts: dict, merge: bool) -> None:
    fresh = _normalize_hosts(hosts)
    if merge:
        merged = load_cookie_records(include_expired=False)
        merged.update(fresh)
        fresh = merged
    fresh = {host: [r for r in records if not _expired(r)]
             for host, records in fresh.items()}
    fresh = {host: records for host, records in fresh.items() if records}
    payload = {
        "version": COOKIE_MAP_VERSION,
        "saved_at": int(time.time()),
        "hosts": fresh,
    }
    security.save_secret(paths.cookie_map_file(),
                         json.dumps(payload, ensure_ascii=False))


def update_cookie_map(host: str, records) -> None:
    """一次请求后把某个域的最新 cookie 合并回快照。"""
    save_cookie_map({host: records}, merge=True)


def clear_cookie_map() -> None:
    """登出时一并清掉登录窗的 cookie 快照，否则静默续期会拿它把会话复活。"""
    security.save_secret(paths.cookie_map_file(), "")


# ------------------------------------------------------------------- read
def load_cookie_records(include_expired: bool = False) -> dict[str, list[dict]]:
    with _MAP_LOCK:
        return _load_cookie_records_locked(include_expired)


def _load_cookie_records_locked(include_expired: bool) -> dict[str, list[dict]]:
    raw = security.load_secret(paths.cookie_map_file())
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    hosts = data.get("hosts") if isinstance(data.get("hosts"), dict) else data
    out = _normalize_hosts(hosts)
    if include_expired:
        return out
    live = {host: [r for r in records if not _expired(r)]
            for host, records in out.items()}
    return {host: records for host, records in live.items() if records}


def load_cookie_map() -> dict[str, dict[str, str]]:
    """兼容旧调用方：{host: {name: value}}。"""
    return {
        host: {r["name"]: r["value"] for r in records}
        for host, records in load_cookie_records().items()
    }


def auth_age_seconds() -> float | None:
    """快照最后一次更新的时间；没有快照时返回 None。"""
    stored = security.stored_secret_path(paths.cookie_map_file())
    if stored is None:
        return None
    try:
        return max(0.0, time.time() - stored.stat().st_mtime)
    except OSError:
        return None


# ------------------------------------------------------- per-domain jars
def save_cookies(cookies: dict[str, str]) -> None:
    security.save_secret(paths.canvas_session_file(), json.dumps(cookies, ensure_ascii=False))


def load_cookies() -> dict[str, str]:
    raw = security.load_secret(paths.canvas_session_file())
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def clear_cookies() -> None:
    # 走 save_secret("")：主文件、.plain 回退和钥匙串条目一起清掉
    security.save_secret(paths.canvas_session_file(), "")


def save_ams_cookies(cookies: dict[str, str]) -> None:
    security.save_secret(paths.ams_session_file(), json.dumps(cookies, ensure_ascii=False))


def load_ams_cookies() -> dict[str, str]:
    raw = security.load_secret(paths.ams_session_file())
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def clear_ams_cookies() -> None:
    security.save_secret(paths.ams_session_file(), "")


def has_canvas_session() -> bool:
    return bool(load_cookies())


def has_ams_session() -> bool:
    return bool(load_ams_cookies())


def has_any_canvas_auth() -> bool:
    return bool(load_cookies()) or bool(security.load_secret(paths.canvas_token_file()))
