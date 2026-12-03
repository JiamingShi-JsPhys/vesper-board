"""作业页：分组归属、已交不可点、点击未交条目把详情交给宿主。"""

from __future__ import annotations

import os
from datetime import datetime, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QTextBrowser

from wsdock.ui.widgets import ElidedLabel
from wsdock.models import Assignment, Snapshot


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    yield instance


@pytest.fixture()
def page(app):
    from wsdock.ui import theme
    from wsdock.ui.pages.assignments import AssignmentsPage
    theme.install_qss_hook()
    theme.apply_mode("dark")
    widget = AssignmentsPage()
    yield widget
    widget.close()
    widget.deleteLater()


def _at(day_offset: int, hour: int = 12) -> datetime:
    base = datetime.now().replace(hour=hour, minute=0, second=0, microsecond=0)
    return base + timedelta(days=day_offset)


def _assignment(aid: int, title: str, due_at: datetime | None,
                submitted: bool = False) -> Assignment:
    return Assignment(
        id=aid, course_id=aid, course_name="课程 %d" % aid, title=title,
        due_at=due_at, html_url="https://canvas.example/%d" % aid,
        submitted=submitted, graded=False,
        submission_types=["online_upload"])


def _snapshot() -> Snapshot:
    now = datetime.now()
    # 今天：23:59 一定仍属于今天，哪怕测试跑在深夜
    today_due = now.replace(hour=23, minute=59, second=0, microsecond=0)
    assignments = [
        _assignment(1, "今天截止", today_due),
        _assignment(2, "明天截止", _at(1)),
        _assignment(3, "三天后截止", _at(3)),
        _assignment(4, "十天后截止", _at(10)),
        _assignment(5, "已经交掉", _at(-2), submitted=True),
        # 不需要提交的提醒：不进任何一组
        Assignment(id=6, course_id=6, course_name="课程 6", title="只是提醒",
                   due_at=_at(1), html_url="https://canvas.example/6",
                   submitted=False, graded=False, submission_types=["none"]),
    ]
    return Snapshot(assignments=assignments, user_name="李同学")


def _section_texts(page) -> list[str]:
    values = [label.text() for label in page.findChildren(QLabel)]
    values += [label.text() for label in page.findChildren(ElidedLabel)]
    values += [browser.toPlainText() for browser in page.findChildren(QTextBrowser)]
    return values


def test_groups_split_by_due_date(page):
    page.apply_snapshot(_snapshot())

    assert [name for name, _bucket in page.groups] == [
        "今天", "明天", "7 天内", "更晚", "已交"]
    titles = {name: [a.title for a in bucket] for name, bucket in page.groups}
    assert titles["今天"] == ["今天截止"]
    assert titles["明天"] == ["明天截止"]
    assert titles["7 天内"] == ["三天后截止"]
    assert titles["更晚"] == ["十天后截止"]
    assert titles["已交"] == ["已经交掉"]

    # 渲染顺序与分组一致，提醒作业一条都不出现
    assert [a.title for a, _card in page.rows] == [
        "今天截止", "明天截止", "三天后截止", "十天后截止", "已经交掉"]

    texts = _section_texts(page)
    for name in ("今天", "明天", "7 天内", "更晚", "已交"):
        assert name in texts
    assert texts.count("1 项") == 5


def test_subtitle_counts_pending_only(page):
    page.apply_snapshot(_snapshot())
    # 6 条里 4 条待交；最近一条今天到期 → 0 天
    assert page.subtitle.text() == "待交 4 项 · 最近 0 天"


def test_submitted_card_is_not_clickable(page):
    page.apply_snapshot(_snapshot())
    _assignment_obj, card = next(
        (a, row) for a, row in page.rows if a.title == "已经交掉")
    assert card.testAttribute(Qt.WidgetAttribute.WA_Hover) is False

    seen: list[Assignment] = []
    page.detail_requested.connect(seen.append)
    QTest.mouseClick(card, Qt.MouseButton.LeftButton)
    assert seen == []


def test_pending_click_emits_detail_once(page):
    page.apply_snapshot(_snapshot())
    assignment, card = next(
        (a, row) for a, row in page.rows if a.title == "明天截止")

    seen: list[Assignment] = []
    page.detail_requested.connect(seen.append)
    QTest.mouseClick(card, Qt.MouseButton.LeftButton)

    assert len(seen) == 1
    assert seen[0].title == "明天截止"
    assert seen[0] is assignment


def test_empty_snapshot_shows_empty_state(page):
    page.apply_snapshot(Snapshot(assignments=[
        Assignment(id=9, course_id=9, course_name="课程 9", title="只是提醒",
                   due_at=_at(1), html_url="", submitted=False, graded=False,
                   submission_types=["none"]),
    ]))

    assert page.rows == []
    assert page.subtitle.text() == "待交 0 项"
    texts = _section_texts(page)
    assert "没有待交作业" in texts


# --------------------------------------------------------- 面板内展开详情
def _detail_for(assignment: Assignment):
    from wsdock.models import AssignmentDetail, Attachment
    return AssignmentDetail(
        assignment=assignment,
        description="写清楚误差来源。",
        attachments=[Attachment(id=1, name="数据表.xlsx", size=2048,
                                url="https://canvas.example/f1")])


def _row_for(page, title: str):
    return next((a, card) for a, card in page.rows if a.title == title)


