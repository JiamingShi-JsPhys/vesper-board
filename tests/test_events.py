"""自建日程：加密落盘、输入校验、坏记录不拖垮页面。"""

from __future__ import annotations

from datetime import date, datetime, time

import pytest

from wsdock import events, paths, vault


@pytest.fixture()
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "root_dir", lambda: tmp_path)
    vault.reset_cache()
    yield tmp_path
    vault.reset_cache()


def test_add_and_load_roundtrip(data):
    day = datetime.now().date()
    event = events.add_event("开组会", day, time(14, 0), time(15, 30), "E3-201")
    assert len(event.id) == 12

    loaded = events.load_events()
    assert [(e.title, e.start, e.end, e.location) for e in loaded] == [
        ("开组会", "14:00", "15:30", "E3-201")]
    assert loaded[0].start_at() == datetime.combine(day, time(14, 0))
    assert loaded[0].end_at() == datetime.combine(day, time(15, 30))


def test_file_is_encrypted(data):
    events.add_event("看牙医", date(2026, 5, 4), "09:00", "10:00")
    blob = paths.events_file().read_bytes()
    assert blob[:4] == b"VBX1"
    assert "看牙医".encode("utf-8") not in blob


def test_rejects_bad_input(data):
    day = date(2026, 5, 4)
    with pytest.raises(ValueError):
        events.add_event("   ", day, "09:00", "10:00")
    with pytest.raises(ValueError):
        events.add_event("x", "2026-13-40", "09:00", "10:00")
    with pytest.raises(ValueError):
        events.add_event("x", day, "25:00", "26:00")
    with pytest.raises(ValueError):
        events.add_event("x", day, "10:00", "10:00")
    assert events.load_events() == []


def test_title_and_note_are_truncated(data):
    event = events.add_event("长" * 200, "2026-05-04", "09:00", "10:00",
                             note="注" * 900)
    assert len(event.title) == events.MAX_TITLE
    assert len(event.note) == events.MAX_NOTE


def test_remove(data):
    first = events.add_event("A", "2026-05-04", "09:00", "10:00")
    events.add_event("B", "2026-05-05", "09:00", "10:00")
    assert events.remove_event(first.id) is True
    assert [e.title for e in events.load_events()] == ["B"]
    assert events.remove_event("nope") is False


def test_broken_records_are_dropped(data):
    vault.write_json("events", paths.events_file(), {"events": [
        {"title": "坏日期", "day": "2026-02-30", "start": "09:00", "end": "10:00"},
        {"title": "", "day": "2026-05-04", "start": "09:00", "end": "10:00"},
        "not-a-dict",
        {"title": "存活", "day": "2026-05-04", "start": "09:00", "end": "08:00"},
    ]})
    loaded = events.load_events()
    assert len(loaded) == 1
    # end <= start 的记录不整条丢掉，按 60 分钟补齐
    assert (loaded[0].title, loaded[0].end) == ("存活", "10:00")


def test_late_event_does_not_get_an_end_before_start(data):
    """23:30 补一小时会跨过午夜；不能补出 00:30 这种 end < start 的记录。"""
    vault.write_json("events", paths.events_file(), {"events": [
        {"title": "夜聊", "day": "2026-05-04", "start": "23:30", "end": "23:00"},
        {"title": "压线", "day": "2026-05-05", "start": "23:59", "end": "23:59"},
    ]})
    loaded = events.load_events()
    assert len(loaded) == 1
    assert loaded[0].end_at() > loaded[0].start_at()
    assert loaded[0].end == "23:59"


def test_unreadable_file_falls_back_to_empty(data):
    paths.events_file().parent.mkdir(parents=True, exist_ok=True)
    paths.events_file().write_bytes(b"not-a-vault-blob")

    assert events.load_events() == []
    assert events.read_error()           # 页面要能区分「坏了」和「没有」

    # 读不出来就不许写回：否则一次 add 就把整份日程覆盖成一条
    with pytest.raises(OSError):
        events.add_event("新日程", "2026-05-04", "09:00", "10:00")
    assert paths.events_file().read_bytes() == b"not-a-vault-blob"


def test_capacity_is_reported_not_swallowed(data, monkeypatch):
    monkeypatch.setattr(events, "MAX_EVENTS", 2)
    events.add_event("A", "2026-05-04", "09:00", "10:00")
    events.add_event("B", "2026-05-05", "09:00", "10:00")
    with pytest.raises(ValueError):
        events.add_event("C", "2026-05-06", "09:00", "10:00")
    # 上限内两条都还在，没有被静默切掉
    assert [e.title for e in events.load_events()] == ["A", "B"]
