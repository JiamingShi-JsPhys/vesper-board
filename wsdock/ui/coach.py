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

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QTimer, Signal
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
        self._foot = foot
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

        # 卡片宽度按内容来：中文三颗按钮 360 刚好，英文的 “Don't show again”
        # 一颗就要两百多像素，写死 360 会把底排挤到互相压住（自 origin/main
        # 的 _fit_width 移植）。只增不减，免得翻到最后一步（按钮换成更短的
        # “Got it”）时卡片忽地缩一下。
        self._card_width = 360
        self._card.setFixedWidth(self._card_width)
        # 重新量的计时器（见 _schedule_refresh）：挂在 self 上，导览销毁时一起没。
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(0)
        self._refresh_timer.timeout.connect(self._refresh)
        # 页面后加的子控件会盖在蒙版上面，布局变了洞也要重画：盯住宿主，
        # 尺寸/布局一变就重新量一遍（合并到下一个事件循环，只跑一次）。
        self._owner.installEventFilter(self)
        self._render()

    # ------------------------------------------------------------------
    def _target(self):
        """这一条要指的控件；没显示出来就当没有，换成整页居中。"""
        if not self._steps:
            return None
        target = self._steps[self._index][2]
        if isinstance(target, QWidget):
            widget = target
        else:
            widget = getattr(self._owner, str(target), None)
        if widget is None:
            return None
        try:
            return widget if widget.isVisible() else None
        except RuntimeError:
            # 页面重渲染过（刷新/换插件），旧控件的 C++ 对象已经没了：
            # 当成「没得指」，别让 paintEvent 抛异常——那会导致整块蒙版不画。
            return None

    def _target_rect(self):
        widget = self._target()
        if widget is None:
            return None
        # 目标可能在滚动区里、和蒙版不是父子关系；统一绕一圈全局坐标。
        try:
            rect = QRect(widget.mapToGlobal(QPoint(0, 0)), widget.size())
        except RuntimeError:         # 同上：控件已销毁
            return None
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

    def showEvent(self, event) -> None:            # noqa: N802
        super().showEvent(event)
        # 页面后来加的子控件会盖在蒙版上面：显示时抬一次就够了，别在每次
        # 重新量的时候都重排一遍子控件顺序（拖动窗口时会一帧一次）。
        self.raise_()
        # 显示的那一刻页面常常还没走完布局：卡片位置和「洞」都是拿旧几何量
        # 的，蒙版就画成整页压暗、一处没框。隔一个事件循环再量一次。
        self._schedule_refresh()

    def eventFilter(self, obj, event) -> bool:     # noqa: N802
        if obj is self._owner and event.type() in (
                QEvent.Type.Resize, QEvent.Type.Show,
                QEvent.Type.LayoutRequest):
            self._schedule_refresh()
        return super().eventFilter(obj, event)

    def _schedule_refresh(self) -> None:
        # 计时器必须是自己的子对象：`QTimer.singleShot` 那种写法只有 Python
        # 包装器活着，导览关掉（deleteLater）之后计时器一响就是
        # 「Internal C++ object already deleted」。
        if not self._refresh_timer.isActive():
            self._refresh_timer.start()

    def _refresh(self) -> None:
        """按当前几何重新量一遍：卡片尺寸、位置、蒙版上的洞。"""
        if not self.isVisible():
            return
        self._fit_card()
        self._card.adjustSize()
        self._place()          # 里面会 update()，蒙版跟着重画

    # ------------------------------------------------------------------
    def _place(self) -> None:
        self._card.adjustSize()
        width, height = self.width(), self.height()
        card = self._card
        hole = self._target_rect()
        if hole is None:
            card.move(max(0, (width - card.width()) // 2),
                      max(0, (height - card.height()) // 2))
            self.update()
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
        # 卡片只是子控件，它自己挪位置不会让父控件的蒙版重画——洞留在原处，
        # 看起来就是「框选和说明对不上」。
        self.update()

    def _render(self) -> None:
        if not self._steps:            # 数据驱动的页面可能给一条空教程
            self._finish()
            return
        step = self._steps[self._index]
        if len(step) > 3 and step[3] and self._goto is not None:
            self._goto(step[3])    # 跨页引导：先把要讲的页面切出来
        self._title.setText(translate(step[0]))
        self._body.setText("\n\n".join(translate(part) for part in step[1]))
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
        self._fit_card()
        self._card.adjustSize()
        self._place()
        self.update()

    def _fit_card(self) -> None:
        """定卡片宽度与正文高度。

        宽度按底排（计数 + 三颗按钮）的最小宽度来：布局在空间不够时不会
        报错，只会把按钮压到比文字还窄——看着就是「按钮叠在一起」。英文的
        “Don't show again” 一颗就要两百多像素，写死 360 一定会互相压住。

        高度不能靠 `QLabel.sizeHint()`：换了宽度之后它还按上一次的宽度报高
        度，卡片就按「旧宽度下两行」的高度定死，真铺开时三行塞进两行的高度，
        末行被底排压住、首行被卡片上沿切掉。换行后的真实行数只有
        `heightForWidth()` 知道，所以正文高度直接按最终宽度写死。
        """
        self._foot.invalidate()
        # 用 sizeHint 而不是 minimumSize：`_ghost` 们可能被显式设成很窄的
        # 最小宽，minimumSize 会报一个「压扁也合规」的数，算不出真实需要。
        # 32 是左右内边距，2 是卡片描边，4 留给布局取整——差这两像素
        # 就会把最长的按钮切掉半个字母。
        need = self._foot.sizeHint().width() + 38
        cap = max(320, self._owner.width() - 32)
        self._card_width = max(self._card_width, min(need, cap))
        width = min(self._card_width, cap)
        if width != self._card.width():
            self._card.setFixedWidth(width)
        body_width = max(120, width - 32)
        self._body.setFixedWidth(body_width)
        needed = self._body.heightForWidth(body_width)
        if needed > 0 and needed != self._body.height():
            self._body.setFixedHeight(needed)

    def _go(self, delta: int) -> None:
        if delta > 0 and self._index >= len(self._steps) - 1:
            self._finish()
            return
        self._index = max(0, min(self._index + delta, len(self._steps) - 1))
        self._render()

    def _finish(self) -> None:
        # 走完/关掉就别再盯住宿主了：调用方随后会 hide + deleteLater，
        # 这期间宿主的一次布局请求不该再惊动一个正在拆的控件。
        try:
            self._owner.removeEventFilter(self)
        except RuntimeError:           # 宿主先没了
            pass
        self._refresh_timer.stop()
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
