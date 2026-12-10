"""设置页：单层分段导航 + 玻璃卡片 + 统一行高的原生设置界面。

旧实现把 `ui/settings_page.py` 整页嵌进来看起来像两层侧栏、控件左一堆右一堆。
这里按 Apple / Fluent 的设置页惯例重做：

* 顶部只有一层分段导航（常规 / 账号 / 作业 / 高级）；
* 每个分组是一张 18px 玻璃卡片，行高统一 48px；
* 左侧标题 + 说明，右侧控件右对齐；
* 开关统一用 iOS 式 Switch，按钮统一胶囊；
* 「常规」里的外观只有一张卡：先悬浮球（形象、大小、柔光、角标、层级），
  再主窗口（字号、主题），同类的项挨在一起；语言单独一张卡。
  导入的形象会多占一行，所以内容超出时允许纵向滚动。
"""

from __future__ import annotations

import logging
import re
import sys
import time
from pathlib import Path

from PySide6.QtCore import QProcess, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QButtonGroup, QComboBox, QFileDialog, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QProgressDialog, QPushButton,
    QSlider, QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

from ... import campus, paths, security, session as session_store, update_trust, vault
from ...autostart import is_enabled as autostart_enabled, set_enabled as set_autostart
from ...i18n import set_language, t, zh
from ...redact import redact_sensitive_data
from ...settings import Settings
from ...version import VERSION, version_line, version_tuple
from .. import theme
from ..kit import Page, _hline, _label, _muted
from ..localize import translate
from ..updates import (
    RELEASES_URL, _ConnectionCheck, _DownloadUpdate, _ReleaseAssets,
    _UpdateCheck, safe_release_url,
)
from ..skin_picker import SkinPicker

log = logging.getLogger("wsdock.settings")

try:
    from ..login import LoginWindow, clear_web_sessions
    WEB_LOGIN = True
except Exception:                       # pragma: no cover - env dependent
    LoginWindow = None                  # type: ignore[assignment]
    clear_web_sessions = None           # type: ignore[assignment]
    WEB_LOGIN = False

SECTIONS = ("常规", "账号", "作业", "高级")
# 显示文案与内部键分开：改「常规」这类文案不会把持久化/跳转用的键一起改坏。
SECTION_KEYS = ("general", "account", "assign", "advanced")
_RUNNING_CHECKS: set = set()


