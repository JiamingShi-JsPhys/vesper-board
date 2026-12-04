"""英文层：控件树翻译与切回中文的原文恢复。"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from wsdock import i18n
from wsdock.ui.localize import localize_widget, translate


@pytest.fixture(autouse=True)
def restore_language():
    before = i18n.LANG
    yield
    i18n.set_language(before)


def test_translate_static_and_dynamic():
    i18n.set_language("en")
    assert translate("作业") == "Homework"
    assert translate("待交 3 项 · 最近 1 天") == "3 to submit · soonest in 1 days"
    assert translate("第 2 节") == "Period 2"
    assert translate("还有 15 分钟") == "15 min left"
    assert translate("开放 12-10 08:00") == "Available 12-10 08:00"
    assert translate("可提交至 12-20 08:00") == "Submit until 12-20 08:00"
    assert translate("Classical Mechanics") == "Classical Mechanics"


def test_translate_returns_chinese_when_not_english():
    i18n.set_language("zh")
    assert translate("作业") == "作业"


def test_widget_tree_translates_and_restores():
    from PySide6.QtWidgets import QApplication, QLabel, QPushButton

    app = QApplication.instance() or QApplication([])
    label = QLabel("作业")
    button = QPushButton("刷新")
    hold = QLabel("自定义课程名")            # 用户数据不应被改
    from PySide6.QtWidgets import QWidget
    root = QWidget()
    from PySide6.QtWidgets import QVBoxLayout
    box = QVBoxLayout(root)
    box.addWidget(label)
    box.addWidget(button)
    box.addWidget(hold)

    i18n.set_language("en")
    localize_widget(root)
    assert label.text() == "Homework"
    assert button.text() == "Refresh"
    assert hold.text() == "自定义课程名"

    i18n.set_language("zh")
    localize_widget(root)
    assert label.text() == "作业"
    assert button.text() == "刷新"
    app.processEvents()


def test_main_pages_have_no_chinese_when_english(tmp_path, monkeypatch):
    """英文模式下主页面不应再残留中文标签（回归守卫）。"""
    import re
    from datetime import datetime, timedelta

    from PySide6.QtWidgets import QApplication, QAbstractButton, QLabel

    from wsdock import paths, vault
    from wsdock.models import Assignment, Snapshot
    from wsdock.settings import Settings
    from wsdock.ui import theme
    from wsdock.ui.shell import Shell

    monkeypatch.setattr(paths, "root_dir", lambda: tmp_path)
    vault.reset_cache()
    theme.install_qss_hook()
    theme.apply_mode("dark")
    app = QApplication.instance() or QApplication([])
    i18n.set_language("en")
    shell = Shell(settings=Settings())
    now = datetime.now()
    shell.apply_snapshot(Snapshot(
        user_name="Alice",
        assignments=[Assignment(id=1, course_id=1, course_name="Linear Algebra",
                                title="Problem set 4", due_at=now + timedelta(days=1),
                                html_url="https://x/1", submitted=False,
                                graded=False, submission_types=["online_upload"])],
    ))
    cjk = re.compile(r"[\u4e00-\u9fff]")
    leftovers = set()
    for key in ("today", "courses", "assign", "messages", "plugins", "settings"):
        shell.open_page(key)
        app.processEvents()
        page = shell._pages[key]
        for widget in list(page.findChildren(QLabel)) + list(page.findChildren(QAbstractButton)):
            text = widget.text()
            if text and cjk.search(text):
                leftovers.add(text)
    shell.deleteLater()
    assert leftovers == set(), leftovers
