"""主窗口骨架：侧栏计数、页面切换、搜索索引、卸载目录守卫。"""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from wsdock.models import Assignment, CourseGrade, Lesson, Notice, Snapshot


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    instance = QApplication.instance() or QApplication([])
    yield instance


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path, monkeypatch):
    """Shell 启动就会初始化真实数据目录（vault、dock.log、插件状态）。

    不加这层隔离，跑一次测试就会覆盖用户 `%LOCALAPPDATA%\\VesperBoard` 里的
    `cookies.bin` / `canvas_session.bin`，相当于把真实登录态写坏。
    各平台 `root_dir()` 的基准目录全部指到 tmp_path 下。
    """
    for key in ("LOCALAPPDATA", "APPDATA", "XDG_DATA_HOME"):
        monkeypatch.setenv(key, str(tmp_path / key.lower()))
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


@pytest.fixture()
def shell(app):
    from wsdock.ui import theme
    from wsdock.ui.shell import Shell
    theme.install_qss_hook()
    theme.apply_mode("dark")
    window = Shell()
    yield window
    window.close()
    window.deleteLater()


def _snapshot() -> Snapshot:
    now = datetime.now()
    start = now.replace(hour=9, minute=0, second=0, microsecond=0)
    lessons = [
        Lesson(title="线性代数", start=start, end=start + timedelta(minutes=90),
               location="E1-203", teacher="赵老师"),
        Lesson(title="写作与沟通", start=start + timedelta(hours=4),
               end=start + timedelta(hours=5, minutes=30), location="H2-110"),
    ]
    assignments = [
        Assignment(id=1, course_id=1, course_name="线性代数", title="习题集 6",
                   due_at=now + timedelta(days=1), html_url="https://canvas.example/1",
                   submitted=False, graded=False, submission_types=["online_upload"]),
        Assignment(id=2, course_id=2, course_name="写作与沟通", title="读书报告",
                   due_at=now + timedelta(days=4), html_url="https://canvas.example/2",
                   submitted=False, graded=False, submission_types=["online_text_entry"]),
        Assignment(id=3, course_id=1, course_name="线性代数", title="习题集 5",
                   due_at=now - timedelta(days=3), html_url="https://canvas.example/3",
                   submitted=True, graded=True, submission_types=["online_upload"]),
    ]
    notices = [
        Notice(uid="n1", title="关于调课的通知", posted_at=now, source="ams",
               url="https://ams.example/1"),
        Notice(uid="n2", title="实验报告已发布", posted_at=now, source="canvas",
               course="线性代数", url=""),
    ]
    grades = [CourseGrade(course_id=1, name="线性代数", current=91.5)]
    return Snapshot(assignments=assignments, lessons=lessons, lessons_week=lessons,
                    grades=grades, notices=notices, user_name="李同学")


def test_sidebar_badges_count_only_pending(shell):
    shell.apply_snapshot(_snapshot())
    # 3 条作业里只有 2 条需要交
    assert shell.sidebar._items["assign"].badge.text() == "2"
    # 消息角标是「未读数」（含成绩），不是通知总数
    unread = shell.messages.unread_count("all")
    assert unread > 0
    assert shell.sidebar._items["messages"].badge.text() == str(unread)
    assert shell.sidebar.user_label.text() == "李同学"


def test_nav_switches_pages(shell):
    shell.apply_snapshot(_snapshot())
    shell.open_page("messages")
    assert shell.stack.currentWidget() is shell.messages
    shell.open_page("plugins")
    assert shell.stack.currentWidget() is shell.plugins
    shell.open_page("today")
    assert shell.stack.currentWidget() is shell.today


def test_search_filters_and_links(shell):
    shell.apply_snapshot(_snapshot())
    shell.today.search.setText("线性代数")
    assert not shell.today.results.isHidden()
    rows = shell.today.results_box.count()
    assert rows >= 2

    shell.today.search.setText("写作")
    assert shell.today.results_box.count() >= 1

    shell.today.search.setText("")
    assert shell.today.results.isHidden()


def test_search_can_jump_to_pages(shell):
    shell.apply_snapshot(_snapshot())
    shell.today.search.setText("插件中心")
    assert shell.today.results_box.count() == 1


def test_uninstall_only_touches_user_plugins(tmp_path, monkeypatch):
    from wsdock.ui import shell as shell_mod
    base = tmp_path / "plugins"
    good = base / "library"
    good.mkdir(parents=True)
    builtin = tmp_path / "wsdock" / "hub" / "builtin" / "sample"
    builtin.mkdir(parents=True)

    monkeypatch.setattr(shell_mod, "user_plugin_dir", lambda: base)

    assert shell_mod.uninstall_target(good, "library") == good.resolve()
    assert shell_mod.uninstall_target(builtin, "sample") is None
    assert shell_mod.uninstall_target(good, "other") is None
    assert shell_mod.uninstall_target(good, "../escape") is None
    assert shell_mod.uninstall_target(None, "library") is None
    assert shell_mod.uninstall_target(Path("/"), "library") is None


def test_login_button_appears_when_not_connected(shell):
    snap = _snapshot()
    snap.canvas_ok = False
    snap.ams_ok = True
    shell.apply_snapshot(snap)
    assert not shell.today.login_btn.isHidden()
    assert shell.today.login_btn.text() == "登录 Canvas"

    modes = []
    shell.login_requested.connect(modes.append)
    shell.today.login_btn.click()
    assert modes == ["canvas"]

    snap.canvas_ok = True
    snap.ams_ok = True
    shell.apply_snapshot(snap)
    assert shell.today.login_btn.isHidden()


