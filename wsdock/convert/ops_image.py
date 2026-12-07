"""图片处理：缩放、转格式、压到目标字节、水印、旋转翻转、灰度、模糊、亮度对比度。

全部用 Qt 自带的 `QImage` / `QPainter`，不引入 Pillow。这样做有两个实际好处：
安装包不额外长十几 MB，也不需要在打包时处理 C 扩展；代价是「锐化 / 浮雕」
这类卷积滤镜没有现成实现——宁可不出现在界面上，也不塞一个慢到卡住队列的
纯 Python 卷积。

压缩到目标字节是这里最有用的一条：先二分 JPEG/WebP 质量，仍超标再逐步缩边，
最多六轮。用户要的是「这张图发得出去」，不是某个固定质量值。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import (QColor, QFont, QImage, QImageReader, QImageWriter,
                           QPainter, QTransform)

from .errors import Cancelled, FileProcError
from .model import human_size
from .ops_general import Context, OpResult, _fail, _ok, _skip, sanitize

IMAGE_EXTS = frozenset({"jpg", "jpeg", "png", "webp", "bmp", "gif", "tif", "tiff"})
OUTPUT_FORMATS = ("jpg", "png", "webp", "bmp")

MIN_QUALITY = 25
MAX_QUALITY = 95
MAX_SHRINK_STEPS = 6


def is_image(path: Path) -> bool:
    return path.suffix.lower().lstrip(".") in IMAGE_EXTS


def _load(path: Path) -> QImage:
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    if not reader.canRead():
        raise FileProcError("读不出这张图片：%s" % (reader.errorString() or path.name))
    image = reader.read()
    if image.isNull():
        raise FileProcError("图片内容为空：%s" % path.name)
    return image


def _flatten(image: QImage) -> QImage:
    """JPEG 没有 alpha：透明区域先铺白底，否则会变成黑块。"""
    if image.format() in (QImage.Format.Format_RGB32, QImage.Format.Format_RGB888):
        return image.convertToFormat(QImage.Format.Format_RGB32)
    flat = QImage(image.size(), QImage.Format.Format_RGB32)
    flat.fill(Qt.GlobalColor.white)
    painter = QPainter(flat)
    try:
        painter.drawImage(0, 0, image)
    finally:
        painter.end()
    return flat


def _resize(image: QImage, params: dict) -> QImage:
    longest = int(params.get("resize_max") or 0)
    percent = int(params.get("resize_pct") or 0)
    if longest > 0 and max(image.width(), image.height()) > longest:
        return image.scaled(longest, longest, Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
    if 0 < percent < 100:
        width = max(1, int(image.width() * percent / 100))
        height = max(1, int(image.height() * percent / 100))
        return image.scaled(width, height, Qt.AspectRatioMode.IgnoreAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
    return image


def _orient(image: QImage, params: dict) -> QImage:
    if params.get("flip_h"):
        image = image.mirrored(True, False)
    if params.get("flip_v"):
        image = image.mirrored(False, True)
    angle = int(params.get("rotation") or 0) % 360
    if angle:
        image = image.transformed(QTransform().rotate(angle),
                                  Qt.TransformationMode.SmoothTransformation)
    return image


def _grayscale(image: QImage) -> QImage:
    return image.convertToFormat(QImage.Format.Format_Grayscale8) \
        .convertToFormat(QImage.Format.Format_RGB32)


def _blur(image: QImage, radius: int) -> QImage:
    """缩小再放大近似高斯：比逐像素卷积快两个数量级，效果够用。"""
    factor = max(2, min(16, int(radius)))
    small = image.scaled(max(1, image.width() // factor),
                         max(1, image.height() // factor),
                         Qt.AspectRatioMode.IgnoreAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
    return small.scaled(image.size(), Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.SmoothTransformation)


def _levels(image: QImage, brightness: int, contrast: float) -> QImage:
    """亮度/对比度用 256 项查找表，`bytes.translate` 是 C 速度。

    像素格式先统一成 RGB32（BGRA，alpha 恒为 255），这样四个字节可以共用
    同一张表；alpha 再单独刷回 255，避免对比度调低时把图片刷成半透明。
    """
    if brightness == 0 and abs(contrast - 1.0) < 0.01:
        return image
    source = image.convertToFormat(QImage.Format.Format_RGB32)
    table = bytearray(256)
    for value in range(256):
        mapped = (value - 128) * contrast + 128 + brightness
        table[value] = max(0, min(255, int(round(mapped))))
    data = bytearray(bytes(source.constBits()))
    data = bytearray(data.translate(bytes(table)))
    if len(data) >= 4:
        data[3::4] = b"\xff" * (len(data) // 4)
    result = QImage(bytes(data), source.width(), source.height(),
                    source.bytesPerLine(), QImage.Format.Format_RGB32)
    return result.copy()                   # 脱离临时 bytes 的生命周期


def _watermark(image: QImage, text: str) -> QImage:
    base = image.convertToFormat(QImage.Format.Format_ARGB32)
    painter = QPainter(base)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        size = max(14, min(base.width(), base.height()) // 16)
        font = QFont()
        font.setFamilies(["Microsoft YaHei UI", "PingFang SC", "Noto Sans CJK SC",
                          "Segoe UI"])
        font.setPixelSize(size)
        font.setBold(True)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        width = metrics.horizontalAdvance(text)
        height = metrics.height()
        margin = max(12, size // 2)
        x = max(margin, base.width() - width - margin)
        y = max(height, base.height() - margin)
        # 先画一层暗影，白字压在浅色照片上才看得清。
        painter.setPen(QColor(0, 0, 0, 110))
        painter.drawText(x + 1, y + 1, text)
        painter.setPen(QColor(255, 255, 255, 190))
        painter.drawText(x, y, text)
    finally:
        painter.end()
    return base


def _encode(image: QImage, fmt: str, quality: int) -> bytes:
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    try:
        writer = QImageWriter(buffer, fmt.encode("ascii"))
        if fmt in ("jpg", "webp"):
            writer.setQuality(max(1, min(100, quality)))
        if not writer.write(image):
            raise FileProcError("写不出图片：%s" % writer.errorString())
        return bytes(buffer.data())
    finally:
        buffer.close()


def _under_target(image: QImage, fmt: str, target: int,
                  ctx: Context) -> tuple[bytes, int]:
    """二分质量；仍超标就缩边。返回 (字节, 使用的质量)。"""
    low, high = MIN_QUALITY, MAX_QUALITY
    best = _encode(image, fmt, low)
    if len(best) <= target:
        # 从低往高找能塞下的最大质量。
        while low < high:
            ctx.tick()
            middle = (low + high + 1) // 2
            data = _encode(image, fmt, middle)
            if len(data) <= target:
                best, low = data, middle
            else:
                high = middle - 1
        return best, low
    # 最低质量都超标：缩边重试。
    current = image
    quality = MIN_QUALITY
    for _ in range(MAX_SHRINK_STEPS):
        ctx.tick()
        current = current.scaled(max(1, int(current.width() * 0.85)),
                                 max(1, int(current.height() * 0.85)),
                                 Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
        best = _encode(current, fmt, quality)
        if len(best) <= target:
            return best, quality
    raise FileProcError("压到 %s 以内仍失败（当前 %s）"
                        % (human_size(target), human_size(len(best))))


def _save(image: QImage, dest: Path, fmt: str, params: dict,
          ctx: Context) -> None:
    target = int(params.get("target_size") or 0)
    quality = int(params.get("jpeg_quality") or 88)
    if fmt == "jpg":
        image = _flatten(image)
    elif fmt == "bmp":
        target = 0                         # BMP 无损，谈目标字节没有意义
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        if target > 0 and fmt in ("jpg", "webp"):
            data, _used = _under_target(image, fmt, target, ctx)
            dest.write_bytes(data)
            return
        if target > 0 and fmt == "png":
            current = image
            for _ in range(MAX_SHRINK_STEPS):
                ctx.tick()
                data = _encode(current, "png", 100)
                if len(data) <= target:
                    dest.write_bytes(data)
                    return
                current = current.scaled(max(1, int(current.width() * 0.85)),
                                         max(1, int(current.height() * 0.85)),
                                         Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation)
            raise FileProcError("PNG 压到 %s 以内仍失败" % human_size(target))
        dest.write_bytes(_encode(image, fmt, quality))
    except (OSError, FileProcError):
        try:
            if dest.exists():
                dest.unlink()              # 不留半截文件
        except OSError:
            pass
        raise


def process(ctx: Context, src: Path, params: dict, step_id: str = "") -> OpResult:
    if src.suffix.lower().lstrip(".") not in IMAGE_EXTS:
        return _skip(src, "image", "不是受支持的图片格式", step_id)
    fmt = str(params.get("target_format") or "jpg").lower()
    if fmt == "jpeg":
        fmt = "jpg"
    if fmt not in OUTPUT_FORMATS:
        fmt = "jpg"
    if ctx.dry_run:
        name = "%s_processed.%s" % (src.stem, fmt)
        return _ok(src, "image", "→ %s" % name, ctx.out_dir / name, step_id)
    try:
        image = _load(src)
        ctx.tick()
        image = _resize(image, params)
        image = _orient(image, params)
        if params.get("grayscale"):
            image = _grayscale(image)
        if params.get("blur"):
            image = _blur(image, int(params.get("blur") or 1))
        bright = int(params.get("brightness") or 0)
        contrast = float(params.get("contrast") or 1.0)
        image = _levels(image, bright, contrast)
        if str(params.get("watermark") or "").strip():
            image = _watermark(image, str(params["watermark"]).strip()[:80])

        dest = ctx.unique(ctx.out_dir / sanitize("%s_processed.%s"
                                                 % (src.stem, fmt)))
        _save(image, dest, fmt, params, ctx)
    except Cancelled:
        raise
    except (FileProcError, OSError, ValueError) as exc:
        return _fail(src, "image", str(exc), step_id)
    ctx.journal.record("write", dst=dest, note="image")
    detail = "→ %s（%s" % (dest.name, human_size(dest.stat().st_size))
    if int(params.get("target_size") or 0):
        detail += "，目标 ≤ %s" % human_size(int(params["target_size"]))
    detail += "）"
    return _ok(src, "image", detail, dest, step_id)
