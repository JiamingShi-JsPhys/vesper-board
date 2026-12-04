"""今天页：三种「空」必须长得不一样。

用户已经登录、AMS 也同步成功，但当天没有课时，以前这里写的是
「课表还没同步」——把「今天没课」说成了「登录出了问题」。
"""

from __future__ import annotations

import os
from datetime import datetime, time, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from wsdock.models import Lesson, Snapshot


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def page(app):
    from wsdock.ui import theme
    from wsdock.ui.shell import TodayPage
    theme.install_qss_hook()
    theme.apply_mode("dark")
    widget = TodayPage()
    yield widget
    widget.close()
    widget.deleteLater()


def _texts(layout) -> list[str]:
    """把一层布局里所有控件的文字摊平，按出现顺序返回。"""
    from PySide6.QtWidgets import QLabel

    out: list[str] = []
    for index in range(layout.count()):
        item = layout.itemAt(index)
        widget = item.widget()
        if widget is not None:
            if isinstance(widget, QLabel):
                out.append(widget.text())
            else:
                # CardRow 这类复合控件：它自己不带 text，文字在里面的标签上
                out.extend(label.text() for label in widget.findChildren(QLabel))
        elif item.layout() is not None:
            out.extend(_texts(item.layout()))
    return out


def _next_monday() -> datetime:
    today = datetime.now().date()
    offset = (7 - today.weekday()) % 7 or 7
    return datetime.combine(today + timedelta(days=offset), time(8, 0))


def test_synced_but_empty_day_says_no_class(page):
    """同步成功、今天确实没课：不能再说「课表还没同步」。"""
    page.apply_snapshot(Snapshot(ams_ok=True))

    texts = _texts(page.lessons_box)
    assert "今天没有课" in texts
    assert "课表还没同步" not in texts


def test_expired_session_reports_the_reason(page):
    page.apply_snapshot(Snapshot(ams_ok=False,
                                 ams_error="AMS 登录已失效（返回的不是 JSON）"))

    assert "AMS 登录已失效，请重新登录" in _texts(page.lessons_box)


def test_missing_login_says_not_connected(page):
    page.apply_snapshot(Snapshot(ams_ok=False, ams_error="尚未登录 AMS"))

    assert "还没有登录 AMS" in _texts(page.lessons_box)


def test_sync_failure_does_not_claim_today_has_no_class(page):
    """没拿到课表时，卡片不能说「今天没有课了」——那是把失败当成事实。"""
    page.apply_snapshot(Snapshot(ams_ok=False, ams_error="尚未登录 AMS"))

    assert page.next_name.text() == "还没有课表"
    assert page.next_name.text() != "今天没有课了"
    # 具体原因只在左边课表栏出现一次，别在两张卡片上各说一遍
    assert "还没有登录 AMS" in _texts(page.lessons_box)


def test_next_lesson_rolls_over_into_next_week(page):
    """今天和明天都没课，下一节要落到下周一，而不是「明天没有安排」。"""
    start = _next_monday()
    page.apply_snapshot(Snapshot(ams_ok=True, lessons_ahead=[
        Lesson(title="高等数学", start=start,
               end=start + timedelta(minutes=90), location="E1-203"),
    ]))

    assert page.next_name.text() == "高等数学"
    assert page.next_time.text() == "08:00"
    assert page.next_meta.text() == "周一 · E1-203"
    assert page.next_meta.text() != "课表里没有明天的安排"


def test_stale_timetable_is_labelled(page):
    """这一轮没拉到、显示的是上一轮的课表时，要说清楚。"""
    start = datetime.now().replace(hour=9, minute=0, second=0, microsecond=0)
    page.apply_snapshot(Snapshot(
        ams_ok=False, ams_error="网络不通：timed out",
        lessons=[Lesson(title="线性代数", start=start,
                        end=start + timedelta(minutes=90))]))

    assert "显示的是上次同步的课表" in _texts(page.lessons_box)