def test_clicking_card_expands_inline_panel(page):
    page.apply_snapshot(_snapshot())
    assignment, card = _row_for(page, "明天截止")

    seen: list[Assignment] = []
    page.detail_requested.connect(seen.append)
    QTest.mouseClick(card, Qt.MouseButton.LeftButton)

    assert seen == [assignment]
    assert page.detail_panel is not None
    assert page.isAncestorOf(page.detail_panel)
    # 不能是独立窗口
    assert page.detail_panel.window() is page.window()
    assert not isinstance(page.detail_panel, QDialog)


def test_collapse_button_clears_selection(page):
    page.apply_snapshot(_snapshot())
    assignment, card = _row_for(page, "明天截止")
    QTest.mouseClick(card, Qt.MouseButton.LeftButton)
    page.show_detail(_detail_for(assignment))
    assert page.detail_panel is not None

    page.detail_panel.collapse_btn.click()
    assert page.detail_panel is None
    assert page.expanded_id is None


def test_show_detail_fills_the_same_inline_panel(page):
    page.apply_snapshot(_snapshot())
    assignment, card = _row_for(page, "明天截止")
    QTest.mouseClick(card, Qt.MouseButton.LeftButton)

    page.show_detail(_detail_for(assignment))

    assert page.detail_panel is not None
    assert page.detail_panel.detail is not None
    assert page.detail_panel.detail.assignment.id == assignment.id
    texts = _section_texts(page.detail_panel)
    assert any("写清楚误差来源" in text for text in texts)
    assert any("数据表.xlsx" in text for text in texts)


def test_clicking_another_card_moves_expansion(page):
    page.apply_snapshot(_snapshot())
    first, first_card = _row_for(page, "明天截止")
    second, second_card = _row_for(page, "三天后截止")

    QTest.mouseClick(first_card, Qt.MouseButton.LeftButton)
    page.show_detail(_detail_for(first))
    first_panel = page.detail_panel

    QTest.mouseClick(second_card, Qt.MouseButton.LeftButton)
    assert page.expanded_id == second.id
    assert page.detail_panel is not None
    assert page.detail_panel is not first_panel
    assert not first_panel.isVisible()


def test_snapshot_refresh_keeps_expanded_detail(page):
    page.apply_snapshot(_snapshot())
    assignment, card = _row_for(page, "明天截止")
    QTest.mouseClick(card, Qt.MouseButton.LeftButton)
    page.show_detail(_detail_for(assignment))

    page.apply_snapshot(_snapshot())

    assert page.expanded_id == assignment.id
    assert page.detail_panel is not None
    assert page.detail_panel.detail is not None
    assert page.detail_panel.detail.assignment.id == assignment.id


def test_snapshot_refresh_keeps_selected_files(page, tmp_path):
    page.apply_snapshot(_snapshot())
    assignment, card = _row_for(page, "明天截止")
    QTest.mouseClick(card, Qt.MouseButton.LeftButton)
    page.show_detail(_detail_for(assignment))

    file_path = tmp_path / "draft.pdf"
    file_path.write_bytes(b"%PDF-1.4 test")
    page.detail_panel.add_files([str(file_path)])

    page.apply_snapshot(_snapshot())

    assert page.detail_panel is not None
    assert page.detail_panel.selected_files() == [str(file_path)]


def test_submit_and_archive_signals_come_from_inline_panel(page, tmp_path):
    page.apply_snapshot(_snapshot())
    assignment, card = _row_for(page, "明天截止")
    QTest.mouseClick(card, Qt.MouseButton.LeftButton)
    page.show_detail(_detail_for(assignment))

    file_path = tmp_path / "report.pdf"
    file_path.write_bytes(b"%PDF-1.4 test")
    submitted: list[tuple] = []
    archived: list[Assignment] = []
    page.submit_requested.connect(lambda a, files: submitted.append((a, files)))
    page.archive_requested.connect(archived.append)

    panel = page.detail_panel
    panel.add_files([str(file_path)])
    panel.submit_btn.click()
    assert submitted and submitted[0][0].id == assignment.id
    assert submitted[0][1] == [str(file_path)]

    panel.archive_btn.click()
    assert [a.id for a in archived] == [assignment.id]
    assert page.detail_panel is None


def test_expanded_panel_is_not_a_dialog(page):
    page.apply_snapshot(_snapshot())
    _assignment_obj, card = _row_for(page, "明天截止")
    QTest.mouseClick(card, Qt.MouseButton.LeftButton)

    dialogs = [w for w in page.findChildren(QDialog) if w.isVisible()]
    assert dialogs == []


def test_master_detail_split_keeps_actions_out_of_the_scroll(page):
    page.apply_snapshot(_snapshot())
    assignment, card = _row_for(page, "明天截止")
    QTest.mouseClick(card, Qt.MouseButton.LeftButton)
    page.show_detail(_detail_for(assignment))

    panel = page.detail_panel
    assert page.splitter.count() == 2
    assert panel is not None and panel.parent() is page.detail_host
    # 提交按钮固定在底部操作条，不跟正文一起滚走
    assert panel.body_scroll.isAncestorOf(panel.submit_btn) is False
    # 正文区域在可滚动容器里
    assert panel.body_scroll.isAncestorOf(panel.title_label) is False
