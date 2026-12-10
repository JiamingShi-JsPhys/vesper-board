"""蒙版导览（从文件处理页提炼，全 APP 共用）。

压暗整个窗口，只在要讲的那一块留个洞，卡片贴着它说话——比在页面顶部
插一张卡更清楚，人不用在「说的」和「指的」之间来回找。

步骤是 ``(标题, 正文段, 目标[, 页面 key])``：

* 目标给控件引用，或 owner 的属性名（文件处理页的老写法）；
* 目标没显示出来（页面还没切过去、控件还收着）就当没有，卡片整页居中；
* 带第 4 个元素时，渲染这一步前先经 ``goto`` 回调切页——跨页引导用，
  蒙版盖在窗口上不动，底下的页面按步骤走。
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QHBoxLayout, QPushButton, QVBoxLayout,
                               QWidget)

from . import theme
from .ds import H_ACTION
from .kit import _label, _muted
from .localize import translate


def _ghost(text: str, tip: str = "") -> QPushButton:
    """行内文字按钮：默认灰，悬停变浅底（文件处理页同款）。"""
    button = QPushButton(text)
    button.setFont(theme.font(9))
    button.setFixedHeight(H_ACTION)
    button.setMinimumWidth(24)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if tip:
        button.setToolTip(tip)
    button.setStyleSheet(
        "QPushButton { color: __MUTED__; background: transparent;"
        " border: 1px solid transparent; border-radius: 12px; padding: 0 8px; }"
        "QPushButton:hover { color: __TEXT__; background: __INK10__; }"
        "QPushButton:focus { border-color: __ACCENT__; }"
        "QPushButton:disabled { color: __INK34__; background: transparent; }")
    return button


class Coach(QWidget):
    """首次使用的分步说明：蒙版聚光，叠在窗口（或页面）之上。"""

    closed = Signal()

    def __init__(self, owner, steps, *, goto=None) -> None:
        super().__init__(owner)
        self._owner = owner
        self._goto = goto
        self._steps = [tuple(step) for step in steps]
        self._index = 0
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

        self._card = QWidget(self)
        self._card.setObjectName("coachCard")
        self._card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._card.setStyleSheet(
            # 卡片必须不透明：半透明的话，底下的文件名会从字缝里透出来。
            "QWidget#coachCard { background: __CARD__;"
            " border: 1px solid __INK26__; border-radius: 12px; }")
        col = QVBoxLayout(self._card)
        col.setContentsMargins(16, 12, 16, 12)
        col.setSpacing(8)
        self._title = _label("", 10, weight=QFont.Weight.DemiBold)
        self._body = _muted("", 9)
        self._body.setWordWrap(True)
        for widget in (self._title, self._body):
            col.addWidget(widget)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        self._count = _muted("", 9)
        foot.addWidget(self._count)
        foot.addStretch(1)
        self._prev = _ghost(translate("上一步"), translate("回到上一条"))
        self._prev.clicked.connect(lambda: self._go(-1))
        foot.addWidget(self._prev)
        self._skip = _ghost(translate("不再显示"), translate("以后不再自动出现"))
        self._skip.clicked.connect(self._finish)
        foot.addWidget(self._skip)
        self._next = QPushButton("下一步")
        self._next.setFont(theme.font(9, QFont.Weight.DemiBold))
        self._next.setFixedHeight(H_ACTION)
        self._next.setMinimumWidth(80)
        self._next.setCursor(Qt.CursorShape.PointingHandCursor)
        self._next.setStyleSheet(
            "QPushButton { color: white; background: %s; border: none;"
            " border-radius: 12px; padding: 0 12px; }"
            "QPushButton:hover { background: %s; }"
            % (theme.ACCENT.name(), theme.ACCENT.lighter(112).name()))
        self._next.clicked.connect(lambda: self._go(1))
        foot.addWidget(self._next)
        col.addLayout(foot)

        self._card.setFixedWidth(360)
        self._render()

    # ------------------------------------------------------------------
    def _target(self):
        """这一条要指的控件；没显示出来就当没有，换成整页居中。"""
        target = self._steps[self._index][2]
        if isinstance(target, QWidget):
            widget = target
        else:
            widget = getattr(self._owner, str(target), None)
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
        whole.addRect(self.rect())
        hole = self._target_rect()
        if hole is not None:
            cut = QPainterPath()
            cut.addRoundedRect(hole, 12, 12)
            whole = whole.subtracted(cut)
        painter.fillPath(whole, veil)
        if hole is not None:
            pen = QPen(theme.ACCENT, 2)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(hole.adjusted(1, 1, -1, -1), 12, 12)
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
        step = self._steps[self._index]
        if len(step) > 3 and step[3] and self._goto is not None:
            self._goto(step[3])    # 跨页引导：先把要讲的页面切出来
        self._title.setText(translate(step[0]))
        self._body.setText("\n\n".join(translate(part) for part in step[1]))
        self._body.setFixedWidth(self._card.width() - 32)
        self._count.setText(translate("第 %d / %d 步")
                            % (self._index + 1, len(self._steps)))
        # 按钮也要跟渲染走：导览是显示时才创建的，创建之后全局 localize
        # 扫描不会再经过这里（按钮文案曾因此在英文界面残留中文）。
        self._prev.setText(translate("上一步"))
        self._prev.setToolTip(translate("回到上一条"))
        self._skip.setText(translate("不再显示"))
        self._skip.setToolTip(translate("以后不再自动出现"))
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
