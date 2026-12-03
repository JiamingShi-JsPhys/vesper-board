"""主窗口：左侧栏（今天 / 课程 / 作业 / 消息 + 已装插件）与右侧页面。

对应 `prototype/web/v15.html`，但只用**真实数据**：没有数据的页面显示空状态，不铺假行。
会落盘的东西仍然只有设置与插件状态（都走 `vault` 加密）；搜索索引只活在内存里。
"""

from __future__ import annotations

import logging
import re
import shutil
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import QTimer, QUrl, Qt, Signal
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QKeySequence,
                          QLinearGradient, QPainter, QPainterPath, QPixmap,
                          QRadialGradient, QShortcut)
from PySide6.QtWidgets import (
    QButtonGroup, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QScrollArea, QStackedWidget, QVBoxLayout, QWidget,
)

from .. import archive, i18n, paths
from ..hub import integrity
from ..hub.api import host_allowed
from ..hub.loader import discover, find_manifest, is_builtin, load_file, user_plugin_dir
from ..hub.manifest import ManifestError
from ..hub.store import PluginStore
from ..models import CourseGrade, Snapshot
from ..version import APP_VERSION
from . import theme
from .kit import (Card, CardRow, ClickRow, LinkRow, Page, _drop_layout, _hline,
                  _label, _muted, _row, _score_text, brand_pixmap)
from .localize import localize_widget, translate
from .pages.assignments import AssignmentsPage
from .pages.courses import CoursesPage
from .pages.messages import MessagesPage
from .pages.settings import SettingsPage as SettingsView
from .widgets import EmptyState, due_text, due_tone

log = logging.getLogger("wsdock.shell")

BUILTIN_PAGES = [
    ("今天", "概览、下一节课、要交、顶部搜索"),
    ("课程", "周课表、周次与假期、培养方案"),
    ("作业", "待交清单、详情与提交"),
    ("消息", "邮件、通知、公告与成绩"),
    ("设置", "账号、外观、提醒、更新"),
    ("插件中心", "安装、权限与卸载"),
]

_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def read_plugin_folder(folder: Path) -> tuple[object | None, str]:
    """读一个插件目录的清单；返回 (manifest, 错误文案)。"""
    manifest_path = find_manifest(folder)
    if manifest_path is None:
        return None, "这个目录里没有 manifest.toml。"
    try:
        manifest = load_file(manifest_path)
    except ManifestError as exc:
        return None, "清单有问题：%s" % exc
    if not _ID_RE.match(manifest.id or ""):
        return None, "插件 id 不合法。"
    return manifest, ""


def _make_registry():
    """给窗口用的最小注册表：不联网，只负责加载本地插件与它们的视图。"""
    try:
        from ..hub import ActionGate, AuthBroker, CookieAuth, HubRegistry
        registry = HubRegistry(AuthBroker(cookie=CookieAuth(("westlake.edu.cn",))),
                               ActionGate())
        registry.refresh()
        return registry
    except Exception as exc:            # 插件框架坏了也不能拖垮主窗口
        log.warning("插件注册表没起来：%s", type(exc).__name__)
        return None


def uninstall_target(path: Path | None, plugin_id: str) -> Path | None:
    """校验要删的目录：必须正好是 plugins/<合法 id>，绝不碰内置插件和别处。"""
    if path is None or not _ID_RE.match(plugin_id or ""):
        return None
    base = user_plugin_dir().resolve()
    try:
        target = Path(path).resolve()
    except OSError:
        return None
    if target.parent != base or target.name != plugin_id:
        return None
    return target


