"""全局英文守卫：整窗 + 按需界面现场生成后，界面上不允许残留中文。

漏翻的老窝点不是「没词条」，而是**扫描追不上创建**：详情面板、消息
展开区、事件对话框都是点开才建的，全局 localize 扫描不会再来第二遍。
这里用纯 ASCII 假数据把所有界面都逼出来（数据不含汉字，抓到的中文
必是界面文案），一处处收进同一张网。
"""

from __future__ import annotations

import os
import re
from datetime import datetime, time, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

CJK = re.compile(r"[\u4e00-\u9fff]")


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture()
def en_shell(app, monkeypatch):
    """英文模式 + 隔离用户数据（事件库/归档读真实目录会混进用户内容）。"""
    from wsdock import i18n, session as session_store
    from wsdock.settings import Settings
    from wsdock.ui import theme
    from wsdock.ui.pages import courses as courses_mod
    from wsdock.ui.shell import Shell

    i18n.set_language("en")
    theme.install_qss_hook()
    theme.apply_mode("dark")

    class _FakeEvents:
        def load_events(self):
            return []

        def read_error(self):
            return ""

        def add_event(self, *a, **k):
            return None

        def delete_event(self, *a, **k):
            return None

    monkeypatch.setattr(courses_mod, "events_store", _FakeEvents())
    import wsdock.archive as archive_mod
    monkeypatch.setattr(archive_mod, "entries", lambda *a, **k: [])
    monkeypatch.setattr(session_store, "has_any_canvas_auth", lambda: True)
    monkeypatch.setattr(session_store, "has_ams_session", lambda: True)

    shell = Shell(settings=Settings())
    try:
        yield shell
    finally:
        shell.deleteLater()
        i18n.set_language("zh")
        theme.apply_mode("dark")


def _ascii_snapshot():
    from wsdock.models import Assignment, Lesson, Notice, Snapshot

    now = datetime.combine(datetime.now().date(), time(9, 0))
    lesson = Lesson(title="Classical Mechanics", start=now,
                    end=now + timedelta(hours=1), location="E13-211",
                    teacher="Smith", raw={})
    assignment = Assignment(id=1, course_id=1,
                            course_name="Probability and Statistics",
                            title="Assignment 12", due_at=now + timedelta(days=2),
                            html_url="", submitted=False, graded=False,
                            submission_types=["online_upload"])
    notice = Notice(uid="n1", title="Quiz this week", source="canvas",
                    posted_at=now, body="Closed book quiz", url="")
    return Snapshot(lessons=[lesson], lessons_week=[lesson],
                    assignments=[assignment], notices=[notice],
                    ams_ok=True, canvas_ok=True)


def _collect_cjk(root) -> list[str]:
    """一层控件树里所有含汉字的界面文案（文字/占位/悬停/窗口标题/下拉项）。"""
    from PySide6.QtWidgets import (QAbstractButton, QComboBox, QLabel,
                                   QLineEdit, QWidget)

    from wsdock.ui.widgets import ElidedLabel

    out: list[str] = []
    for widget in [root] + list(root.findChildren(QWidget)):
        try:
            if widget.isWindow() and widget.windowTitle() and CJK.search(
                    widget.windowTitle()):
                out.append("title: " + widget.windowTitle())
            if isinstance(widget, (QLabel, QAbstractButton, ElidedLabel)):
                text = widget.text()
                if text and CJK.search(text):
                    out.append("text: " + text[:60])
            if isinstance(widget, QLineEdit) and widget.placeholderText() \
                    and CJK.search(widget.placeholderText()):
                out.append("placeholder: " + widget.placeholderText())
            tip = widget.toolTip()
            if tip and CJK.search(tip):
                out.append("tooltip: " + tip[:60])
            if isinstance(widget, QComboBox):
                for index in range(widget.count()):
                    item = widget.itemText(index)
                    if item and CJK.search(item):
                        out.append("combo: " + item[:60])
        except RuntimeError:      # deleteLater 过的控件
            continue
    return out


def test_no_chinese_left_in_english_ui(en_shell, app):
    from wsdock.models import AssignmentDetail

    shell = en_shell
    shell.apply_snapshot(_ascii_snapshot())
    shell.resize(1160, 760)
    shell.show()
    app.processEvents()

    # 点开才建的界面，一个都不能漏：
    # ① 作业详情面板（先选中再喂详情，show_detail 会校验选中）
    shell.assignments._selected_id = 1
    shell.assignments.show_detail(AssignmentDetail(
        assignment=shell._snapshot.assignments[0],
        description="Read chapter 3 and answer."))
    # ② 消息展开区
    if shell.messages._visible:
        shell.messages._activate(shell.messages._visible[0])
    # ③ 设置页账号区（refresh 用 zh()/t() 动态重设文字）
    shell.settings_page.refresh()
    # ④ 首次引导（Coach 的步骤文案）
    shell._show_app_tour(force=True)
    # ⑤ 日程事件对话框
    from datetime import date as date_cls

    from wsdock.ui.pages.courses import _EventDialog
    dialog = _EventDialog(shell, date_cls.today())
    dialog.show()
    app.processEvents()

    misses = _collect_cjk(shell) + _collect_cjk(dialog)
    assert misses == [], "英文界面残留中文：\n" + "\n".join(misses)

    shell._close_app_tour()
    dialog.deleteLater()


def test_collector_catches_chinese(en_shell):
    """正向对照：收集器必须真的能抓到中文，别让它空转成永远绿。"""
    from PySide6.QtWidgets import QLabel

    probe = QLabel("测试")
    probe.setParent(en_shell)
    try:
        misses = _collect_cjk(probe)
        assert any("测试" in m for m in misses)
    finally:
        probe.setParent(None)
        probe.deleteLater()


def test_dynamic_button_text_translates(en_shell):
    """详情面板的提交按钮随文件数重设文字：动态路径也要出英文。"""
    from wsdock.models import AssignmentDetail

    shell = en_shell
    shell.apply_snapshot(_ascii_snapshot())
    shell.assignments._selected_id = 1
    shell.assignments.show_detail(AssignmentDetail(
        assignment=shell._snapshot.assignments[0],
        description="Read chapter 3 and answer."))

    panel = shell.assignments.detail_panel
    panel.add_files([])                    # 触发 _refresh_submit
    assert CJK.search(panel.submit_btn.text()) is None, panel.submit_btn.text()
    assert panel.submit_btn.text() == "Submit files"