def test_settings_changes_are_forwarded_to_host(shell, monkeypatch):
    """设置页改了值，Shell 要通知 Dock 去应用（球大小/柔光/角标等）。"""
    monkeypatch.setattr(shell._settings, "save", lambda: None)
    seen = []
    shell.settings_changed.connect(lambda: seen.append(True))
    shell.settings_page.changed.emit()
    assert seen == [True]


def test_today_assignment_row_opens_detail(shell, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    shell.apply_snapshot(_snapshot())
    card = shell.today.due_box.itemAt(0).widget()
    QTest.mouseClick(card, Qt.MouseButton.LeftButton)
    app.processEvents()
    assert shell.stack.currentWidget() is shell.assignments
    assert shell.assignments.expanded_id is not None


def test_today_next_card_navigates_to_courses(shell, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    shell.apply_snapshot(_snapshot())
    QTest.mouseClick(shell.today.next_card, Qt.MouseButton.LeftButton)
    app.processEvents()
    assert shell.stack.currentWidget() is shell.courses


def test_today_refresh_button_emits(shell, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QPushButton

    seen = []
    shell.today.refresh_requested.connect(lambda: seen.append(True))
    button = next(b for b in shell.today.findChildren(QPushButton)
                  if b.text() == "刷新")
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert seen == [True]


def test_avatar_opens_account_settings(shell, app):
    """点左下角头像 = 直接进设置页的「账号」段。"""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    QTest.mouseClick(shell.sidebar.user_box, Qt.MouseButton.LeftButton)
    app.processEvents()
    assert shell.stack.currentWidget() is shell.settings_page
    # 常规 / 账号 / 作业 / 高级：形象已经并进常规，段数少了一段。
    assert shell.settings_page.current_section() == "account"
    assert shell.settings_page.stack.currentIndex() == 1
    assert shell.settings_page._segments.button(1).isChecked()


def test_plugin_loaded_switches_page_and_hides_overlay(shell, app):
    """读完才切页：遮罩收起、页面对上、超时计时器停掉。"""
    from wsdock.ui.localize import translate

    shell.loading.show_over(shell.today, translate("加载中"))
    shell._current_key = "plugin:slow"
    shell._begin_loading("slow", "Slow")
    assert shell._load_watchdog.isActive() is True

    shell._on_plugin_loaded("slow", True)
    app.processEvents()

    assert shell._pending_plugin == ""
    assert shell._load_watchdog.isActive() is False
    assert shell.loading.running is False
    assert shell.stack.currentWidget() is shell.plugin_page


def test_plugin_load_timeout_replaces_the_spinner(shell, app):
    """插件永不返回：收起遮罩、作废旧结果，换成说明页。"""
    shell.loading.show_over(shell.today, "加载中")
    shell._current_key = "plugin:slow"
    shell._begin_loading("slow", "Slow")

    shell._on_load_timeout()
    app.processEvents()

    assert shell._pending_plugin == ""
    assert shell.loading.running is False
    assert shell.stack.currentWidget() is shell.plugin_page
    assert shell.plugin_page._plugin_id == "slow"
    # 页面已经明确说了「超时」，而不是留一张空白的插件页。
    assert shell.plugin_page._items == []


def test_leaving_the_plugin_page_cancels_the_load(shell, app):
    shell.loading.show_over(shell.today, "加载中")
    shell._current_key = "plugin:slow"
    shell._begin_loading("slow", "Slow")

    shell.open_page("today")
    app.processEvents()

    assert shell._pending_plugin == ""
    assert shell.loading.running is False
    assert shell.stack.currentWidget() is shell.today


def _today_labels(shell) -> list[str]:
    """首页上**看得见**的文案：被移出布局的旧卡片只是还没被 deleteLater 收走。"""
    from PySide6.QtWidgets import QLabel

    return [w.text() for w in shell.today.findChildren(QLabel)
            if w.isVisibleTo(shell.today)]


def test_reading_messages_clears_today_unread(shell, app):
    """读完消息后首页那条「未读 N 条」必须消失。

    首页以前拿的是快照里公告的**总条数**，等于「永远未读」：读掉一条不
    清零、点刷新也看不出变化（1.3.13 前就是这个症状）。
    """
    snap = Snapshot(notices=[Notice(uid="n1", title="A"),
                             Notice(uid="n2", title="B")],
                    canvas_ok=True, ams_ok=True)
    shell.apply_snapshot(snap)
    app.processEvents()
    assert any("未读 2 条" in text for text in _today_labels(shell)), _today_labels(shell)

    shell.messages._mark_all_read()
    app.processEvents()

    assert shell.messages.unread_count("all") == 0
    assert not any("未读" in text for text in _today_labels(shell)), \
        "读完消息后首页还挂着未读条"


def test_busy_switches_the_refresh_button(shell):
    """刷新期间按钮要变成「刷新中…」并禁用：点了没反应最像按钮坏了。"""
    shell.set_busy(True)
    assert shell.today.refresh_btn.text() == "刷新中…"
    assert shell.today.refresh_btn.isEnabled() is False

    shell.set_busy(False)
    assert shell.today.refresh_btn.text() == "刷新"
    assert shell.today.refresh_btn.isEnabled() is True
