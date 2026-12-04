"""用户自建日程。

课程来自 AMS，日程是用户自己加的。两者画在同一张周视图里，但日程只存在
本地（加密 JSON），不随 Canvas/AMS 的刷新丢失，也不需要联网。
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta

from . import paths, vault

log = logging.getLogger("wsdock.events")

MAX_EVENTS = 2000
MAX_TITLE = 80
MAX_NOTE = 500

_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_STORE = "events"

# 最近一次读取失败的原因。非空时拒绝写回：读不出来不等于没有日程，
# 拿空列表覆盖会把用户数据整份抹掉。
_UNREADABLE = ""


@dataclass
class Event:
    id: str
    title: str
    day: str          # YYYY-MM-DD
    start: str        # HH:MM
    end: str          # HH:MM
    location: str = ""
    note: str = ""

    def start_at(self) -> datetime:
        return datetime.combine(date.fromisoformat(self.day),
                                time.fromisoformat(self.start))

    def end_at(self) -> datetime:
        return datetime.combine(date.fromisoformat(self.day),
                                time.fromisoformat(self.end))


def parse_day(text) -> date | None:
    try:
        return date.fromisoformat(str(text or "").strip())
    except ValueError:
        return None


def parse_time(text) -> time | None:
    match = _TIME_RE.match(str(text or "").strip())
    if match is None:
        return None
    return time(int(match.group(1)), int(match.group(2)))


def _clean(raw) -> Event | None:
    """把磁盘上的一条记录收敛成 Event；坏记录直接丢掉，不让整页崩掉。"""
    if not isinstance(raw, dict):
        return None
    day = parse_day(raw.get("day"))
    start = parse_time(raw.get("start"))
    end = parse_time(raw.get("end"))
    title = str(raw.get("title") or "").strip()[:MAX_TITLE]
    if day is None or start is None or end is None or not title:
        return None
    if end <= start:
        # 补齐一小时；23:30 这种会跨过午夜，`+60min` 的日期进位被 .time() 丢掉，
        # 结果还是 end <= start。退到 23:59，实在补不出合法区间就整条丢掉。
        end = (datetime.combine(day, start) + timedelta(minutes=60)).time()
        if end <= start:
            end = time(23, 59)
            if end <= start:
                return None
    return Event(
        id=str(raw.get("id") or uuid.uuid4().hex[:12]),
        title=title,
        day=day.isoformat(),
        start=start.strftime("%H:%M"),
        end=end.strftime("%H:%M"),
        location=str(raw.get("location") or "").strip()[:80],
        note=str(raw.get("note") or "").strip()[:MAX_NOTE],
    )


def _read() -> dict | None:
    """读原始结构；读不出来返回 None，并把原因记在 `_UNREADABLE` 里。"""
    global _UNREADABLE
    _UNREADABLE = ""
    path = paths.events_file()
    data = vault.read_bytes(_STORE, path)
    if data is None:
        if path.exists():
            _UNREADABLE = "日程文件读不出来"
        return None
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        _UNREADABLE = "日程文件内容已损坏"
        return None
    if not isinstance(value, dict):
        _UNREADABLE = "日程文件结构不对"
        return None
    return value


def load_events() -> list[Event]:
    raw = _read()
    items = raw.get("events") if raw is not None else None
    if not isinstance(items, list):
        return []
    out = []
    for item in items:
        event = _clean(item)
        if event is not None:
            out.append(event)
    if len(out) > MAX_EVENTS:
        # 超出上限的部分不静默切掉：下一次保存会把它们永久删掉。
        log.warning("日程超出上限（%d 条），本次只显示前 %d 条", len(out), MAX_EVENTS)
        out = out[:MAX_EVENTS]
    return out


def read_error() -> str:
    """最近一次读取失败的原因；空串表示读到了（或本来就没有文件）。

    页面拿它区分「真的没有日程」和「读不出来」——这两种情况在界面上长得
    一样的话，用户会以为是日程丢了。
    """
    return _UNREADABLE


def save_events(events: list[Event]) -> None:
    if _UNREADABLE:
        raise OSError("%s，为免覆盖原有日程，这次没有写入" % _UNREADABLE)
    if len(events) > MAX_EVENTS:
        raise ValueError("日程数量已达上限（%d 条）" % MAX_EVENTS)
    payload = {"events": [asdict(event) for event in events]}
    vault.write_json(_STORE, paths.events_file(), payload)


def add_event(title: str, day, start, end, location: str = "",
              note: str = "") -> Event:
    """新建一条日程。参数不合法时抛 ValueError，由调用方转成提示。"""
    title = str(title or "").strip()[:MAX_TITLE]
    if not title:
        raise ValueError("标题不能为空")
    day_value = day if isinstance(day, date) else parse_day(day)
    if day_value is None:
        raise ValueError("日期不合法")
    start_value = start if isinstance(start, time) else parse_time(start)
    end_value = end if isinstance(end, time) else parse_time(end)
    if start_value is None or end_value is None:
        raise ValueError("时间不合法")
    if end_value <= start_value:
        raise ValueError("结束时间要晚于开始时间")
    event = Event(
        id=uuid.uuid4().hex[:12],
        title=title,
        day=day_value.isoformat(),
        start=start_value.strftime("%H:%M"),
        end=end_value.strftime("%H:%M"),
        location=str(location or "").strip()[:80],
        note=str(note or "").strip()[:MAX_NOTE],
    )
    events = load_events()
    if len(events) >= MAX_EVENTS:
        # 到上限就明说。默默 append 再被 save 切掉，用户会以为存成功了。
        raise ValueError("日程数量已达上限（%d 条），先删几条再加" % MAX_EVENTS)
    events.append(event)
    save_events(events)
    return event


def remove_event(event_id: str) -> bool:
    events = load_events()
    kept = [event for event in events if event.id != str(event_id)]
    if len(kept) == len(events):
        return False
    save_events(kept)
    return True
