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


# --------------------------------------------------------- AMS 静默续期
class _FakeWorker:
    """只带 _collect_ams 用到的三个属性：日志、失效信号、上一份课表。"""

    def __init__(self) -> None:
        self.logs: list[str] = []
        self.expired: list[str] = []
        self._last_week = None
        self.log = type("E", (), {"emit": lambda _s, m: self.logs.append(m)})()
        self.auth_expired = type("E", (), {"emit": lambda _s, m: self.expired.append(m)})()


_SETTINGS = type("S", (), {"ams_url": "https://ams.westlake.edu.cn"})()


def _patch_ams(monkeypatch, *, weeks, renew_result, saved, stored=None):
    """AmsClient 按 weeks 序列依次抛错/返回；renew_ams 返回固定结果。

    ``stored`` 是盘上的旧会话，默认 ``{"SESSION": "old"}``；传 ``{}``
    模拟「什么都没存」，用来走「启动即续期」那条分支。
    """
    from wsdock import worker as worker_mod

    seq = list(weeks)
    on_disk = {"SESSION": "old"} if stored is None else stored

    class _Client:
        def __init__(self, base, cookies=None):
            self.cookies = cookies

        def week(self):
            item = seq.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        def notices(self):
            return []

    monkeypatch.setattr(worker_mod, "AmsClient", _Client)
    monkeypatch.setattr(worker_mod.session_store, "load_ams_cookies",
                        lambda: dict(on_disk))
    monkeypatch.setattr(worker_mod.session_store, "save_ams_cookies", saved.append)
    monkeypatch.setattr(worker_mod.sso, "renew_ams", lambda *a, **k: renew_result)


def test_collect_ams_renews_and_clears_stale_error(monkeypatch):
    """换票成功后重试拿到的课表要算成功——不能把上一轮的「登录已失效」留在结果里。

    这个坑在接入静默续期之前就存在：任何「首轮失败、次轮成功」的重试都会被
    误报成失败，界面上就是「明明有课表却提示登录失效」。
    """
    from wsdock import worker as worker_mod
    from wsdock.ams import AmsError

    saved: list[dict] = []
    _patch_ams(monkeypatch,
               weeks=[AmsError("登录已失效（返回的不是 JSON）"), "WEEK"],
               renew_result={"SESSION": "new"},
               saved=saved)

    fake = _FakeWorker()
    result = worker_mod.Worker._collect_ams(fake, _SETTINGS)

    assert result["ok"] is True
    assert result["error"] == ""
    assert result["week"] == "WEEK"
    assert saved == [{"SESSION": "new"}]
    assert fake.expired == []
    assert any("自动续期" in m for m in fake.logs)


def test_collect_ams_renews_when_nothing_saved(monkeypatch):
    """盘上没有 AMS 会话时先换票，别一上来就让用户去登录。"""
    from wsdock import worker as worker_mod

    saved: list[dict] = []
    _patch_ams(monkeypatch, weeks=["WEEK"], renew_result={"SESSION": "new"},
               saved=saved, stored={})

    fake = _FakeWorker()
    result = worker_mod.Worker._collect_ams(fake, _SETTINGS)

    assert result["ok"] is True and result["week"] == "WEEK"
    assert saved == [{"SESSION": "new"}]


def test_collect_ams_signals_relogin_only_after_renew_fails(monkeypatch):
    from wsdock import worker as worker_mod
    from wsdock.ams import AmsError

    saved: list[dict] = []
    _patch_ams(monkeypatch,
               weeks=[AmsError("登录已失效（返回的不是 JSON）")],
               renew_result={},                 # IAM 也过期了，换不到票
               saved=saved)

    fake = _FakeWorker()
    result = worker_mod.Worker._collect_ams(fake, _SETTINGS)

    assert fake.expired == ["ams"]
    assert saved == []                          # 没换到就别往盘上写
    assert result["ok"] is False
