"""蒙版式界面引导：压暗整页，只在要讲的那块留个洞，卡片贴着它说话。

和文件处理页的教程同一套观感：目标控件画一圈强调色描边，卡片跟着它走，
Esc / ← / → 可以走完。步骤是 `(标题, [段落…], 目标控件或 None)`，目标不可见
时卡片自动居中，不会画一个退化的洞。
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QPushButton, QVBoxLayout,
                               QWidget)

from . import theme
from .kit import _label, _muted
from .localize import translate

CARD_WIDTH = 360


class Coach(QWidget):
    """盖在页面上的逐步讲解。"""

    closed = Signal()

    def __init__(self, page: QWidget, steps, parent=None) -> None:
        super().__init__(page if parent is None else parent)
        self._page = page
        self._steps = list(steps)
        self._index = 0
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

        self._card = QFrame(self)
        self._card.setObjectName("coachCard")
        self._card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # 必须不透明：半透明的话，底下的课程名会从字缝里透出来。
        card_bg = "#FFFFFF" if theme.is_light() else "#16181D"
        card_edge = ("rgba(20,26,38,0.10)" if theme.is_light()
                     else "rgba(255,255,255,0.12)")
        self._card.setStyleSheet(
            "QFrame#coachCard { background: %s; border: 1px solid %s;"
            " border-radius: 12px; }" % (card_bg, card_edge))
        col = QVBoxLayout(self._card)
        col.setContentsMargins(16, 12, 16, 12)
        col.setSpacing(8)
        self._title = _label("", 10, weight=QFont.Weight.DemiBold)
        self._body = _muted("", 9)
        self._body.setWordWrap(True)
        for widget in (self._title, self._body):
            col.addWidget(widget)

        foot = QHBoxLayout()
        foot.setSpacing(6)
        self._count = _muted("", 9)
        foot.addWidget(self._count)
        foot.addStretch(1)
        self._prev = self._ghost("上一步", "回到上一条")
        self._prev.clicked.connect(lambda: self._go(-1))
        foot.addWidget(self._prev)
        self._skip = self._ghost("不再显示", "以后不再自动出现")
        self._skip.clicked.connect(self._finish)
        foot.addWidget(self._skip)
        self._next = QPushButton("下一步")
        self._next.setFont(theme.font(9, QFont.Weight.DemiBold))
        self._next.setFixedHeight(28)
        self._next.setMinimumWidth(80)
        self._next.setCursor(Qt.CursorShape.PointingHandCursor)
        self._next.setStyleSheet(
            "QPushButton { color: #FFFFFF; background: %s; border: none;"
            " border-radius: 12px; padding: 0 12px; }"
            "QPushButton:hover { background: %s; }"
            % (theme.ACCENT.name(), theme.ACCENT.lighter(112).name()))
        self._next.clicked.connect(lambda: self._go(1))
        foot.addWidget(self._next)
        col.addLayout(foot)

        self._card.setFixedWidth(CARD_WIDTH)
        self._render()

    @staticmethod
    def _ghost(text: str, tip: str = "") -> QPushButton:
        button = QPushButton(translate(text))
        button.setFont(theme.font(9))
        button.setFixedHeight(28)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        if tip:
            button.setToolTip(translate(tip))
        button.setStyleSheet(
            "QPushButton { color: %s; background: transparent;"
            " border: 1px solid transparent; border-radius: 12px; padding: 0 8px; }"
            "QPushButton:hover { color: %s; background: %s; }"
            "QPushButton:focus { border-color: %s; }"
            "QPushButton:disabled { color: %s; }"
            % (theme.TEXT_MUTED.name(), theme.TEXT.name(), theme.ink(10),
               theme.ACCENT.name(), theme.ink(34)))
        return button

    # ------------------------------------------------------------------
    def _target(self):
        widget = self._steps[self._index][2] if self._steps else None
        if widget is None or not widget.isVisible():
            return None
        return widget

    def _target_rect(self):
        widget = self._target()
        if widget is None:
            return None
        # 目标可能在滚动区里、和蒙版不是父子关系；统一绕一圈全局坐标。
        rect = QRect(widget.mapToGlobal(QPoint(0, 0)), widget.size())
        rect.moveTopLeft(self.mapFromGlobal(rect.topLeft()))
        if rect.width() < 24 or rect.height() < 24:
            return None          # 还没铺开或者没显示，别画一个退化的洞
        return rect.adjusted(-6, -6, 6, 6)

    def paintEvent(self, event) -> None:           # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        veil = QColor(0, 0, 0, 132) if theme.is_light() else QColor(0, 0, 0, 168)
        whole = QPainterPath()
        whole.addRect(QRectF(self.rect()))
        hole = self._target_rect()
        if hole is not None:
            cut = QPainterPath()
            cut.addRoundedRect(QRectF(hole), 12, 12)
            whole = whole.subtracted(cut)
        painter.fillPath(whole, veil)
        if hole is not None:
            painter.setPen(QPen(theme.ACCENT, 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(hole).adjusted(1, 1, -1, -1), 12, 12)
        painter.end()

    def resizeEvent(self, event) -> None:          # noqa: N802
        super().resizeEvent(event)
        self._place()

    # ------------------------------------------------------------------
    def _place(self) -> None:
        self._card.adjustSize()
        width, height = self.width(), self.height()
        card = self._card
        hole = self._target_rect()
        if hole is None:
            card.move(max(0, (width - card.width()) // 2),
                      max(0, (height - card.height()) // 2))
            return
        x = hole.center().x() - card.width() // 2
        x = max(16, min(x, width - card.width() - 16))
        below = hole.bottom() + 12
        above = hole.top() - card.height() - 12
        if below + card.height() <= height - 16:
            y = below
        elif above >= 16:
            y = above
        else:
            y = max(16, height - card.height() - 16)
        card.move(int(x), int(y))

    def _render(self) -> None:
        if not self._steps:
            self._finish()
            return
        title, parts, _target = self._steps[self._index]
        self._title.setText(translate(title))
        self._body.setText("\n\n".join(translate(part) for part in parts))
        self._body.setFixedWidth(self._card.width() - 32)
        self._count.setText(translate("第 %d / %d 步")
                            % (self._index + 1, len(self._steps)))
        last = self._index == len(self._steps) - 1
        self._next.setText(translate("知道了" if last else "下一步"))
        self._prev.setEnabled(self._index > 0)
        self._skip.setVisible(not last)
        self._card.adjustSize()
        self._place()
        self.update()

    def _go(self, delta: int) -> None:
        if delta > 0 and self._index >= len(self._steps) - 1:
            self._finish()
            return
        self._index = max(0, min(self._index + delta, len(self._steps) - 1))
        self._render()

    def _finish(self) -> None:
        self.closed.emit()

    # ------------------------------------------------------------------
    def mousePressEvent(self, event) -> None:      # noqa: N802
        event.accept()          # 蒙版吞掉点击，别让下面的控件被误触

    def mouseReleaseEvent(self, event) -> None:    # noqa: N802
        event.accept()

    def keyPressEvent(self, event) -> None:        # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self._finish()
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter,
                           Qt.Key.Key_Right):
            self._go(1)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Left:
            self._go(-1)
            event.accept()
            return
        super().keyPressEvent(event)
