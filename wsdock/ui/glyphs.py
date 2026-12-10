"""线性图标：用 QPainter 现画，不引第三方图标库。

网格 24×24、1.7 单位描边、圆头圆角——和正文的细笔画同一路数，图标不会比
文字更吵。只画轮廓、不填色，颜色一律由调用方给（默认取当前主题），浅色与
深色模式下都不会出现一块黑图标。

加一个图标就在 `_DRAWERS` 里加一个函数，坐标写死在 24 的网格里；不要在这里
读 `i18n.LANG`，图标不随语言变。
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QIcon, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPixmap)

from . import theme

GRID = 24.0
_STROKE = 1.7
_CACHE: dict[tuple, QIcon] = {}


def _rr(path: QPainterPath, x: float, y: float, w: float, h: float,
        r: float = 2.6) -> None:
    path.addRoundedRect(QRectF(x, y, w, h), r, r)


def _line(path: QPainterPath, x1: float, y1: float, x2: float, y2: float) -> None:
    path.moveTo(x1, y1)
    path.lineTo(x2, y2)


# ---------------------------------------------------------------- 内容类
def _image(path: QPainterPath) -> None:
    _rr(path, 3.4, 4.4, 17.2, 15.2, 3.2)
    path.addEllipse(QPointF(8.6, 9.8), 1.7, 1.7)
    path.moveTo(4.6, 17.4)
    path.lineTo(9.8, 12.0)
    path.lineTo(13.4, 15.4)
    path.lineTo(16.8, 12.2)
    path.lineTo(19.4, 15.0)


def _doc(path: QPainterPath) -> None:
    path.moveTo(6.4, 3.4)
    path.lineTo(13.6, 3.4)
    path.lineTo(18.2, 8.0)
    path.lineTo(18.2, 20.6)
    path.lineTo(6.4, 20.6)
    path.closeSubpath()
    path.moveTo(13.6, 3.4)
    path.lineTo(13.6, 8.0)
    path.lineTo(18.2, 8.0)
    _line(path, 9.2, 12.6, 15.4, 12.6)
    _line(path, 9.2, 15.8, 15.4, 15.8)
    _line(path, 9.2, 18.4, 13.0, 18.4)


def _text(path: QPainterPath) -> None:
    _line(path, 5.4, 6.2, 18.6, 6.2)
    _line(path, 12.0, 6.2, 12.0, 18.2)
    _line(path, 8.8, 18.4, 15.2, 18.4)


def _audio(path: QPainterPath) -> None:
    for x, height in ((5.2, 5.6), (8.8, 11.4), (12.4, 16.4), (16.0, 9.4),
                      (19.6, 4.6)):
        _line(path, x, 12 - height / 2, x, 12 + height / 2)


def _archive(path: QPainterPath) -> None:
    _rr(path, 3.6, 6.2, 16.8, 14.2, 2.8)
    _line(path, 3.6, 9.8, 20.4, 9.8)
    path.moveTo(9.8, 6.2)
    path.lineTo(9.8, 3.8)
    path.lineTo(14.2, 3.8)
    path.lineTo(14.2, 6.2)


def _zip(path: QPainterPath) -> None:
    _archive(path)
    for y in (11.6, 14.0, 16.4, 18.8):
        _line(path, 12.0, y, 12.0, y + 0.6)


def _convert(path: QPainterPath) -> None:
    _rr(path, 3.8, 3.4, 11.6, 13.0, 2.6)
    _line(path, 6.6, 7.4, 12.4, 7.4)
    _line(path, 6.6, 10.4, 10.6, 10.4)
    # 环形箭头：换格式，不是「查找替换」那种直线对调
    ring = QRectF(12.0, 11.6, 8.4, 8.4)
    path.arcMoveTo(ring, 300)
    path.arcTo(ring, 300, 300)
    path.moveTo(17.2, 19.4)
    path.lineTo(20.6, 19.8)
    path.lineTo(19.6, 16.6)


def _extract(path: QPainterPath) -> None:
    _line(path, 4.6, 15.4, 4.6, 20.2)
    _line(path, 4.6, 20.2, 19.4, 20.2)
    _line(path, 19.4, 20.2, 19.4, 15.4)
    _line(path, 12.0, 16.2, 12.0, 5.2)
    path.moveTo(9.0, 8.2)
    path.lineTo(12.0, 5.2)
    path.lineTo(15.0, 8.2)


def _tex(path: QPainterPath) -> None:
    _rr(path, 4.4, 4.0, 15.2, 16.4, 2.6)
    _line(path, 8.2, 9.0, 15.8, 9.0)
    _line(path, 12.0, 9.0, 12.0, 16.0)


def _watermark(path: QPainterPath) -> None:
    path.moveTo(12.0, 3.6)
    path.cubicTo(16.2, 8.6, 18.2, 11.6, 18.2, 14.2)
    path.cubicTo(18.2, 17.6, 15.4, 20.4, 12.0, 20.4)
    path.cubicTo(8.6, 20.4, 5.8, 17.6, 5.8, 14.2)
    path.cubicTo(5.8, 11.6, 7.8, 8.6, 12.0, 3.6)
    path.closeSubpath()


# ---------------------------------------------------------------- 整理类
def _rename(path: QPainterPath) -> None:
    path.moveTo(4.4, 19.6)
    path.lineTo(5.8, 14.6)
    path.lineTo(15.2, 5.2)
    path.lineTo(18.8, 8.8)
    path.lineTo(9.4, 18.2)
    path.closeSubpath()
    _line(path, 14.0, 6.4, 17.6, 10.0)


def _move(path: QPainterPath) -> None:
    path.moveTo(3.4, 8.2)
    path.lineTo(9.2, 8.2)
    path.lineTo(10.8, 10.4)
    path.lineTo(20.6, 10.4)
    path.lineTo(20.6, 19.6)
    path.lineTo(3.4, 19.6)
    path.closeSubpath()
    _line(path, 11.2, 15.0, 16.4, 15.0)
    path.moveTo(14.2, 12.8)
    path.lineTo(16.6, 15.0)
    path.lineTo(14.2, 17.2)


def _copy(path: QPainterPath) -> None:
    _rr(path, 3.8, 3.8, 10.6, 10.6, 2.4)
    _rr(path, 9.6, 9.6, 10.6, 10.6, 2.4)


def _dedup(path: QPainterPath) -> None:
    path.addEllipse(QPointF(9.4, 9.8), 5.0, 5.0)
    path.addEllipse(QPointF(14.6, 14.2), 5.0, 5.0)


def _delete(path: QPainterPath) -> None:
    _line(path, 4.6, 7.0, 19.4, 7.0)
    path.moveTo(9.4, 7.0)
    path.lineTo(9.4, 4.6)
    path.lineTo(14.6, 4.6)
    path.lineTo(14.6, 7.0)
    path.moveTo(6.8, 7.2)
    path.lineTo(7.8, 20.4)
    path.lineTo(16.2, 20.4)
    path.lineTo(17.2, 7.2)


# ---------------------------------------------------------------- 界面类
def _sort(path: QPainterPath) -> None:
    path.moveTo(3.8, 5.2)
    path.lineTo(20.2, 5.2)
    path.lineTo(14.0, 12.6)
    path.lineTo(14.0, 19.8)
    path.lineTo(10.0, 17.2)
    path.lineTo(10.0, 12.6)
    path.closeSubpath()


def _sparkle(path: QPainterPath) -> None:
    path.moveTo(12.0, 3.4)
    path.quadTo(12.0, 12.0, 20.6, 12.0)
    path.quadTo(12.0, 12.0, 12.0, 20.6)
    path.quadTo(12.0, 12.0, 3.4, 12.0)
    path.quadTo(12.0, 12.0, 12.0, 3.4)


def _grid(path: QPainterPath) -> None:
    for x, y in ((4.0, 4.0), (13.0, 4.0), (4.0, 13.0), (13.0, 13.0)):
        _rr(path, x, y, 7.0, 7.0, 2.2)


def _chevron(path: QPainterPath) -> None:
    path.moveTo(9.4, 5.6)
    path.lineTo(15.4, 12.0)
    path.lineTo(9.4, 18.4)


def _close(path: QPainterPath) -> None:
    _line(path, 6.6, 6.6, 17.4, 17.4)
    _line(path, 17.4, 6.6, 6.6, 17.4)


# ---------------------------------------------------------------- 操作专属
# 一个操作一个形状：看图就知道是干什么的，不必先读名字。都画在 24 网格里。
def _doc_text(path: QPainterPath) -> None:
    _doc(path)
    _line(path, 8.6, 12.4, 15.6, 12.4)
    _line(path, 12.1, 12.4, 12.1, 18.2)
    _line(path, 10.4, 18.2, 13.8, 18.2)


def _doc_md(path: QPainterPath) -> None:
    """文件 + 井号：井号就是 Markdown 的通用记号，比一个字母 M 认得准。"""
    _doc(path)
    _line(path, 9.8, 11.8, 8.8, 18.4)
    _line(path, 14.0, 11.8, 13.0, 18.4)
    _line(path, 7.8, 14.0, 15.6, 14.0)
    _line(path, 7.4, 16.2, 15.2, 16.2)


def _replace(path: QPainterPath) -> None:
    _line(path, 4.6, 9.0, 14.4, 9.0)
    path.moveTo(11.8, 6.6)
    path.lineTo(14.6, 9.0)
    path.lineTo(11.8, 11.4)
    _line(path, 19.4, 15.0, 9.6, 15.0)
    path.moveTo(12.2, 12.6)
    path.lineTo(9.4, 15.0)
    path.lineTo(12.2, 17.4)


def _normalize(path: QPainterPath) -> None:
    for y, right in ((7.0, 19.4), (11.0, 16.2), (15.0, 19.4), (19.0, 13.8)):
        _line(path, 4.6, y, right, y)


def _encoding(path: QPainterPath) -> None:
    path.moveTo(9.0, 5.4)
    path.lineTo(4.6, 12.0)
    path.lineTo(9.0, 18.6)
    path.moveTo(15.0, 5.4)
    path.lineTo(19.4, 12.0)
    path.lineTo(15.0, 18.6)
    _line(path, 13.2, 6.2, 10.8, 17.8)


def _levels(path: QPainterPath) -> None:
    for x, knob in ((5.6, 8.4), (12.0, 14.6), (18.4, 6.6)):
        _line(path, x, 4.2, x, 19.8)
        path.addEllipse(QPointF(x, knob), 1.9, 1.9)


def _layers(path: QPainterPath) -> None:
    for y in (7.4, 12.0, 16.6):
        path.moveTo(3.6, y)
        path.lineTo(12.0, y - 3.4)
        path.lineTo(20.4, y)
        path.lineTo(12.0, y + 3.4)
        path.closeSubpath()


def _sigma(path: QPainterPath) -> None:
    path.moveTo(17.6, 5.4)
    path.lineTo(7.4, 5.4)
    path.lineTo(13.4, 12.0)
    path.lineTo(7.4, 18.6)
    path.lineTo(17.6, 18.6)


def _dedup_check(path: QPainterPath) -> None:
    _rr(path, 3.6, 3.6, 12.4, 12.4, 3.0)
    _rr(path, 8.0, 8.0, 12.4, 12.4, 3.0)
    path.moveTo(11.8, 14.6)
    path.lineTo(13.8, 16.6)
    path.lineTo(17.4, 12.2)


def _info(path: QPainterPath) -> None:
    path.addEllipse(QPointF(12, 12), 8.6, 8.6)
    _line(path, 12, 11.4, 12, 16.6)
    _line(path, 12, 7.8, 12, 8.4)


def _help(path: QPainterPath) -> None:
    path.addEllipse(QPointF(12, 12), 8.6, 8.6)
    path.moveTo(9.3, 9.5)
    path.cubicTo(9.8, 7.6, 14.2, 7.6, 14.7, 9.7)
    path.cubicTo(15.1, 11.7, 12.0, 11.7, 12.0, 14.1)
    _line(path, 12, 16.4, 12, 16.7)


def _drop(path: QPainterPath) -> None:
    _line(path, 4.6, 14.8, 4.6, 19.8)
    _line(path, 4.6, 19.8, 19.4, 19.8)
    _line(path, 19.4, 19.8, 19.4, 14.8)
    _line(path, 12.0, 4.4, 12.0, 14.0)
    path.moveTo(8.8, 10.9)
    path.lineTo(12.0, 14.2)
    path.lineTo(15.2, 10.9)


_DRAWERS = {
    "image": _image, "doc": _doc, "text": _text, "audio": _audio,
    "archive": _archive, "zip": _zip, "convert": _convert, "extract": _extract,
    "tex": _sigma, "watermark": _watermark,
    "rename": _rename, "move": _move, "copy": _copy, "dedup": _dedup_check,
    "delete": _delete, "doc_text": _doc_text, "doc_md": _doc_md,
    "replace": _replace, "normalize": _normalize, "encoding": _encoding,
    "levels": _levels, "layers": _layers,
    "info": _info, "help": _help, "drop": _drop,
    "sort": _sort, "sparkle": _sparkle, "grid": _grid, "chevron": _chevron,
    "close": _close,
}


def pixmap(name: str, size: int = 18, color: QColor | None = None,
           ratio: float = 2.0) -> QPixmap:
    drawer = _DRAWERS.get(name)
    canvas = int(round(size * ratio))
    pm = QPixmap(canvas, canvas)
    pm.setDevicePixelRatio(ratio)
    pm.fill(Qt.GlobalColor.transparent)
    if drawer is None:
        return pm
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    scale = size / GRID
    painter.scale(scale, scale)
    pen = QPen(color or theme.TEXT, _STROKE)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    path = QPainterPath()
    drawer(path)
    painter.drawPath(path)
    painter.end()
    return pm


def icon(name: str, size: int = 18, color: QColor | None = None) -> QIcon:
    """同尺寸同颜色只渲染一次；主题切换靠 `theme.MODE` 让缓存失效。"""
    tint = color or theme.TEXT
    key = (name, size, tint.name(), tint.alpha(), theme.MODE)
    hit = _CACHE.get(key)
    if hit is None:
        hit = QIcon(pixmap(name, size, tint))
        _CACHE[key] = hit
    return hit


# ---------------------------------------------------------------- 应用图标
# 圆角底板 + 白色线稿：一个操作一块「App 图标」。底板用超椭圆（squircle），
# 不是普通圆角矩形——Apple 的连续曲率在 40 px 上下差别很明显。
_TILE_CACHE: dict[tuple, QPixmap] = {}


def _squircle(rect: QRectF, n: float = 4.6, steps: int = 96) -> QPainterPath:
    """|x|^n + |y|^n = 1 的超椭圆，用折线密采样后交给抗锯齿。"""
    path = QPainterPath()
    cx, cy = rect.center().x(), rect.center().y()
    rx, ry = rect.width() / 2, rect.height() / 2
    for i in range(steps + 1):
        angle = 2 * math.pi * i / steps
        ca, sa = math.cos(angle), math.sin(angle)
        x = math.copysign(abs(ca) ** (2 / n), ca) * rx
        y = math.copysign(abs(sa) ** (2 / n), sa) * ry
        if i == 0:
            path.moveTo(cx + x, cy + y)
        else:
            path.lineTo(cx + x, cy + y)
    path.closeSubpath()
    return path


def _deep(tint: QColor) -> QColor:
    """把分类色压到白线稿读得清的深度：亮度封顶、饱和度托底，色相不动。

    接近灰的颜色（整理类）不能补饱和度——补了会凭空变成红色，看上去像是
    另一个分类。这一类就压深一点，保持中性。
    """
    hue, light, sat = tint.hueF(), tint.lightnessF(), tint.saturationF()
    if sat < 0.18:
        return QColor.fromHslF(0.0, 0.0, min(light, 0.44))
    return QColor.fromHslF(hue, max(sat, 0.62), min(light, 0.52))


def app_icon(name: str, size: int = 44, tint: QColor | None = None,
             ratio: float = 2.0) -> QPixmap:
    base = _deep(tint or theme.ACCENT)
    key = (name, size, base.name(), theme.MODE)
    hit = _TILE_CACHE.get(key)
    if hit is not None:
        return hit

    canvas = int(round(size * ratio))
    pm = QPixmap(canvas, canvas)
    pm.setDevicePixelRatio(ratio)
    pm.fill(Qt.GlobalColor.transparent)
    drawer = _DRAWERS.get(name)

    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    body = QRectF(0, 0, size, size)
    shape = _squircle(body)

    grad = QLinearGradient(0, 0, 0, size)
    grad.setColorAt(0.0, base.lighter(116))
    grad.setColorAt(1.0, base.darker(120))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(grad)
    painter.drawPath(shape)

    # 顶部一层很淡的高光：只在边缘附近看得出，中间不受影响。
    painter.save()
    painter.setClipPath(shape)
    gloss = QLinearGradient(0, 0, 0, size * 0.62)
    gloss.setColorAt(0.0, QColor(255, 255, 255, 54))
    gloss.setColorAt(1.0, QColor(255, 255, 255, 0))
    painter.setBrush(gloss)
    painter.drawRect(body)
    painter.restore()

    if drawer is not None:
        inner = size * 0.52
        painter.save()
        painter.translate((size - inner) / 2, (size - inner) / 2)
        painter.scale(inner / GRID, inner / GRID)
        pen = QPen(QColor(255, 255, 255, 242), 2.05)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        path = QPainterPath()
        drawer(path)
        painter.drawPath(path)
        painter.restore()

    # 浅色模式下白底白图标会糊在一起，靠一圈极淡的描边留住轮廓。
    edge = QColor(0, 0, 0, 26) if theme.is_light() else QColor(255, 255, 255, 30)
    ring = QPen(edge, 1.0)
    painter.setPen(ring)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(_squircle(body.adjusted(0.5, 0.5, -0.5, -0.5)))
    painter.end()

    _TILE_CACHE[key] = pm
    return pm
