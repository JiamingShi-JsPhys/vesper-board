"""主窗口的公共小件：卡片、列表行、页面骨架。

各个页面模块（`wsdock/ui/pages/`）都从这里拿同一个视觉语言，
不要在页面里另写一套圆角/边距。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy,
    QVBoxLayout, QWidget,
)

from .. import paths
from ..models import CourseGrade
from . import theme
from .widgets import ElidedLabel

# --------------------------------------------------------------------- 小件
def _label(text: str, size: float = 9, color: QColor | None = None,
           weight: QFont.Weight = QFont.Weight.Normal) -> QLabel:
    lab = QLabel(text)
    # 标题/说明里可能有插件或公告带来的尖括号文本；强制纯文本，
    # 避免 AutoText 把 <img src=...> 当成富文本去解析。
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setFont(theme.font(size, weight))
    lab.setStyleSheet("background: transparent; color: %s;" % (color or theme.TEXT).name())
    return lab


def _muted(text: str, size: float = 8.5) -> QLabel:
    return _label(text, size, theme.TEXT_MUTED)


def ams_hint(error: str) -> str:
    """把 worker 的 AMS 失败原因收敛成一句能指导下一步的话。

    worker 的原文是给日志看的（可能带 URL、超时细节），界面上只需要分清
    「没登录」「掉登录」「网络不通」。认不出来就退回原文案，别硬编。

    放在这里是因为「今天」页和课表页都要用：两处对「空课表」的解释必须
    一致，否则同一件事会出现两种说法。
    """
    text = (error or "").strip()
    if not text:
        return "课表还没同步"
    if "尚未登录" in text:
        return "还没有登录 AMS"
    if "登录已失效" in text:
        return "AMS 登录已失效，请重新登录"
    if "网络不通" in text or "超时" in text:
        return "网络不通，课表还没同步"
    return "课表还没同步"


def _hline() -> QFrame:
    line = QFrame()
    line.setFixedHeight(1)
    line.setStyleSheet("background: %s;" % theme.card_border())
    return line


def _row(title: str, meta: str = "", note: str = "",
         note_color: QColor | None = None) -> QFrame:
    """一条通用列表行：主标题 + 次要说明 + 右对齐的一行小字。"""
    frame = QFrame()
    frame.setObjectName("row")
    frame.setStyleSheet(
        "QFrame#row { background: transparent; border-bottom: 1px solid __INK14__; }")
    layout = QHBoxLayout(frame)
    layout.setContentsMargins(2, 9, 2, 9)
    layout.setSpacing(10)

    left = QVBoxLayout()
    left.setSpacing(2)
    left.addWidget(_label(title, 9))
    if meta:
        left.addWidget(_muted(meta))
    layout.addLayout(left, 1)
    if note:
        layout.addWidget(_label(note, 8.5, note_color or theme.TEXT_MUTED))
    return frame


class ClickRow(QFrame):
    clicked = Signal()

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class LinkRow(ClickRow):
    """可点的行：打开链接或跳到另一个页面。"""

    def __init__(self, title: str, meta: str = "", note: str = "",
                 elide: bool = False) -> None:
        super().__init__()
        self.setObjectName("row")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            "QFrame#row { background: transparent; border-bottom: 1px solid __INK14__; }"
            "QFrame#row:hover { background: __INK8__; }")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 9, 2, 9)
        layout.setSpacing(10)
        left = QVBoxLayout()
        left.setSpacing(2)
        if elide:
            title_widget = ElidedLabel(title, theme.font(9), theme.TEXT,
                               translatable=True)
            title_widget.setToolTip(title)
        else:
            title_widget = _label(title, 9)
        left.addWidget(title_widget)
        if meta:
            if elide:
                meta_widget = ElidedLabel(meta, theme.font(8), theme.TEXT_MUTED,
                              translatable=True)
                meta_widget.setToolTip(meta)
            else:
                meta_widget = _muted(meta)
            left.addWidget(meta_widget)
        layout.addLayout(left, 1)
        if note:
            layout.addWidget(_label(note, 8.5, theme.TEXT_MUTED))


class Card(QFrame):
    """分组卡片：12 px 圆角、1 px 发丝边、18 px 内距；可点的才响应悬停。"""

    def __init__(self, padding: int = 16, interactive: bool = False) -> None:
        super().__init__()
        self.setObjectName("card")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, interactive)
        hover = ("QFrame#card:hover { border-color: %s;"
                 " background: __INK10__; }" % theme.accent_rgba(0.55)) if interactive else ""
        self.setStyleSheet(
            "QFrame#card { background: %s; border: 1px solid %s;"
            " border-radius: 18px; }" % (theme.card_bg(), theme.card_border()) + hover)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(padding, padding, padding, padding)
        self.body.setSpacing(6)

    def set_title(self, text: str, meta: str = "") -> None:
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(_label(text, 9, weight=QFont.Weight.DemiBold))
        if meta:
            row.addWidget(_muted(meta, 8))
        row.addStretch(1)
        self.body.addLayout(row)


class CardRow(ClickRow):
    """一张独立卡片：一门课 / 一条待交 / 一条消息。"""

    def __init__(self, title: str, meta: str = "", note: str = "",
                 note_color: QColor | None = None, interactive: bool = True,
                 chevron: bool = False, status_dot: bool = False,
                 elide: bool = False) -> None:
        super().__init__()
        self.setObjectName("crd")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, interactive)
        if interactive:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            extra = ("QFrame#crd:hover { border-color: %s;"
                     " background: __INK10__; }" % theme.accent_rgba(0.55))
        else:
            extra = ""
        self._base_style = (
            "QFrame#crd { background: %s; border: 1px solid %s;"
            " border-radius: 18px; }" % (theme.card_bg(), theme.card_border()))
        self._hover_style = extra
        self.setStyleSheet(self._base_style + self._hover_style)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(15, 11, 15, 11)
        layout.setSpacing(10)
        left = QVBoxLayout()
        left.setSpacing(2)
        if elide:
            title_widget = ElidedLabel(title, theme.font(9), theme.TEXT,
                               translatable=True)
            title_widget.setToolTip(title)
        else:
            title_widget = _label(title, 9)
        left.addWidget(title_widget)
        if meta:
            if elide:
                meta_widget = ElidedLabel(meta, theme.font(8), theme.TEXT_MUTED,
                              translatable=True)
                meta_widget.setToolTip(meta)
            else:
                meta_widget = _muted(meta)
            left.addWidget(meta_widget)
        layout.addLayout(left, 1)
        if note:
            note_row = QHBoxLayout()
            note_row.setSpacing(5)
            if status_dot:
                dot = _label("●", 6.5, note_color or theme.TEXT_MUTED)
                dot.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
                note_row.addWidget(dot)
            note_label = _label(note, 8.5, note_color or theme.TEXT_MUTED)
            note_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            note_row.addWidget(note_label)
            layout.addLayout(note_row)
        self._chevron = None
        if chevron and interactive:
            self._chevron = _label("›", 13, theme.TEXT_MUTED)
            self._chevron.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            layout.addWidget(self._chevron)

    def set_selected(self, selected: bool) -> None:
        """展开中的作业卡片：描边亮起来，箭头朝下。"""
        self._selected = bool(selected)
        tint = ("QFrame#crd { border-color: %s;"
                " background: %s; }" % (theme.accent_rgba(0.85),
                                        theme.accent_rgba(18 / 255))) if selected else ""
        self.setStyleSheet(self._base_style + self._hover_style + tint)
        if self._chevron is not None:
            self._chevron.setText("▾" if selected else "›")


def _score_text(grade: CourseGrade) -> str:
    return "—" if grade.current is None else "%.1f" % grade.current


def brand_pixmap(size: int = 22) -> QPixmap | None:
    """侧栏品牌位：有官方图标就用它，圆角 6 px；没有就返回 None，退回字母。"""
    source = QPixmap(str(paths.bundle_dir() / "assets" / "app_icon.png"))
    if source.isNull():
        return None
    source = source.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                           Qt.TransformationMode.SmoothTransformation)
    out = QPixmap(size, size)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    clip = QPainterPath()
    clip.addRoundedRect(0, 0, size, size, 6, 6)
    painter.setClipPath(clip)
    painter.drawPixmap(0, 0, source)
    painter.end()
    return out


def _drop_layout(layout) -> None:  # noqa: ANN001
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            break
        widget = item.widget()
        if widget is not None:
            # 先藏再删：deleteLater 要等事件循环，期间它会停在旧位置继续画
            widget.hide()
            widget.deleteLater()
        elif item.layout() is not None:
            _drop_layout(item.layout())


# ------------------------------------------------------------------- 页面
class Page(QWidget):
    """带标题栏和滚动区的页面骨架。"""

    def __init__(self, title: str, subtitle: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("Page { background: transparent; }")
        root = QVBoxLayout(self)
        root.setContentsMargins(26, 22, 22, 16)
        root.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(10)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.title = _label(title, 13, weight=QFont.Weight.DemiBold)
        col.addWidget(self.title)
        self.subtitle = _muted(subtitle, 8.5)
        col.addWidget(self.subtitle)
        head.addLayout(col, 1)
        self.actions_row = QHBoxLayout()
        self.actions_row.setSpacing(6)
        head.addLayout(self.actions_row)
        root.addLayout(head)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(theme.SCROLL_QSS)
        # 视口要透明，否则会拿一个平底色盖住整窗的渐变，又变成"贴上去的一块板"
        scroll.viewport().setAutoFillBackground(False)
        scroll.viewport().setStyleSheet("background: transparent;")
        self.scroll = scroll
        self.content = QWidget()
        self.content.setStyleSheet("background: transparent;")
        self.body = QVBoxLayout(self.content)
        self.body.setContentsMargins(0, 0, 8, 8)
        self.body.setSpacing(14)
        scroll.setWidget(self.content)
        root.addWidget(scroll, 1)

    def add_action(self, text: str, slot) -> QPushButton:
        btn = QPushButton(text)
        btn.setFont(theme.font(8))
        btn.setFixedHeight(26)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        # 必须显式写 :disabled：这里的样式把 color/background 都定死了，
        # 不加这一条，禁用中的按钮和可用的一模一样，「不能点」这件事
        # 就只能靠点了没反应来传达。
        btn.setStyleSheet(
            "QPushButton { color: __TEXT__; background: __INK10__;"
            " border: 1px solid __INK18__; border-radius: 13px; padding: 0 12px; }"
            "QPushButton:hover { background: __INK20__; }"
            "QPushButton:disabled { color: __MUTED__; background: __INK6__;"
            " border-color: __INK12__; }")
        btn.clicked.connect(slot)
        self.actions_row.addWidget(btn)
        return btn

    def section(self, text: str, meta: str = "") -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(_label(text, 8.5, weight=QFont.Weight.DemiBold))
        if meta:
            row.addWidget(_muted(meta, 8))
        row.addStretch(1)
        self.body.addLayout(row)
        return row

    def clear(self) -> None:
        # 和 _drop_layout 一样「先藏再删」：deleteLater 要等事件循环，
        # 这段时间里旧控件会停在原处继续画，重绘时看起来像页面闪了一下。
        _drop_layout(self.body)
