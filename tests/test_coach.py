"""全 APP 首次引导（ui/coach.py + shell 接线）的回归测试。

蒙版导览从文件处理页提炼成共享组件：这里锁的是「能走完、能记住看过、
指得到控件、切得动页面」，不测像素。
"""

from __future__ import annotations

import pytest


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication

    instance = QApplication.instance() or QApplication([])
    yield instance


# ---------------------------------------------------------------- 组件本身
def test_coach_walks_steps_and_finishes(app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QWidget
    from wsdock.ui.coach import Coach

    owner = QWidget()
    finished = []
    coach = Coach(owner, [("第一步", ("正文",), owner), ("第二步", ("正文",), owner)])
    coach.closed.connect(lambda: finished.append(True))

    assert coach._index == 0
    QTest.keyClick(coach, Qt.Key.Key_Right)
    assert coach._index == 1
    QTest.keyClick(coach, Qt.Key.Key_Right)          # 最后一步再前进 = 收尾
    assert finished == [True]


def test_coach_escape_and_left_boundary(app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QWidget
    from wsdock.ui.coach import Coach

    owner = QWidget()
    finished = []
    coach = Coach(owner, [("唯一一步", ("正文",), owner)])
    coach.closed.connect(lambda: finished.append(True))

    QTest.keyClick(coach, Qt.Key.Key_Left)           # 第一步往回：停在原地
    assert coach._index == 0 and finished == []
    QTest.keyClick(coach, Qt.Key.Key_Escape)         # Esc 随时能走
    assert finished == [True]


def test_coach_resolves_widget_and_attr_targets(app):
    from PySide6.QtWidgets import QLabel, QWidget
    from wsdock.ui.coach import Coach

    owner = QWidget()
    owner.show()                                      # offscreen 下可见即可
    target = QLabel("目标", owner)
    target.show()
    owner.demo_target = target

    by_attr = Coach(owner, [("步骤", ("正文",), "demo_target")])
    assert by_attr._target() is target
    by_ref = Coach(owner, [("步骤", ("正文",), target)])
    assert by_ref._target() is target
    # 没显示出来的目标：不当真，卡片整页居中（返回 None）
    hidden = Coach(owner, [("步骤", ("正文",), "not_there")])
    assert hidden._target() is None


def test_coach_calls_goto_for_page_bound_steps(app):
    from PySide6.QtWidgets import QWidget
    from wsdock.ui.coach import Coach

    owner = QWidget()
    visited: list[str] = []
    steps = [("第一步", ("正文",), owner, "assign"),
             ("第二步", ("正文",), owner, None)]
    Coach(owner, steps, goto=visited.append)
    assert visited == ["assign"]                      # 首步渲染即切页


# ---------------------------------------------------------------- Shell 接线
def _shell(app, monkeypatch, tmp_path):
    from wsdock.settings import Settings
    from wsdock.ui.shell import Shell

    monkeypatch.setattr(Settings, "save", lambda self: None)   # 别写真实用户目录
    return Shell(settings=Settings())


def test_shell_pending_tour_until_flag_set(app, monkeypatch, tmp_path):
    shell = _shell(app, monkeypatch, tmp_path)
    assert shell._tour is None
    assert shell._app_tour_pending is True            # Settings() 默认没看过


def test_shell_tour_steps_shape_and_page_keys(app, monkeypatch, tmp_path):
    shell = _shell(app, monkeypatch, tmp_path)
    steps = shell._app_tour_steps()

    assert len(steps) == 5                    # 侧栏 + 作业 + 消息 + 插件 + 设置
    for step in steps:
        assert len(step) == 4
        title, _parts, target, page_key = step
        assert title and target is not None
        assert page_key is None or page_key in shell._pages
    # 目标都指得到：侧栏、各页面本体、导航项
    assert steps[0][2] is shell.sidebar
    keys = [s[3] for s in steps]
    assert "assign" in keys and "messages" in keys
    assert "plugins" in keys and "settings" in keys


def test_tour_plugins_step_points_at_plugins_center(app, monkeypatch, tmp_path):
    """文件处理等能力是插件、不默认安装：引导指向插件中心，不跳插件页。"""
    shell = _shell(app, monkeypatch, tmp_path)
    steps = shell._app_tour_steps()

    plugin_steps = [s for s in steps if s[3] == "plugins"]
    assert len(plugin_steps) == 1
    assert plugin_steps[0][2] is shell.sidebar._items["plugins"]
    # 没有任何一步跳进插件页面（插件不装也看得懂引导）
    assert all(not (s[3] or "").startswith("plugin:") for s in steps)


def test_show_and_close_app_tour_persists_flag(app, monkeypatch, tmp_path):
    from wsdock.settings import Settings
    from wsdock.ui.shell import Shell

    saved = []
    monkeypatch.setattr(Settings, "save", lambda self: saved.append(True))
    shell = Shell(settings=Settings())

    shell._show_app_tour(force=True)
    assert shell._tour is not None
    assert shell._tour.parent() is shell
    assert shell._tour_return == shell._current_key   # 记着出发页

    shell._close_app_tour()
    assert shell._tour is None
    assert shell._settings.app_tour_seen is True
    assert saved == [True]                            # 看过这件事落了盘
    assert shell._current_key in ("today", "assign", "messages",
                                  "settings")         # 回到内置页面

    # 看过之后不再自动出现（_show_app_tour 无 force 时直接返回）
    shell._show_app_tour()
    assert shell._tour is None
    assert shell._settings.app_tour_seen is True


def test_open_page_tour_does_not_switch_page(app, monkeypatch, tmp_path):
    shell = _shell(app, monkeypatch, tmp_path)
    before = shell.stack.currentWidget()
    shell.open_page("tour")
    assert shell.stack.currentWidget() is before      # 不是页面，不切换
    assert shell._tour is not None                    # 但引导亮了
    shell._close_app_tour()


def test_tour_reopens_from_sidebar_entry(app, monkeypatch, tmp_path):
    shell = _shell(app, monkeypatch, tmp_path)
    assert "tour" in shell.sidebar._items             # 侧栏入口存在
    shell.sidebar.navigate.emit("tour")
    assert shell._tour is not None
    shell._close_app_tour()


def test_close_app_tour_returns_to_origin_page(app, monkeypatch, tmp_path):
    shell = _shell(app, monkeypatch, tmp_path)
    shell.open_page("messages")
    origin = shell.stack.currentWidget()
    shell._show_app_tour(force=True)
    shell._close_app_tour()
    assert shell.stack.currentWidget() is origin      # 看完回到出发页
