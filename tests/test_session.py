"""登录态落盘：完整 cookie 记录、旧格式兼容、过期过滤与响应轮换。"""

from __future__ import annotations

import http.cookiejar
import json
import os
import time

from wsdock import net, paths, security, session


def _bind(tmp_path, monkeypatch):
    target = tmp_path / "cookies.bin"
    monkeypatch.setattr(paths, "cookie_map_file", lambda: target)
    return target


def _record(name="SESSION", value="abc", domain="ams.westlake.edu.cn", **extra):
    record = {
        "name": name,
        "value": value,
        "domain": domain,
        "path": "/",
        "secure": True,
        "http_only": True,
        "same_site": "None",
        "expires": None,
    }
    record.update(extra)
    return record


def test_full_cookie_records_roundtrip(tmp_path, monkeypatch):
    _bind(tmp_path, monkeypatch)
    records = {
        "canvas.westlake.edu.cn": [_record("_normandy_session", "c1",
                                           domain="canvas.westlake.edu.cn")],
        "iam.westlake.edu.cn": [_record("usk", "iam")],
    }

    session.save_cookie_map(records, merge=False)
    loaded = session.load_cookie_records()

    assert loaded["canvas.westlake.edu.cn"][0]["name"] == "_normandy_session"
    assert loaded["iam.westlake.edu.cn"][0]["same_site"] == "None"
    assert loaded["iam.westlake.edu.cn"][0]["http_only"] is True
    # 旧的 name -> value 视图仍然可用
    assert session.load_cookie_map()["iam.westlake.edu.cn"] == {"usk": "iam"}


def test_legacy_name_value_map_is_migrated(tmp_path, monkeypatch):
    target = _bind(tmp_path, monkeypatch)
    security.save_secret(target, json.dumps({
        "canvas.westlake.edu.cn": {"_normandy_session": "old"},
    }))

    records = session.load_cookie_records()

    assert records["canvas.westlake.edu.cn"][0]["name"] == "_normandy_session"
    assert records["canvas.westlake.edu.cn"][0]["value"] == "old"
    assert records["canvas.westlake.edu.cn"][0]["path"] == "/"
    assert records["canvas.westlake.edu.cn"][0]["secure"] is True


def test_expired_cookies_are_not_restored(tmp_path, monkeypatch):
    target = _bind(tmp_path, monkeypatch)
    past = int(time.time()) - 60
    future = int(time.time()) + 3600
    records = {
        "canvas.westlake.edu.cn": [
            _record("dead", "x", expires=past),
            _record("alive", "y", expires=future),
        ],
    }

    # 正常落盘会把过期的直接丢掉
    session.save_cookie_map(records, merge=False)
    names = [r["name"] for r in session.load_cookie_records()["canvas.westlake.edu.cn"]]
    assert names == ["alive"]

    # 调试/迁移时仍能显式读到历史里的过期记录
    security.save_secret(target, json.dumps({"version": 2, "hosts": records}))
    assert len(session.load_cookie_records(include_expired=True)
               ["canvas.westlake.edu.cn"]) == 2


def test_update_cookie_map_merges_other_hosts(tmp_path, monkeypatch):
    _bind(tmp_path, monkeypatch)
    session.save_cookie_map({
        "iam.westlake.edu.cn": [_record("usk", "iam")],
    }, merge=False)

    session.update_cookie_map("canvas.westlake.edu.cn",
                              [_record("_normandy_session", "new",
                                       domain="canvas.westlake.edu.cn")])

    loaded = session.load_cookie_records()
    assert set(loaded) == {"iam.westlake.edu.cn", "canvas.westlake.edu.cn"}
    assert loaded["canvas.westlake.edu.cn"][0]["value"] == "new"


def test_auth_age_seconds_uses_cookie_map_mtime(tmp_path, monkeypatch):
    target = _bind(tmp_path, monkeypatch)
    session.save_cookie_map({"iam.westlake.edu.cn": [_record("usk", "iam")]},
                            merge=False)
    old = time.time() - 7200
    stored = security.stored_secret_path(target)
    assert stored is not None          # Linux CI 没有可用 keychain 时是 *.plain
    os.utime(stored, (old, old))

    age = session.auth_age_seconds()
    assert age is not None and 7100 < age < 7300


def _cookie(name, value, domain, rest=None):
    return http.cookiejar.Cookie(
        version=0, name=name, value=value, port=None, port_specified=False,
        domain=domain, domain_specified=True, domain_initial_dot=False,
        path="/", path_specified=True, secure=False, expires=None,
        discard=True, comment=None, comment_url=None, rest=rest or {},
        rfc2109=False)


def test_snapshot_cookies_extracts_attributes_and_filters_hosts():
    jar = http.cookiejar.CookieJar()
    jar.set_cookie(_cookie("SESSION", "v1", "ams.westlake.edu.cn",
                           {"HttpOnly": None, "SameSite": "None"}))
    jar.set_cookie(_cookie("other", "v2", "example.com"))

    records = net.snapshot_cookies(jar, "westlake.edu.cn")

    assert [r["name"] for r in records] == ["SESSION"]
    assert records[0]["domain"] == "ams.westlake.edu.cn"
    assert records[0]["path"] == "/"
    assert records[0]["secure"] is False
    assert records[0]["http_only"] is True
    assert records[0]["same_site"] == "None"