# ---------------------------------------------------------------- 基础控件
class Switch(QAbstractButton):
    """iOS 式开关：40x24 的轨道 + 会滑动的白色圆点。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(42, 24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(42, 24)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        on = self.isChecked()
        track = QRectF(1, 2, 40, 20)
        if on:
            painter.setBrush(theme.ACCENT)
        elif theme.is_light():
            painter.setBrush(QColor(20, 26, 38, 40))
        else:
            painter.setBrush(QColor(255, 255, 255, 34))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(track, 10, 10)
        painter.setBrush(QColor(255, 255, 255))
        painter.drawEllipse(QRectF(21 if on else 3, 3, 18, 18))
        painter.end()


def _pill(text: str, slot, kind: str = "neutral") -> QPushButton:
    btn = QPushButton(text)
    btn.setFont(theme.font(8.5))
    btn.setFixedHeight(30)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if kind == "primary":
        qss = ("QPushButton { color: white; background: %s; border: none;"
               " border-radius: 15px; padding: 0 16px; }"
               "QPushButton:hover { background: %s; }"
               "QPushButton:disabled { background: __INK18__; color: __TEXT__; }"
               % (theme.ACCENT.name(), theme.accent_hover()))
    elif kind == "danger":
        qss = ("QPushButton { color: %s; background: transparent;"
               " border: 1px solid rgba(255,69,58,0.35); border-radius: 15px;"
               " padding: 0 14px; }"
               "QPushButton:hover { background: rgba(255,69,58,0.12); }"
               % theme.DANGER.name())
    else:
        qss = ("QPushButton { color: __TEXT__; background: __INK10__;"
               " border: 1px solid __INK18__; border-radius: 15px;"
               " padding: 0 14px; }"
               "QPushButton:hover { background: __INK20__; }")
    btn.setStyleSheet(qss)
    if slot is not None:
        btn.clicked.connect(slot)
    return btn


def _combo(items: list[tuple[str, object]]) -> QComboBox:
    box = QComboBox()
    for label, value in items:
        box.addItem(label, value)
    box.setFont(theme.font(8.5))
    box.setFixedHeight(30)
    box.setMinimumWidth(190)
    box.setCursor(Qt.CursorShape.PointingHandCursor)
    box.setStyleSheet(
        "QComboBox { background: __INK10__; border: 1px solid __INK18__;"
        " border-radius: 15px; padding: 0 12px; color: __TEXT__; }"
        "QComboBox:hover { background: __INK16__; }"
        "QComboBox QAbstractItemView { background: __CARD__; color: __TEXT__;"
        " selection-background-color: __ACCENT__; border: 1px solid __INK18__; }")
    return box


def _spin(maximum: int, suffix_key: str = "", minimum: int = 0) -> QSpinBox:
    """`suffix_key` 是 i18n 的键而不是成品文字：切语言时 `_sync_suffixes()`
    会拿它重设一次（英文层只翻控件文字，不碰 QSpinBox 的后缀）。"""
    box = QSpinBox()
    box.setRange(minimum, maximum)
    if suffix_key:
        box.setSuffix(" " + t(suffix_key))
        box.setProperty("vb_suffix_zh", suffix_key)
    box.setFont(theme.font(8.5))
    box.setFixedHeight(30)
    box.setMinimumWidth(104)
    box.setStyleSheet(
        "QSpinBox { background: __INK10__; border: 1px solid __INK18__;"
        " border-radius: 8px; padding: 0 8px; color: __TEXT__; }")
    return box


class _Segmented(QWidget):
    """三挡选择器（字号小/中/大）。"""

    changed = Signal(str)

    def __init__(self, items: list[tuple[str, str]], parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("segmented")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "QWidget#segmented { background: __INK6__; border: 1px solid __INK12__;"
            " border-radius: 10px; }")
        box = QHBoxLayout(self)
        box.setContentsMargins(3, 3, 3, 3)
        box.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._values: dict[int, str] = {}
        for index, (label, value) in enumerate(items):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setFont(theme.font(8.5))
            btn.setFixedHeight(26)
            btn.setMinimumWidth(52)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                "QPushButton { color: __MUTED__; background: transparent;"
                " border: none; border-radius: 7px; padding: 0 10px; }"
                "QPushButton:hover { color: __TEXT__; }"
                "QPushButton:checked { color: __TEXT__; background: __INK14__; }")
            self._group.addButton(btn, index)
            self._values[index] = value
            box.addWidget(btn)
        self._group.idClicked.connect(
            lambda index: self.changed.emit(self._values[index]))

    def value(self) -> str:
        index = self._group.checkedId()
        return self._values.get(index, "small")

    def set_value(self, value: str) -> None:
        for index, item in self._values.items():
            if item == str(value):
                button = self._group.button(index)
                if button is not None:
                    button.setChecked(True)
                return


class SettingsRow(QWidget):
    """一行设置：左侧标题，右侧控件。"""

    def __init__(self, title: str, control: QWidget | None, parent=None) -> None:
        super().__init__(parent)
        self.title = title       # 布局顺序的断言用；渲染走的仍是下面那个 label
        self.setMinimumHeight(48)
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 8, 16, 8)
        row.setSpacing(16)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(_label(title, 9))
        row.addLayout(col, 1)
        if control is not None:
            row.addWidget(control, 0, Qt.AlignmentFlag.AlignRight
                           | Qt.AlignmentFlag.AlignVCenter)


class SettingsGroup(QWidget):
    """一个分组：小标题 + 玻璃卡片。"""

    def __init__(self, title: str = "", parent=None) -> None:
        super().__init__(parent)
        self.title = title       # 同 SettingsRow：给测试断言分组顺序用
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        if title:
            layout.addWidget(_label(title, 8.5, weight=QFont.Weight.DemiBold))
        self.card = QFrame()
        self.card.setObjectName("setCard")
        self.card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.card.setStyleSheet(
            "QFrame#setCard { background: %s; border: 1px solid %s;"
            " border-radius: 18px; }" % (theme.card_bg(), theme.card_border()))
        self.rows = QVBoxLayout(self.card)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setSpacing(0)
        layout.addWidget(self.card)

    def add(self, row: QWidget) -> None:
        if self.rows.count():
            self.rows.addWidget(_hline())
        self.rows.addWidget(row)

    def add_block(self, widget: QWidget) -> None:
        if self.rows.count():
            self.rows.addWidget(_hline())
        holder = QWidget()
        holder.setStyleSheet("background: transparent;")
        box = QVBoxLayout(holder)
        box.setContentsMargins(16, 8, 16, 8)
        box.addWidget(widget)
        self.rows.addWidget(holder)


class SettingsPage(Page):
    changed = Signal()
    logged_in = Signal(str)
    logged_out = Signal(str)
    export_requested = Signal()
    language_changed = Signal(str)

    def __init__(self, settings: Settings | None = None, registry=None,
                 parent=None) -> None:
        super().__init__("", "", parent)
        self.settings = settings or Settings.load()
        self._registry = registry
        # 设置页不再写第二遍「设置」标题；内容放不下时才纵向滚动。
        self.title.hide()
        self.subtitle.hide()
        self.layout().setContentsMargins(26, 8, 22, 16)
        self.layout().setSpacing(10)
        # 合并后的常规页比原来高：导入几个形象就会多出一行卡片，
        # 内容放不下时让它滚，而不是被裁掉半行。
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._check_thread = None
        self._update_thread = None
        self._release_thread = None
        self._download_thread = None
        self._quit_hooked = False
        self._installing = False
        self._progress = None
        self._update_tag = ""
        self._update_url = RELEASES_URL
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(250)
        self._save_timer.timeout.connect(self._save_now)

        self._pages = {
            "general": self._build_general(),
            "account": self._build_account(),
            "assign": self._build_assignments(),
            "advanced": self._build_advanced(),
        }
        if self._ai_section_visible():
            # 插件边界：AI 助手是目录插件（vesper.ai），设置分区只在该
            # 插件已安装时出现；配置本体由宿主的 wsdock.ai 模块存 vault。
            self._pages["ai"] = self._build_ai()
        self._section_keys = list(self._pages.keys())
        self._build_nav(self._section_keys)
        self.stack = QStackedWidget()
        self.body.addWidget(self.stack, 1)
        for key in self._section_keys:
            self.stack.addWidget(self._pages[key])
        self._segments.button(0).setChecked(True)
        self.stack.setCurrentIndex(0)
        self.refresh()

    def _ai_section_visible(self) -> bool:
        """vesper.ai 插件已安装（无论启用与否）才显示配置分区。"""
        if self._registry is None:
            return False
        try:
            manifests = self._registry.manifests()
        except Exception:               # noqa: BLE001 - 清单坏了按不可见处理
            return False
        return any(getattr(m, "id", "") == "vesper.ai" for m in manifests)

    def _build_ai(self) -> QWidget:
        """AI 助手分区：学校模型（默认）的模型 / 令牌 / 系统提示。"""
        from ...ai import (SCHOOL_KEY_PAGE, SCHOOL_MODELS, load_config,
                           save_config, school_key)

        page, box = self._make_page()
        cfg = load_config()
        school = cfg.get("school") or {}

        group = SettingsGroup("学校模型")
        hint = _muted("仅校园网/VPN 内可用。令牌在学校发钥页登录后自动发放："
                      "点「获取令牌」打开页面，复制后粘贴到这里——"
                      "本应用不保存、也不需要任何商业密钥。", 8)
        hint.setWordWrap(True)
        hint.setTextFormat(Qt.TextFormat.PlainText)
        group.add(SettingsRow("说明", hint))

        self._ai_model = QComboBox()
        self._ai_model.setFont(theme.font(8.5))
        self._ai_model.setFixedHeight(30)
        from .. import ds
        ds.apply_field_qss(self._ai_model)
        for model in SCHOOL_MODELS:
            self._ai_model.addItem("%s · %s" % (model["id"], model["name"]),
                                   model["id"])
        current = str(school.get("model") or "deepseek-flash")
        mindex = next((i for i in range(self._ai_model.count())
                       if self._ai_model.itemData(i) == current), 0)
        self._ai_model.setCurrentIndex(mindex)
        group.add(SettingsRow("模型", self._ai_model))

        token_row = QWidget()
        trow = QHBoxLayout(token_row)
        trow.setContentsMargins(0, 0, 0, 0)
        trow.setSpacing(8)
        self._ai_token = QLineEdit()
        self._ai_token.setFont(theme.font(8.5))
        self._ai_token.setFixedHeight(30)
        self._ai_token.setEchoMode(QLineEdit.EchoMode.Password)
        self._ai_token.setPlaceholderText("学校 NewAPI 令牌（粘贴一次，加密保存）")
        self._ai_token.setText(str(school.get("key") or ""))
        trow.addWidget(self._ai_token, 1)
        get_btn = _pill("获取令牌", lambda _checked=False: self._open_site(
            SCHOOL_KEY_PAGE))
        trow.addWidget(get_btn)
        group.add(SettingsRow("令牌", token_row))

        self._ai_system = QLineEdit()
        self._ai_system.setFont(theme.font(8.5))
        self._ai_system.setFixedHeight(30)
        self._ai_system.setPlaceholderText(
            "可选。例如：你是西湖大学的学习助手，回答简洁、用中文。")
        self._ai_system.setText(str(cfg.get("system_prompt") or ""))
        group.add(SettingsRow("系统提示", self._ai_system))
        box.addWidget(group)

        def _persist() -> None:
            cfg = load_config()
            cfg["engine"] = "school"
            cfg.setdefault("school", {})
            cfg["school"]["key"] = self._ai_token.text().strip()
            cfg["school"]["model"] = str(self._ai_model.currentData()
                                         or "deepseek-flash")
            cfg["system_prompt"] = self._ai_system.text().strip()
            save_config(cfg)

        self._ai_model.currentIndexChanged.connect(lambda _i: _persist())
        self._ai_token.editingFinished.connect(_persist)
        self._ai_system.editingFinished.connect(_persist)
        box.addStretch(1)
        return page

    # ------------------------------------------------------------- 顶部导航
    def _build_nav(self, keys: list[str]) -> None:
        labels = dict(zip(SECTION_KEYS, SECTIONS))
        labels.setdefault("ai", "AI 助手")
        trough = QFrame()
        trough.setObjectName("segTrough")
        trough.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        trough.setStyleSheet(
            "QFrame#segTrough { background: __INK6__; border: 1px solid __INK12__;"
            " border-radius: 12px; }")
        row = QHBoxLayout(trough)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(2)
        self._segments = QButtonGroup(self)
        self._segments.setExclusive(True)
        for index, key in enumerate(keys):
            btn = QPushButton(labels.get(key, key))
            btn.setCheckable(True)
            btn.setFont(theme.font(8.5))
            btn.setFixedHeight(30)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                "QPushButton { color: __MUTED__; background: transparent;"
                " border: none; border-radius: 9px; padding: 0 20px; }"
                "QPushButton:hover { color: __TEXT__; }"
                "QPushButton:checked { color: __TEXT__; background: __INK14__; }")
            self._segments.addButton(btn, index)
            row.addWidget(btn)
        row.addStretch(1)
        self.body.addWidget(trough)
        self._segments.idClicked.connect(self.stack_set_index)

    def stack_set_index(self, index: int) -> None:
        self.stack.setCurrentIndex(index)

    def show_section(self, key: str) -> None:
        """外部入口（点侧栏头像）直接跳到某一段：general / account /
        assign / advanced / ai。"""
        index = (self._section_keys.index(key)
                 if key in self._section_keys else 0)
        button = self._segments.button(index)
        if button is not None:
            button.setChecked(True)
        self.stack.setCurrentIndex(index)
        self.refresh()

    def current_section(self) -> str:
        """当前停在哪一段；换主题重建窗口后据此回到原位。"""
        index = self.stack.currentIndex()
        keys = getattr(self, "_section_keys", list(SECTION_KEYS))
        return keys[index] if 0 <= index < len(keys) else "general"

    # ------------------------------------------------------------- 通用页
    def _make_page(self) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 0, 8, 0)
        box.setSpacing(12)
        return page, box

    def _build_general(self) -> QWidget:
        page, box = self._make_page()

        # 「外观」合并成一张卡：上半都是悬浮球（形象、大小、柔光、状态点、
        # 角标、层级、显示与否），下半是主窗口（字号、主题）。同类相邻，
        # 不再拆成两张卡，免得「大小」和「字号」隔着分组标题对望。
        look = SettingsGroup("外观")
        self._build_ball_rows(look)
        self._build_window_rows(look)
        box.addWidget(look)

        language = SettingsGroup("语言")
        self.language = _combo([
            (zh("set.lang_system"), "system"),
            ("中文", "zh"),
            ("English", "en"),
        ])
        self.language.currentIndexChanged.connect(self._on_language)
        language.add(SettingsRow("界面语言", self.language))
        box.addWidget(language)
        box.addStretch(1)
        return page

    def _build_ball_rows(self, look: SettingsGroup) -> None:
        """悬浮球自己的那一组：形象 → 大小 → 光效 → 角标 → 层级/显示。"""
        self.skin = SkinPicker(getattr(self.settings, "pet_skin", "") or "")
        self.skin.changed.connect(self._on_skin)
        look.add_block(self.skin)
        self.import_btn = _pill("导入形象…", self._import_skin)
        look.add(SettingsRow("自定义形象", self.import_btn))

        size_box = QWidget()
        size_row = QHBoxLayout(size_box)
        size_row.setContentsMargins(0, 0, 0, 0)
        size_row.setSpacing(10)
        self.size_slider = QSlider(Qt.Orientation.Horizontal)
        self.size_slider.setRange(48, 200)
        self.size_slider.setSingleStep(4)
        self.size_slider.setFixedWidth(190)
        self.size_slider.setStyleSheet(
            "QSlider::groove:horizontal { height: 4px; background: __INK26__;"
            " border-radius: 2px; }"
            "QSlider::handle:horizontal { width: 14px; height: 14px; margin: -5px 0;"
            " border-radius: 7px; background: %s; }" % theme.ACCENT.name())
        self.size_slider.valueChanged.connect(self._on_size)
        size_row.addWidget(self.size_slider)
        self.size_value = _muted("92 px", 8.5)
        self.size_value.setFixedWidth(48)
        size_row.addWidget(self.size_value)
        look.add(SettingsRow("大小", size_box))

        self.glow_switch = Switch()
        self.glow_switch.toggled.connect(self._on_glow)
        look.add(SettingsRow("人物背后的柔光", self.glow_switch))
        self.badge_switch = Switch()
        self.badge_switch.toggled.connect(self._on_badge_dots)
        look.add(SettingsRow("右上角状态点", self.badge_switch))

        self.badge_mode = _combo([
            (zh("set.badge_count"), "count"),
            (zh("set.badge_due"), "due"),
        ])
        self.badge_mode.currentIndexChanged.connect(self._on_badge_mode)
        look.add(SettingsRow("角标内容", self.badge_mode))

        self.level = _combo([
            (zh("level.top"), "top"),
            (zh("level.normal"), "normal"),
            (zh("level.desktop"), "desktop"),
        ])
        self.level.currentIndexChanged.connect(self._on_level)
        look.add(SettingsRow("悬浮球层级", self.level))
        self.ball_switch = Switch()
        self.ball_switch.toggled.connect(self._on_show_ball)
        look.add(SettingsRow("显示悬浮球", self.ball_switch))

    def _build_window_rows(self, look: SettingsGroup) -> None:
        """主窗口自己的外观，紧跟在悬浮球那组后面（同一张卡）。"""
        self.font_size = _Segmented([
            ("小", "small"), ("中", "medium"), ("大", "large"),
        ])
        self.font_size.set_value(getattr(self.settings, "font_size", "small"))
        self.font_size.changed.connect(self._on_font_size)
        look.add(SettingsRow("字号", self.font_size))

        self.theme_box = _combo([
            (zh("theme.system"), "system"),
            (zh("theme.light"), "light"),
            (zh("theme.dark"), "dark"),
        ])
        self.theme_box.currentIndexChanged.connect(self._on_theme)
        look.add(SettingsRow("主题", self.theme_box))

    # ------------------------------------------------------------- 账号页
    def _build_account(self) -> QWidget:
        page, box = self._make_page()

        group = SettingsGroup("账号")
        self.account_row = QWidget()
        row = QHBoxLayout(self.account_row)
        row.setContentsMargins(16, 10, 16, 10)
        row.setSpacing(16)
        col = QVBoxLayout()
        col.setSpacing(4)
        self.account_title = _label("未登录", 9.5, weight=QFont.Weight.DemiBold)
        col.addWidget(self.account_title)
        dots = QHBoxLayout()
        dots.setSpacing(6)
        self.canvas_dot = QLabel()
        self.canvas_dot.setFixedSize(8, 8)
        dots.addWidget(self.canvas_dot)
        dots.addWidget(_muted("Canvas", 8))
        self.ams_dot = QLabel()
        self.ams_dot.setFixedSize(8, 8)
        dots.addWidget(self.ams_dot)
        dots.addWidget(_muted("AMS", 8))
        dots.addStretch(1)
        col.addLayout(dots)
        row.addLayout(col, 1)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.login_btn = _pill("重新登录", self._login_any, "primary")
        self.test_btn = _pill("测试", self._test_any)
        self.logout_btn = _pill("登出", self._logout_any, "danger")
        buttons.addWidget(self.login_btn)
        buttons.addWidget(self.test_btn)
        buttons.addWidget(self.logout_btn)
        row.addLayout(buttons)
        group.add(self.account_row)
        box.addWidget(group)
        self.account_msg = _muted("", 8)
        self.account_msg.setWordWrap(True)
        self.account_msg.setContentsMargins(6, 0, 6, 0)
        self.account_msg.hide()
        box.addWidget(self.account_msg)

        login_group = SettingsGroup("登录方式")
        self.embedded_switch = Switch()
        self.embedded_switch.toggled.connect(self._on_embedded)
        login_group.add(SettingsRow("用内置窗口登录", self.embedded_switch))
        self.token_row = SettingsRow("Canvas 访问令牌", self._token_edit())
        login_group.add(self.token_row)
        self.session_row = SettingsRow("AMS SESSION", self._session_edit())
        login_group.add(self.session_row)
        box.addWidget(login_group)

        # 三个校内站点：只给标题和「打开」，不加分组标题也不写用途。
        # 域名统一取自 campus，避免哪天换域名时这里还留着旧地址。
        sites = SettingsGroup()
        for title, host, tail in (
                ("Canvas", campus.CANVAS_HOST, "/"),
                ("AMS", campus.AMS_HOST, "/home/"),
                ("统一身份认证", campus.IAM_HOST, "/")):
            url = "https://" + host + tail
            sites.add(SettingsRow(
                title,
                _pill("打开", lambda _checked=False, u=url: self._open_site(u))))
        box.addWidget(sites)
        box.addStretch(1)
        return page

    def _open_site(self, url: str) -> None:
        """只把 https 交给系统浏览器；http 可能是明文或被劫持的页面。"""
        parsed = QUrl(url)
        if parsed.scheme() != "https" or not parsed.host():
            return
        if QDesktopServices.openUrl(parsed):
            return
        # 系统没有默认浏览器（或注册表坏了）时 openUrl 返回 False，点了没反应
        # 是最难排查的失败方式——把地址直接给用户。
        box = QMessageBox(QMessageBox.Icon.Warning, "打不开浏览器",
                          "系统没能打开这个地址，可以手动复制：\n%s" % url,
                          parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.exec()

    def _token_edit(self) -> QLineEdit:
        self.token_edit = QLineEdit(security.load_secret(paths.canvas_token_file()))
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText(zh("set.token_hint"))
        self.token_edit.setFixedHeight(30)
        self.token_edit.setMinimumWidth(260)
        self.token_edit.setStyleSheet(self._edit_qss())
        self.token_edit.editingFinished.connect(self._save_token)
        return self.token_edit

    def _session_edit(self) -> QLineEdit:
        self.session_edit = QLineEdit(
            session_store.load_ams_cookies().get("SESSION", ""))
        self.session_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.session_edit.setPlaceholderText(zh("set.session_hint"))
        self.session_edit.setFixedHeight(30)
        self.session_edit.setMinimumWidth(260)
        self.session_edit.setStyleSheet(self._edit_qss())
        self.session_edit.editingFinished.connect(self._save_session)
        return self.session_edit

    @staticmethod
    def _edit_qss() -> str:
        return ("QLineEdit { background: __INK10__; border: 1px solid __INK18__;"
                " border-radius: 8px; padding: 0 10px; color: __TEXT__; }")

    # ------------------------------------------------------------- 作业页
    def _build_assignments(self) -> QWidget:
        page, box = self._make_page()

        display = SettingsGroup("显示范围")
        self.show_older = Switch()
        self.show_older.toggled.connect(self._on_display)
        display.add(SettingsRow("逾期超过一周的作业", self.show_older))
        self.show_far = Switch()
        self.show_far.toggled.connect(self._on_display)
        display.add(SettingsRow("14 天以后 / 无截止时间", self.show_far))
        self.show_reminders = Switch()
        self.show_reminders.toggled.connect(self._on_display)
        display.add(SettingsRow("仅提醒、不用交的作业", self.show_reminders))
        self.overdue_days = _spin(60, "set.days", 1)
        self.overdue_days.valueChanged.connect(self._on_display)
        display.add(SettingsRow("「更早」阈值", self.overdue_days))
        self.ahead_days = _spin(90, "set.days", 1)
        self.ahead_days.valueChanged.connect(self._on_display)
        display.add(SettingsRow("「更晚」阈值", self.ahead_days))
        box.addWidget(display)

        remind = SettingsGroup("提醒")
        care = QWidget()
        care_row = QHBoxLayout(care)
        care_row.setContentsMargins(0, 0, 0, 0)
        care_row.setSpacing(8)
        self.class_remind = Switch()
        self.class_remind.toggled.connect(self._on_reminders)
        self.class_minutes = _spin(60, "set.min_before", 1)
        self.class_minutes.valueChanged.connect(self._on_reminders)
        care_row.addWidget(self.class_remind)
        care_row.addWidget(self.class_minutes)
        remind.add(SettingsRow("上课提醒", care))
        self.daily_brief = Switch()
        self.daily_brief.toggled.connect(self._on_reminders)
        remind.add(SettingsRow("每日早报", self.daily_brief))
        quiet = QWidget()
        quiet_row = QHBoxLayout(quiet)
        quiet_row.setContentsMargins(0, 0, 0, 0)
        quiet_row.setSpacing(6)
        self.quiet_start = _spin(23, "set.oclock")
        self.quiet_end = _spin(23, "set.oclock")
        quiet_row.addWidget(self.quiet_start)
        quiet_row.addWidget(_muted("–", 8))
        quiet_row.addWidget(self.quiet_end)
        self.quiet_start.valueChanged.connect(self._on_reminders)
        self.quiet_end.valueChanged.connect(self._on_reminders)
        remind.add(SettingsRow("勿扰时段", quiet))
        box.addWidget(remind)
        box.addStretch(1)
        return page

    # ------------------------------------------------------------- 高级页
    def _build_advanced(self) -> QWidget:
        page, box = self._make_page()

        sync = SettingsGroup("同步")
        self.interval = _spin(60, "set.minutes", 1)
        self.interval.valueChanged.connect(self._on_interval)
        sync.add(SettingsRow("刷新间隔", self.interval))
        self.autostart_switch = Switch()
        self.autostart_switch.toggled.connect(self._on_autostart)
        sync.add(SettingsRow("开机自动启动", self.autostart_switch))
        box.addWidget(sync)

        data = SettingsGroup("数据")
        export_btn = _pill("导出 .ics", lambda _checked=False: self.export_requested.emit())
        data.add(SettingsRow("导出课表", export_btn))
        log_btn = _pill("导出诊断日志", self._export_log)
        data.add(SettingsRow("诊断日志", log_btn))
        box.addWidget(data)

        about = SettingsGroup("关于")
        ver = _muted(version_line(), 8.5)
        about.add(SettingsRow("版本", ver))
        self.update_btn = _pill("检查更新", self._check_update)
        about.add(SettingsRow("更新", self.update_btn))
        box.addWidget(about)
        self.update_status = QWidget()
        status_box = QVBoxLayout(self.update_status)
        status_box.setContentsMargins(6, 0, 6, 0)
        status_box.setSpacing(6)
        self.update_msg = _muted("", 8)
        self.update_msg.setWordWrap(True)
        # 状态行会带上版本号与资产名（来自远端 JSON）：按纯文本渲染，
        # 否则 `<b>` 一类字符能让标签显示成完全不同的东西。
        self.update_msg.setTextFormat(Qt.TextFormat.PlainText)
        status_box.addWidget(self.update_msg)
        self.update_install = _pill(zh("set.install_update"), self._install_update,
                                    "primary")
        self.update_install.hide()
        status_box.addWidget(self.update_install, 0, Qt.AlignmentFlag.AlignLeft)
        self.update_open = _pill("打开下载页", self._open_releases)
        self.update_open.hide()
        status_box.addWidget(self.update_open, 0, Qt.AlignmentFlag.AlignLeft)
        self.update_status.hide()
        box.addWidget(self.update_status)
        box.addStretch(1)
        return page

    # ------------------------------------------------------------- 刷新
    def refresh(self) -> None:
        s = self.settings
        self.skin.set_current(getattr(s, "pet_skin", "") or "")
        self.size_slider.blockSignals(True)
        self.size_slider.setValue(int(getattr(s, "pet_size", 92) or 92))
        self.size_slider.blockSignals(False)
        self.size_value.setText("%d px" % self.size_slider.value())
        self._set_switch(self.glow_switch, bool(getattr(s, "pet_glow", False)))
        self._set_switch(self.badge_switch, bool(getattr(s, "show_badge", False)))
        self._set_combo(self.badge_mode, getattr(s, "badge_mode", "count"))
        self._set_combo(self.level, getattr(s, "window_level", "top"))
        self._set_switch(self.ball_switch, bool(getattr(s, "show_ball", True)))
        self._set_combo(self.language, getattr(s, "language", "system"))
        self._set_combo(self.theme_box, getattr(s, "theme_mode", "system"))
        self.font_size.set_value(getattr(s, "font_size", "small"))
        self._set_switch(self.autostart_switch, autostart_enabled())

        has_canvas = session_store.has_any_canvas_auth()
        has_ams = session_store.has_ams_session()
        self.login_btn.setText(zh("set.relogin") if (has_canvas and has_ams)
                               else zh("set.login"))
        self.logout_btn.setEnabled(has_canvas or has_ams)
        self.account_title.setText(zh("set.signed_both") if (has_canvas and has_ams)
                                   else zh("set.signed_out")
                                   if not (has_canvas or has_ams)
                                   else zh("set.signed_canvas_only")
                                   if has_canvas else zh("set.signed_ams_only"))
        self._dot(self.canvas_dot, has_canvas)
        self._dot(self.ams_dot, has_ams)
        self._set_switch(self.embedded_switch, bool(getattr(s, "use_embedded_login", True)))
        self.token_row.setVisible(not self.embedded_switch.isChecked())
        self.session_row.setVisible(not self.embedded_switch.isChecked())

        self._set_switch(self.show_older, bool(getattr(s, "show_older", True)))
        self._set_switch(self.show_far, bool(getattr(s, "show_far", True)))
        self._set_switch(self.show_reminders, bool(getattr(s, "show_reminders", False)))
        self.overdue_days.blockSignals(True)
        self.overdue_days.setValue(int(getattr(s, "overdue_days", 7)))
        self.overdue_days.blockSignals(False)
        self.ahead_days.blockSignals(True)
        self.ahead_days.setValue(int(getattr(s, "ahead_days", 14)))
        self.ahead_days.blockSignals(False)

        self._set_switch(self.class_remind, bool(getattr(s, "class_reminders", True)))
        self.class_minutes.blockSignals(True)
        self.class_minutes.setValue(int(getattr(s, "class_remind_minutes", 10)))
        self.class_minutes.blockSignals(False)
        self._set_switch(self.daily_brief, bool(getattr(s, "daily_brief", True)))
        self.quiet_start.blockSignals(True)
        self.quiet_start.setValue(int(getattr(s, "quiet_start", 23)))
        self.quiet_start.blockSignals(False)
        self.quiet_end.blockSignals(True)
        self.quiet_end.setValue(int(getattr(s, "quiet_end", 7)))
        self.quiet_end.blockSignals(False)

        self.interval.blockSignals(True)
        self.interval.setValue(max(1, int(getattr(s, "poll_minutes", 5))))
        self.interval.blockSignals(False)

    @staticmethod
    def _set_switch(switch: Switch, value: bool) -> None:
        switch.blockSignals(True)
        switch.setChecked(bool(value))
        switch.blockSignals(False)

    @staticmethod
    def _set_combo(combo: QComboBox, value) -> None:
        combo.blockSignals(True)
        index = combo.findData(str(value))
        combo.setCurrentIndex(max(0, index))
        combo.blockSignals(False)

    @staticmethod
    def _dot(label: QLabel, on: bool) -> None:
        color = theme.OK.name() if on else theme.TEXT_MUTED.name()
        label.setStyleSheet("background: %s; border-radius: 4px;" % color)

    # ------------------------------------------------------------- 保存
    def _persist(self) -> None:
        self._save_timer.start()
        self.changed.emit()

    def _save_now(self) -> None:
        try:
            self.settings.save()
        except OSError:
            pass

    def _on_font_size(self, value: str) -> None:
        # 真正的缩放由 Dock 统一改（改完要整窗重建），这里只落设置。
        self.settings.font_size = str(value or "small")
        self._persist()

    def _on_skin(self, key: str) -> None:
        self.settings.pet_skin = str(key or "")
        self._persist()

    def _on_size(self, value: int) -> None:
        self.settings.pet_size = int(value)
        self.size_value.setText("%d px" % int(value))
        self._persist()

    def _on_glow(self, on: bool) -> None:
        self.settings.pet_glow = bool(on)
        self._persist()

    def _on_badge_dots(self, on: bool) -> None:
        self.settings.show_badge = bool(on)
        self._persist()

    def _on_badge_mode(self, _index: int) -> None:
        self.settings.badge_mode = str(self.badge_mode.currentData() or "count")
        self._persist()

    def _on_level(self, _index: int) -> None:
        self.settings.window_level = str(self.level.currentData() or "top")
        self._persist()

    def _on_show_ball(self, on: bool) -> None:
        self.settings.show_ball = bool(on)
        self._persist()

    def _on_language(self, _index: int) -> None:
        code = str(self.language.currentData() or "system")
        self.settings.language = code
        set_language(code)
        self.language_changed.emit(code)
        self._sync_suffixes()
        # 形象卡片是自绘的，英文层看不见，切语言要自己重扫一遍
        self.skin.reload()
        self._persist()

    def _sync_suffixes(self) -> None:
        """数字框的后缀不在英文层的处理范围里，切语言时自己重设一遍。"""
        for box in self.findChildren(QSpinBox):
            key = box.property("vb_suffix_zh")
            if key:
                box.setSuffix(" " + t(str(key)))

    def _on_theme(self, _index: int) -> None:
        # 只改设置、发信号。真正切主题的是 Dock：它要在切换前记下旧模式，
        # 才能判断「颜色变了 → 整窗重建」。这里先 apply_mode 的话，Dock 会
        # 误以为模式没变，只做 update()，深色时写死的白字就留在浅色底上。
        self.settings.theme_mode = str(self.theme_box.currentData() or "system")
        self._persist()

    def _on_autostart(self, on: bool) -> None:
        self.settings.start_with_windows = bool(on)
        try:
            set_autostart(bool(on))
        except OSError as exc:
            self._warn("开机自启动设置失败：%s" % exc)
        self._persist()

    def _on_embedded(self, on: bool) -> None:
        self.settings.use_embedded_login = bool(on)
        self.token_row.setVisible(not on)
        self.session_row.setVisible(not on)
        self._persist()

    def _on_display(self, *_args) -> None:
        self.settings.show_older = self.show_older.isChecked()
        self.settings.show_far = self.show_far.isChecked()
        self.settings.show_reminders = self.show_reminders.isChecked()
        self.settings.overdue_days = int(self.overdue_days.value())
        self.settings.ahead_days = int(self.ahead_days.value())
        self._persist()

    def _on_reminders(self, *_args) -> None:
        self.settings.class_reminders = self.class_remind.isChecked()
        self.settings.class_remind_minutes = int(self.class_minutes.value())
        self.settings.daily_brief = self.daily_brief.isChecked()
        self.settings.quiet_start = int(self.quiet_start.value())
        self.settings.quiet_end = int(self.quiet_end.value())
        self._persist()

    def _on_interval(self, value: int) -> None:
        self.settings.poll_minutes = int(value)
        self._persist()

    # ------------------------------------------------------------- 登录/测试
    def _login_any(self) -> None:
        self._login("canvas")

    def _login(self, mode: str) -> None:
        if not WEB_LOGIN or LoginWindow is None:
            self._set_account_msg("这个环境缺少 WebEngine，登录窗打不开。", False)
            return
        window = LoginWindow(mode, self, seed=False)
        window.succeeded.connect(self._on_login_success)
        window.exec()

    def _on_login_success(self, mode: str, payload: dict) -> None:
        cookies = (payload or {}).get("cookies") or {}
        if cookies:
            if mode == "ams":
                session_store.save_ams_cookies(cookies)
            else:
                session_store.save_cookies(cookies)
        self._set_account_msg(t("set.saved"), True)
        self.refresh()
        self.logged_in.emit(mode)

    def _test_any(self) -> None:
        if self._check_thread is not None and self._check_thread.isRunning():
            return
        self.test_btn.setEnabled(False)
        self._set_account_msg("正在检查…", None)
        thread = _ConnectionCheck(self.settings)
        self._check_thread = thread
        _RUNNING_CHECKS.add(thread)
        thread.done.connect(self._on_check_done)
        thread.finished.connect(self._on_check_finished)
        thread.finished.connect(lambda t=thread: _RUNNING_CHECKS.discard(t))
        thread.finished.connect(thread.deleteLater)
        self._watch_quit()
        thread.start()

    def _on_check_done(self, ok_canvas: bool, ok_ams: bool,
                       canvas_text: str, ams_text: str) -> None:
        self._set_account_msg(" · ".join((canvas_text, ams_text)),
                              ok_canvas and ok_ams)

    def _on_check_finished(self) -> None:
        self.test_btn.setEnabled(True)
        if self.sender() is self._check_thread:
            self._check_thread = None

    def _logout_any(self) -> None:
        session_store.clear_cookies()
        session_store.clear_cookie_map()
        security.save_secret(paths.canvas_token_file(), "")
        session_store.clear_ams_cookies()
        if callable(clear_web_sessions):
            clear_web_sessions()            # 还活着的登录窗也要清 cookie / 缓存
        self.token_edit.clear()
        self.session_edit.clear()
        self._set_account_msg("", None)
        self.refresh()
        self.logged_out.emit("canvas")

    def _set_account_msg(self, text: str, ok: bool | None) -> None:
        color = theme.TEXT_MUTED
        if ok is True:
            color = theme.OK
        elif ok is False:
            color = theme.DANGER
        self.account_msg.setStyleSheet(
            "background: transparent; color: %s;" % color.name())
        self.account_msg.setText(text)
        self.account_msg.setVisible(bool(text))

    def _save_token(self) -> None:
        security.save_secret(paths.canvas_token_file(), self.token_edit.text().strip())

    def _save_session(self) -> None:
        value = self.session_edit.text().strip()
        if value:
            session_store.save_ams_cookies({"SESSION": value})
        else:
            session_store.clear_ams_cookies()

    # ------------------------------------------------------------- 数据/更新
    def _export_log(self) -> None:
        base = paths.log_file()
        target, _ = QFileDialog.getSaveFileName(
            self, t("set.export_log"),
            str(Path.home() / "VesperBoard-diagnostic.log"), "*.log")
        if not target:
            return
        parts = []
        for i in (2, 1):
            older = base.with_name("%s.%d" % (base.name, i))
            if older.exists():
                parts.append(vault.LogSink(older).read())
        parts.append(vault.log_sink().read())
        # 启动轨迹只有阶段名与毫秒；startup-error.log 是启动崩溃的 traceback。
        # 两份都跟着诊断日志一起导出，用户不用自己去目录里翻。
        diag = paths.boot_dir()
        for extra in ("boot-trace.log", "startup-error.log"):
            path = diag / extra
            try:
                if path.is_file():
                    parts.append("\n===== %s =====\n" % extra)
                    parts.append(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
        try:
            # 导出是明文：Authorization / Cookie / 签名参数先抹掉再写。
            Path(target).write_text(
                redact_sensitive_data("".join(parts)), encoding="utf-8")
            self._set_account_msg("日志已导出到 %s" % target, True)
        except OSError as exc:
            self._set_account_msg("导出失败：%s" % exc, False)

    def _watch_quit(self) -> None:
        """第一次起后台线程时接上退出钩子。

        QThread 对象在运行中被销毁会直接 abort（PySide 打印
        "QThread: Destroyed while thread is still running"，打包后就是闪退），
        所以退出前必须先取消再等一会儿。和 `prepare.shutdown()` 同一套做法。
        """
        if self._quit_hooked:
            return
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._stop_workers)
            self._quit_hooked = True

    def _stop_workers(self) -> None:
        """退出前尽量把更新线程停住；等不到就交给进程回收，日志留一条。"""
        workers = [getattr(self, name, None)
                   for name in ("_download_thread", "_release_thread",
                                "_update_thread", "_check_thread")]
        workers = [worker for worker in workers if worker is not None]
        for worker in workers:
            try:
                cancel = getattr(worker, "cancel", None)
                if callable(cancel):
                    cancel()
            except RuntimeError:           # 底层对象已经没了
                pass
        # 总共等 8 秒，而不是每个线程各等 8 秒：退出拖太久用户会以为程序卡死。
        deadline = time.monotonic() + 8.0
        for worker in workers:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                log.warning("退出时仍有更新线程没停下，转入后台回收")
                return
            try:
                if worker.isRunning() and not worker.wait(int(remaining * 1000)):
                    log.warning("退出时仍有更新线程没停下，转入后台回收")
                    return
            except RuntimeError:
                continue

    def _check_update(self) -> None:
        if self._update_thread is not None and self._update_thread.isRunning():
            return
        if self._download_thread is not None and self._download_thread.isRunning():
            return
        if self._release_thread is not None and self._release_thread.isRunning():
            return
        self.update_btn.setEnabled(False)
        self.update_btn.setText(zh("set.checking"))
        self.update_status.hide()
        self.update_install.setVisible(False)
        self.update_open.setVisible(False)
        self._update_url = RELEASES_URL
        self._update_tag = ""
        thread = _UpdateCheck(self)
        self._update_thread = thread
        thread.done.connect(self._on_update_result)
        thread.finished.connect(self._on_update_finished)
        self._watch_quit()
        thread.start()

    def _on_update_finished(self) -> None:
        self.update_btn.setEnabled(True)
        self.update_btn.setText(zh("set.check_update"))
        if self.sender() is self._update_thread:
            self._update_thread = None

    def _on_update_result(self, ok: bool, tag: str, url: str) -> None:
        if ok and tag:
            self._update_url = safe_release_url(url)
            self._update_tag = tag
            if version_tuple(tag) > version_tuple(VERSION):
                self.update_msg.setText(t("set.update_available") % tag)
                self.update_install.setVisible(True)
                self.update_install.setEnabled(True)
                self.update_install.setText(zh("set.install_update"))
                # 等状态文字先画出来，再问；否则用户先看到弹窗、不知道背景发生了什么。
                QTimer.singleShot(0, self._ask_install)
            else:
                self.update_msg.setText(t("set.up_to_date"))
        else:
            self.update_msg.setText(t("set.update_failed"))
            self.update_open.setVisible(True)
        self.update_status.show()

    def _ask_install(self) -> None:
        if not self._update_tag:
            return
        if not paths.is_windows():
            # 目前只有 Windows 安装包；别让用户下到一个在本机打不开的 exe。
            self.update_msg.setText(t("set.no_installer"))
            self.update_open.setVisible(True)
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(t("set.update_title"))
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(t("set.update_ask") % self._update_tag)
        yes = box.addButton(t("set.install_update"),
                            QMessageBox.ButtonRole.AcceptRole)
        no = box.addButton(t("common.cancel"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(no)
        box.setEscapeButton(no)
        box.exec()
        if box.clickedButton() is yes:
            self._install_update()

    def _install_update(self) -> None:
        """用户确认后：查资产 → 下载 → 校验 → 交给安装器。"""
        if not self._update_tag:
            return
        if not paths.is_windows():
            self.update_msg.setText(t("set.no_installer"))
            self.update_open.setVisible(True)
            return
        if self._release_thread is not None and self._release_thread.isRunning():
            return
        if self._download_thread is not None and self._download_thread.isRunning():
            # 已经在下了：再点一次只会白等一轮。
            return
        self.update_install.setEnabled(False)
        self.update_install.setText(t("set.preparing"))
        self.update_msg.setText(t("set.preparing"))
        self.update_open.setVisible(False)
        self.update_status.show()
        thread = _ReleaseAssets(self._update_tag, self)
        self._release_thread = thread
        thread.done.connect(self._on_release_assets)
        thread.finished.connect(self._on_release_finished)
        self._watch_quit()
        thread.start()

    def _on_release_finished(self) -> None:
        if self.sender() is self._release_thread:
            self._release_thread = None

    def _on_release_assets(self, ok: bool, info, error: str) -> None:
        sender = self.sender()
        if sender is not None and sender is not self._release_thread:
            return
        if not ok or info is None:
            self.update_msg.setText(t("set.update_assets_failed") % (error or "未知错误"))
            self.update_open.setVisible(True)
            self._reset_install_button()
            return
        asset = getattr(info, "asset", None)
        if asset is None:
            self.update_msg.setText(t("set.no_installer"))
            self.update_open.setVisible(True)
            self._reset_install_button()
            return
        if not asset.sha256:
            # 没有校验值的 exe 不能自动执行：下载链路被劫持时用户不会有机会发现。
            self.update_msg.setText(t("set.no_checksum"))
            self.update_open.setVisible(True)
            self._reset_install_button()
            return
        self._start_download(asset)

    def _reset_install_button(self) -> None:
        self.update_install.setEnabled(True)
        self.update_install.setText(zh("set.install_update"))

    def _start_download(self, asset) -> None:
        if self._download_thread is not None and self._download_thread.isRunning():
            # 连点会开第二个下载写同一个 `.part`：一个删文件、一个还在写。
            return
        # 文件名自己拼，不用资产名：它来自远端 JSON，`CON`、`NUL`、尾随点、
        # `..` 之类在 Windows 上会让写入落到意料之外的地方。
        tag = re.sub(r"[^0-9A-Za-z._-]", "_", self._update_tag or "")[:40]
        target = paths.data_dir() / "updates" / (
            "VesperBoard-%s-setup.exe" % (tag or "update"))
        self._progress = QProgressDialog(
            t("set.downloading") % 0, t("common.cancel"), 0, 100, self)
        self._progress.setWindowTitle(t("set.update_title"))
        self._progress.setWindowModality(Qt.WindowModality.WindowModal)
        self._progress.setMinimumDuration(0)
        self._progress.setAutoClose(False)
        self._progress.setAutoReset(False)
        thread = _DownloadUpdate(asset, target, self)
        self._download_thread = thread
        thread.progress.connect(self._on_download_progress)
        thread.done.connect(self._on_download_done)
        thread.finished.connect(self._on_download_finished)
        self._progress.canceled.connect(self._cancel_download)
        self._progress.show()
        self._watch_quit()
        thread.start()

    def _cancel_download(self) -> None:
        if self._download_thread is not None:
            self._download_thread.cancel()
        if self._progress is not None:
            self._progress.setLabelText(t("set.cancelling"))

    def _on_download_progress(self, done: int, total: int) -> None:
        if self._progress is None:
            return
        percent = min(100, int(done * 100 / total)) if total > 0 else 0
        self._progress.setValue(percent)
        self._progress.setLabelText(t("set.downloading") % percent)

    def _on_download_finished(self) -> None:
        if self.sender() is self._download_thread:
            self._download_thread = None

    def _on_download_done(self, ok: bool, payload: str) -> None:
        # 只认当前这条下载线程：取消后重新点「安装」时，旧线程的 done
        # 可能还在队列里，直接处理会把新进度条关掉。
        sender = self.sender()
        if sender is not None and sender is not self._download_thread:
            return
        progress, self._progress = self._progress, None
        if progress is not None:
            progress.close()
            progress.deleteLater()
        if not ok:
            self.update_msg.setText(t("set.download_failed") % payload)
            self.update_open.setVisible(True)
            self._reset_install_button()
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(t("set.update_title"))
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(t("set.install_confirm"))
        yes = box.addButton(t("set.install_update"),
                            QMessageBox.ButtonRole.AcceptRole)
        no = box.addButton(t("common.cancel"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(no)
        box.setEscapeButton(no)
        box.exec()
        if box.clickedButton() is yes:
            self._run_installer(payload)
        else:
            self.update_msg.setText(t("set.update_saved") % payload)
            self._reset_install_button()

    def _run_installer(self, path_text: str) -> None:
        if self._installing:
            # 连点两次会拉起两个安装器，第二个在第一个替换文件时撞上占用。
            return
        installer = Path(path_text)
        if not installer.is_file() or installer.suffix.lower() != ".exe":
            self._warn(t("set.install_failed") % "找不到安装包")
            return
        # 签名存在但验不过（字节被改过、根不受信任、证书过期/吊销）就不执行。
        # 未签名在当前发布里是正常状态，只记日志——我们没有证书，不能拿它
        # 当门禁，否则等于关掉自动更新。
        if not update_trust.allows_install(update_trust.inspect(installer)):
            message = t("set.install_untrusted")
            self.update_msg.setText(message)
            self.update_open.setVisible(True)
            self.update_status.show()
            self._reset_install_button()
            self._warn(message)
            return
        try:
            self.settings.save()
        except OSError:
            # 设置写不进磁盘不该阻止安装；安装器不碰用户数据，重启后会再读。
            log.warning("安装前保存设置失败", exc_info=True)
        # /S 静默安装；/NOAUTOSTART=1 保留用户原来的开机启动选择；
        # /RESTART=1 由新的安装器在文件替换完成后拉起新版本，避免单实例锁
        # 把「自己启动自己」挡掉；/APPDIR= 把当前安装目录明确带过去，安装器
        # 不用去信 HKCU 里的 InstallLocation（那是同用户可以随便写的）。
        args = ["/S", "/NOAUTOSTART=1", "/RESTART=1"]
        if getattr(sys, "frozen", False):
            args.append("/APPDIR=" + str(Path(sys.executable).resolve().parent))
        # PySide6 的静态重载返回 (是否启动, pid)，不是 bool：直接
        # `if not started` 判永远为假，安装器起不来程序也照样退出。
        self._installing = True
        result = QProcess.startDetached(str(installer), args)
        started = result[0] if isinstance(result, tuple) else bool(result)
        if not started:
            self._installing = False
            # 不把按钮复位的话，页面上只剩一个禁用的「正在准备下载…」，
            # 右下的下载页入口也还藏着——用户只能重开一次「检查更新」。
            message = t("set.install_failed") % "QProcess"
            self.update_msg.setText(message)
            self.update_open.setVisible(True)
            self.update_status.show()
            self._reset_install_button()
            self._warn(message)
            return
        self.update_msg.setText(t("set.install_started"))
        self.update_install.setVisible(False)
        self.update_open.setVisible(False)
        QTimer.singleShot(300, QApplication.quit)

    def _open_releases(self) -> None:
        QDesktopServices.openUrl(QUrl(safe_release_url(self._update_url)))

    def _import_skin(self) -> None:
        import shutil
        folder = QFileDialog.getExistingDirectory(self, t("set.import_skin"))
        if not folder:
            return
        src = Path(folder)
        if not (src / "idle.png").exists():
            self._warn(t("set.import_bad"))
            return
        name = re.sub(r"[^0-9A-Za-z_\-一-鿿]", "_", src.name) or "skin"
        dst = paths.pet_user_dir() / name
        n = 2
        while dst.exists():
            dst = paths.pet_user_dir() / ("%s_%d" % (name, n))
            n += 1
        try:
            shutil.copytree(src, dst, symlinks=True)
        except OSError as exc:
            self._warn(t("set.import_failed") % exc)
            return
        key = "user/" + dst.name
        self.skin.reload()
        self.skin.set_current(key)
        self._on_skin(key)

    def _warn(self, text: str) -> None:
        """设置页自己的提示：不写账号页那条提示带，它不在当前这一段，看不见。"""
        box = QMessageBox(QMessageBox.Icon.Warning, t("set.title"),
                          translate(text), parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.exec()