# ------------------------------------------------------------------ 导航项
class NavItem(QFrame):
    clicked = Signal()

    def __init__(self, text: str, badge: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("navItem")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(34)
        self._active = False

        layout = QHBoxLayout(self)
        layout.setContentsMargins(9, 0, 9, 0)
        layout.setSpacing(6)
        self.title = QLabel(text)
        self.title.setFont(theme.font(9))
        self.badge = QLabel(badge)
        self.badge.setFont(theme.font(8))
        self.badge.setFixedHeight(18)
        self.badge.setMinimumWidth(18)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setVisible(bool(badge))
        layout.addWidget(self.title)
        layout.addStretch(1)
        layout.addWidget(self.badge)
        self._paint()

    def set_badge(self, text: str) -> None:
        self.badge.setText(text)
        self.badge.setVisible(bool(text))

    def set_active(self, active: bool) -> None:
        if active != self._active:
            self._active = active
            self._paint()

    def _paint(self) -> None:
        if self._active:
            bg, fg = theme.accent_rgba(0.20), theme.ACCENT.name()
        else:
            bg, fg = "transparent", theme.nav_text()
        self.setStyleSheet(
            "QFrame#navItem { background: %s; border-radius: 10px; }"
            "QFrame#navItem:hover { background: %s; }" % (bg, theme.ink(12)))
        self.title.setStyleSheet("background: transparent; color: %s;" % fg)
        self.badge.setStyleSheet(
            "background: %s; border-radius: 8px; padding: 0 6px; color: %s;"
            % (theme.ink(12) if not self._active else theme.accent_rgba(0.28),
               theme.ACCENT.name() if self._active else theme.TEXT_MUTED.name()))

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


# ------------------------------------------------------------------- 侧栏
class Sidebar(QFrame):
    navigate = Signal(str)
    search_requested = Signal()
    account_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("side")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(252)
        self.setStyleSheet(
            "QFrame#side { background: %s; border: 1px solid %s;"
            " border-radius: 20px; }" % (theme.glass_bg(16), theme.card_border()))

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 14, 12, 12)
        root.setSpacing(2)

        brand = QHBoxLayout()
        brand.setContentsMargins(6, 0, 6, 10)
        brand.setSpacing(8)
        mark = QLabel()
        mark.setFixedSize(22, 22)
        mark.setStyleSheet("background: transparent;")
        pix = brand_pixmap(22)
        if pix is not None:
            mark.setPixmap(pix)
        else:
            mark.setText("V")
            mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
            mark.setFont(theme.font(8, QFont.Weight.Bold))
            mark.setStyleSheet(
                "background: %s; color: white; border-radius: 6px;" % theme.ACCENT.name())
        brand.addWidget(mark)
        brand.addWidget(_label("晚星看板", 10.5, weight=QFont.Weight.DemiBold), 1)
        brand.addWidget(_muted(APP_VERSION, 8))
        root.addLayout(brand)

        find = QPushButton("搜索…")
        find.setToolTip("Ctrl K")
        find.setFont(theme.font(8.5))
        find.setFixedHeight(30)
        find.setCursor(Qt.CursorShape.PointingHandCursor)
        find.setStyleSheet(
            "QPushButton { color: __MUTED__; background: __INK8__;"
            " border: 1px solid __INK14__; border-radius: 15px; padding: 0 12px;"
            " text-align: left; }"
            "QPushButton:hover { background: __INK14__; color: __TEXT__; }")
        find.clicked.connect(self.search_requested.emit)
        root.addWidget(find)
        root.addSpacing(6)

        self._items: dict[str, NavItem] = {}
        for key, text in (("today", "今天"), ("courses", "课程"),
                          ("assign", "作业"), ("messages", "消息")):
            item = NavItem(text)
            item.clicked.connect(lambda k=key: self.navigate.emit(k))
            root.addWidget(item)
            self._items[key] = item

        gap = QVBoxLayout()
        gap.setContentsMargins(0, 10, 0, 10)
        gap.addWidget(_hline())
        root.addLayout(gap)

        head = QHBoxLayout()
        head.setContentsMargins(8, 0, 8, 4)
        head.addWidget(_muted("插件", 7.5))
        self.plugin_count = _muted("0 个", 7.5)
        head.addWidget(self.plugin_count, 0, Qt.AlignmentFlag.AlignRight)
        root.addLayout(head)

        self.plugin_box = QVBoxLayout()
        self.plugin_box.setSpacing(2)
        root.addLayout(self.plugin_box)

        self.empty_hint = NavItem("还没有插件")
        self.empty_hint.clicked.connect(lambda: self.navigate.emit("plugins"))
        root.addWidget(self.empty_hint)

        root.addStretch(1)

        foot = QVBoxLayout()
        foot.setContentsMargins(0, 8, 0, 0)
        foot.setSpacing(2)
        foot.addWidget(_hline())
        for key, text in (("plugins", "插件中心"), ("settings", "设置")):
            item = NavItem(text)
            item.clicked.connect(lambda k=key: self.navigate.emit(k))
            foot.addWidget(item)
            self._items[key] = item
        root.addLayout(foot)

        # 左下角这一块本身就是「账号入口」：点一下直接进设置的账号段。
        user_box = ClickRow()
        user_box.setObjectName("userPill")
        user_box.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        user_box.setCursor(Qt.CursorShape.PointingHandCursor)
        user_box.setToolTip("账号设置")
        user_box.setStyleSheet(
            "QFrame#userPill { background: %s; border: 1px solid %s;"
            " border-radius: 12px; }"
            "QFrame#userPill:hover { border-color: %s; }"
            % (theme.glass_bg(10), theme.card_border(), theme.accent_rgba(0.55)))
        user_box.clicked.connect(self.account_requested.emit)
        user = QHBoxLayout(user_box)
        user.setContentsMargins(8, 7, 8, 7)
        user.setSpacing(8)
        self.avatar = QLabel("·")
        self.avatar.setFixedSize(22, 22)
        self.avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.avatar.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.avatar.setStyleSheet(
            "background: %s; color: %s; border-radius: 11px;"
            % (theme.accent_rgba(0.22), theme.ACCENT.name()))
        user.addWidget(self.avatar)
        self.user_label = _muted("未登录", 8)
        self.user_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        user.addWidget(self.user_label, 1)
        chevron = _label("›", 12, theme.TEXT_MUTED)
        chevron.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        user.addWidget(chevron)
        root.addWidget(user_box)
        self.user_box = user_box

    # ---------------------------------------------------------------- 更新
    def set_active(self, key: str) -> None:
        for name, item in self._items.items():
            item.set_active(name == key)

    def set_badges(self, assign: int, messages: int) -> None:
        self._items["assign"].set_badge(str(assign) if assign else "")
        self._items["messages"].set_badge(str(messages) if messages else "")

    def set_message_badge(self, count: int) -> None:
        """其余页面（消息已读）变化时只更新消息角标，不动作业角标。"""
        self._items["messages"].set_badge(str(count) if count else "")

    def set_user(self, name: str) -> None:
        self.user_label.setText(name or "未登录")
        self.avatar.setText((name or "·")[:1])
        # 头像色从用户名哈希出来：同一个人每次都是同一色，且不抢系统蓝
        seed = sum((i + 1) * ord(ch) for i, ch in enumerate(name or "?"))
        tone = QColor.fromHsv(seed % 360, 150, 235)
        fg = tone.darker(150).name() if theme.is_light() else tone.name()
        self.avatar.setStyleSheet(
            "background: %s; color: %s; border-radius: 11px;"
            % (theme.rgba(tone, 52), fg))

    def set_plugins(self, plugins: list[tuple[str, str]]) -> None:
        _drop_layout(self.plugin_box)
        self.plugin_count.setText("%d 个" % len(plugins))
        self.empty_hint.setVisible(not plugins)
        for pid, name in plugins:
            item = NavItem(name)
            item.clicked.connect(lambda p=pid: self.navigate.emit("plugin:" + p))
            self.plugin_box.addWidget(item)


