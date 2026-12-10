"""主窗口：左侧栏（今天 / 日程 / 作业 / 消息 + 已装插件）与右侧页面。

对应 `prototype/web/v15.html`，但只用**真实数据**：没有数据的页面显示空状态，不铺假行。
会落盘的东西仍然只有设置与插件状态（都走 `vault` 加密）；搜索索引只活在内存里。
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import threading
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import QObject, QThread, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QKeySequence,
                          QLinearGradient, QPainter, QRadialGradient,
                          QShortcut)
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton,
    QScrollArea, QSplitter, QStackedWidget, QTextBrowser, QVBoxLayout,
    QWidget,
)

from .. import archive, campus, i18n, paths
from ..hub import catalog, importer, integrity, runtime, texbuild
from ..hub.api import host_allowed
from ..hub.loader import discover, user_plugin_dir
from ..hub.store import PluginStore
from ..models import Snapshot
from ..version import APP_VERSION
from . import theme
from .coach import Coach
from .kit import (CardRow, ClickRow, LinkRow, Page, _drop_layout, _hline,
                  _label, _muted, _score_text, ams_hint, brand_pixmap)
from .widgets import ElidedLabel
from .loading import LoadingOverlay
from .localize import localize_widget, translate
from .pages.ai_chat import AiChatPage
from .pages.assignments import AssignmentsPage
from .pages.convert import ConvertPage
from .pages.courses import AgendaPage
from .pages.messages import MessagesPage
from .pages.settings import SettingsPage as SettingsView
from .widgets import EmptyState, due_text, due_tone

log = logging.getLogger("wsdock.shell")

# 后台读插件视图的兜底时限：正常联网取索引是几秒级，超过这个数基本可以
# 判断插件卡死了（或者网络永远不超时），再等下去只是让用户看着转圈。
_LOAD_TIMEOUT_MS = 30_000

_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


# 精确到服务的校内域：不再把整个 westlake.edu.cn 交给 CookieAuth。
# 主机名集中在 campus.py，设置层的白名单用的是同一份。
AUTH_DOMAINS = campus.SERVICES


class ActionPrompter(QObject):
    """把插件的写操作提案变成宿主自己的确认框。

    `ActionGate.propose()` 可能从后台线程调用，Qt 控件只能在主线程碰；
    这里用信号把「有新卡片」投递到主线程，再由宿主调用 gate.confirm()。
    插件只拿到 propose()，拿不到 gate，也拿不到这个对象。
    """

    incoming = Signal(str)

    def __init__(self, gate=None, parent=None) -> None:
        super().__init__(parent)
        self._gate = gate
        # 队列连接：即使插件在 activate() 里就 propose，也等主窗口起来再弹框，
        # 不会在加载插件的调用栈里直接 exec() 一个模态框。
        self.incoming.connect(self._ask, Qt.ConnectionType.QueuedConnection)

    def notify(self, ticket: dict) -> None:
        ticket_id = str((ticket or {}).get("id") or "")
        if ticket_id:
            self.incoming.emit(ticket_id)

    def _ask(self, ticket_id: str) -> None:
        # Qt 槽里的异常只会进 stderr；打包成窗口程序后 stderr 是 None，
        # 等于凭空消失，用户看到的是「点了确认什么都没发生」。
        try:
            self._ask_inner(ticket_id)
        except Exception as exc:        # noqa: BLE001 - 槽函数必须自己兜底
            log.error("处理插件写操作卡片失败：ticket=%s", ticket_id, exc_info=True)
            box = QMessageBox(QMessageBox.Icon.Warning, "操作失败",
                              "%s: %s" % (type(exc).__name__, exc))
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.exec()

    def _ask_inner(self, ticket_id: str) -> None:
        if self._gate is None:
            log.error("写操作卡片没有绑定 ActionGate（ticket=%s），插件将收不到确认",
                      ticket_id)
            return
        info = self._gate.get(ticket_id)
        if not info:
            # 2 分钟 TTL 内没人点、或已被取消/执行：插件以为提过，用户什么也没看到。
            log.warning("写操作卡片已失效，未向用户展示：ticket=%s", ticket_id)
            return
        text = str(info.get("title") or "")
        detail = str(info.get("detail") or "").strip()
        if detail:
            text += "\n\n" + detail
        text += "\n\n" + "插件：%s" % info.get("plugin", "")
        if not info.get("reversible", True):
            text += "\n" + "注意：这个操作不可撤销。"
        box = QMessageBox(QMessageBox.Icon.Question,
                          "确认插件操作", text,
                          QMessageBox.StandardButton.Yes
                          | QMessageBox.StandardButton.No)
        # 标题和说明来自插件：AutoText 会把 <b>/<a> 当富文本渲染，插件可以借此
        # 把确认框伪装成宿主自己的提示。强制纯文本。
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        box.button(QMessageBox.StandardButton.Yes).setText("确认执行")
        box.button(QMessageBox.StandardButton.No).setText("取消")
        if box.exec() == QMessageBox.StandardButton.Yes:
            self._gate.confirm(ticket_id)
        else:
            self._gate.cancel(ticket_id)


def _make_registry():
    """给窗口用的最小注册表：不联网，只负责加载本地插件与它们的视图。"""
    try:
        # 上次导入被打断时可能留下 .importing/pkg-xxxx，启动时收掉——否则
        # 每崩一次就多一份几十兆的残包，而用户完全不知道它们在哪。
        importer.discard_all()
    except Exception as exc:            # noqa: BLE001 - 清理失败不该挡住启动
        log.warning("清理导入暂存目录失败：%s", exc)
    try:
        from ..hub import ActionGate, AuthBroker, CookieAuth, HubRegistry
        prompter = ActionPrompter()
        gate = ActionGate(notify=prompter.notify)
        prompter._gate = gate
        registry = HubRegistry(AuthBroker(cookie=CookieAuth(AUTH_DOMAINS)), gate)
        registry._action_prompter = prompter    # 保住引用，别让 Qt 对象被回收
        registry.refresh()
        return registry
    except Exception as exc:            # 插件框架坏了也不能拖垮主窗口
        # 只写类型名的话，用户看到「0 个插件」，会以为插件被删了。
        log.warning("插件注册表没起来：%s", exc, exc_info=True)
        return None


def uninstall_target(path: Path | None, plugin_id: str) -> Path | None:
    """校验要删的目录：必须正好是 plugins/<合法 id>，绝不碰内置插件和别处。

    只看词法位置，**不**做 `resolve()`：`plugins/<id>` 被换成 junction 时，
    `resolve()` 会指到链接那一头，于是校验的是别人的目录、删的也是别人的
    目录。链接本身要留在这个位置，交给 `catalog._safe_rmtree` 只摘链接。
    """
    if path is None or not _ID_RE.match(plugin_id or ""):
        return None
    base = Path(os.path.abspath(user_plugin_dir()))
    try:
        target = Path(os.path.abspath(path))
    except OSError:
        return None
    if os.path.normcase(target.parent) != os.path.normcase(base):
        return None
    if target.name != plugin_id:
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
        for key, text in (("today", "今天"), ("courses", "日程"),
                          ("assign", "作业"), ("messages", "消息")):
            item = NavItem(text)
            item.clicked.connect(lambda k=key: self.navigate.emit(k))
            root.addWidget(item)
            self._items[key] = item

        gap = QVBoxLayout()
        gap.setContentsMargins(0, 10, 0, 10)
        gap.addWidget(_hline())
        root.addLayout(gap)

        # 没有插件时不显示这一段（「插件 0 个」+「还没有插件」两句话是重复的）
        self.plugin_head = QWidget()
        head = QHBoxLayout(self.plugin_head)
        head.setContentsMargins(8, 0, 8, 4)
        head.addWidget(_muted("插件", 7.5))
        self.plugin_count = _muted("0 个", 7.5)
        head.addWidget(self.plugin_count, 0, Qt.AlignmentFlag.AlignRight)
        self.plugin_head.hide()
        root.addWidget(self.plugin_head)

        self.plugin_box = QVBoxLayout()
        self.plugin_box.setSpacing(2)
        root.addLayout(self.plugin_box)

        root.addStretch(1)

        foot = QVBoxLayout()
        foot.setContentsMargins(0, 8, 0, 0)
        foot.setSpacing(2)
        foot.addWidget(_hline())
        for key, text in (("plugins", "插件中心"), ("settings", "设置"),
                          ("tour", "使用引导")):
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
        self.plugin_head.setVisible(bool(plugins))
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
        self.search.setPlaceholderText("搜索")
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
        self.next_card.setToolTip(translate("打开本周课表"))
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
        # 课名是用户数据、可能很长：用省略号收窄，别把两列布局撑出横向滚动。
        # translatable=True：状态尾注（「正在进行/还有 N 分钟」）是界面文字，
        # 要进 localize 扫描；课名本身是用户数据，查不到词条就原样保留。
        self.next_name = ElidedLabel("今天没有课",
                                     theme.font(9.5, QFont.Weight.DemiBold),
                                     theme.TEXT, translatable=True)
        self.next_meta = ElidedLabel("—", theme.font(8), theme.TEXT_MUTED,
                                     translatable=True)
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
        tomorrow = sorted((l for l in snap.lessons_tomorrow if l.start),
                          key=lambda l: l.start or datetime.max)
        # 「今天」「明天」都空了不代表没课可上：周五傍晚的下一节在下周一。
        # 这份数据由 worker 按需补拉（Snapshot.lessons_ahead）。
        ahead = sorted((l for l in snap.lessons_ahead if l.start),
                       key=lambda l: l.start or datetime.max)

        nxt, source = None, ""
        if upcoming:
            nxt, source = upcoming[0], "today"
        elif tomorrow:
            nxt, source = tomorrow[0], "tomorrow"
        elif ahead:
            nxt, source = ahead[0], "ahead"

        if nxt is not None:
            self.next_time.setText(nxt.start.strftime("%H:%M"))
            self.next_name.setText(nxt.title)
            bit = " · ".join(x for x in (nxt.location, nxt.teacher) if x)
            if source == "today":
                mins = int((nxt.start - now).total_seconds() // 60)
                tail = "还有 %d 分钟" % mins if mins > 0 else "正在进行"
                self.next_meta.setText(" · ".join(x for x in (bit, tail) if x))
            else:
                when = ("明天" if source == "tomorrow"
                        else "周%s" % "一二三四五六日"[nxt.start.weekday()])
                self.next_meta.setText(" · ".join(x for x in (when, bit) if x))
        else:
            self.next_time.setText("—")
            if lessons or snap.ams_ok:
                self.next_name.setText("今天没有课了")
                self.next_meta.setText("课表里没有明天的安排")
            else:
                # 具体原因（没登录 / 掉登录 / 网络）留给左边课表栏说一次，
                # 这里只说「还没有」——同一句话在屏幕上出现两遍就成了噪音。
                self.next_name.setText("还没有课表")
                self.next_meta.setText("")

        if not lessons:
            # 三种「空」要长得不一样：没登录、登录失效、今天真的没课。
            # 以前一律写「课表还没同步」，于是每个没课的日子都像登录坏了
            # ——用户明明在线，却被提示没同步。
            self.lessons_box.addWidget(_muted(
                "今天没有课" if snap.ams_ok else ams_hint(snap.ams_error), 8.5))
        elif not snap.ams_ok:
            # 有课程但这一轮没拉到：上面是上一轮的数据，不标出来会被当成实时。
            self.lessons_box.addWidget(_muted("显示的是上次同步的课表", 8.5))
        for lesson in lessons:
            card = CardRow(
                lesson.title,
                " · ".join(x for x in (lesson.location, lesson.teacher) if x),
                lesson.start.strftime("%H:%M") if lesson.start else "",
                interactive=True, chevron=True, elide=True)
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
                due_tone(assignment.due_at), interactive=True, chevron=True,
                elide=True)
            card.clicked.connect(
                lambda a=assignment: self.detail_requested.emit(a))
            self.due_box.addWidget(card)


# --------------------------------------------------------------- 插件中心
class PluginsPage(Page):
    changed = Signal()

    def __init__(self, registry=None, parent=None) -> None:
        super().__init__("插件中心", "", parent)
        self.registry = registry
        # 检查更新后的反馈写在页面里，不弹一次就消失的 toast：
        # 「已是最新」和「发现 N 个更新」都需要能回头看见。
        self._check_note = ""
        # 已替换文件、但当前进程还跑着旧模块的插件：重启后才真正生效。
        self._updated: dict[str, object] = {}
        self._pending_restart: set[str] = set()
        self.add_action("检查更新", self._check_updates)
        self.add_action("导入…", self._import_package)

    def refresh(self) -> None:
        self.clear()
        manifests = self.installed()
        updates = catalog.updates(manifests)
        if self._check_note:
            self.body.addWidget(_muted(self._check_note, 8))
        if updates:
            self.section(translate("插件更新"), "%d 个" % len(updates))
            self.body.addLayout(
                self._grid([self._update_card(old, new)
                            for old, new in updates], 1))

        self.section("已安装插件", "%d 个" % len(manifests))
        if manifests:
            self.body.addLayout(self._grid([self._card(m) for m in manifests]))
        else:
            self.body.addWidget(EmptyState("还没有安装插件", ""))

        installed_ids = {m.id for m in manifests}
        pending = catalog.available(installed_ids)
        self.section("未安装插件", "%d 个" % len(pending))
        if pending:
            # 未安装的是一条条「可装的东西」，整行排开、右侧一个「＋」更顺眼
            self.body.addLayout(
                self._grid([self._catalog_card(m) for m in pending], 1))
        else:
            self.body.addWidget(EmptyState("没有可安装的插件", ""))

        self.body.addStretch(1)

    def _check_updates(self) -> None:
        """重扫 `wsdock/hub/catalog`，把新版本/新插件反映到列表里。

        目录随安装包分发，所以「检查更新」只在应用升级过、或开发时往目录里
        放了新版本之后才会发现东西——这是本地市场，不联网抓插件。
        """
        found = catalog.updates(self.installed())
        self._check_note = translate(
            "发现 %d 个插件可以更新" % len(found) if found else "插件已是最新版本")
        self.refresh()

    def _update_card(self, old, new) -> QFrame:
        """一条可更新记录：旧版本 → 新版本，右侧一个「更新」。"""
        card = QFrame()
        card.setObjectName("ucard")
        card.setStyleSheet(
            "QFrame#ucard { background: __INK6__; border: 1px solid __ACCENT__;"
            " border-radius: 10px; }")
        layout = QHBoxLayout(card)
        layout.setContentsMargins(12, 10, 10, 10)
        layout.setSpacing(8)

        col = QVBoxLayout()
        col.setSpacing(3)
        col.addWidget(_label(new.name, 9, weight=QFont.Weight.DemiBold))
        note = "%s → %s" % (old.version, new.version)
        if new.id in self._pending_restart:
            note = translate("%s · 重启后生效" % note)
        col.addWidget(_muted(note, 8))
        layout.addLayout(col, 1)

        btn = QPushButton(translate("立即更新"))
        btn.setFont(theme.font(7.5))
        btn.setFixedHeight(24)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setStyleSheet(
            "QPushButton { color: #FFFFFF; background: __ACCENT__;"
            " border: none; border-radius: 12px; padding: 0 12px; }"
            "QPushButton:hover { background: __ACCENT__; }"
            "QPushButton:pressed { background: __INK30__; }"
            "QPushButton:disabled { color: __MUTED__; background: __INK12__; }")
        btn.clicked.connect(lambda _=False, o=old, n=new: self._apply_update(o, n))
        layout.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
        return card

    def _apply_update(self, old, new) -> None:
        """把新版本复制进用户插件目录；已加载的插件提示重启后生效。"""
        lines = new.permission_lines()
        text = "%s %s → %s" % (new.name, old.version, new.version)
        if new.permissions != old.permissions:
            text += ("\n\n" + translate("新版本权限：") + "\n"
                     + "\n".join("· " + line for line in lines))
        else:
            text += "\n\n" + translate("权限没有变化。")
        # 插件名和权限行都来自清单文件：按纯文本渲染，别让一个叫 `<b>…`
        # 的插件改掉对话框的样子。
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(translate("更新插件"))
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(text)
        yes = box.addButton(translate("立即更新"), QMessageBox.ButtonRole.AcceptRole)
        no = box.addButton(translate("取消"), QMessageBox.ButtonRole.RejectRole)
        # 默认落在「取消」：回车不该替用户决定换掉正在跑的代码。
        box.setDefaultButton(no)
        box.setEscapeButton(no)
        box.exec()
        if box.clickedButton() is not yes:
            return
        try:
            updated = catalog.update(old, new)
        except FileExistsError as exc:
            QMessageBox.warning(self, translate("更新失败"), str(exc))
            return
        except OSError as exc:
            QMessageBox.warning(self, translate("更新失败"), str(exc))
            return
        except Exception as exc:               # noqa: BLE001 - 单个插件失败不能炸窗口
            log.exception("更新插件 %s 失败", old.id)
            self._warn_plain(translate("更新失败"),
                             "%s: %s" % (type(exc).__name__, exc))
            return

        self._updated[updated.id] = updated
        # 新版本可能多了一个外部依赖（比如换了转换引擎）：装依赖走安装时
        # 那套流程，失败不影响插件本身。
        try:
            self._ensure_requires(updated)
        except Exception:                     # noqa: BLE001 - 依赖失败别吞掉更新
            log.exception("更新后准备插件 %s 的依赖时出错", updated.id)
        running = (self.registry is not None
                   and self.registry.is_enabled(updated.id, default=False))
        if running:
            # 不热重载：旧插件可能已经起了线程/定时器，换掉模块对象不等于
            # 把那些东西停掉；重启是唯一干净的时刻。
            self._pending_restart.add(updated.id)
            self._check_note = translate(
                "%s 已更新到 %s，重启程序后生效" % (updated.name, updated.version))
        else:
            if self.registry is not None:
                self.registry.refresh()
            self._pending_restart.discard(updated.id)
            self._check_note = translate(
                "%s 已更新到 %s" % (updated.name, updated.version))
        log.info("插件 %s 更新到 %s（需重启：%s）",
                 updated.id, updated.version, running)
        # `changed` 由外壳接到 `_reload_plugins`，那里会重排侧栏并刷新本页；
        # 这里再 refresh 一次等于把整页卡片建两遍。
        self.changed.emit()

    @staticmethod
    def _grid(cards: list, columns: int = 2) -> QHBoxLayout:
        """多列卡片；列不满时在那一列收尾，不把最后一张纵向拉满。"""
        grid = QHBoxLayout()
        grid.setSpacing(10)
        lanes = max(1, int(columns))
        columns_: list[QVBoxLayout] = []
        for index, card in enumerate(cards):
            if index % lanes == 0:
                col = QVBoxLayout()
                col.setSpacing(10)
                columns_.append(col)
                grid.addLayout(col, 1)
            columns_[-1].addWidget(card)
        # 给网格加一根横向 stretch 会让各列只剩 1/(列数+1) 宽；
        # 收尾要放在列里。
        if columns_ and len(cards) % lanes != 0:
            columns_[-1].addStretch(1)
        return grid

    def installed(self) -> list:
        """已安装 = 随包插件 + 用户目录里的插件。

        刚替换完文件、还没重启的插件用磁盘上的新清单覆盖 registry 里的旧清单，
        否则页面会一直显示旧版本、更新卡片也消不掉。
        """
        manifests = (self.registry.manifests() if self.registry is not None
                     else discover())
        return [self._updated.get(m.id, m) for m in manifests
                if getattr(m, "path", None) is not None]

    def _install_from_catalog(self, manifest) -> None:
        """点「＋」直接装：插件就装在安装包里，不用再让用户去挑目录。

        装完立即启用。随包目录里的代码和内置插件同源、跟安装包一起签名分发，
        信任级别等同于安装包本身——要是装完还要再点一次「启用」，这个「＋」
        就等于白点（用户会以为它坏了）。
        """
        try:
            installed = catalog.install(manifest)
        except FileExistsError:
            # 目录已经在了，但未必是「装好的」：上次装到一半被杀、目录被手工
            # 拷过，都会走到这里。先刷新看它到底能不能加载，别一律当成功。
            log.warning("插件 %s 的目录已存在，检查它能否加载", manifest.id)
            if self.registry is None:
                self._warn_incomplete(manifest)
                return
            self.registry.refresh()
            known = [m.id for m in self.registry.manifests()]
            if manifest.id not in known or self._load_error(manifest.id):
                self._warn_incomplete(manifest)
                self.changed.emit()
                return
            # 走同一条收尾：set_enabled 写不进磁盘时也要说清楚，不能因为
            # 「目录早就在」就当成装好了。
            self._prepare_requires(manifest)
            return
        except OSError as exc:
            QMessageBox.warning(self, translate("安装失败"), str(exc))
            return
        except Exception as exc:               # noqa: BLE001 - 单个插件失败不能炸窗口
            # 清单校验、权限、半个坏包……任何一条都只该影响这一个插件。以前
            # 这里没兜底，异常会一路冒到 Qt 事件循环，用户看到的是「点了没反应」。
            log.exception("安装插件 %s 失败", manifest.id)
            self._warn_plain(translate("安装失败"),
                             "%s: %s" % (type(exc).__name__, exc))
            return

        log.info("已安装插件 %s（随包目录）", installed.id)
        self._prepare_requires(installed)

    def _ensure_requires(self, manifest) -> None:
        """把插件依赖的外部程序准备好。

        失败只记日志：插件本身是好的，缺的是运行时；转换页在用到时会给出
        「重新准备」的入口，不必卸载重装。
        """
        pending = []
        for requirement in getattr(manifest, "requires", ()):
            if not requirement.applies():
                log.info("插件 %s 的依赖 %s 不适用于当前系统，跳过",
                         manifest.id, requirement.id)
                continue
            if runtime.executable(
                    requirement.id,
                    owner=requirement.owner or manifest.id) is not None:
                log.info("插件 %s 的依赖 %s 已就绪，跳过下载",
                         manifest.id, requirement.id)
                continue
            pending.append(requirement)
        if not pending:
            return
        # 导入放在这里：只有安装/更新插件时才需要这套下载 UI，启动路径不必
        # 把 requests + 进度条都拉进来。
        from .prepare import prepare_requirement
        for requirement in pending:
            path = prepare_requirement(self, requirement)
            if path is None:
                log.warning("插件 %s 的依赖 %s 没有准备好",
                            manifest.id, requirement.id)

    def _prepare_requires(self, installed) -> None:
        """装完的收尾：先备依赖，再启用。

        依赖失败不回滚插件——插件本身是好的，缺的是运行时；转换页会在用到时
        给出「重新准备」的入口，不必卸载重装。

        收尾放在 ``finally``：启用只跟「插件装好了」有关，跟依赖成没成无关。
        漏了这一步的后果是插件文件在、卡片却永远停在「启用」，而且没有任何
        提示——比依赖下载失败更难排查。
        """
        try:
            self._ensure_requires(installed)
        except Exception:                     # noqa: BLE001 - 收尾必须走到
            log.exception("准备插件 %s 的依赖时出错", installed.id)
        finally:
            self._after_install(installed)

    def _import_package(self) -> None:
        """导入用户自己打包的插件（.zip）。

        先解到暂存目录、确认权限，用户点「导入」之后才落地；取消等于什么都没
        发生。落地与完整性登记走 `importer.Package.commit()`，和随包安装同一套。
        """
        path, _selected = QFileDialog.getOpenFileName(
            self, translate("选择插件包"), "", "ZIP (*.zip)")
        if not path:
            return
        try:
            self._import_file(Path(path))
        except Exception as exc:          # noqa: BLE001
            # 槽函数里逃出去的异常在打包后既没有 stderr 也没有日志：
            # 用户看到的是「选完 zip 什么都没发生」。这里必须兜住。
            log.exception("导入插件时出现未预期的异常：%s", path)
            self._warn_plain(translate("导入失败"),
                             "%s: %s" % (type(exc).__name__, exc))

    def _import_file(self, path: Path) -> None:
        try:
            package = importer.inspect(path)
        except importer.PluginImportError as exc:
            self._warn_plain(translate("导入失败"), str(exc))
            return
        try:
            if not self._confirm_import(package.manifest):
                return
            installed = package.commit()
        except importer.PluginImportError as exc:
            self._warn_plain(translate("导入失败"), str(exc))
            return
        finally:
            package.discard()
        log.info("已导入插件 %s", installed.id)
        self._after_install(installed)

    def _warn_plain(self, title: str, text: str) -> None:
        """弹一条纯文本警告：消息里可能带着压缩包里的**未受信**文件名。"""
        box = QMessageBox(QMessageBox.Icon.Warning, title, text, parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.exec()

    def _confirm_import(self, manifest) -> bool:
        """装之前把权限逐条摆出来：插件和宿主同进程，这一步不能省。"""
        lines = manifest.permission_lines()
        detail = "\n".join("· " + line for line in lines) or "不需要额外权限"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(translate("导入插件"))
        # 名字和权限都来自压缩包里的清单，是**未受信**文本。按富文本渲染的话，
        # 一个叫 `<b>…` 的插件就能改这张对话框的样子（甚至塞进链接）。
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText("%s %s" % (manifest.name, manifest.version))
        box.setInformativeText(
            "%s\n\n插件代码在本程序内运行，只导入你信任的来源。" % detail)
        ok = box.addButton(translate("导入"), QMessageBox.ButtonRole.AcceptRole)
        cancel = box.addButton(translate("取消"),
                              QMessageBox.ButtonRole.RejectRole)
        # 默认按钮落在「取消」：回车不该等于同意运行一段陌生代码。
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() is ok

    def _after_install(self, installed) -> None:
        """装完统一收尾：启用、刷新、把「装好但没加载」说清楚。"""
        # 重装同一个 id 时，之前「已更新、等重启」的内存覆盖必须丢掉，
        # 否则卡片会拿旧的新版本清单盖住刚装进来的这一份。
        self._updated.pop(getattr(installed, "id", ""), None)
        self._pending_restart.discard(getattr(installed, "id", ""))
        if self.registry is None:
            # 插件框架整体没起来（日志里有原因）。文件确实落地了，但既不会
            # 加载、也没有「启用」可点——不说清楚的话，用户会以为装成功了。
            self._warn_plain(
                translate("装好了，但插件系统没起来"),
                translate("%s 的文件已经装好，但插件系统这次没能启动，"
                          "它暂时不会出现。请重启本程序再看。" % installed.name))
            self.changed.emit()
            return
        saved = self.registry.set_enabled(installed.id, True)
        self.registry.refresh()
        if not saved:
            box = QMessageBox(
                QMessageBox.Icon.Warning, translate("装好了，但没能启用"),
                translate("%s 的代码已经装好，但启用状态写不进磁盘（可能是主密钥"
                          "不可用）。它暂时不会出现，请在卡片上点「启用」重试。"
                          % installed.name))
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.exec()
        elif self._load_error(installed.id):
            # 文件装上了、也标成启用了，但 registry 拒绝加载（完整性校验没过、
            # 字节码清不掉……）。不吭声的话用户只会看到「装好了」却什么都没有。
            self._warn_incomplete(installed)
        self.changed.emit()

    def _load_error(self, plugin_id: str) -> str:
        """registry 里这个插件的加载错误；没有就返回空串。"""
        return _load_failure(self.registry, plugin_id)

    def _warn_incomplete(self, manifest) -> None:
        box = QMessageBox(
            QMessageBox.Icon.Warning, translate("没能装好"),
            translate("%s 的文件在，但加载不了：%s\n\n"
                      "请到插件卡片上卸载后重装。" %
                      (manifest.name, self._load_error(manifest.id) or "原因未知")))
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.exec()

    # ------------------------------------------------------------ 插件卡片
    def _catalog_card(self, manifest) -> QFrame:
        """未安装的插件：整张卡只有一个动作——「＋」装它。"""
        card = QFrame()
        card.setObjectName("ccard")
        card.setStyleSheet(
            "QFrame#ccard { background: transparent; border: 1px dashed __INK28__;"
            " border-radius: 10px; }")
        layout = QHBoxLayout(card)
        layout.setContentsMargins(12, 10, 10, 10)
        layout.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(_label(manifest.name, 9, weight=QFont.Weight.DemiBold))
        top.addWidget(_muted(manifest.version, 8))
        top.addStretch(1)
        layout.addLayout(top, 1)

        plus = QPushButton("＋")
        plus.setFixedSize(26, 26)
        plus.setCursor(Qt.CursorShape.PointingHandCursor)
        plus.setToolTip(translate("安装"))
        plus.setStyleSheet(
            "QPushButton { color: __ACCENT__; background: transparent;"
            " border: 1px solid __INK28__; border-radius: 13px;"
            " font-size: 14px; padding: 0 0 1px 0; }"
            "QPushButton:hover { color: #FFFFFF; background: __ACCENT__;"
            " border-color: __ACCENT__; }"
            "QPushButton:pressed { background: __INK30__; }")
        plus.clicked.connect(
            lambda _=False, m=manifest: self._install_from_catalog(m))
        layout.addWidget(plus, 0, Qt.AlignmentFlag.AlignTop)
        return card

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
        if manifest.id in self._pending_restart:
            # 只有卡片上看得见的提示，才能解释「版本号变了、行为却没变」。
            top.addWidget(_muted(translate("重启后生效"), 7.5))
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

        # 插件卡只留「名字 + 版本 + 动作」。manifest.description 仍然保留在
        # 清单里（日志和排错要靠它），但不再铺到界面上：一行功能说明在这个
        # 尺寸的卡片里只会让人多读一次。
        problem = self._load_error(manifest.id)
        if problem:
            # 卡片看起来正常、插件却从没被加载过，是最容易让人以为「程序坏了」
            # 的状态；把 registry 拒绝加载的原因直接写出来。
            note = _label(translate("加载失败：%s" % problem), 7.5, theme.WARN)
            note.setWordWrap(True)
            layout.addWidget(note)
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
            if not self.registry.set_enabled(manifest.id, enable):
                # 写不进磁盘时内存已经回滚，别让界面显示成「已停用」骗人：
                # 用户以为关掉了插件，重启后它照常加载。
                box = QMessageBox(QMessageBox.Icon.Warning, translate("没能保存"),
                                  translate("插件状态写不进磁盘（可能是主密钥不可用）。"
                                            "这次改动没有生效。"))
                box.setTextFormat(Qt.TextFormat.PlainText)
                box.exec()
                self.registry.refresh()
                self.changed.emit()
                return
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
        except OSError as exc:
            QMessageBox.warning(self, translate("卸载失败"), str(exc))
            return
        # 卸载是这层保护最需要的地方：`plugins/<id>` 被换成 junction 时，
        # `shutil.rmtree` 会把链接那头的东西删掉。`_safe_rmtree` 只摘链接。
        if not catalog._safe_rmtree(target, user_plugin_dir()):
            QMessageBox.warning(
                self, translate("卸载失败"),
                translate("插件目录删不掉，可能还有程序占着它。"))
            return
        integrity.forget(manifest.id)
        self._updated.pop(manifest.id, None)
        self._pending_restart.discard(manifest.id)
        if self.registry is not None:
            forget = getattr(self.registry, "forget", None)
            if callable(forget):
                forget(manifest.id)
            self.registry.refresh()
        log.info("已卸载插件 %s", manifest.id)
        self.changed.emit()


def _load_failure(registry, plugin_id: str) -> str:
    """registry 里这个插件的加载错误；没有（或没装）就返回空串。"""
    if registry is None:
        return ""
    try:
        for entry in registry.entries():
            if entry.manifest.id == plugin_id:
                return str(getattr(entry, "error", "") or "")
    except Exception as exc:     # noqa: BLE001 - 查错误信息不该反过来炸界面
        # 返回空串等于告诉调用方「这个插件没问题」。读不到状态本身就是问题，
        # 得让调用方没法把它当成正常。
        log.warning("读取插件 %s 的加载状态失败", plugin_id, exc_info=True)
        return "读不到插件状态：%s" % type(exc).__name__
    return ""


def _plugin_url_allowed(url: str, allowed: tuple[str, ...]) -> bool:
    """插件给出的链接要同时满足：https、标准 443、无 userinfo、域名在清单里。"""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return False
    try:
        if parsed.port not in (None, 443):
            return False
    except ValueError:
        return False
    return host_allowed(parsed.hostname or "", allowed)


class _TexWorker(QThread):
    """后台下载源码并编译；界面线程只负责显示状态和取消。"""

    status = Signal(str)
    done = Signal(bool, str, list)

    def __init__(self, repo: str, target: Path, parent=None) -> None:
        super().__init__(parent)
        self._repo = repo
        self._target = Path(target)
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        try:
            files = texbuild.build(self._repo, self._target,
                                   status=self.status.emit, cancel=self._cancel)
            self.done.emit(True, "", [str(path) for path in files])
        except texbuild.Cancelled:
            self.done.emit(False, "已取消", [])
        except Exception as exc:        # noqa: BLE001 - 错误原样带回界面
            self.done.emit(False, str(exc) or type(exc).__name__, [])


class _ViewTask(QObject):
    """后台线程里读插件视图；结果通过信号回到界面线程。

    插件 API 是纯数据接口（`read_view` 返回 dict，不碰 Qt 对象）；放到后台
    是为了让「联网取索引」这类慢插件不冻结窗口。用 daemon 线程而不是
    QThread：退出应用时不必等一个卡在网络超时里的读请求。

    信号把 seq / 插件 / 视图一起带回来，接收方是 `PluginHostPage` 的绑定
    方法，Qt 会把跨线程的投递排进界面线程的队列。
    """

    done = Signal(int, str, str, object)
    failed = Signal(int, str, str, str)

    def __init__(self, registry, plugin_id: str, view_id: str, seq: int,
                 name: str) -> None:
        super().__init__()
        self._registry = registry
        self._plugin_id = plugin_id
        self._view_id = view_id
        self._seq = seq
        self._name = name

    def start(self) -> None:
        threading.Thread(target=self._run, name="plugin-view",
                         daemon=True).start()

    def _run(self) -> None:
        try:
            payload = self._registry.read_view(self._plugin_id, self._view_id)
        except Exception as exc:        # noqa: BLE001 - 原样带回界面
            log.warning("插件 %s 的视图读不出来", self._plugin_id, exc_info=True)
            self.failed.emit(self._seq, self._plugin_id, self._name,
                             "%s: %s" % (type(exc).__name__, exc))
            return
        self.done.emit(self._seq, self._plugin_id, self._name, payload)


class PluginHostPage(Page):
    """插件视图：搜索 + 分类 + 左列表 / 右详情。"""

    notice = Signal(str)
    load_finished = Signal(str, bool)   # plugin_id, 是否成功
    load_started = Signal(str)          # 刷新按钮：同样走后台 + 遮罩

    def __init__(self, registry=None, parent=None) -> None:
        super().__init__("插件", "", parent)
        self.registry = registry
        self.rows: list = []
        self._items: list[dict] = []
        self._filtered: list[dict] = []
        self._selected_key = None
        self._cards: dict[int, CardRow] = {}
        self._combos: dict[str, QComboBox] = {}
        self._facets: list[dict] = []
        self._allowed: tuple[str, ...] = ()
        self._search: QLineEdit | None = None
        self._count = None
        self._plugin_id = ""
        self._plugin_name = ""
        self._tex_worker = None
        self._tex_button = None
        self._tex_dialog = None
        self._load_seq = 0
        self._tasks: list[_ViewTask] = []
        # 正在读的是哪个 (插件, 视图)：重复点同一个插件不该再开一个线程。
        self._pending_key: tuple[str, str] | None = None
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(180)
        self._filter_timer.timeout.connect(self._apply_filter)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._stop_tex)

    def _stop_tex(self) -> None:
        worker = self._tex_worker
        if worker is not None and worker.isRunning():
            worker.cancel()
            worker.wait(15_000)

    @staticmethod
    def _open_external(url: str) -> None:
        if not QDesktopServices.openUrl(QUrl(url)):
            # 卡片看起来能点、点了却什么都不发生，是最难自己排查的一种失败。
            log.warning("打不开插件给出的链接：%s", url)

    # ------------------------------------------------------------- 入口
    def load_plugin(self, plugin_id: str, name: str = "") -> bool:
        """后台读视图，读完再渲染。

        返回 True 表示已排队（调用方应保留加载遮罩），False 表示没有视图、
        页面已经同步画好，直接切换即可。
        """
        views = self._views_for(plugin_id)
        if not views:
            self._load_seq += 1
            self._pending_key = None
            self._render_nothing(plugin_id, name)
            return False

        view_id = str(views[0]["id"])
        if self._pending_key == (plugin_id, view_id):
            # 已经在读了：重复点击（或切走又切回来）只被动等同一个结果，
            # 不再多起一个线程去联网。
            return True

        self._load_seq += 1
        seq = self._load_seq
        self._pending_key = (plugin_id, view_id)
        task = _ViewTask(self.registry, plugin_id, view_id, seq, name)
        task.done.connect(self._on_view_done)
        task.failed.connect(self._on_view_failed)
        self._tasks.append(task)
        task.start()
        return True

    def cancel_load(self) -> None:
        """离开插件页：让还没回来的结果失效，别把用户拉回插件页。"""
        self._load_seq += 1
        self._pending_key = None

    def _drop_task(self, task: "_ViewTask") -> None:
        try:
            self._tasks.remove(task)
        except ValueError:
            pass

    def _release_task(self) -> None:
        sender = self.sender()
        if isinstance(sender, _ViewTask):
            self._drop_task(sender)

    def _on_view_done(self, seq: int, plugin_id: str, name: str, payload) -> None:
        self._release_task()
        self._finish_load(seq, plugin_id, name, payload, "")

    def _on_view_failed(self, seq: int, plugin_id: str, name: str,
                        message: str) -> None:
        self._release_task()
        self._finish_load(seq, plugin_id, name, None, message)

    def _views_for(self, plugin_id: str) -> list[dict]:
        if self.registry is None:
            return []
        try:
            return [v for v in self.registry.views() if v["plugin"] == plugin_id]
        except Exception:              # noqa: BLE001 - 插件坏了别拖垮导航
            log.warning("取插件 %s 的视图失败", plugin_id, exc_info=True)
            return []

    def _finish_load(self, seq: int, plugin_id: str, name: str,
                     payload, error: str) -> None:
        if seq != self._load_seq:
            return                     # 用户已经切走或又点了别的插件
        self._pending_key = None
        ok = False
        try:
            if error:
                self._render_error(plugin_id, name, error)
            else:
                self._render_payload(plugin_id, name, payload)
                ok = True
        except Exception:              # noqa: BLE001 - 插件数据再怪也不能卡死宿主
            # 渲染在界面线程里跑；这里漏出去会让 load_finished 发不出去，
            # 遮罩就一直转下去，用户只能重启应用。
            log.exception("插件 %s 的视图渲染失败", plugin_id)
            try:
                self._render_error(plugin_id, name, "插件返回的数据没法显示")
            except Exception:          # noqa: BLE001 - 兜底也失败就只报错
                log.exception("渲染错误页也失败了：%s", plugin_id)
        finally:
            self.load_finished.emit(plugin_id, ok)

    # ------------------------------------------------------------- 渲染
    def _reset(self, plugin_id: str, name: str) -> None:
        self.clear()
        self.rows = []
        self._items = []
        self._filtered = []
        self._cards = {}
        self._combos = {}
        self._search = None
        self._count = None
        self._selected_key = None
        self._plugin_id = plugin_id
        self._plugin_name = name or plugin_id
        self.title.setText(name or plugin_id)
        self.subtitle.setText("")

    def _render_nothing(self, plugin_id: str, name: str) -> None:
        """没有可显示的视图：加载失败 / 被停用 / 真的没声明视图，分开说。"""
        self._reset(plugin_id, name)
        error = _load_failure(self.registry, plugin_id)
        if error:
            self.body.addWidget(EmptyState("插件没加载起来", error))
        elif (self.registry is not None
              and not self.registry.is_enabled(plugin_id, default=True)):
            self.body.addWidget(EmptyState(
                "插件已停用", "到插件中心把它启用，再回到这里"))
        else:
            self.body.addWidget(EmptyState("这个插件没有界面", ""))
        self.body.addStretch(1)

    def _render_error(self, plugin_id: str, name: str, message: str) -> None:
        self._reset(plugin_id, name)
        self.body.addWidget(EmptyState("插件没加载起来", message))
        self.body.addStretch(1)

    def _render_payload(self, plugin_id: str, name: str, payload: dict) -> None:
        self._reset(plugin_id, name)
        if not isinstance(payload, dict):
            self._render_error(plugin_id, name, "read_view 必须返回 dict")
            return

        items = payload.get("items") or []
        if not items:
            self.body.addWidget(EmptyState(payload.get("empty") or "没有内容", ""))
            self.body.addStretch(1)
            return

        manifest = None
        if self.registry is not None:
            manifest = next((m for m in self.registry.manifests()
                             if m.id == plugin_id), None)
        self._allowed = ((tuple(manifest.permissions.network)
                          + tuple(manifest.permissions.auth))
                         if manifest is not None else ())
        self._items = list(items)
        self._facets = list(payload.get("facets") or [])
        self.subtitle.setText(str(payload.get("subtitle") or ""))

        self._build_toolbar(payload)
        self._build_split()
        self._apply_filter()
        self._show_placeholder()

    # ------------------------------------------------------------- 搜索/分类
    def _build_toolbar(self, payload: dict) -> None:
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        search = QLineEdit()
        search.setFont(theme.font(8.5))
        search.setFixedHeight(30)
        search.setClearButtonEnabled(True)
        search.setPlaceholderText(
            translate(str(payload.get("search") or "搜索…")))
        search.setStyleSheet(
            "QLineEdit { color: %s; background: %s; border: 1px solid %s;"
            " border-radius: 9px; padding: 0 10px; }"
            "QLineEdit:focus { border-color: %s; }"
            % (theme.TEXT.name(), theme.ink(8), theme.ink(18),
               theme.ACCENT.name()))
        search.textChanged.connect(self._queue_filter)
        toolbar.addWidget(search, 1)
        self._search = search

        for facet in self._facets[:2]:
            facet_id = str(facet.get("id") or "")
            if not facet_id:
                continue
            combo = QComboBox()
            combo.setFont(theme.font(8))
            combo.setFixedHeight(30)
            combo.setStyleSheet(
                "QComboBox { color: %s; background: %s; border: 1px solid %s;"
                " border-radius: 9px; padding: 0 8px; }"
                "QComboBox::drop-down { border: none; width: 18px; }"
                % (theme.TEXT.name(), theme.ink(8), theme.ink(18)))
            label = translate(str(facet.get("label") or facet_id))
            toolbar.addWidget(_muted(label, 8))
            combo.addItem(translate("全部"), "")
            for option in facet.get("options") or []:
                value = str(option.get("value") or "")
                combo.addItem(translate(str(option.get("label") or value)), value)
            combo.currentIndexChanged.connect(self._apply_filter)
            toolbar.addWidget(combo)
            self._combos[facet_id] = combo

        self._count = _muted("", 8)
        toolbar.addWidget(self._count)
        refresh = QPushButton(translate("刷新"))
        refresh.setFont(theme.font(8))
        refresh.setFixedHeight(30)
        refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        refresh.setToolTip(translate(
            "重新读取列表；作者/Star 会在后台抓取完成后出现"))
        refresh.setStyleSheet(
            "QPushButton { color: %s; background: %s; border: 1px solid %s;"
            " border-radius: 9px; padding: 0 12px; }"
            "QPushButton:hover { background: %s; }"
            % (theme.TEXT.name(), theme.ink(8), theme.ink(18),
               theme.ink(12)))
        refresh.clicked.connect(self._reload_view)
        toolbar.addWidget(refresh)
        self.body.addLayout(toolbar)

    # ------------------------------------------------------------- 分栏
    def _build_split(self) -> None:
        # 页面本身不再整体滚动：左右两栏各管各的滚动。
        self.scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(0)
        splitter.setStyleSheet(
            "QSplitter::handle { background: transparent; }")

        self.list_scroll = QScrollArea()
        self.list_scroll.setWidgetResizable(True)
        self.list_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.list_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_scroll.setStyleSheet(theme.render_qss(theme.SCROLL_QSS))
        self.list_scroll.viewport().setAutoFillBackground(False)
        self.list_scroll.viewport().setStyleSheet("background: transparent;")
        self.list_content = QWidget()
        self.list_content.setStyleSheet("background: transparent;")
        self.list_body = QVBoxLayout(self.list_content)
        self.list_body.setContentsMargins(0, 0, 8, 8)
        self.list_body.setSpacing(10)
        self.list_scroll.setMinimumWidth(500)
        self.list_scroll.setWidget(self.list_content)
        splitter.addWidget(self.list_scroll)

        self.detail_scroll = QScrollArea()
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.detail_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.detail_scroll.setStyleSheet(theme.render_qss(theme.SCROLL_QSS))
        self.detail_scroll.viewport().setAutoFillBackground(False)
        self.detail_scroll.viewport().setStyleSheet("background: transparent;")
        self.detail_content = QWidget()
        self.detail_content.setStyleSheet("background: transparent;")
        self.detail_body = QVBoxLayout(self.detail_content)
        self.detail_body.setContentsMargins(6, 0, 8, 8)
        self.detail_body.setSpacing(10)
        self.detail_scroll.setMinimumWidth(300)
        self.detail_scroll.setWidget(self.detail_content)
        splitter.addWidget(self.detail_scroll)

        splitter.setStretchFactor(0, 6)
        splitter.setStretchFactor(1, 5)
        splitter.setSizes([520, 360])
        self.body.addWidget(splitter, 1)

    def _reload_view(self) -> None:
        """刷新按钮：和首次进入一样走后台读取，慢插件不再冻住窗口。"""
        if not self._plugin_id:
            return
        if self.load_plugin(self._plugin_id, self._plugin_name):
            self.load_started.emit(self._plugin_id)

    def show_timeout(self, plugin_id: str, name: str = "") -> None:
        """后台读太久没回来：给一张说明页，别让「加载中」一直转下去。"""
        self._reset(plugin_id, name)
        self.body.addWidget(EmptyState(
            "加载超时", "插件一直没返回数据。可以点上面的刷新再试一次，"
                        "或者去插件中心看看它的状态。"))
        self.body.addStretch(1)

    def _queue_filter(self) -> None:
        if self._search is not None:
            self._filter_timer.start()

    @staticmethod
    def _haystack(item: dict) -> str:
        parts = [item.get("title"), item.get("subtitle"),
                 item.get("note"), item.get("badge"), item.get("url"),
                 item.get("search")]
        detail = item.get("detail") or {}
        parts.append(detail.get("description"))
        for pair in detail.get("fields") or []:
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                parts.extend(pair)
        for link in detail.get("links") or []:
            if isinstance(link, dict):
                parts.append(link.get("label"))
        parts.extend((item.get("facets") or {}).values())
        return " ".join(str(part) for part in parts if part).casefold()

    def _apply_filter(self, *_args) -> None:
        if self._search is None:
            return
        text = self._search.text().strip().casefold()
        chosen = {facet_id: str(combo.currentData() or "")
                  for facet_id, combo in self._combos.items()}
        filtered = []
        for item in self._items:
            facets = item.get("facets") or {}
            if any(value and str(facets.get(facet_id) or "") != value
                   for facet_id, value in chosen.items()):
                continue
            if text and text not in self._haystack(item):
                continue
            filtered.append(item)
        self._filtered = filtered
        if self._count is not None:
            self._count.setText(translate("共 %d 项") % len(filtered))
        self._render_list()
        if (self._selected_key is not None
                and all(id(item) != self._selected_key for item in filtered)):
            self._show_placeholder()

    def _render_list(self) -> None:
        _drop_layout(self.list_body)
        self.rows = []
        self._cards = {}
        if not self._filtered:
            self.list_body.addWidget(EmptyState(
                translate("没有匹配的资料"),
                translate("换个关键词或分类试试")))
            self.list_body.addStretch(1)
            return
        for item in self._filtered:
            note = str(item.get("note") or "")
            if item.get("badge"):
                note = translate(str(item["badge"]))
                if item.get("stars") is not None:
                    try:
                        note += " · ★ %d" % int(item["stars"])
                    except (TypeError, ValueError):
                        pass
            row = CardRow(str(item.get("title") or ""),
                          str(item.get("subtitle") or ""),
                          note,
                          interactive=True, chevron=True, elide=True)
            row.clicked.connect(lambda i=item, r=row: self._select(i, r))
            if self._selected_key == id(item):
                row.set_selected(True)
            self.rows.append(row)
            self._cards[id(item)] = row
            self.list_body.addWidget(row)
        self.list_body.addStretch(1)

    def _select(self, item: dict, row: CardRow) -> None:
        previous = self._cards.get(self._selected_key)
        if previous is not None and previous is not row:
            try:
                previous.set_selected(False)
            except RuntimeError:
                pass
        self._selected_key = id(item)
        try:
            row.set_selected(True)
        except RuntimeError:
            pass
        self._render_detail(item)

    # ------------------------------------------------------------- 详情
    def _show_placeholder(self) -> None:
        _drop_layout(self.detail_body)
        self.detail_body.addWidget(EmptyState(
            translate("从左边选一条资料"),
            translate("点开后显示仓库、作者、Star 和下载入口")))
        self.detail_body.addStretch(1)
        self._selected_key = None

    def _render_detail(self, item: dict) -> None:
        _drop_layout(self.detail_body)
        detail = item.get("detail") or {}

        top = QHBoxLayout()
        top.setSpacing(8)
        for link in detail.get("links") or []:
            if not isinstance(link, dict):
                continue
            url = str(link.get("url") or "")
            if not _plugin_url_allowed(url, self._allowed):
                continue
            label = str(link.get("label") or url)
            button = QPushButton(translate(label))
            button.setFont(theme.font(8))
            button.setFixedHeight(28)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setStyleSheet(
                "QPushButton { color: %s; background: %s;"
                " border: 1px solid %s; border-radius: 14px; padding: 0 12px; }"
                "QPushButton:hover { background: %s; }"
                % (theme.ACCENT.name(), theme.ink(8), theme.ink(18),
                   theme.ink(12)))
            button.clicked.connect(
                lambda _=False, target=url: self._open_external(target))
            top.addWidget(button)
        top.addStretch(1)
        self.detail_body.addLayout(top)

        title = _label(str(item.get("title") or ""), 13,
                       weight=QFont.Weight.DemiBold)
        title.setWordWrap(True)
        self.detail_body.addWidget(title)

        meta = _muted(str(item.get("subtitle") or ""), 8.5)
        meta.setWordWrap(True)
        self.detail_body.addWidget(meta)

        description = str(detail.get("description") or "")
        if description:
            body = _label(description, 9)
            body.setWordWrap(True)
            self.detail_body.addWidget(body)

        fields = []
        for pair in detail.get("fields") or []:
            if (isinstance(pair, (list, tuple)) and len(pair) == 2
                    and str(pair[1] or "").strip()):
                fields.append((str(pair[0]), str(pair[1])))
        if fields:
            grid = QGridLayout()
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(7)
            grid.setColumnStretch(1, 1)
            for index, (key, value) in enumerate(fields):
                key_label = _muted(translate(key), 8)
                key_label.setFixedWidth(46)
                key_label.setAlignment(
                    Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
                value_label = _label(value, 8.5)
                value_label.setWordWrap(True)
                value_label.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextSelectableByMouse)
                grid.addWidget(key_label, index, 0)
                grid.addWidget(value_label, index, 1)
            self.detail_body.addLayout(grid)

        notice = str(detail.get("notice") or "")
        if notice:
            hint = _muted(translate(notice), 8)
            hint.setWordWrap(True)
            self.detail_body.addWidget(hint)

        tabs = [tab for tab in detail.get("tabs") or []
                if isinstance(tab, dict) and str(tab.get("markdown") or "").strip()]
        if tabs:
            row = QHBoxLayout()
            row.setSpacing(6)
            browser = QTextBrowser()
            browser.setOpenExternalLinks(True)
            browser.setReadOnly(True)
            browser.setMinimumHeight(260)
            browser.setStyleSheet(
                "QTextBrowser { color: %s; background: %s;"
                " border: 1px solid %s; border-radius: 10px; padding: 8px; }"
                % (theme.TEXT.name(), theme.ink(4), theme.ink(12)))
            buttons = []

            def show(tab, button):
                browser.setMarkdown(str(tab.get("markdown") or ""))
                browser.verticalScrollBar().setValue(0)
                for other in buttons:
                    other.setChecked(other is button)

            for tab in tabs:
                button = QPushButton(translate(str(tab.get("label") or "")))
                button.setCheckable(True)
                button.setFont(theme.font(8))
                button.setFixedHeight(26)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.setStyleSheet(
                    "QPushButton { color: %s; background: transparent;"
                    " border: 1px solid transparent; border-radius: 8px;"
                    " padding: 0 10px; }"
                    "QPushButton:hover { background: %s; }"
                    "QPushButton:checked { color: %s; background: %s;"
                    " border-color: %s; }"
                    % (theme.TEXT_MUTED.name(), theme.ink(8),
                       theme.ACCENT.name(), theme.ink(10),
                       theme.ink(18)))
                button.clicked.connect(
                    lambda _=False, t=tab, b=button: show(t, b))
                buttons.append(button)
                row.addWidget(button)
            row.addStretch(1)
            self.detail_body.addLayout(row)
            self.detail_body.addWidget(browser)
            buttons[0].setChecked(True)
            browser.setMarkdown(str(tabs[0]["markdown"]))

        spec = detail.get("compile")
        if (isinstance(spec, dict)
                and texbuild.repo_name(str(spec.get("repo") or ""))):
            row = QHBoxLayout()
            button = QPushButton(translate("编译 PDF"))
            button.setFont(theme.font(8))
            button.setFixedHeight(28)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(translate(
                "下载仓库里的 LaTeX 源码并在本机编译；需要 TeX Live（xelatex）"))
            button.setStyleSheet(
                "QPushButton { color: #FFFFFF; background: %s; border: none;"
                " border-radius: 14px; padding: 0 16px; }"
                "QPushButton:hover { background: %s; }"
                "QPushButton:disabled { color: %s; background: %s; }"
                % (theme.ACCENT.name(), theme.accent_hover(),
                   theme.ink(45), theme.ink(18)))
            button.clicked.connect(
                lambda _=False, s=spec, b=button: self._start_compile(s, b))
            row.addWidget(button)
            row.addStretch(1)
            self.detail_body.addLayout(row)

        self.detail_body.addStretch(1)
        self.detail_scroll.verticalScrollBar().setValue(0)

    # ------------------------------------------------------------ 编译 PDF
    def _start_compile(self, spec: dict, button: QPushButton) -> None:
        if self._tex_worker is not None and self._tex_worker.isRunning():
            self.notice.emit(translate("正在编译上一个 PDF，请稍等"))
            return
        if shutil.which("xelatex") is None:
            self.notice.emit(translate(
                "本机没有 xelatex，无法编译。请先安装 TeX Live 或 MacTeX。"))
            return
        folder = QFileDialog.getExistingDirectory(
            self, translate("选择保存 PDF 的文件夹"), str(paths.download_dir()))
        if not folder:
            return
        dialog, label = self._open_compile_dialog(spec)
        worker = _TexWorker(str(spec.get("repo") or ""), Path(folder), self)
        self._tex_worker = worker
        self._tex_button = button
        worker.status.connect(label.setText)
        worker.done.connect(self._on_tex_done)
        worker.finished.connect(worker.deleteLater)
        button.setEnabled(False)
        worker.start()
        dialog.show()

    def _open_compile_dialog(self, spec: dict):
        dialog = QDialog(self)
        dialog.setWindowTitle(
            translate("编译 PDF · %s") % str(spec.get("name") or "notes"))
        dialog.setMinimumWidth(460)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)
        label = QLabel(translate("正在准备…"))
        label.setWordWrap(True)
        layout.addWidget(label)
        bar = QProgressBar(dialog)
        bar.setRange(0, 0)
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        layout.addWidget(bar)
        tip = QLabel(translate("编译可能要几分钟，期间可以继续用其它页面。"))
        tip.setWordWrap(True)
        tip.setStyleSheet("color: %s;" % theme.ink(55))
        layout.addWidget(tip)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton(translate("取消"))
        cancel.setFixedHeight(28)
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.clicked.connect(self._cancel_compile)
        row.addWidget(cancel)
        layout.addLayout(row)
        dialog.rejected.connect(self._cancel_compile)
        self._tex_dialog = dialog
        return dialog, label

    def _cancel_compile(self) -> None:
        worker = self._tex_worker
        if worker is not None and worker.isRunning():
            worker.cancel()

    def _on_tex_done(self, ok: bool, message: str, files: list) -> None:
        dialog, self._tex_dialog = self._tex_dialog, None
        if dialog is not None:
            try:
                dialog.accept()
                dialog.deleteLater()
            except RuntimeError:
                pass
        button, self._tex_button = self._tex_button, None
        if button is not None:
            try:
                button.setEnabled(True)
            except RuntimeError:
                pass
        self._tex_worker = None
        if ok:
            folder = str(Path(files[0]).parent) if files else ""
            self.notice.emit(translate("已保存 %d 个 PDF 到 %s")
                             % (len(files), folder))
        else:
            self.notice.emit(translate("编译失败：%s") % (message or "未知原因"))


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
        self.courses = AgendaPage()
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
        self.settings_page = SettingsView(self._settings, registry=self.registry)
        self.settings_page.changed.connect(self._on_settings_changed)
        self.settings_page.logged_in.connect(lambda _mode: self._request_refresh())
        self.settings_page.logged_out.connect(lambda _mode: self._request_refresh())
        self.settings_page.export_requested.connect(self.export_requested.emit)
        self.plugin_page = PluginHostPage(self.registry)
        self.plugin_page.notice.connect(self.toast)
        self.plugin_page.load_finished.connect(self._on_plugin_loaded)
        self.plugin_page.load_started.connect(self._on_plugin_reload)
        self.settings_page.language_changed.connect(
            lambda _code: self._on_language_switched())
        self.convert = ConvertPage(self.registry, self._settings)
        self.ai_chat = AiChatPage(self.registry, self._settings)
        self.ai_chat.open_settings.connect(
            lambda: self.open_page("settings"))

        for page in (self.today, self.courses, self.assignments, self.messages,
                     self.plugins, self.settings_page, self.plugin_page,
                     self.convert, self.ai_chat):
            self.stack.addWidget(page)
        self._pages = {"today": self.today, "courses": self.courses,
                       "assign": self.assignments, "messages": self.messages,
                       "plugins": self.plugins, "settings": self.settings_page}

        # 慢插件读数据时盖住主内容区；120ms 之前的加载不显示，避免闪一下。
        self.loading = LoadingOverlay(self.stack)
        self._pending_plugin = ""
        self._pending_name = ""
        self._loading_timer = QTimer(self)
        self._loading_timer.setSingleShot(True)
        self._loading_timer.setInterval(120)
        self._loading_timer.timeout.connect(self._show_loading)
        # 插件可能卡在一个永不返回的网络上；超过这个时间就收起遮罩改成
        # 说明页，不能让「加载中」变成永久状态。
        self._load_watchdog = QTimer(self)
        self._load_watchdog.setSingleShot(True)
        self._load_watchdog.setInterval(_LOAD_TIMEOUT_MS)
        self._load_watchdog.timeout.connect(self._on_load_timeout)

        self._shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self._shortcut.activated.connect(self._focus_search)

        self._reload_plugins()
        self.open_page("today")
        localize_widget(self)          # 英文模式下把首次构建的文案统一翻译
        # 首次使用的全 APP 导览（ui/coach.py）：等窗口真正显示出来再开讲，
        # 构造时控件还没有几何，蒙版的洞会画在左上角。
        self._tour = None
        self._tour_return = ""
        self._app_tour_pending = not bool(
            getattr(self._settings, "app_tour_seen", False))

    def _apply_window_title(self) -> None:
        self.setWindowTitle("Vesper Board" if i18n.LANG == "en" else "晚星看板")

    def showEvent(self, event) -> None:            # noqa: N802
        super().showEvent(event)
        if self._app_tour_pending:
            self._app_tour_pending = False
            QTimer.singleShot(0, self._show_app_tour)

    def resizeEvent(self, event) -> None:          # noqa: N802
        super().resizeEvent(event)
        if self._tour is not None:
            self._tour.setGeometry(self.rect())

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
    def _reload_plugins(self) -> None:
        manifests = self.plugins.installed()
        self.sidebar.set_plugins([(m.id, m.name) for m in manifests])
        self.plugins.refresh()
        # 正停在一个被卸载/停用的插件页上时，别把用户留在一张空页里。
        if self._current_key.startswith("plugin:"):
            current = self._current_key.split(":", 1)[1]
            if current not in {m.id for m in manifests}:
                self.open_page("plugins")

    def _plugin_view(self, plugin_id: str) -> tuple[str, str]:
        """第一个视图的 (类型, id)；决定点开插件时用哪张页面。

        插件加载失败时 `views()` 里根本没有它，这里返回空——调用方会退回
        `PluginHostPage`（插件托管页，不是插件中心），由它把 `entry.error`
        摆出来，不会显示成「没有界面」。
        """
        if self.registry is None:
            return "", ""
        try:
            views = [v for v in self.registry.views() if v["plugin"] == plugin_id]
        except Exception:                  # noqa: BLE001 - 插件坏了别拖垮导航
            return "", ""
        if not views:
            return "", ""
        return str(views[0].get("kind") or ""), str(views[0].get("id") or "")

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

    def _on_language_switched(self) -> None:
        """切语言：静态文案重译之外，数据行（成绩/列表）也按新语言重建——
        不刷新的话旧卡片会一直挂着旧语言（用户实测：「成绩」残留）。"""
        localize_widget(self)
        self.convert.refresh_language()
        self.courses.refresh_language()
        if self._snapshot is not None:
            self.apply_snapshot(self._snapshot)

    def _on_settings_changed(self) -> None:
        # 不在这里落盘：设置页自己有 250ms 防抖保存，Dock 也会在大约 400ms
        # 后补一次。拖动滑块时每次 tick 都 save() 就是几十次 AES-GCM 写盘（审计 O4）。
        # Dock 负责把新设置应用到悬浮球、主题和 worker；Shell 只转发信号。
        self.settings_changed.emit()
        self._apply_window_title()
        localize_widget(self)          # 语言切换后立刻重译/还原
        # 自绘控件（形象卡片、周视图的星期名）与按数据拼的行，英文层都够不着：
        # 切语言后各自重建一遍。
        self.convert.refresh_language()
        self.courses.refresh_language()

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
        if not key.startswith("plugin:"):
            # 离开插件页：还没回来的后台读取作废，遮罩也收起。
            self._cancel_plugin_load()

        if key.startswith("plugin:"):
            plugin_id = key.split(":", 1)[1]
            self.sidebar.set_active("")
            name = plugin_id
            for manifest in (self.registry.manifests() if self.registry else []):
                if manifest.id == plugin_id:
                    name = manifest.name
                    break
            kind, view_id = self._plugin_view(plugin_id)
            if kind == "convert":
                # 转换页是宿主实现的：格式表是纯数据，读得很快，不需要遮罩。
                self._cancel_plugin_load()
                self.convert.set_plugin(plugin_id, view_id)
                page = self.convert
                self.stack.setCurrentWidget(page)
                self._current_key = key
                localize_widget(page)
                return
            if kind == "chat":
                # AI 助手同款：页面在宿主，插件只贡献侧栏入口。
                self._cancel_plugin_load()
                self.ai_chat.set_plugin(plugin_id, view_id)
                page = self.ai_chat
                self.stack.setCurrentWidget(page)
                self._current_key = key
                localize_widget(page)
                return

            # 先留在原页面上把遮罩盖好，等后台读完再切过去；这样用户不会
            # 看到一张正在被清空的插件页。
            self._current_key = key
            if not self.plugin_page.load_plugin(plugin_id, name):
                self._clear_loading()
                self.stack.setCurrentWidget(self.plugin_page)
                localize_widget(self.plugin_page)
                return
            self._begin_loading(plugin_id, name)
            return
        if key == "tour":
            # 「使用引导」不是页面：点亮导览浮层，停在当前页不动。
            self._show_app_tour(force=True)
            return
        page = self._pages.get(key)
        if page is None:
            log.warning("导航到未知页面：%s", key)
            return
        self.sidebar.set_active(key)
        self.stack.setCurrentWidget(page)
        self._current_key = key
        localize_widget(page)

    # ------------------------------------------------------------ 首次引导
    def _app_tour_steps(self) -> list[tuple]:
        """全 APP 的首次导览：顺着侧栏把各页面走一遍。

        步骤是 ``(标题, 正文段, 目标, 页面 key)``——渲染时经 open_page 先切
        到那一页再指，蒙版本身盖在窗口上不动。文件处理这类能力是插件、
        不一定装着，所以这一步指向插件中心，而不是替用户假定它存在。
        """
        steps: list[tuple] = [
            ("欢迎来到晚星看板",
             ("作业、课表、消息都收在这块板子里。左边一栏是各个页面的入口，"
              "按 Ctrl K 全局搜索；不用的时候关掉窗口，悬浮球还在。",),
             self.sidebar, None),
            ("作业在这里交",
             ("点开一条作业能看详情、交作业、存附件。快到期的排在前面，"
              "悬浮球也会提前提醒。",),
             self.assignments, "assign"),
            ("通知、公告和成绩",
             ("新消息在这里攒着，看过自动记已读；成绩发布也会送进来。"
              "侧栏的角标就是未读数。",),
             self.messages, "messages"),
            ("别的能力在插件中心",
             ("文件处理这类能力以插件提供：到「插件中心」挑选安装，"
              "装好就会出现在侧栏。",),
             self.sidebar._items["plugins"], "plugins"),
            ("外观、语言和账号",
             ("深浅色主题、中英文、登录状态都在设置里。"
              "左下角点头像可以直达账号设置。",),
             self.sidebar._items["settings"], "settings"),
        ]
        return steps

    def _show_app_tour(self, force: bool = False) -> None:
        """首次使用盖上蒙版讲几步；`force` 是从侧栏「使用引导」再点开的。"""
        if self._tour is not None:
            return
        if not force and getattr(self._settings, "app_tour_seen", False):
            return
        self._tour_return = self._current_key
        coach = Coach(self, self._app_tour_steps(), goto=self.open_page)
        coach.setGeometry(self.rect())
        coach.closed.connect(self._close_app_tour)
        self._tour = coach
        coach.show()
        coach.raise_()

    def _close_app_tour(self) -> None:
        tour = self._tour
        self._tour = None
        if tour is not None:
            tour.hide()
            tour.setParent(None)
            tour.deleteLater()
        # 引导带着用户翻了几页：看完回到出发页，别把人撂在设置里。
        # 插件页不回跳（可能要重新加载），停在当前页就好。
        if getattr(self, "_tour_return", "") in self._pages:
            self.open_page(self._tour_return)
        if not getattr(self._settings, "app_tour_seen", False):
            self._settings.app_tour_seen = True
            self._settings.save()

    # ------------------------------------------------------------ 插件加载
    def _begin_loading(self, plugin_id: str, name: str = "") -> None:
        self._pending_plugin = plugin_id
        self._pending_name = name or plugin_id
        self._loading_timer.start()
        self._load_watchdog.start()

    def _show_loading(self) -> None:
        if not self._pending_plugin:
            return
        self.loading.show_over(self.stack.currentWidget(),
                               translate("加载中"))

    def _on_plugin_reload(self, plugin_id: str) -> None:
        """插件页自己发起的刷新：还在这个页面上，同样给遮罩和超时。"""
        if self._current_key != "plugin:" + plugin_id:
            return
        name = self._plugin_name(plugin_id)
        self._begin_loading(plugin_id, name)

    def _plugin_name(self, plugin_id: str) -> str:
        for manifest in (self.registry.manifests() if self.registry else []):
            if manifest.id == plugin_id:
                return manifest.name
        return plugin_id

    def _on_plugin_loaded(self, plugin_id: str, _ok: bool) -> None:
        if plugin_id != self._pending_plugin:
            return                     # 已经切到别的插件/页面，别把人拽回来
        self._pending_plugin = ""
        self._pending_name = ""
        self._loading_timer.stop()
        self._load_watchdog.stop()
        if self._current_key == "plugin:" + plugin_id:
            self.stack.setCurrentWidget(self.plugin_page)
            localize_widget(self.plugin_page)
        self.loading.hide_over()

    def _on_load_timeout(self) -> None:
        plugin_id = self._pending_plugin
        if not plugin_id:
            return
        log.warning("插件 %s 的视图读取超过 %d 秒", plugin_id,
                    _LOAD_TIMEOUT_MS // 1000)
        name = self._pending_name
        # 结果作废：之后再回来也不能把用户从正在看的页面拽走。
        self._pending_plugin = ""
        self._pending_name = ""
        self._loading_timer.stop()
        self.loading.hide_over()
        self.plugin_page.cancel_load()
        self.plugin_page.show_timeout(plugin_id, name)
        self.stack.setCurrentWidget(self.plugin_page)
        self._current_key = "plugin:" + plugin_id
        localize_widget(self.plugin_page)

    def _clear_loading(self) -> None:
        self._pending_plugin = ""
        self._pending_name = ""
        self._loading_timer.stop()
        self._load_watchdog.stop()
        self.loading.hide_over()

    def _cancel_plugin_load(self) -> None:
        self._clear_loading()
        self.plugin_page.cancel_load()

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
            page.results_box.addWidget(EmptyState("没有匹配的条目", ""))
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
        # 部分课程加载失败：canvas_ok 仍是 True，但用户必须知道少了东西
        if getattr(view, "canvas_partial", None):
            self.toast("部分课程作业未加载（%d 门）：%s"
                       % (len(view.canvas_partial),
                          "；".join(view.canvas_partial[:2])))
        self._index = self._build_index(view)
        localize_widget(self)          # 动态内容（列表/角标/分数）也要翻译

    def _build_index(self, snap: Snapshot) -> list[tuple[str, str, str, str, str]]:
        """搜索索引只放在内存里：标题是用户数据，不落盘。"""
        index: list[tuple[str, str, str, str, str]] = []
        for assignment in snap.assignments:
            index.append(("作业", assignment.title, assignment.course_name,
                          "assign", assignment.html_url))
        for lesson in snap.lessons_week or snap.lessons:
            index.append(("日程", lesson.title,
                          " ".join(x for x in (lesson.location, lesson.teacher) if x),
                          "courses", ""))
        for notice in snap.notices:
            index.append(("消息", notice.title, notice.course or notice.source,
                          "messages", notice.url))
        for grade in snap.grades:
            index.append(("成绩", grade.name, _score_text(grade), "messages", ""))
        for key, target in (("今天", "today"), ("日程", "courses"), ("作业", "assign"),
                            ("消息", "messages"), ("插件中心", "plugins"),
                            ("设置", "settings")):
            index.append(("页面", key, "", target, ""))
        return index
