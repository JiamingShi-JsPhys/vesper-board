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


# ---------------------------------------------------------------- 卡片排版
# 1.3.9 的知识库 / 文件工具首启引导：卡片还是 360 宽、正文高度按上一次的
# 宽度算，英文的长句与三颗按钮全挤在一起——末行被底排压住，按钮互相覆盖。
def _english_coach(app, monkeypatch, body, owner_width=1200):
    from PySide6.QtWidgets import QLabel, QWidget
    from wsdock import i18n
    from wsdock.ui import theme
    from wsdock.ui.coach import Coach

    monkeypatch.setattr(i18n, "LANG", "en")
    theme.install_qss_hook()
    theme.apply_mode("dark")
    owner = QWidget()
    owner.resize(owner_width, 720)
    target = QLabel("目标", owner)
    target.setGeometry(40, 40, 640, 30)
    target.show()
    owner.show()
    coach = Coach(owner, [("把文件拿进来", body, target),
                          ("能用什么，这里都列着", ["这批文件跑得动的操作都列在这里。"],
                           target)])
    coach.setGeometry(owner.rect())
    coach.show()
    for _ in range(3):
        app.processEvents()
    return owner, target, coach


def test_coach_card_fits_its_footer_in_english(app, monkeypatch):
    """底排（计数 + 三颗按钮）必须排得开，不互相压住。"""
    owner, target, coach = _english_coach(
        app, monkeypatch,
        ["Drag them in here, or use + Files / + Folder. Ctrl+O picks files, "
         "Ctrl+V pastes files or a folder, and dropping works too."])

    card = coach._card
    buttons = [coach._prev, coach._skip, coach._next]
    assert all(button.isVisible() for button in buttons), \
        "第 1 步的底排应该是 上一步 / 不再显示 / 下一步 三颗"
    for button in buttons:
        assert card.rect().contains(button.geometry()), \
            "%r 超出卡片边界" % button.text()
    for left, right in zip(buttons, buttons[1:]):
        assert left.geometry().right() < right.geometry().left(), \
            "%r 和 %r 压在一起了" % (left.text(), right.text())
    # 卡片宽度至少要有底排 sizeHint 那么宽（含左右内边距）
    assert card.width() >= coach._foot.sizeHint().width() + 32

    coach.deleteLater()
    owner.deleteLater()


def test_coach_body_is_tall_enough_for_wrapped_english(app, monkeypatch):
    """正文高度按最终宽度算：行数不够就会压在底排上。"""
    owner, target, coach = _english_coach(
        app, monkeypatch,
        ["Drag them in here, or use + Files / + Folder. Ctrl+O picks files, "
         "Ctrl+V pastes files or a folder, and dropping works from Explorer "
         "too. Everything stays on this machine — nothing is uploaded."])

    body = coach._body
    needed = body.heightForWidth(body.width())
    assert needed > 0
    assert body.height() >= needed, "正文比它的位置高，末行会被底排切掉"
    # 正文下沿不能越过底排上沿
    assert body.geometry().bottom() < coach._count.geometry().top()

    coach.deleteLater()
    owner.deleteLater()


def test_coach_paints_veil_and_hole(app, monkeypatch):
    """蒙版要压暗整页，只在目标处留洞 + 一圈强调色描边。"""
    owner, target, coach = _english_coach(
        app, monkeypatch, ["正文"], owner_width=400)
    owner.setStyleSheet("background: #FFFFFF;")

    hole = coach._target_rect()
    assert hole is not None, "目标显示着却算不出洞，蒙版会整页压暗、一处没框"

    image = owner.grab().toImage()
    outside = image.pixelColor(4, owner.height() - 6)
    inside = image.pixelColor(hole.center())
    assert inside.value() > outside.value() + 40, "洞里没有留白，蒙版盖住了目标"

    # 描边是强调色（蓝），沿着洞的上沿能扫到
    ring = [image.pixelColor(x, hole.top() + 2)
            for x in range(hole.left() + 8, hole.right() - 8, 2)]
    assert any(color.blue() > color.red() + 60 for color in ring), \
        "洞的描边没画出来"

    coach.deleteLater()
    owner.deleteLater()


def test_coach_remeasures_after_page_layout(app, monkeypatch):
    """引导在页面布局之前建好时，卡片先居中；布局一落定就跟回目标。

    1.3.9 的知识库首启引导正是这一步没做：卡片停在中间，目标没有被框住。
    """
    from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

    from wsdock import i18n
    from wsdock.ui import theme
    from wsdock.ui.coach import Coach

    monkeypatch.setattr(i18n, "LANG", "en")
    theme.install_qss_hook()
    theme.apply_mode("dark")

    owner = QWidget()
    owner.resize(900, 600)
    column = QVBoxLayout(owner)
    header = QLabel("页头")
    search = QLabel("搜索框")
    search.setFixedHeight(30)
    column.addWidget(header)
    column.addWidget(search)
    column.addStretch(1)

    # 还没 show：目标不可见，卡片只能整页居中
    coach = Coach(owner, [("搜索", ["按课程、作者或关键词搜索。"], search)])
    coach.setGeometry(owner.rect())
    centered = coach._card.geometry().top()

    coach.show()
    owner.show()
    for _ in range(4):
        app.processEvents()

    hole = coach._target_rect()
    assert hole is not None, "页面布局好了，洞还是没算出来"
    assert coach._card.geometry().top() != centered, "卡片停在中间没跟回目标"
    assert coach._card.geometry().top() > hole.bottom(), "卡片应该贴在洞的下方"

    coach.deleteLater()
    owner.deleteLater()


def test_coach_stops_listening_after_finish(app, monkeypatch):
    """关掉之后别再盯住宿主：调用方马上要 hide + deleteLater。

    之前用 `QTimer.singleShot(0, self._refresh)` 排重新量，计时器只有 Python
    包装器活着，导览被销毁后再响一次就是「Internal C++ object already deleted」。
    """
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication

    owner, target, coach = _english_coach(app, monkeypatch, ["正文"])

    finished = []
    coach.closed.connect(lambda: finished.append(True))
    coach._finish()
    assert finished == [True]
    assert not coach._refresh_timer.isActive()

    # 宿主再发一次布局请求，不该再把计时器点起来
    QApplication.sendEvent(owner, QEvent(QEvent.Type.LayoutRequest))
    assert not coach._refresh_timer.isActive(), "收尾后还在跟住宿主的布局"

    coach.deleteLater()
    owner.deleteLater()
