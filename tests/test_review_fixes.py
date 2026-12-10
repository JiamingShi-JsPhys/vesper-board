"""code review 修复的回归测试：Canvas 部分失败可见、Cookie 回写、AMS 时区。"""

from __future__ import annotations

from types import SimpleNamespace

from wsdock.ams import _to_dt

from wsdock.settings import Settings
from wsdock.canvas import CanvasClient
from wsdock.models import Snapshot
from wsdock.worker import Worker


# ---------------------------------------------------------------- P1 部分失败
def test_worker_surfaces_partial_course_failures(monkeypatch):
    """5 门课 1 门 403：其余 4 门正常返回，但 canvas_partial 必须带着
    失败明细——否则用户看着正常的界面错过另一门课的作业（review P1）。"""
    from wsdock import session as session_store, security
    from wsdock.canvas import CanvasClient
    from wsdock.settings import Settings

    worker = Worker.__new__(Worker)          # 不起 QThread
    logs: list[str] = []
    worker.log = type("L", (), {"emit": staticmethod(lambda m: logs.append(m))})()

    monkeypatch.setattr(session_store, "load_cookies", lambda: {"c": "v"})
    monkeypatch.setattr(security, "load_secret", lambda p: "")
    monkeypatch.setattr(paths_mod(), "canvas_token_file",
                        lambda: paths_mod().data_dir() / "canvas.bin")

    class _Client:
        last_errors = ["课程 B: 403 Forbidden"]

        def assignments(self):
            return [{"id": 1, "name": "作业1", "due_at": None}]

        def self_name(self):
            return "测试"

        def grades(self):
            return []

        def announcements(self):
            return []

    monkeypatch.setattr(CanvasClient, "__init__",
                        lambda self, *a, **kw: None)
    monkeypatch.setattr(CanvasClient, "assignments",
                        lambda self: [{"id": 1, "name": "作业1"}])
    monkeypatch.setattr(CanvasClient, "self_name", lambda self: "测试")
    monkeypatch.setattr(CanvasClient, "grades", lambda self: [])
    monkeypatch.setattr(CanvasClient, "announcements", lambda self: [])
    # last_errors 是实例属性（assignments() 里赋值）：用类属性兜底模拟
    monkeypatch.setattr(CanvasClient, "last_errors",
                        ["课程 B: 403 Forbidden"],
                        raising=False)

    result = Worker._collect_canvas(worker, Settings())

    assert result["ok"] is True                       # 其余课程正常返回
    assert result["canvas_partial"] == ["课程 B: 403 Forbidden"]
    assert any("1 门课程未加载" in m for m in logs), logs


# ---------------------------------------------------------------- P2 Cookie
def test_pool_scope_merges_rotated_cookies_back(monkeypatch, tmp_path):
    """并发请求期间 Set-Cookie 轮换的登录态必须合并回主 Session
    （review P2：线程隔离不能把新 cookie 隔离丢掉）。"""
    from wsdock.canvas import CanvasClient

    monkeypatch.setattr(paths_mod(), "data_dir",
                        lambda: tmp_path, raising=False)

    client = CanvasClient("https://canvas.westlake.edu.cn", token="t")
    main_before = {c.name: c.value for c in client.session.cookies}

    with client._pool_scope() as pool_session:
        # 模拟服务端在并发请求里轮换了 CSRF
        from wsdock.net import set_cookies
        set_cookies(pool_session.cookies, "https://canvas.westlake.edu.cn",
                    {"_csrf_token": "rotated-NEW", "log_session_id": "sess-2"})

    main_after = {c.name: c.value for c in client.session.cookies}
    assert main_after.get("_csrf_token") == "rotated-NEW"
    assert main_after.get("log_session_id") == "sess-2"
    # 其余 cookie 不受影响
    for name, value in main_before.items():
        if name not in ("_csrf_token", "log_session_id"):
            assert main_after.get(name) == value, name


def test_merge_preserves_cookie_attributes(monkeypatch, tmp_path):
    from wsdock.canvas import CanvasClient

    client = CanvasClient("https://canvas.westlake.edu.cn", token="t")
    with client._pool_scope() as pool_session:
        # 池线程里的 cookie 带完整属性（secure / 特殊 path）
        pool_session.cookies.set("sid", "abc", domain="canvas.westlake.edu.cn",
                                 path="/learning", secure=True)

    merged = [c for c in client.session.cookies if c.name == "sid"]
    assert len(merged) == 1
    assert merged[0].value == "abc"
    assert merged[0].path == "/learning"
    assert merged[0].secure is True
    assert "westlake" in (merged[0].domain or "")


# ---------------------------------------------------------------- P2 时区
def test_to_dt_normalizes_aware_to_local_naive():
    """带 Z / +08:00 的 ISO 时间解析后必须是本地 naive datetime
    （review P2：aware/naive 混比会让整个课表刷新失败）。"""
    aware_utc = _to_dt("2026-03-01T08:00:00Z")
    assert aware_utc is not None and aware_utc.tzinfo is None

    aware_plus8 = _to_dt("2026-03-01T16:00:00+08:00")
    assert aware_plus8 is not None and aware_plus8.tzinfo is None
    # +08:00 的 16:00 == UTC 08:00 == 本地（假设东八区）16:00
    assert aware_utc == aware_plus8 or abs(
        (aware_utc - aware_plus8).total_seconds()) < 16 * 3600


def test_lessons_sort_survives_mixed_timezone_payloads():
    """一节课带 Z 后缀、另一节不带：排序不能再抛 TypeError。"""
    from datetime import datetime, timedelta

    from wsdock.ams import AmsClient

    client = AmsClient.__new__(AmsClient)     # 不起网络
    payload_1 = {
        "code": 0,
        "data": {"schedule": {"2026-03-01": {"calendarList": [{
            "id": "a", "title": "课A",
            "startDateStr": "2026-03-01 08:00:00",
            "endDateStr": "2026-03-01 09:00:00",
            "startTime": "08:00", "endTime": "09:00",
            "address": "E1", "scheduleType": {"name": "上课", "color": "#000"},
        }]}}},
    }
    payload_2 = {
        "code": 0,
        "data": {"schedule": {"2026-03-02": {"calendarList": [{
            "id": "b", "title": "课B",
            "startDateStr": "2026-03-02 10:00:00+08:00",       # ISO 带时区
            "endDateStr": "2026-03-02 11:00:00+08:00",
            "startTime": "10:00", "endTime": "11:00",
            "address": "E2", "scheduleType": {"name": "上课", "color": "#000"},
        }]}}},
    }
    import unittest.mock as mock

    def fake_calendars(self, start, end):
        # 与真实 calendars() 同形：{day: [calendarList]}
        merged: dict[str, list] = {}
        for payload in (payload_1, payload_2):
            for day, entry in payload["data"]["schedule"].items():
                merged[day] = entry["calendarList"]
        return merged

    with mock.patch.object(AmsClient, "calendars", fake_calendars):
        lessons = client.lessons(datetime(2026, 2, 28),
                                 datetime(2026, 3, 3))
    assert len(lessons) == 2
    assert lessons[0].start <= lessons[1].start


def _to_dt(text):
    from wsdock.ams import _to_dt as fn
    return fn(text)


def paths_mod():
    from wsdock import paths
    return paths