# ------------------------------------------------------------------ 今天页
class TodayPage(Page):
    navigate = Signal(str)
    search_changed = Signal(str)
    refresh_requested = Signal()
    login_requested = Signal()
    detail_requested = Signal(object)

    def __init__(self, parent=None) -> None:
        super().__init__("今天", "—", parent)
        self.login_btn = self.add_action("登录", lambda: self.login_requested.emit())
        self.login_btn.hide()
        self.add_action("刷新", lambda: self.refresh_requested.emit())

        self.search = QLineEdit()
        self.search.setFont(theme.font(9))
        self.search.setFixedHeight(36)
        self.search.setPlaceholderText("搜索课程、作业、消息、设置，或直接输入动作")
        self.search.setStyleSheet(
            "QLineEdit { background: __INK8__; border: 1px solid __INK18__;"
            " border-radius: 10px; padding: 0 12px; color: __TEXT__; }"
            "QLineEdit:focus { border-color: __ACCENT__; }")
        self.search.textChanged.connect(self.search_changed.emit)
        self.body.addWidget(self.search)

        self.results = QFrame()
        self.results.setObjectName("results")
        self.results.setStyleSheet(
            "QFrame#results { background: __INK6__; border: 1px solid __INK14__;"
            " border-radius: 10px; }")
        self.results_box = QVBoxLayout(self.results)
        self.results_box.setContentsMargins(10, 4, 10, 4)
        self.results_box.setSpacing(0)
        self.results.hide()
        self.body.addWidget(self.results)

        self.next_card = ClickRow()
        self.next_card.setObjectName("next")
        self.next_card.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_card.setToolTip("打开本周课表")
        self.next_card.clicked.connect(lambda: self.navigate.emit("courses"))
        self.next_card.setStyleSheet(
            "QFrame#next { background: %s;"
            " border: 1px solid %s; border-radius: 18px; }"
            "QFrame#next:hover { border-color: %s; }"
            % (theme.accent_rgba(0.10), theme.accent_rgba(0.28),
               theme.accent_rgba(0.55)))
        card = QHBoxLayout(self.next_card)
        card.setContentsMargins(14, 12, 14, 12)
        card.setSpacing(12)
        self.next_time = _label("—", 12, weight=QFont.Weight.DemiBold)
        card.addWidget(self.next_time)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.next_name = _label("今天没有课", 9.5, weight=QFont.Weight.DemiBold)
        self.next_meta = _muted("—", 8)
        col.addWidget(self.next_name)
        col.addWidget(self.next_meta)
        card.addLayout(col, 1)
        card.addWidget(_label("下一节", 8, theme.ACCENT))
        self.body.addWidget(self.next_card)

        self.body.addLayout(self._columns())

        self.unread_box = QVBoxLayout()
        self.unread_box.setSpacing(8)
        self.body.addLayout(self.unread_box)
        self.body.addStretch(1)

    def _columns(self) -> QHBoxLayout:
        cols = QHBoxLayout()
        cols.setSpacing(22)

        left = QVBoxLayout()
        left.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(_label("今天", 8.5, weight=QFont.Weight.DemiBold))
        head.addWidget(_muted("AMS 课表", 8))
        head.addStretch(1)
        left.addLayout(head)
        self.lessons_box = QVBoxLayout()
        self.lessons_box.setSpacing(8)
        left.addLayout(self.lessons_box)
        left.addStretch(1)
        cols.addLayout(left, 1)

        right = QVBoxLayout()
        right.setSpacing(8)
        head2 = QHBoxLayout()
        head2.setSpacing(8)
        head2.addWidget(_label("要交", 8.5, weight=QFont.Weight.DemiBold))
        head2.addWidget(_muted("Canvas", 8))
        head2.addStretch(1)
        right.addLayout(head2)
        self.due_box = QVBoxLayout()
        self.due_box.setSpacing(8)
        right.addLayout(self.due_box)
        right.addStretch(1)
        cols.addLayout(right, 1)
        return cols

    # ---------------------------------------------------------------- 数据
    def apply_snapshot(self, snap: Snapshot) -> None:
        now = datetime.now()
        self.subtitle.setText("%d 月 %d 日 · 周%s" % (
            now.month, now.day, "一二三四五六日"[now.weekday()]))

        _drop_layout(self.lessons_box)
        _drop_layout(self.due_box)

        lessons = sorted((l for l in snap.lessons if l.start),
                         key=lambda l: l.start or datetime.max)
        upcoming = [l for l in lessons if l.end is None or l.end >= now]
        nxt = upcoming[0] if upcoming else None
        if nxt is not None:
            self.next_time.setText(nxt.start.strftime("%H:%M"))
            self.next_name.setText(nxt.title)
            bit = " · ".join(x for x in (nxt.location, nxt.teacher) if x)
            mins = int((nxt.start - now).total_seconds() // 60)
            tail = "还有 %d 分钟" % mins if mins > 0 else "正在进行"
            self.next_meta.setText(" · ".join(x for x in (bit, tail) if x))
        else:
            tomorrow = sorted((l for l in snap.lessons_tomorrow if l.start),
                              key=lambda l: l.start or datetime.max)
            if tomorrow:
                first = tomorrow[0]
                self.next_time.setText(first.start.strftime("%H:%M"))
                self.next_name.setText(first.title)
                bit = " · ".join(x for x in (first.location, first.teacher) if x)
                self.next_meta.setText("明天 · " + bit if bit else "明天")
            else:
                self.next_time.setText("—")
                self.next_name.setText("今天没有课了")
                self.next_meta.setText("课表里没有明天的安排")

        if not lessons:
            self.lessons_box.addWidget(_muted("课表还没同步", 8.5))
        for lesson in lessons:
            card = CardRow(
                lesson.title,
                " · ".join(x for x in (lesson.location, lesson.teacher) if x),
                lesson.start.strftime("%H:%M") if lesson.start else "",
                interactive=True, chevron=True)
            card.clicked.connect(lambda: self.navigate.emit("courses"))
            self.lessons_box.addWidget(card)

        _drop_layout(self.unread_box)
        canvas_notices = sum(1 for n in snap.notices if n.source == "canvas")
        other_notices = len(snap.notices) - canvas_notices
        if snap.notices:
            row = CardRow(
                "未读 %d 条" % len(snap.notices),
                "公告 %d · 通知 %d" % (canvas_notices, other_notices),
                "查看", theme.ACCENT, interactive=True)
            row.clicked.connect(lambda: self.navigate.emit("messages"))
            self.unread_box.addWidget(row)

        pending = [a for a in snap.assignments if not a.is_submitted and a.needs_submission]
        pending.sort(key=lambda a: (a.due_at is None, a.due_at or now))
        if not pending:
            self.due_box.addWidget(_muted("没有待交的作业", 8.5))
        for assignment in pending[:5]:
            card = CardRow(
                assignment.title, assignment.course_name,
                due_text(assignment.due_at) if assignment.due_at else "",
                due_tone(assignment.due_at), interactive=True, chevron=True)
            card.clicked.connect(
                lambda a=assignment: self.detail_requested.emit(a))
            self.due_box.addWidget(card)


# --------------------------------------------------------------- 插件中心
class PluginsPage(Page):
    changed = Signal()

    def __init__(self, registry=None, parent=None) -> None:
        super().__init__("插件中心", "装了才出现在左栏；不装就不占位置，也不碰对应系统", parent)
        self.registry = registry
        self.add_action("安装插件…", self._install)
        self.add_action("浏览插件", self._browse)

    def _browse(self) -> None:
        QMessageBox.information(
            self, translate("浏览插件"),
            translate("插件索引还没接上：现在用「安装插件…」从本地目录装，"
                      "装完会出现在左栏和上面的列表里。"))

    def refresh(self) -> None:
        self.clear()
        self.section("随包功能", "%d 个页面" % len(BUILTIN_PAGES))
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        for index, (name, desc) in enumerate(BUILTIN_PAGES):
            cell = Card(14)
            cell.set_title(name)
            cell.body.addWidget(_muted(desc, 8))
            grid.addWidget(cell, index // 3, index % 3)
        for column in range(3):
            grid.setColumnStretch(column, 1)
        self.body.addLayout(grid)

        manifests = self.installed()
        self.section("已安装插件", "%d 个" % len(manifests))
        if not manifests:
            self.body.addWidget(EmptyState(
                "还没有安装插件", "图书馆、场地预约这些会做成插件，装完才出现在左栏。"))
        else:
            grid = QHBoxLayout()
            grid.setSpacing(10)
            col = None
            for index, manifest in enumerate(manifests):
                if index % 2 == 0:
                    col = QVBoxLayout()
                    col.setSpacing(10)
                    grid.addLayout(col, 1)
                if col is not None:
                    col.addWidget(self._card(manifest))
            if len(manifests) % 2 == 1 and col is not None:
                grid.addStretch(1)
            self.body.addLayout(grid)

        self.body.addStretch(1)

    def installed(self) -> list:
        """已安装 = 随包插件 + 用户目录里的插件。"""
        manifests = (self.registry.manifests() if self.registry is not None
                     else discover())
        return [m for m in manifests if getattr(m, "path", None) is not None]

    def _install(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择插件目录")
        if not folder:
            return
        source = Path(folder)
        manifest, problem = read_plugin_folder(source)
        if manifest is None:
            QMessageBox.warning(self, translate("不能安装"), problem)
            return

        target = user_plugin_dir() / manifest.id
        if target.exists():
            QMessageBox.information(
                self, translate("已经装过"),
                translate("%s 已经在插件列表里。" % manifest.name))
            return

        lines = manifest.permission_lines() or ["不申请任何权限"]
        text = ("%s %s\n\n它会申请：\n- %s\n\n插件会以你的身份运行代码，只装你信任的。"
                "装好后默认不加载，需要在卡片上点「启用」。"
                % (manifest.name, manifest.version, "\n- ".join(lines)))
        answer = QMessageBox.question(
            self, translate("安装 %s" % manifest.name), text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return

        staging = target.with_name(target.name + ".installing")
        shutil.rmtree(staging, ignore_errors=True)
        try:
            shutil.copytree(source, staging)
            staging.rename(target)
        except OSError as exc:
            shutil.rmtree(staging, ignore_errors=True)
            QMessageBox.warning(self, translate("安装失败"), str(exc))
            return
        manifest.path = target
        integrity.record(manifest)           # 装好就把每个文件的哈希锚定下来
        log.info("已安装插件 %s", manifest.id)
        if self.registry is not None:
            self.registry.refresh()
        self.changed.emit()

    def _card(self, manifest) -> QFrame:
        card = QFrame()
        card.setObjectName("pcard")
        card.setStyleSheet(
            "QFrame#pcard { background: __INK8__; border: 1px solid __INK16__;"
            " border-radius: 10px; }")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(_label(manifest.name, 9, weight=QFont.Weight.DemiBold))
        top.addWidget(_muted(manifest.version, 8))
        top.addStretch(1)
        if getattr(manifest, "kind", "inproc") != "inproc":
            # 进程宿主还没实现；明确告诉用户，别给一个按了也没用的「启用」。
            top.addWidget(_muted("process 暂不支持", 7.5))
        elif uninstall_target(getattr(manifest, "path", None), manifest.id or "") is None:
            top.addWidget(_muted("随包", 7.5))
        else:
            enabled = (self.registry.is_enabled(manifest.id, default=False)
                       if self.registry is not None else False)
            toggle = QPushButton("停用" if enabled else "启用")
            toggle.setFont(theme.font(7.5))
            toggle.setFixedHeight(22)
            toggle.setCursor(Qt.CursorShape.PointingHandCursor)
            toggle.setStyleSheet(
                "QPushButton { color: __ACCENT__; background: transparent;"
                " border: none; border-radius: 6px; padding: 0 6px; }"
                "QPushButton:hover { background: __INK10__; }")
            toggle.clicked.connect(
                lambda _=False, m=manifest, on=not enabled: self._toggle_plugin(m, on))
            top.addWidget(toggle)

            btn = QPushButton("卸载")
            btn.setFont(theme.font(7.5))
            btn.setFixedHeight(22)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                "QPushButton { color: __SOFT__; background: transparent; border: none;"
                " border-radius: 6px; padding: 0 6px; }"
                "QPushButton:hover { color: __WARN__; background: __INK10__; }")
            btn.clicked.connect(lambda _=False, m=manifest: self._uninstall(m))
            top.addWidget(btn)
        layout.addLayout(top)

        if manifest.description:
            desc = _muted(manifest.description, 8)
            desc.setWordWrap(True)
            layout.addWidget(desc)
        return card

    def _toggle_plugin(self, manifest, enable: bool) -> None:
        """第三方插件默认关闭；开启前必须再确认一次「以你的身份运行」。"""
        if enable:
            answer = QMessageBox.question(
                self, translate("启用 %s" % manifest.name),
                translate("插件会在主进程内以当前 Windows 用户的身份运行 Python 代码，"
                          "权限 API 不等于沙箱。只开启你信任来源的插件。"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return
        if self.registry is not None:
            self.registry.set_enabled(manifest.id, enable)
            self.registry.refresh()
        self.changed.emit()

    def _uninstall(self, manifest) -> None:
        target = uninstall_target(getattr(manifest, "path", None), manifest.id or "")
        if target is None:
            QMessageBox.warning(self, translate("不能卸载"),
                                translate("只允许卸载用户插件目录里的插件。"))
            return
        answer = QMessageBox.question(
            self, translate("卸载 %s" % manifest.name),
            translate("会删掉插件代码和它缓存的加密数据，不能撤销。"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            PluginStore(manifest.id).clear()
            shutil.rmtree(target)
        except OSError as exc:
            QMessageBox.warning(self, translate("卸载失败"), str(exc))
            return
        integrity.forget(manifest.id)
        if self.registry is not None:
            forget = getattr(self.registry, "forget", None)
            if callable(forget):
                forget(manifest.id)
            self.registry.refresh()
        log.info("已卸载插件 %s", manifest.id)
        self.changed.emit()


class PluginHostPage(Page):
    """插件声明的视图：把 read_view() 返回的 items 渲染成卡片。"""

    def __init__(self, registry=None, parent=None) -> None:
        super().__init__("插件", "", parent)
        self.registry = registry
        self.rows: list = []

    def show_plugin(self, plugin_id: str, name: str = "") -> None:
        self.clear()
        self.rows = []
        self.title.setText(name or plugin_id)
        self.subtitle.setText("来自插件 %s" % plugin_id)

        views = []
        if self.registry is not None:
            try:
                views = [v for v in self.registry.views() if v["plugin"] == plugin_id]
            except Exception:
                views = []
        if not views:
            self.body.addWidget(EmptyState(
                "这个插件没有界面", "它可能在后台提供数据，或者还没加载起来。"))
            self.body.addStretch(1)
            return

        try:
            payload = self.registry.read_view(plugin_id, views[0]["id"])
        except Exception as exc:
            self.body.addWidget(EmptyState(
                "插件没加载起来", "%s: %s" % (type(exc).__name__, exc)))
            self.body.addStretch(1)
            return

        items = payload.get("items") or []
        if not items:
            self.body.addWidget(EmptyState(payload.get("empty") or "没有内容", ""))
            self.body.addStretch(1)
            return
        for item in items:
            url = str(item.get("url") or "")
            external = False
            if url.startswith("https://") and self.registry is not None:
                manifest = next((m for m in self.registry.manifests()
                                 if m.id == plugin_id), None)
                allowed = ((tuple(manifest.permissions.network)
                            + tuple(manifest.permissions.auth))
                           if manifest is not None else ())
                external = host_allowed(urlsplit(url).hostname or "", allowed)
            row = CardRow(str(item.get("title", "")),
                          str(item.get("subtitle", "")),
                          str(item.get("badge", "")),
                          interactive=external)
            if external:
                row.clicked.connect(lambda u=url: QDesktopServices.openUrl(QUrl(u)))
            self.rows.append(row)
            self.body.addWidget(row)
        self.body.addStretch(1)


# -------------------------------------------------------------------- 窗口
class Shell(QWidget):
    login_requested = Signal(str)
    settings_changed = Signal()
    export_requested = Signal()

    def __init__(self, registry=None, on_refresh=None, on_detail=None,
                 on_submit=None, on_download=None, settings=None, parent=None) -> None:
        super().__init__(parent)
        self._on_refresh = on_refresh
        self._on_detail = on_detail
        self._on_submit = on_submit
        self._on_download = on_download
        self._toast = None
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.setInterval(3200)
        self._toast_timer.timeout.connect(self._hide_toast)
        self._login_refreshing = False
        if settings is None:
            from ..settings import Settings
            settings = Settings.load()
        self._settings = settings
        if registry is None:
            registry = _make_registry()
        self.registry = registry
        self._canvas_ok = True
        self._ams_ok = True
        self._apply_window_title()
        self.setMinimumSize(940, 620)
        self.resize(1160, 760)
        self.setObjectName("shell")

        self._snapshot: Snapshot | None = None
        self._current_key = "today"
        self._index: list[tuple[str, str, str, str, str]] = self._build_index(Snapshot())

        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 14, 12)
        root.setSpacing(14)

        self.sidebar = Sidebar()
        self.sidebar.navigate.connect(self.open_page)
        self.sidebar.search_requested.connect(self._focus_search)
        self.sidebar.account_requested.connect(self._open_account_settings)
        root.addWidget(self.sidebar)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        self.today = TodayPage()
        self.today.search_changed.connect(self._search)
        self.today.navigate.connect(self.open_page)
        self.today.refresh_requested.connect(self._request_refresh)
        self.today.login_requested.connect(self._request_login)
        self.today.detail_requested.connect(self._open_assignment)
        self.courses = CoursesPage()
        self.assignments = AssignmentsPage()
        self.assignments.detail_requested.connect(self._request_detail)
        self.assignments.submit_requested.connect(self._request_submit)
        self.assignments.download_requested.connect(self._request_download)
        self.assignments.archive_requested.connect(self._archive)
        self.assignments.open_url.connect(self._open_url)
        self.assignments.restore_requested.connect(self._restore)
        self.messages = MessagesPage()
        self.messages.open_url.connect(self._open_url)
        self.messages.unread_changed.connect(self.sidebar.set_message_badge)
        self.plugins = PluginsPage(self.registry)
        self.plugins.changed.connect(self._reload_plugins)
        self.settings_page = SettingsView(self._settings)
        self.settings_page.changed.connect(self._on_settings_changed)
        self.settings_page.logged_in.connect(lambda _mode: self._request_refresh())
        self.settings_page.logged_out.connect(lambda _mode: self._request_refresh())
        self.settings_page.export_requested.connect(self.export_requested.emit)
        self.plugin_page = PluginHostPage(self.registry)

        for page in (self.today, self.courses, self.assignments, self.messages,
                     self.plugins, self.settings_page, self.plugin_page):
            self.stack.addWidget(page)
        self._pages = {"today": self.today, "courses": self.courses,
                       "assign": self.assignments, "messages": self.messages,
                       "plugins": self.plugins, "settings": self.settings_page}

        self._shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self._shortcut.activated.connect(self._focus_search)

        self._reload_plugins()
        self.open_page("today")
        localize_widget(self)          # 英文模式下把首次构建的文案统一翻译

    def _apply_window_title(self) -> None:
        self.setWindowTitle("Vesper Board" if i18n.LANG == "en" else "晚星看板")

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        top, bottom = theme.page_colors()
        gradient = QLinearGradient(0, 0, 0, self.height())
        gradient.setColorAt(0.0, top)
        gradient.setColorAt(1.0, bottom)
        painter.fillRect(self.rect(), gradient)

        # 左上角一层很淡的高光，给整块背景一点方向感
        glow = QRadialGradient(self.width() * 0.18, -self.height() * 0.12,
                               self.height() * 1.15)
        if theme.is_light():
            glow.setColorAt(0.0, QColor(255, 255, 255, 255))
            glow.setColorAt(1.0, QColor(255, 255, 255, 0))
        else:
            # 只有一束很轻的斜上方光，不做流动/彩色光斑
            glow.setColorAt(0.0, QColor(255, 255, 255, 12))
            glow.setColorAt(0.55, QColor(255, 255, 255, 4))
            glow.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.fillRect(self.rect(), glow)
        super().paintEvent(event)

    # ---------------------------------------------------------------- 组装
    def _placeholder(self, title: str, hint: str) -> Page:
        page = Page(title, "")
        page.body.addWidget(EmptyState(hint, "这次先把外壳和今天、消息、插件中心做出来。"))
        page.body.addStretch(1)
        return page

    def _reload_plugins(self) -> None:
        manifests = self.plugins.installed()
        self.sidebar.set_plugins([(m.id, m.name) for m in manifests])
        self.plugins.refresh()

    def _request_refresh(self) -> None:
        if callable(self._on_refresh):
            self._on_refresh()

    def _request_detail(self, assignment) -> None:
        if callable(self._on_detail):
            self._on_detail(assignment)

    def _open_assignment(self, assignment) -> None:
        """Today 页点作业：切到作业页并选中它，详情出现在右栏。"""
        self.open_page("assign")
        self.assignments.select(assignment)

    def _open_account_settings(self) -> None:
        """点左下角头像：进设置页并停在「账号」段。"""
        self.open_page("settings")
        show = getattr(self.settings_page, "show_section", None)
        if callable(show):
            show("account")

    def show_detail(self, detail) -> None:
        """worker 取回详情后，在作业列表里原地展开。"""
        self.assignments.show_detail(detail)

    # ------------------------------------------------------------ 写操作
    def _request_submit(self, assignment, files) -> None:
        if callable(self._on_submit):
            self._on_submit(assignment, list(files))
        else:
            self.toast("没有可用的上传通道")

    def _request_download(self, attachment) -> None:
        if not callable(self._on_download):
            self.toast("没有可用的下载通道")
            return
        # 先让用户选存哪里：直接丢进 Downloads 再让人去翻，等于没下载过。
        name = getattr(attachment, "name", "") or "附件"
        suggested = paths.download_dir() / name
        target, _selected = QFileDialog.getSaveFileName(
            self, "保存附件", str(suggested))
        if not target:
            return                      # 取消就不下载
        self._on_download(attachment, target)
        self.toast("开始下载…")

    def on_submit_result(self, result) -> None:
        ok = bool(result.get("ok"))
        message = result.get("message") or "完成"
        self.assignments.set_submit_result(message, ok)
        self.toast(message)
        self._request_refresh()

    def on_download_result(self, result) -> None:
        self.toast(result.get("message") or "完成")

    def _archive(self, assignment) -> None:
        try:
            archive.add(assignment)
        except Exception as exc:            # 归档失败不该影响界面
            log.warning("归档失败：%s", type(exc).__name__)
            self.toast("归档失败")
            return
        self.toast("已归档")
        self.apply_snapshot(self._snapshot) if self._snapshot else None

    def _restore(self, assignment) -> None:
        try:
            archive.remove(assignment.id)
        except Exception:
            self.toast("恢复失败")
            return
        self.toast("已恢复")
        if self._snapshot is not None:
            self.apply_snapshot(self._snapshot)

    # -------------------------------------------------------------- toast
    def toast(self, text: str) -> None:
        if self._toast is None:
            label = QLabel(self)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setStyleSheet(
                "QLabel { background: %s; color: %s; border: 1px solid %s;"
                " border-radius: 10px; padding: 7px 14px; }"
                % (theme.card_bg(), theme.TEXT.name(), theme.card_border()))
            label.hide()
            self._toast = label
        self._toast.setText(text)
        self._toast.adjustSize()
        width, height = self._toast.width(), self._toast.height()
        self._toast.setGeometry((self.width() - width) // 2,
                                self.height() - height - 24, width, height)
        self._toast.show()
        self._toast.raise_()
        self._toast_timer.start()          # 单例定时器：新的 toast 会重置时间

    def _hide_toast(self) -> None:
        if self._toast is not None:
            self._toast.hide()

    def _on_settings_changed(self) -> None:
        # 不在这里落盘：设置页自己有 250ms 防抖保存，Dock 也会在大约 400ms
        # 后补一次。拖动滑块时每次 tick 都 save() 就是几十次 AES-GCM 写盘（审计 O4）。
        # Dock 负责把新设置应用到悬浮球、主题和 worker；Shell 只转发信号。
        self.settings_changed.emit()
        self._apply_window_title()
        localize_widget(self)          # 语言切换后立刻重译/还原

    def _request_login(self) -> None:
        self.login_requested.emit("canvas" if not self._canvas_ok else "ams")

    def set_auth(self, canvas_ok: bool, ams_ok: bool) -> None:
        """没登录就在「今天」右上角挂一个登录按钮，不弹窗、不拦路。"""
        self._canvas_ok, self._ams_ok = bool(canvas_ok), bool(ams_ok)
        if self._login_refreshing:
            self._show_refreshing_button()
            return
        missing = not (canvas_ok and ams_ok)
        self.today.login_btn.setVisible(missing)
        self.today.login_btn.setEnabled(True)
        if missing:
            self.today.login_btn.setText("登录 Canvas" if not canvas_ok else "登录 AMS")

    def set_login_refreshing(self, refreshing: bool) -> None:
        """静默续期期间把登录按钮换成「正在续期」，别让用户误点出第二个登录窗。"""
        self._login_refreshing = bool(refreshing)
        if refreshing:
            self._show_refreshing_button()
        else:
            self.set_auth(self._canvas_ok, self._ams_ok)

    def _show_refreshing_button(self) -> None:
        self.today.login_btn.setVisible(True)
        self.today.login_btn.setEnabled(False)
        self.today.login_btn.setText("正在续期登录…")

    # ---------------------------------------------------------------- 导航
    def open_page(self, key: str) -> None:
        if key.startswith("plugin:"):
            plugin_id = key.split(":", 1)[1]
            self.sidebar.set_active("")
            name = plugin_id
            for manifest in (self.registry.manifests() if self.registry else []):
                if manifest.id == plugin_id:
                    name = manifest.name
                    break
            self.plugin_page.show_plugin(plugin_id, name)
            self.stack.setCurrentWidget(self.plugin_page)
            self._current_key = key
            localize_widget(self.plugin_page)
            return
        page = self._pages.get(key)
        if page is None:
            return
        self.sidebar.set_active(key)
        self.stack.setCurrentWidget(page)
        self._current_key = key
        localize_widget(page)

    def _focus_search(self) -> None:
        self.open_page("today")
        self.today.search.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.today.search.selectAll()

    def _open_url(self, url: str) -> None:
        # 只把 https 交给系统浏览器；http 可能是明文/被劫持页面。
        parsed = QUrl(url)
        if parsed.scheme() == "https" and parsed.host():
            QDesktopServices.openUrl(parsed)

    # ---------------------------------------------------------------- 搜索
    def _search(self, text: str) -> None:
        query = (text or "").strip().lower()
        page = self.today
        _drop_layout(page.results_box)
        if not query:
            page.results.hide()
            return
        hits = [item for item in self._index if query in (item[1] + item[2]).lower()]
        for kind, title, meta, target, url in hits[:20]:
            row = LinkRow(title, meta, kind)
            if url:
                row.clicked.connect(lambda u=url: self._open_url(u))
            else:
                row.clicked.connect(lambda p=target: self.open_page(p))
            page.results_box.addWidget(row)
        actions: list[tuple[str, str, object]] = []
        if any(word in query for word in ("刷新", "同步", "refresh")):
            actions.append(("刷新数据", "重新拉一次 Canvas 与 AMS", self._request_refresh))
        if any(word in query for word in ("归档", "archiv")):
            actions.append(("查看已归档", "在作业页底部", lambda: self.open_page("assign")))
        for title, meta, slot in actions:
            row = LinkRow(title, meta, "动作")
            row.clicked.connect(slot)
            page.results_box.addWidget(row)
        if not hits and not actions:
            page.results_box.addWidget(
                EmptyState("没有匹配的条目", "换个关键词，或清空搜索框。"))
        page.results.show()

    # ---------------------------------------------------------------- 数据
    def apply_snapshot(self, snap: Snapshot) -> None:
        self._snapshot = snap
        try:
            archived = archive.entries()
        except Exception:
            archived = []
        hidden = {a.id for a in archived}
        view = replace(snap, assignments=[a for a in snap.assignments
                                          if a.id not in hidden])

        self.sidebar.set_user(snap.user_name)
        pending = sum(1 for a in view.assignments
                      if not a.is_submitted and a.needs_submission)
        self.today.apply_snapshot(view)
        self.courses.apply_snapshot(view)
        self.assignments.set_archived(archived)
        self.assignments.apply_snapshot(view)
        self.messages.apply_snapshot(view)
        # 消息角标用「未读数」而不是通知总数：全部读过之后角标应该消失。
        self.sidebar.set_badges(pending, self.messages.unread_count("all"))
        self.set_auth(view.canvas_ok, view.ams_ok)
        self._index = self._build_index(view)
        localize_widget(self)          # 动态内容（列表/角标/分数）也要翻译

    def _build_index(self, snap: Snapshot) -> list[tuple[str, str, str, str, str]]:
        """搜索索引只放在内存里：标题是用户数据，不落盘。"""
        index: list[tuple[str, str, str, str, str]] = []
        for assignment in snap.assignments:
            index.append(("作业", assignment.title, assignment.course_name,
                          "assign", assignment.html_url))
        for lesson in snap.lessons_week or snap.lessons:
            index.append(("课程", lesson.title,
                          " ".join(x for x in (lesson.location, lesson.teacher) if x),
                          "courses", ""))
        for notice in snap.notices:
            index.append(("消息", notice.title, notice.course or notice.source,
                          "messages", notice.url))
        for grade in snap.grades:
            index.append(("成绩", grade.name, _score_text(grade), "messages", ""))
        for key, target in (("今天", "today"), ("课程", "courses"), ("作业", "assign"),
                            ("消息", "messages"), ("插件中心", "plugins"),
                            ("设置", "settings")):
            index.append(("页面", key, "", target, ""))
        return index
