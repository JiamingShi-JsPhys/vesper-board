"""今天页在小屏幕上不能被长标题撑出横向滚动。

两列布局（AMS 课表 | Canvas 待交）的卡片行用的是普通 QLabel 时，
一个长课名/作业名就会把页面的最小宽度顶到视口之外——底部出现横向
滚动条。所有数据行一律用省略号收窄（convert 页 CardRow 的既有模式）。
"""

from __future__ import annotations

import os
from datetime import datetime, time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from wsdock.models import Assignment, Lesson, Snapshot

_LONG = "西湖大学本科生科研训练总结报告 Westlake University Undergraduate " \
        "Research Training III Scientific Research Training"


def _assignment(idx: int) -> Assignment:
    return Assignment(id=idx, course_id=idx, course_name=_LONG + str(idx),
                      title=_LONG + str(idx), due_at=None, html_url="",
                      submitted=False, graded=False, submission_types=["online"])


def _lesson(title: str) -> Lesson:
    start = datetime.combine(datetime.now().date(), time(8, 0))
    return Lesson(title=title, start=start, end=start, location="E1-207",
                  teacher="Teacher", raw={})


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


def test_long_titles_do_not_widen_page_minimum(page):
    """长课名 + 长作业名：页面最小宽度必须留在小屏视口以内。

    主窗口最小 940×620，侧栏 252 + 边距之后内容视口约 660；
    布局最小宽度一旦超过它，横向滚动条就出来了。
    """
    snap = Snapshot(
        lessons=[_lesson(_LONG) for _ in range(3)],
        assignments=[_assignment(i) for i in range(5)],
        ams_ok=True)
    page.apply_snapshot(snap)
    page.resize(660, 700)
    page.show()

    minimum = page.content.minimumSizeHint().width()
    assert minimum <= 680, minimum


def test_next_card_labels_elide_long_course_name(page):
    """「下一节」卡里的课名也走省略号，不参与撑宽。"""
    from wsdock.ui.widgets import ElidedLabel

    assert isinstance(page.next_name, ElidedLabel)
    assert isinstance(page.next_meta, ElidedLabel)

    page.next_name.setText(_LONG)               # 文本还在，画的时候才截断
    assert page.next_name.text() == _LONG
    assert page.next_name.minimumSizeHint().width() <= 40   # 不再贡献宽度
