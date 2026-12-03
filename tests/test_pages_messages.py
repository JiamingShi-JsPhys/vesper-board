"""消息页：未读计数、筛选、已读落盘（加密）、全部标为已读、邮件空状态。

全部离线：邮件按钮只检查存在与文案，不点开（点了会交给系统浏览器）。
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QWidget

from wsdock import paths, vault
from wsdock.models import CourseGrade, Notice, Snapshot

UID_NOTICE = "ams-20261129-001"
UID_NOTICE2 = "ams-20261129-002"
UID_CANVAS = "canvas-20261129-003"
UID_GRADE = "grade:7"


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    instance = QApplication.instance() or QApplication([])
    yield instance


@pytest.fixture()
def data(tmp_path, monkeypatch):
    """把数据目录指到 tmp，并让 vault 为这个目录重新取/生成一把密钥。"""
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path)
    vault.reset_cache()
    yield tmp_path
    vault.reset_cache()


@pytest.fixture()
def page(app, data):
    from wsdock.ui import theme
    from wsdock.ui.pages.messages import MessagesPage

    theme.install_qss_hook()
    theme.apply_mode("dark")
    widget = MessagesPage()
    widget.apply_snapshot(_snapshot())
    yield widget
    widget.deleteLater()
    _flush(app)


def _snapshot() -> Snapshot:
    now = datetime.now().replace(microsecond=0)
    notices = [
        Notice(uid=UID_NOTICE, title="调课通知", posted_at=now, source="ams",
               url="https://ams.example/1"),
        Notice(uid=UID_NOTICE2, title="选课结果公布", posted_at=now - timedelta(hours=1),
               source="ams", url=""),
        Notice(uid=UID_CANVAS, title="实验报告已发布",
               posted_at=now - timedelta(hours=2), source="canvas",
               course="线性代数", url="https://canvas.example/notice/3"),
    ]
    grades = [CourseGrade(course_id=7, name="线性代数", current=91.5)]
    return Snapshot(notices=notices, grades=grades)


def _flush(app) -> None:
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def _click(page, uid: str) -> None:
    QTest.mouseClick(page._rows[uid], Qt.MouseButton.LeftButton)


def _dots(page) -> int:
    return sum(1 for row in page._rows.values()
               if row.findChild(QWidget, "unreadDot") is not None)


# ------------------------------------------------------------ 未读计数
def test_unread_counts_and_tab_labels(page):
    assert page.unread_count("all") == 4
    assert page.unread_count("notice") == 2
    assert page.unread_count("announce") == 1
    assert page.unread_count("grade") == 1
    assert page.unread_count("mail") == 0

    assert page._tabs["all"].text() == "全部 4"
    assert page._tabs["notice"].text() == "通知 2"
    assert page._tabs["announce"].text() == "公告 1"
    assert page._tabs["grade"].text() == "成绩 1"
    assert page._tabs["mail"].text() == "邮件 0"

    assert _dots(page) == 4


def test_order_is_time_desc_with_grades_last(page):
    assert list(page._rows) == [UID_NOTICE, UID_NOTICE2, UID_CANVAS, UID_GRADE]
    grade_texts = [label.text() for label in page._rows[UID_GRADE].findChildren(QLabel)]
    assert "当前 91.5" in grade_texts


def test_grade_shows_current_score_on_the_right(page):
    page._tabs["grade"].click()
    assert [item.note for item in page._visible] == ["当前 91.5"]


def test_grade_without_score_says_so(page):
    snap = _snapshot()
    snap.grades[0].current = None
    page.apply_snapshot(snap)
    page._tabs["grade"].click()
    assert [item.note for item in page._visible] == ["暂无成绩"]


def test_long_grade_title_elides_so_score_stays_visible(page, app):
    """课程名再长也不能把「当前 X」挤出卡片（真实数据里有 100+ 字的课名）。"""
    from wsdock.ui.widgets import ElidedLabel

    snap = _snapshot()
    snap.grades[0].name = "毛泽东思想" * 20
    page.apply_snapshot(snap)
    page.resize(720, 640)
    page.show()
    page._tabs["grade"].click()
    app.processEvents()

    row = page._rows[UID_GRADE]
    assert row.findChild(ElidedLabel) is not None
    note = next(label for label in row.findChildren(QLabel)
                if "当前" in label.text())
    assert note.isVisible()
    assert note.geometry().right() <= row.width()


def test_grade_row_expands_inline_breakdown(page, app):
    from wsdock.models import GradeItem

    snap = _snapshot()
    snap.grades[0].items = [
        GradeItem(name="作业 1", score=90, points=100, graded_at=datetime.now()),
        GradeItem(name="期中", score=93, points=100, graded_at=datetime.now()),
    ]
    page.apply_snapshot(snap)
    page._tabs["grade"].click()
    _click(page, UID_GRADE)
    _flush(app)

    assert page.detail_panel is not None
    texts = [label.text() for label in page.detail_panel.findChildren(QLabel)]
    assert "作业 1" in texts
    assert "期中" in texts
    assert any("90 / 100" in text for text in texts)
    from PySide6.QtWidgets import QScrollArea
    scroll = page.detail_panel.findChild(QScrollArea)
    assert scroll is not None and scroll.maximumHeight() <= 320


# ------------------------------------------------------------ 点开与落盘
def test_click_marks_read_and_persists_encrypted(page, data):
    from PySide6.QtWidgets import QPushButton

    opened: list[str] = []
    page.open_url.connect(opened.append)

    _click(page, UID_NOTICE)

    # 先在面板里给完整内容，不直接跳浏览器
    assert opened == []
    assert page.detail_panel is not None
    labels = [label.text() for label in page.detail_panel.findChildren(QLabel)]
    assert "调课通知" in labels
    buttons = {b.text(): b for b in page.detail_panel.findChildren(QPushButton)}
    assert "在浏览器打开" in buttons
    buttons["在浏览器打开"].click()
    assert opened == ["https://ams.example/1"]

    assert page.unread_count("all") == 3
    assert page.unread_count("notice") == 1
    assert page._tabs["notice"].text() == "通知 1"
    # 重绘后的这一行不再有蓝点
    assert page._rows[UID_NOTICE].findChild(QWidget, "unreadDot") is None

    path = data / "msg_read.json"
    assert path.exists()
    assert vault.read_json("msg:read", path, []) == [UID_NOTICE]

    blob = path.read_bytes()
    assert blob.startswith(vault.MAGIC)          # 是密文，不是明文 JSON
    assert UID_NOTICE.encode() not in blob       # 只存 uid，也没有标题
    assert "调课通知".encode() not in blob


def test_storage_failure_falls_back_to_memory(app, monkeypatch):
    from wsdock.ui.pages.messages import MessagesPage

    def broken():
        raise OSError("数据目录不可用")

    monkeypatch.setattr(paths, "data_dir", broken)
    widget = MessagesPage()
    widget.apply_snapshot(_snapshot())
    workspace = widget._rows[UID_NOTICE]
    workspace.clicked.emit()                     # 落盘失败也不能崩
    assert widget.unread_count("all") == 3
    assert widget._rows[UID_NOTICE].findChild(QWidget, "unreadDot") is None
    widget.deleteLater()
    _flush(app)


def test_read_state_survives_reopen(app, data):
    from wsdock.ui.pages.messages import MessagesPage

    first = MessagesPage()
    first.apply_snapshot(_snapshot())
    first._rows[UID_CANVAS].clicked.emit()
    first.deleteLater()
    _flush(app)

    second = MessagesPage()
    second.apply_snapshot(_snapshot())
    assert second.unread_count("all") == 3
    assert second.unread_count("announce") == 0
    assert second._rows[UID_CANVAS].findChild(QWidget, "unreadDot") is None
    second.deleteLater()
    _flush(app)


# ------------------------------------------------------------ 筛选
def test_notice_tab_shows_only_notices(page):
    page._tabs["notice"].click()
    assert [item.title for item in page._visible] == ["调课通知", "选课结果公布"]
    assert set(page._rows) == {UID_NOTICE, UID_NOTICE2}
    assert page._tabs["notice"].isChecked()


def test_announce_and_grade_tabs(page):
    page._tabs["announce"].click()
    assert set(page._rows) == {UID_CANVAS}

    page._tabs["grade"].click()
    assert set(page._rows) == {UID_GRADE}

    page._tabs["all"].click()
    assert set(page._rows) == {UID_NOTICE, UID_NOTICE2, UID_CANVAS, UID_GRADE}


# ------------------------------------------------------------ 全部已读
def test_mark_all_read_zeroes_counts_and_persists(page, data, app):
    page._mark_all_button.click()
    _flush(app)

    for key in ("all", "notice", "announce", "grade", "mail"):
        assert page.unread_count(key) == 0
    assert page._tabs["all"].text() == "全部 0"
    assert _dots(page) == 0

    stored = vault.read_json("msg:read", data / "msg_read.json", [])
    assert set(stored) == {UID_NOTICE, UID_NOTICE2, UID_CANVAS, UID_GRADE}


# ------------------------------------------------------------ 邮件
def test_mail_tab_shows_empty_state_and_button(page):
    page._tabs["mail"].click()
    assert page._rows == {}
    assert page._mail_button is not None
    assert page._mail_button.text() == "打开网页版邮箱"
    labels = [label.text() for label in page.findChildren(QLabel)]
    assert "邮箱在网页版打开" in labels


# ------------------------------------------------------------ 空数据
def test_empty_snapshot_shows_empty_state(page, app):
    page.apply_snapshot(Snapshot())
    _flush(app)
    assert page._rows == {}
    assert page.unread_count("all") == 0
    labels = [label.text() for label in page.findChildren(QLabel)]
    assert "这一类还没有内容" in labels


def test_unread_changed_emits_after_reading(page, app):
    seen = []
    page.unread_changed.connect(seen.append)
    page._rows[UID_NOTICE].clicked.emit()
    app.processEvents()
    assert seen
    assert seen[-1] == page.unread_count("all")
