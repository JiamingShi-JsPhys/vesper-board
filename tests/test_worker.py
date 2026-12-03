"""Worker 的纯函数部分：公告排序不能因为 aware/naive 混排炸掉整轮刷新。"""

from __future__ import annotations

from datetime import datetime, timezone

from wsdock.models import Notice
from wsdock.worker import notice_sort_key


def _notice(uid: str, posted_at):
    return Notice(uid=uid, title=uid, posted_at=posted_at)


def test_notice_sort_handles_mixed_timezones_and_none():
    aware = _notice("aware", datetime.now(timezone.utc))
    naive = _notice("naive", datetime.now())
    missing = _notice("none", None)

    ordered = sorted([missing, aware, naive], key=notice_sort_key, reverse=True)

    assert ordered[-1] is missing
    assert {n.uid for n in ordered[:2]} == {"aware", "naive"}


def test_collect_merges_canvas_and_ams_in_parallel(monkeypatch):
    """两路采集结果要合并成一个快照，cookie 写回在合并后各做一次（审计 O5）。"""
    from datetime import timedelta

    from wsdock.models import Lesson
    from wsdock.worker import Worker

    worker = Worker.__new__(Worker)          # 不启动 QThread，只测纯逻辑
    worker._last_week = None
    persisted = []

    now = datetime.now().replace(microsecond=0)
    today_lesson = Lesson(title="今天的课", start=now, end=now + timedelta(minutes=45))
    tomorrow_lesson = Lesson(title="明天的课",
                             start=now + timedelta(days=1),
                             end=now + timedelta(days=1, minutes=45))
    canvas_notice = _notice("canvas-1", now)
    ams_notice = _notice("ams-1", now + timedelta(seconds=5))

    monkeypatch.setattr(worker, "_collect_canvas", lambda settings: {
        "assignments": [], "ok": True, "error": "", "user_name": "同学",
        "grades": [], "notices": [canvas_notice], "client": "canvas-client",
    })
    monkeypatch.setattr(worker, "_collect_ams", lambda settings: {
        "week": [today_lesson, tomorrow_lesson], "ok": True, "error": "",
        "notices": [ams_notice], "client": "ams-client",
    })
    monkeypatch.setattr(worker, "_persist_canvas",
                        lambda client: persisted.append(client))
    monkeypatch.setattr(worker, "_persist_ams",
                        lambda client: persisted.append(client))

    settings = type("S", (), {"canvas_url": "", "ams_url": ""})()
    snap = Worker._collect(worker, settings)

    assert snap.canvas_ok and snap.ams_ok
    assert snap.user_name == "同学"
    assert [l.title for l in snap.lessons] == ["今天的课"]
    assert [l.title for l in snap.lessons_tomorrow] == ["明天的课"]
    assert [n.uid for n in snap.notices] == ["ams-1", "canvas-1"]
    assert persisted == ["canvas-client", "ams-client"]
