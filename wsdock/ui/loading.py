"""加载遮罩：把当前页面拍成一张模糊的静帧，上面放「加载中」和转圈。

插件页的数据读取在后台线程完成；这个遮罩只在耗时超过一小段时间后出现，
避免快插件闪一下。遮罩盖住主内容区，侧栏仍然可用。
"""

from __future__ import annotations

import math

from PySide6.QtCore import QEvent, QPointF, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from . import theme
from .localize import translate

_BLUR_DIVISOR = 14          # 先缩到 1/14 再放大，近似高斯模糊
_SPINNER_SIZE = 40
_TICK_MS = 70


class Spinner(QWidget):
    """12 根短线的转圈；只在遮罩可见时走定时器。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(_SPINNER_SIZE, _SPINNER_SIZE)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._step = 0
        self._timer = QTimer(self)
        self._timer.setInterval(_TICK_MS)
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        if not self._timer.isActive():
            self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def _tick(self) -> None:
        self._step = (self._step + 1) % 12
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        center = QPointF(self.width() / 2, self.height() / 2)
        radius = min(self.width(), self.height()) / 2 - 4
        for i in range(12):
            behind = (self._step - i) % 12
            alpha = int(255 * (1 - behind / 12) ** 1.7)
            color = QColor(theme.ACCENT)
            color.setAlpha(max(16, alpha))
            painter.setPen(QPen(color, 3.0, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap))
            angle = math.radians(i * 30 - 90)
            inner = QPointF(center.x() + math.cos(angle) * (radius - 7),
                            center.y() + math.sin(angle) * (radius - 7))
            outer = QPointF(center.x() + math.cos(angle) * radius,
                            center.y() + math.sin(angle) * radius)
            painter.drawLine(inner, outer)


class LoadingOverlay(QWidget):
    """盖在主内容区上的加载页；`show_over(page)` 会先给 page 拍一张模糊快照。"""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._pixmap = QPixmap()
        self._text = translate("加载中")
        self._spinner = Spinner(self)
        # 遮罩期间把焦点拿过来：否则用户敲字会打进被盖住的搜索框里，
        # 松手时才发现内容跑到了看不见的地方。
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.hide()
        parent.installEventFilter(self)

    # ------------------------------------------------------------ 生命周期
    def show_over(self, page: QWidget | None = None, text: str = "") -> None:
        self._text = text or translate("加载中")
        # 先扔掉上一张快照：新页面拍不到时也不该露出上一个页面的内容。
        self._pixmap = QPixmap()
        if page is not None:
            shot = _blur(page)
            if not shot.isNull():
                self._pixmap = shot
        self._fit()
        self._spinner.start()
        self.show()
        self.raise_()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self.update()

    def hide_over(self) -> None:
        self._spinner.stop()
        self.hide()
        # 快照可能包含消息/课表等内容，收起后立刻释放，不在内存里留着。
        self._pixmap = QPixmap()

    @property
    def running(self) -> bool:
        return self.isVisible()

    @property
    def has_snapshot(self) -> bool:
        """是否已经拍到可用的页面快照（拍不到时只画纯色遮罩）。"""
        return not self._pixmap.isNull()

    # ------------------------------------------------------------ 几何
    def _fit(self) -> None:
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt 命名
        if obj is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self._fit()
        return super().eventFilter(obj, event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._spinner.move((self.width() - _SPINNER_SIZE) // 2,
                           (self.height() - _SPINNER_SIZE) // 2 - 22)

    # ------------------------------------------------------------ 绘制
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        if not self._pixmap.isNull():
            painter.drawPixmap(self.rect(), self._pixmap)
        painter.fillRect(
            self.rect(),
            QColor(250, 251, 253, 112) if theme.is_light()
            else QColor(5, 5, 8, 96))
        painter.setPen(QColor(26, 32, 44) if theme.is_light() else theme.TEXT)
        painter.setFont(theme.font(10.5, QFont.Weight.DemiBold))
        painter.drawText(
            QRect(0, self.height() // 2 + 32, self.width(), 28),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
            self._text)

    # 遮罩就是用来挡住下面的页面的，别让点击穿透到正在加载的控件。
    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        event.accept()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        # 焦点已经在这里了，再把按键放下去等于让它去操作看不见的控件。
        event.accept()


def _blur(page: QWidget) -> QPixmap:
    """用「缩小再放大」近似高斯模糊：比 QGraphicsBlurEffect 便宜且跨平台稳定。

    页面本身是 `background: transparent`，直接 grab 会得到一张大部分透明的
    图；先按窗口同款渐变铺底，模糊后才是一张完整的「当前页面」快照。
    """
    try:
        shot = page.grab()
    except Exception:               # noqa: BLE001 - 拍不到就退化成纯色遮罩
        return QPixmap()
    if shot.isNull():
        return shot
    dpr = shot.devicePixelRatio()
    if dpr and dpr != 1.0:
        # 高 DPI 屏幕上 grab() 给的是物理像素（150% 就是 1.5 倍）。带 DPR 的
        # 位图按逻辑像素绘制，直接铺底只会盖住左上角一块，所以先摊平成 1:1。
        shot = shot.scaled(
            shot.deviceIndependentSize().toSize(),
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation)
        shot.setDevicePixelRatio(1.0)
    width, height = shot.width(), shot.height()
    if width < 8 or height < 8:
        return shot

    canvas = QPixmap(width, height)
    top, bottom = theme.page_colors()
    background = QLinearGradient(0, 0, 0, height)
    background.setColorAt(0.0, top)
    background.setColorAt(1.0, bottom)
    painter = QPainter(canvas)
    painter.fillRect(canvas.rect(), background)
    painter.drawPixmap(0, 0, shot)
    painter.end()

    small = canvas.scaled(
        max(1, width // _BLUR_DIVISOR), max(1, height // _BLUR_DIVISOR),
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation)
    return small.scaled(
        width, height, Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation)
