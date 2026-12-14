"""日程页：共享时间轴的周视图。

重点验证：同一开始时间的课，在任何一天都落在同一条水平线上。
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from wsdock.models import Lesson, Snapshot


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def page(app, tmp_path, monkeypatch):
    from wsdock import paths, vault
    from wsdock.ui import theme
    from wsdock.ui.pages.courses import AgendaPage
    # 页面会顺带读自建日程；指到临时目录，别让真实数据混进断言
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "root_dir", lambda: tmp_path)
    vault.reset_cache()
    theme.install_qss_hook()
    theme.apply_mode("dark")
    widget = AgendaPage()
    yield widget
    widget.close()
    widget.deleteLater()
    vault.reset_cache()


def test_new_event_button_really_opens_the_dialog(page, monkeypatch):
    """点「＋ 新建日程」必须真的弹出对话框。

    Qt 会把槽函数里的异常直接丢掉，界面上只表现为「点了没反应」——
    1.3.6 就是这样：localize_widget 忘了 import，按钮永远打不开窗口。
    这里把 exec() 换成桩，断言它确实被调用，而不是被异常提前打断。
    """
    from PySide6.QtWidgets import QDialog, QPushButton

    opened = []

    def fake_exec(self):
        opened.append(self)
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", fake_exec)
    buttons = [b for b in page.findChildren(QPushButton) if "新建日程" in b.text()]
    assert buttons, "日程页上找不到「新建日程」按钮"
    buttons[0].click()
    assert len(opened) == 1, "点击后没有打开新建日程对话框"


def _monday() -> datetime:
    now = datetime.now()
    return (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0)


def _other_days() -> tuple[int, int, int]:
    today = datetime.now().weekday()
    return tuple(i for i in range(7) if i != today)[:3]  # type: ignore[return-value]


def _lesson(monday: datetime, day: int, hour: int, minute: int,
            title: str, length: int = 45, location: str = "") -> Lesson:
    start = monday + timedelta(days=day, hours=hour, minutes=minute)
    return Lesson(title=title, start=start,
                  end=start + timedelta(minutes=length),
                  location=location)


def _snapshot() -> Snapshot:
    monday = _monday()
    today = datetime.now().weekday()
    day_a, day_b, day_c = _other_days()
    week = [
        _lesson(monday, day_a, 8, 0, "线性代数", location="E1-203"),
        _lesson(monday, day_b, 14, 0, "写作与沟通", location="H2-110"),
        _lesson(monday, today, 10, 30, "大学物理", location="S3-101"),
        _lesson(monday, today, 8, 0, "体育", location="操场"),
        _lesson(monday, day_c, 19, 0, "读书会"),
    ]
    return Snapshot(lessons_week=week)


def test_week_has_seven_columns_and_headers(page):
    page.apply_snapshot(_snapshot())
    view = page.view
    assert view is not None
    assert len(view.day_labels) == 7
    assert view.day_labels[0][0] == "周一"
    monday = _monday()
    assert view.day_labels[0][1] == "%d/%d" % (monday.month, monday.day)
    assert view.today_index == datetime.now().weekday()


def test_lessons_land_in_their_own_day(page):
    page.apply_snapshot(_snapshot())
    view = page.view
    assert view is not None
    day_a, day_b, day_c = _other_days()
    today = datetime.now().weekday()

    def titles(day: int) -> list[str]:
        return [b.lesson.title for b in
                sorted((b for b in view.blocks if b.day_index == day),
                       key=lambda b: b.start)]

    assert titles(day_a) == ["线性代数"]
    assert titles(day_b) == ["写作与沟通"]
    assert titles(day_c) == ["读书会"]
    assert titles(today) == ["体育", "大学物理"]


def test_same_start_time_aligns_horizontally(page, app):
    """同一时间开始的课，跨天必须在同一条 y 线上。"""
    monday = _monday()
    week = [
        _lesson(monday, 0, 9, 0, "周一课", length=90),
        _lesson(monday, 3, 9, 0, "周四课", length=90),
        _lesson(monday, 6, 9, 0, "周日课", length=90),
        # 另一个时间，确认不会都吸到顶部
        _lesson(monday, 2, 13, 30, "下午课", length=45),
    ]
    page.apply_snapshot(Snapshot(lessons_week=week))
    page.resize(1160, 760)
    page.show()
    app.processEvents()
    view = page.view
    assert view is not None
    view._relayout()

    same = [b for b in view.blocks if b.lesson.title.endswith("课") and
            b.lesson.title not in ("下午课",)]
    ys = {b.geometry().y() for b in same}
    assert len(ys) == 1, [(b.lesson.title, b.geometry().y()) for b in same]
    afternoon = next(b for b in view.blocks if b.lesson.title == "下午课")
    assert afternoon.geometry().y() > same[0].geometry().y()


def test_overlapping_lessons_split_lanes(page, app):
    monday = _monday()
    week = [
        _lesson(monday, 1, 9, 0, "A", length=90),
        _lesson(monday, 1, 9, 30, "B", length=90),
    ]
    page.apply_snapshot(Snapshot(lessons_week=week))
    page.resize(1160, 760)
    page.show()
    app.processEvents()
    view = page.view
    assert view is not None
    view._relayout()
    blocks = sorted(view.blocks, key=lambda b: b.geometry().x())
    assert len(blocks) == 2
    assert blocks[0].geometry().x() != blocks[1].geometry().x()
    assert blocks[0].geometry().width() > 0


def test_empty_days_have_no_placeholder_blocks(page):
    page.apply_snapshot(_snapshot())
    view = page.view
    assert view is not None
    assert len(view.day_labels) == 7
    assert len(view.blocks) == 5
    assert len({b.day_index for b in view.blocks}) == 4


def test_subtitle_counts_week_and_today(page):
    page.apply_snapshot(_snapshot())
    assert page.subtitle.text() == "本周 5 项 · 今天 2 项"


def test_lessons_without_start_are_ignored(page):
    page.apply_snapshot(Snapshot(lessons_week=[
        Lesson(title="待定课程", start=None, end=None),
    ]))
    assert page.view is None
    assert page.subtitle.text() == "本周 0 项 · 今天 0 项"


def test_meta_line_is_location_only(page):
    page.apply_snapshot(_snapshot())
    block = next(b for b in page.view.blocks if b.lesson.title == "线性代数")
    assert block.location_label is not None
    assert block.location_label.text() == "E1-203"
    assert "E1-203" in block.toolTip()


def test_day_columns_are_equal_width(page, app):
    page.apply_snapshot(_snapshot())
    page.resize(1160, 760)
    page.show()
    app.processEvents()
    view = page.view
    assert view is not None
    col_w, xs = view._columns()
    gaps = [xs[i + 1] - xs[i] for i in range(6)]
    assert max(gaps) - min(gaps) <= 1
    assert all(g > 70 for g in gaps)


def test_late_lesson_still_renders(page):
    monday = _monday()
    page.apply_snapshot(Snapshot(lessons_week=[
        _lesson(monday, 0, 21, 30, "晚课", length=60),
    ]))
    assert page.view is not None
    assert [b.lesson.title for b in page.view.blocks] == ["晚课"]
    assert page.view.range_end >= 22 * 60
