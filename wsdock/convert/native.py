"""内置转换引擎：转换在本进程里完成，不依赖任何外部可执行文件。

覆盖范围（都只用 Python 标准库 + PySide6，不需要额外装东西）：

| 源 | 可以转成 |
|---|---|
| 图片（png/jpg/webp/bmp/gif/tif/ico）与 svg | png / jpg / webp / bmp / tif / ico / pdf |
| PDF | png / jpg / webp / docx / md / txt（按页取文字） |
| txt / md / html / csv / json / 日志 | pdf / png / jpg / webp / docx / xlsx / md / txt / html / json |
| docx / pptx | pdf / png / jpg / webp / md / txt |
| xlsx | pdf / png / jpg / webp / md / txt / csv / json |

md/txt/html/csv/json 这五类目标产出的是纯文本，写盘前统一过
`TextOptions.apply()`；图片类源到图片/PDF 的路径统一过 `ImageOptions`
处理管线（旋转 → 翻转 → 滤镜 → 亮度对比度 → 水印 → 编码）。

刻意**不**做的事：音视频（mp3/mp4）、PDF 版式还原、Office 复杂排版。这些
要么需要 ffmpeg 这类外部引擎，要么需要一整套排版实现；遇到时 `supports()`
返回假，由宿主回退到插件声明并已准备好的外部引擎，而不是给一个「看起来成功」的坏结果。

线程模型：所有函数都是同步的，由 `convert_many` 在工作线程里逐个调用。
`cancel` 在每个文件、每一页、压缩二分的每一轮之间检查一次，长文档也能及时停下。
"""

from __future__ import annotations

import csv
import html
import io
import json
import logging
import re
from itertools import zip_longest
from pathlib import Path

from PySide6.QtCore import (QBuffer, QIODevice, QMarginsF, QRectF, QSize,
                            QSizeF, Qt, QUrl)
from PySide6.QtGui import (QColor, QFont, QImage, QImageReader, QImageWriter,
                           QPageLayout, QPageSize, QPainter, QPdfWriter,
                           QTextDocument, QTransform)
from PySide6.QtPdf import QPdfDocument

try:                                    # QtSvg 是可选模块：缺了只影响 svg 源
    from PySide6.QtSvg import QSvgRenderer
except Exception:                       # noqa: BLE001 - 精简构建可能没有这个模块
    QSvgRenderer = None                 # type: ignore[assignment,misc]

from . import ooxml
from .options import ImageOptions, TextOptions
from .runner import Cancelled, ConvertError

log = logging.getLogger("wsdock.convert")

LABEL = "内置引擎"
VERSION = "1.1.0"

IMAGE_EXTS = frozenset(
    {"png", "jpg", "jpeg", "jpe", "jfif", "webp", "bmp", "gif", "tif", "tiff", "ico"})
TEXT_EXTS = frozenset(
    {"txt", "md", "markdown", "html", "htm", "csv", "tsv", "json", "log", "rst",
     "xml", "yaml", "yml", "ini", "conf"})
OFFICE_EXTS = frozenset({"docx", "xlsx", "pptx"})
IMAGE_TARGETS = frozenset({"png", "jpg", "jpeg", "webp", "bmp", "tif", "tiff"})
# 产出纯文本的目标：写盘前统一过 TextOptions（含「文本类源产出的内容」）。
TEXT_TARGETS = frozenset({"md", "txt", "html", "csv", "json"})

# A4 @ 144 dpi；PDF 里图片和文字都用这个基准，打印出来不会糊。
_DPI = 144
_PAGE_MARGIN_MM = 14
_MAX_PDF_PAGES = 500


# ------------------------------------------------------------------ 能力表
def _is_image_src(src: str) -> bool:
    """svg 和位图一样能进图片管线；QtSvg 缺席时它就不算图片源。"""
    return src in IMAGE_EXTS or (src == "svg" and QSvgRenderer is not None)


def supports(source: Path | str, target: str) -> bool:
    src = Path(source).suffix.lower().lstrip(".")
    tgt = str(target or "").lower().strip()
    # 同格式文本「转换」＝处理模式的落点：内容过 TextOptions 后原样写回。
    if tgt == src and src in TEXT_EXTS:
        return True
    if tgt == "pdf":
        return _is_image_src(src) or src in TEXT_EXTS or src in OFFICE_EXTS
    if tgt in IMAGE_TARGETS or tgt == "ico":
        return (_is_image_src(src) or src == "pdf" or src in TEXT_EXTS
                or src in OFFICE_EXTS)
    if tgt == "docx":
        return src == "pdf" or src in TEXT_EXTS
    if tgt == "xlsx":
        return src in ("csv", "tsv", "txt", "json")
    if tgt == "md" or tgt == "txt":
        return src == "pdf" or src in TEXT_EXTS or src in OFFICE_EXTS
    if tgt == "html":
        return src in TEXT_EXTS
    if tgt == "csv":
        return src in ("xlsx", "json")
    if tgt == "json":
        return src in ("xlsx", "csv", "tsv", "json")
    return False


def formats(target: str) -> bool:
    """有没有任意一种源能转成 target（对应外部引擎的 `formats <f>`）。"""
    tgt = str(target or "").lower().strip()
    return tgt in (IMAGE_TARGETS | TEXT_TARGETS | {"pdf", "docx", "xlsx", "ico"})


# ------------------------------------------------------------------ 小工具
def _tick(cancel) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled("已取消")


def _unique(path: Path) -> Path:
    """同名文件不覆盖：加 (1)、(2)……和外部引擎的默认行为一致。"""
    if not path.exists():
        return path
    for index in range(1, 1000):
        candidate = path.with_name("%s (%d)%s" % (path.stem, index, path.suffix))
        if not candidate.exists():
            return candidate
    raise ConvertError("输出目录里同名文件太多：%s" % path.name)


def _ext(target: str) -> str:
    value = str(target or "").lower().strip()
    return "jpg" if value == "jpeg" else value


def _flatten(image: QImage) -> QImage:
    """jpg 没有 alpha 通道：先铺白底，否则透明区域会变成黑块。"""
    if not image.hasAlphaChannel():
        return image
    flat = QImage(image.size(), QImage.Format.Format_RGB32)
    flat.fill(Qt.GlobalColor.white)
    painter = QPainter(flat)
    painter.drawImage(0, 0, image)
    painter.end()
    return flat


def _load_svg(path: Path) -> QImage:
    """SVG → 位图：按 SVG 自己声明的默认尺寸栅格化一次。"""
    if QSvgRenderer is None:
        raise ConvertError("本机 Qt 缺少 SVG 模块（QtSvg），读不了 .svg 文件")
    renderer = QSvgRenderer(str(path))
    if not renderer.isValid():
        raise ConvertError("这不是一个能解析的 SVG：%s" % path.name)
    size = renderer.defaultSize()
    if size is None or size.isEmpty() or size.width() <= 0 or size.height() <= 0:
        size = QSize(512, 512)
    if max(size.width(), size.height()) < 128:
        # 很多 SVG 是 24×24 的图标 viewBox，按默认尺寸渲染出来没法看，放大一倍
        size = QSize(size.width() * 2, size.height() * 2)
    image = QImage(size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    try:
        renderer.render(painter, QRectF(image.rect()))
    finally:
        painter.end()
    return image


def _load_image(path: Path) -> QImage:
    if path.suffix.lower() == ".svg":
        return _load_svg(path)
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    if not reader.canRead():
        raise ConvertError("读不出这张图片：%s" % (reader.errorString() or path.name))
    image = reader.read()
    if image.isNull():
        raise ConvertError("图片内容为空：%s" % path.name)
    return image


def _save_ico(image: QImage, dest: Path) -> None:
    """ico 编码器只吃 ≤256px 的图：大了先缩到 256（保比例）。"""
    side = max(image.width(), image.height())
    if side > 256:
        image = _downscale(image, 256.0 / side)
    writer = QImageWriter(str(dest), b"ico")
    if not writer.canWrite():
        raise ConvertError("这个格式的编码器不可用：ICO")
    if not writer.write(image):
        raise ConvertError("写不出图片：%s" % writer.errorString())


def _save_image(image: QImage, dest: Path, quality: int | None = None,
                max_bytes: int | None = None, cancel=None) -> None:
    fmt = dest.suffix.lower().lstrip(".")
    fmt = "jpg" if fmt in ("jpeg", "jpe") else fmt
    if fmt == "jpg":
        image = _flatten(image)
    if max_bytes:
        # 有体积上限：先在内存里压到位，再一次性落盘，避免反复覆写文件
        blob = _fit_bytes(image, fmt, quality, int(max_bytes), cancel)
        try:
            dest.write_bytes(blob)
        except OSError as exc:
            raise ConvertError("写文件失败：%s" % exc) from exc
        return
    writer = QImageWriter(str(dest), fmt.encode("ascii", "ignore"))
    if not writer.canWrite():
        raise ConvertError("这个格式的编码器不可用：%s" % fmt.upper())
    if quality is not None and fmt in ("jpg", "webp"):
        try:
            writer.setQuality(max(1, min(100, int(quality))))
        except (TypeError, ValueError):
            pass
    if not writer.write(image):
        raise ConvertError("写不出图片：%s" % writer.errorString())


# ------------------------------------------------------------------ 体积压缩
_QUALITY_FLOOR = 20            # max_bytes 二分质量的下限
_QUALITY_CEIL = 90             # 没指定 quality 时的二分上限
_DOWNSCALE_STEP = 0.85
_DOWNSCALE_MAX = 4             # 降采样最多 4 次：再小就没什么看的必要了


def _encode_bytes(image: QImage, fmt: str, quality: int | None) -> bytes:
    """在内存里编码一次，用来试探体积。"""
    buffer = QBuffer()
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
        raise ConvertError("编码缓冲区打不开")
    try:
        writer = QImageWriter(buffer, fmt.encode("ascii", "ignore"))
        if not writer.canWrite():
            raise ConvertError("这个格式的编码器不可用：%s" % fmt.upper())
        if quality is not None and fmt in ("jpg", "webp"):
            try:
                writer.setQuality(max(1, min(100, int(quality))))
            except (TypeError, ValueError):
                pass
        if not writer.write(image):
            raise ConvertError("写不出图片：%s" % writer.errorString())
        return bytes(buffer.data())
    finally:
        buffer.close()


def _search_quality(image: QImage, fmt: str, ceiling: int | None,
                    max_bytes: int, cancel=None) -> bytes | None:
    """二分找「体积塞得进 max_bytes 的最高质量」，塞不进返回 None。"""
    low = _QUALITY_FLOOR
    high = _QUALITY_FLOOR if ceiling is None else max(_QUALITY_FLOOR, min(100, int(ceiling)))
    best: bytes | None = None
    while low <= high:
        _tick(cancel)
        mid = (low + high) // 2
        blob = _encode_bytes(image, fmt, mid)
        if len(blob) <= max_bytes:
            best = blob
            low = mid + 1
        else:
            high = mid - 1
    return best


def _downscale(image: QImage, scale: float) -> QImage:
    return image.scaled(max(1, round(image.width() * scale)),
                        max(1, round(image.height() * scale)),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation)


def _fit_bytes(image: QImage, fmt: str, quality: int | None, max_bytes: int,
               cancel=None) -> bytes:
    """把图压进 max_bytes。

    jpg/webp 有质量轴：先二分质量；连下限质量都超了再按 0.85 倍逐步降采样，
    最多 4 次，每次降完重新二分。png 等没有质量轴的格式只能降采样。
    全部手段用尽还超：把最接近的一版写出去——「比目标略大」好过整个转换
    失败，用户看得到体积要求，可以自己再删内容。
    """
    work = image
    if fmt in ("jpg", "webp"):
        # 上限取用户给的 quality，没给就 90；下限固定 20
        ceiling = _QUALITY_CEIL if quality is None else quality
        best = _search_quality(work, fmt, ceiling, max_bytes, cancel)
        scale = 1.0
        for _ in range(_DOWNSCALE_MAX):
            if best is not None:
                return best
            scale *= _DOWNSCALE_STEP
            # 每次都从原图缩，避免上一轮的压缩痕迹糊上加糊
            work = _downscale(image, scale)
            best = _search_quality(work, fmt, ceiling, max_bytes, cancel)
        return best if best is not None else _encode_bytes(work, fmt, _QUALITY_FLOOR)
    blob = _encode_bytes(work, fmt, None)
    if len(blob) <= max_bytes:
        return blob
    scale = 1.0
    for _ in range(_DOWNSCALE_MAX):
        scale *= _DOWNSCALE_STEP
        work = _downscale(image, scale)
        _tick(cancel)
        blob = _encode_bytes(work, fmt, None)
        if len(blob) <= max_bytes:
            return blob
    return blob


# ------------------------------------------------------------------ 图片处理管线
# 3x3 卷积核。blur 除以 9；emboss 结果整体偏暗，卷完 +128 拉回中间调。
_FILTER_KERNELS = {
    "sharpen": ((0, -1, 0), (-1, 5, -1), (0, -1, 0)),
    "blur": ((1, 1, 1), (1, 1, 1), (1, 1, 1)),
    "emboss": ((-2, -1, 0), (-1, 1, 1), (0, 1, 2)),
}
_FILTER_DIVISOR = {"sharpen": 1, "blur": 9, "emboss": 1}
_FILTER_OFFSET = {"sharpen": 0, "blur": 0, "emboss": 128}


def _process_image(image: QImage, opts: ImageOptions | None,
                   cancel=None) -> QImage:
    """按 ImageOptions 走一遍处理管线：旋转 → 翻转 → 滤镜 → 亮度对比度 → 水印。

    顺序固定：水印放最后，保证字永远端正地待在右下角，不跟着图一起被旋转。
    opts 为空或没有生效的处理项时原样返回——一个像素都不碰，编码参数
    （quality）不在管线里，属于 `_save_image` 的事。
    """
    if opts is None or not opts.is_active():
        return image
    out = image
    angle = int(opts.rotate or 0) % 360
    if angle:
        out = out.transformed(QTransform().rotate(angle))
    if opts.flip == "h":
        # 用 QTransform 镜像而不是 mirrored(bool, bool)：后者在 Qt 6.9 起
        # 标记废弃，Qt.Orientation 重载又只在新版才有，这个写法两头都兼容
        out = out.transformed(QTransform().scale(-1.0, 1.0))
    elif opts.flip == "v":
        out = out.transformed(QTransform().scale(1.0, -1.0))
    if opts.filter == "gray":
        out = out.convertToFormat(QImage.Format.Format_Grayscale8)
    elif opts.filter in _FILTER_KERNELS:
        out = _convolve3x3(out, _FILTER_KERNELS[opts.filter],
                           _FILTER_DIVISOR[opts.filter],
                           _FILTER_OFFSET[opts.filter], cancel)
    if opts.brightness != 100 or opts.contrast != 100:
        out = _apply_levels(out, opts.brightness, opts.contrast)
    if opts.watermark:
        out = _watermark(out, opts.watermark)
    return out


def _convolve3x3(image: QImage, kernel, divisor: int, offset: int,
                 cancel=None) -> QImage:
    """手写 3x3 卷积。

    为什么不用 numpy：转换引擎的依赖面必须干净（见 AGENTS.md「不引第三方
    依赖」），纯 Python 逐像素算对几百万像素的大图会慢——但转换本来就在
    后台线程里跑，宁可慢也不能让用户先装一堆科学计算包。边缘用复制填充，
    alpha 不参与卷积（卷了会在边缘发黑/发白）。
    """
    src = image.convertToFormat(QImage.Format.Format_ARGB32)
    width, height = src.width(), src.height()
    if width < 3 or height < 3:
        return image                     # 太小卷不出意义
    stride = src.bytesPerLine()
    raw = bytes(src.constBits())
    rows = [raw[y * stride: y * stride + width * 4] for y in range(height)]
    out_buf = bytearray(stride * height)
    k00, k01, k02 = kernel[0]
    k10, k11, k12 = kernel[1]
    k20, k21, k22 = kernel[2]
    for y in range(height):
        _tick(cancel)
        up = rows[y - 1] if y > 0 else rows[0]
        mid = rows[y]
        down = rows[y + 1] if y < height - 1 else rows[height - 1]
        base = y * stride
        for x in range(width):
            xl = (x - 1 if x > 0 else 0) * 4
            xc = x * 4
            xr = (x + 1 if x < width - 1 else width - 1) * 4
            for ch in (0, 1, 2):
                acc = (k00 * up[xl + ch] + k01 * up[xc + ch] + k02 * up[xr + ch]
                       + k10 * mid[xl + ch] + k11 * mid[xc + ch]
                       + k12 * mid[xr + ch]
                       + k20 * down[xl + ch] + k21 * down[xc + ch]
                       + k22 * down[xr + ch])
                value = acc // divisor + offset
                if value < 0:
                    value = 0
                elif value > 255:
                    value = 255
                out_buf[base + xc + ch] = value
            out_buf[base + xc + 3] = mid[xc + 3]
    result = QImage(bytes(out_buf), width, height, stride,
                    QImage.Format.Format_ARGB32)
    return result.copy()                 # copy 脱离缓冲区，避免底层内存悬空


def _apply_levels(image: QImage, brightness: int, contrast: int) -> QImage:
    """亮度/对比度：256 项查找表先算好，再逐像素查表映射（每通道一次乘加）。"""
    scale = max(0.0, float(brightness)) / 100.0
    factor = max(0.0, float(contrast)) / 100.0
    table = bytearray(256)
    for value in range(256):
        mapped = ((value * scale) - 128.0) * factor + 128.0
        if mapped < 0:
            mapped = 0
        elif mapped > 255:
            mapped = 255
        table[value] = int(mapped + 0.5)
    src = image.convertToFormat(QImage.Format.Format_ARGB32)
    width, height = src.width(), src.height()
    stride = src.bytesPerLine()
    out_buf = bytearray(bytes(src.constBits()))
    # ARGB32 每 4 字节一组，alpha 不动
    for i in range(0, len(out_buf) - 3, 4):
        out_buf[i] = table[out_buf[i]]
        out_buf[i + 1] = table[out_buf[i + 1]]
        out_buf[i + 2] = table[out_buf[i + 2]]
    result = QImage(bytes(out_buf), width, height, stride,
                    QImage.Format.Format_ARGB32)
    return result.copy()


def _watermark(image: QImage, text: str) -> QImage:
    """右下角半透明白字（alpha≈128）。字号随图走：max(16, 短边//15)，
    大图字跟着大、小图保证 16px 起步还能看清。"""
    canvas = image.convertToFormat(QImage.Format.Format_ARGB32)
    size = max(16, min(canvas.width(), canvas.height()) // 15)
    font = _base_font()
    font.setPixelSize(size)
    painter = QPainter(canvas)
    try:
        painter.setFont(font)
        painter.setPen(QColor(255, 255, 255, 128))
        margin = max(4, size // 4)
        rect = canvas.rect().adjusted(margin, margin, -margin, -margin)
        painter.drawText(rect,
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom,
                         text)
    finally:
        painter.end()
    return canvas


def _configure_pdf(writer: QPdfWriter, title: str, landscape: bool = False) -> None:
    writer.setResolution(_DPI)
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    writer.setPageOrientation(
        QPageLayout.Orientation.Landscape if landscape
        else QPageLayout.Orientation.Portrait)
    writer.setPageMargins(QMarginsF(_PAGE_MARGIN_MM, _PAGE_MARGIN_MM,
                                    _PAGE_MARGIN_MM, _PAGE_MARGIN_MM),
                          QPageLayout.Unit.Millimeter)
    try:
        writer.setTitle(title)
    except Exception:                       # noqa: BLE001 - 元数据失败不影响正文
        pass


def _image_pdf(image: QImage, dest: Path) -> None:
    writer = QPdfWriter(str(dest))
    _configure_pdf(writer, dest.stem, landscape=image.width() > image.height())
    painter = QPainter(writer)
    try:
        page = QRectF(0, 0, writer.width(), writer.height())
        painter.fillRect(page, Qt.GlobalColor.white)
        scaled = image.size().scaled(page.size().toSize(),
                                     Qt.AspectRatioMode.KeepAspectRatio)
        target = QRectF(0, 0, scaled.width(), scaled.height())
        target.moveCenter(page.center())
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(target, image)
    finally:
        painter.end()


def _base_font() -> QFont:
    font = QFont()
    # 覆盖三个平台的中文字体；都不在时 Qt 自己会退回系统默认。
    font.setFamilies(["Microsoft YaHei UI", "PingFang SC", "Noto Sans CJK SC",
                      "Segoe UI", "Helvetica Neue"])
    font.setPointSizeF(10.5)
    return font


def _new_document() -> QTextDocument:
    doc = QTextDocument()
    doc.setDefaultFont(_base_font())
    doc.setDocumentMargin(0)
    return doc


def _blocks_html(blocks: list[ooxml.Block]) -> str:
    out: list[str] = []
    for block in blocks:
        text = block.text or ""
        if block.kind == "h1":
            out.append("<h1>%s</h1>" % text)
        elif block.kind == "h2":
            out.append("<h2>%s</h2>" % text)
        elif block.kind == "bullet":
            out.append("<ul><li>%s</li></ul>" % text)
        elif block.kind == "table":
            out.append(text)
        else:
            out.append("<p>%s</p>" % (text or "<br>"))
    return "".join(out)


def _docx_document(path: Path) -> QTextDocument:
    blocks, media = ooxml.read_docx(path)
    doc = _new_document()
    for key, blob in media.items():
        image = QImage.fromData(blob)
        if not image.isNull():
            doc.addResource(QTextDocument.ResourceType.ImageResource,
                            QUrl(key), image)
    doc.setHtml("<html><body>%s</body></html>" % _blocks_html(blocks))
    return doc


def _html_table(rows: list[list[str]]) -> str:
    """rows → 朴素 HTML 表格片段（docx/pdf 渲染和 xlsx 块导出共用）。"""
    body = "".join(
        "<tr>%s</tr>" % "".join("<td>%s</td>" % html.escape(value) for value in row)
        for row in rows)
    if not body:
        return ""
    return ("<table border='1' cellspacing='0' cellpadding='4'>%s</table>" % body)


def _xlsx_document(path: Path) -> QTextDocument:
    sheets = ooxml.read_xlsx(path)
    parts: list[str] = []
    for sheet in sheets:
        parts.append("<h3>%s</h3>" % html.escape(sheet.name))
        if not sheet.rows:
            continue
        parts.append(_html_table(sheet.rows))
    doc = _new_document()
    doc.setHtml("<html><body>%s</body></html>" % "".join(parts))
    return doc


def _pptx_document(path: Path) -> QTextDocument:
    slides = ooxml.read_pptx(path)
    parts: list[str] = []
    for index, (title, lines) in enumerate(slides):
        style = ' style="page-break-after:always"' if index < len(slides) - 1 else ""
        body = "".join("<li>%s</li>" % html.escape(line) for line in lines)
        parts.append('<div%s><h1>%s</h1><ul>%s</ul></div>'
                     % (style, html.escape(title), body))
    doc = _new_document()
    doc.setHtml("<html><body>%s</body></html>" % "".join(parts))
    return doc


def _text_document(path: Path) -> QTextDocument:
    raw = _read_text(path)
    doc = _new_document()
    suffix = path.suffix.lower()
    if suffix in (".md", ".markdown"):
        doc.setMarkdown(raw)
        return doc
    if suffix in (".html", ".htm"):
        # QTextDocument 只按富文本渲染，不执行脚本、也不会去网上取图。
        doc.setHtml(raw)
        return doc
    escaped = html.escape(raw)
    doc.setHtml("<html><body><pre style='white-space:pre-wrap'>%s</pre></body></html>"
                % escaped)
    return doc


def _read_text(path: Path) -> str:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ConvertError("读不了这个文件：%s" % exc) from exc
    for encoding in ("utf-8-sig", "utf-16", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _document(path: Path) -> QTextDocument:
    suffix = path.suffix.lower().lstrip(".")
    if suffix == "docx":
        return _docx_document(path)
    if suffix == "xlsx":
        return _xlsx_document(path)
    if suffix == "pptx":
        return _pptx_document(path)
    if suffix in TEXT_EXTS:
        return _text_document(path)
    raise ConvertError("内置引擎还不会读 .%s 文件" % suffix)


def _doc_pdf(doc: QTextDocument, dest: Path) -> None:
    writer = QPdfWriter(str(dest))
    _configure_pdf(writer, dest.stem)
    doc.setPageSize(QSizeF(writer.width(), writer.height()))
    doc.print_(writer)


def _doc_images(doc: QTextDocument, dest: Path, quality: int | None,
                cancel=None, opts: ImageOptions | None = None) -> list[Path]:
    """按页面切图：先算出总页数，再逐页平移画布。每页位图都过一遍图片管线。"""
    page = QSizeF(1240, 1754)             # A4 @150dpi
    doc.setPageSize(page)
    total = max(1, doc.pageCount())
    out: list[Path] = []
    max_bytes = opts.max_bytes if opts is not None else None
    for index in range(total):
        _tick(cancel)
        image = QImage(int(page.width()), int(page.height()),
                       QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.white)
        painter = QPainter(image)
        try:
            painter.translate(0, -index * page.height())
            doc.drawContents(painter, QRectF(0, index * page.height(),
                                             page.width(), page.height()))
        finally:
            painter.end()
        target = dest if total == 1 else dest.with_name(
            "%s-%03d%s" % (dest.stem, index + 1, dest.suffix))
        target = _unique(target)
        _save_image(_process_image(image, opts, cancel), target, quality,
                    max_bytes, cancel)
        out.append(target)
    return out


# ------------------------------------------------------------------ PDF 读
def _pdf_open(path: Path) -> QPdfDocument:
    doc = QPdfDocument()
    error = doc.load(str(path))
    if error != QPdfDocument.Error.None_ or doc.pageCount() <= 0:
        raise ConvertError("打不开这个 PDF：%s" % path.name)
    if doc.pageCount() > _MAX_PDF_PAGES:
        raise ConvertError("PDF 页数太多（%d 页），已中止" % doc.pageCount())
    return doc


def _pdf_images(path: Path, dest: Path, quality: int | None, cancel,
                opts: ImageOptions | None = None) -> list[Path]:
    doc = _pdf_open(path)
    out: list[Path] = []
    max_bytes = opts.max_bytes if opts is not None else None
    try:
        for index in range(doc.pageCount()):
            _tick(cancel)
            point = doc.pagePointSize(index)
            scale = _DPI / 72.0
            size = QSize(max(1, round(point.width() * scale)),
                         max(1, round(point.height() * scale)))
            image = doc.render(index, size)
            if image.isNull():
                raise ConvertError("第 %d 页渲染失败" % (index + 1))
            target = _unique(dest.with_name("%s-%03d%s"
                                            % (dest.stem, index + 1, dest.suffix)))
            _save_image(_process_image(image, opts, cancel), target, quality,
                        max_bytes, cancel)
            out.append(target)
    finally:
        doc.close()
    return out


def _pdf_blocks(path: Path, cancel) -> list[ooxml.Block]:
    """PDF 按页取文字。版式会丢，但内容顺序保留，适合「转成可编辑文本」。"""
    doc = _pdf_open(path)
    blocks: list[ooxml.Block] = []
    try:
        for index in range(doc.pageCount()):
            _tick(cancel)
            selection = doc.getAllText(index)
            text = selection.text() if selection is not None else ""
            if index:
                blocks.append(ooxml.Block("p", ""))
            for line in (text or "").splitlines():
                blocks.append(ooxml.Block("p", html.escape(line.strip())))
    finally:
        doc.close()
    if not any(block.text for block in blocks):
        raise ConvertError("这个 PDF 里没有可提取的文字（可能是扫描件）")
    return blocks


# ------------------------------------------------------------------ 文本 / 表格
def _text_blocks(path: Path) -> list[ooxml.Block]:
    raw = _read_text(path)
    suffix = path.suffix.lower()
    if suffix in (".md", ".markdown"):
        blocks: list[ooxml.Block] = []
        for line in raw.splitlines():
            stripped = line.strip()
            if not stripped:
                blocks.append(ooxml.Block("p", ""))
            elif stripped.startswith("### "):
                blocks.append(ooxml.Block("h2", html.escape(stripped[4:])))
            elif stripped.startswith("## "):
                blocks.append(ooxml.Block("h2", html.escape(stripped[3:])))
            elif stripped.startswith("# "):
                blocks.append(ooxml.Block("h1", html.escape(stripped[2:])))
            elif stripped.startswith(("- ", "* ", "+ ")):
                blocks.append(ooxml.Block("bullet", html.escape(stripped[2:])))
            else:
                blocks.append(ooxml.Block("p", html.escape(stripped)))
        return blocks
    if suffix in (".html", ".htm"):
        # 转 docx 时不去解析 HTML 结构，按标签剥掉后保留文字。
        text = re.sub(r"<[^>]+>", "", raw)
        return [ooxml.Block("p", html.escape(line.strip()))
                for line in html.unescape(text).splitlines() if line.strip()]
    return [ooxml.Block("p", html.escape(line)) for line in raw.splitlines()]


def _csv_rows(path: Path) -> list[list[str]]:
    raw = _read_text(path)
    delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
    try:
        rows = list(csv.reader(io.StringIO(raw), delimiter=delimiter))
    except csv.Error as exc:
        raise ConvertError("这个表格读不了：%s" % exc) from exc
    return rows[:100000]


# ------------------------------------------------------------------ 块 → 纯文本
def _inline_text(fragment: str) -> str:
    """块内文本带 <b>/<br> 这类内联标签和 HTML 实体，落纯文本时剥掉并反转义。

    刻意不 strip：行尾空白留给 TextOptions.strip_trailing 去处理，引擎自己
    不越权（否则那个选项对这些路径就成了空操作）。
    """
    text = re.sub(r"<br\s*/?>", " ", fragment)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text)


_MD_TABLE_ROW = re.compile(r"<tr>(.*?)</tr>", re.S)
_MD_TABLE_CELL = re.compile(r"<td>(.*?)</td>", re.S)


def _table_rows(fragment: str) -> list[list[str]]:
    """把 ooxml 产出的 <table> 片段拆回行列文本；拆不动返回空列表。"""
    rows: list[list[str]] = []
    for row in _MD_TABLE_ROW.findall(fragment):
        cells = [_inline_text(cell).strip()
                 for cell in _MD_TABLE_CELL.findall(row)]
        if cells:
            rows.append(cells)
    return rows


def _blocks_to_markdown(blocks: list[ooxml.Block]) -> str:
    """blocks → Markdown：h1→#、h2→##、bullet→"- "、表格→管道表（兜底 HTML）。"""
    lines: list[str] = []
    for block in blocks:
        text = block.text or ""
        if block.kind == "table":
            rows = _table_rows(text)
            if not rows:
                lines.extend((text, ""))     # 拆不动的表格原样嵌入（HTML 兜底）
                continue
            lines.append("")
            lines.append("| %s |" % " | ".join(c.replace("|", "\\|") for c in rows[0]))
            lines.append("|%s" % ("---|" * len(rows[0])))
            for row in rows[1:]:
                padded = row + [""] * (len(rows[0]) - len(row))
                lines.append("| %s |"
                             % " | ".join(c.replace("|", "\\|")
                                          for c in padded[:len(rows[0])]))
            lines.append("")
            continue
        content = _inline_text(text)
        if block.kind == "h1":
            lines.append("# %s" % content)
        elif block.kind == "h2":
            lines.append("## %s" % content)
        elif block.kind == "bullet":
            lines.append("- %s" % content)
        else:
            lines.append(content)
        lines.append("")
    body = "\n".join(lines).strip("\n")
    return body + "\n" if body else ""


def _blocks_to_text(blocks: list[ooxml.Block]) -> str:
    """blocks → 纯文本行：标题/段落原样，bullet 加 "- "，表格按 Tab 分列。"""
    lines: list[str] = []
    for block in blocks:
        if block.kind == "table":
            rows = _table_rows(block.text or "")
            if rows:
                lines.extend("\t".join(row) for row in rows)
                continue
        content = _inline_text(block.text or "")
        lines.append("- %s" % content if block.kind == "bullet" else content)
    body = "\n".join(lines).rstrip("\n")
    return body + "\n" if body else ""


def _blocks_to_html(blocks: list[ooxml.Block]) -> str:
    """blocks → 最小干净 HTML（h1/h2/p/ul/table）。连续 bullet 归进同一个 <ul>。

    _inline_text 已把实体反转义回原文，落 HTML 前必须重新 escape——输入
    里的字面 "<script>" 才不会变成真的标签。
    """
    out: list[str] = []
    in_list = False
    for block in blocks:
        text = block.text or ""
        if block.kind == "bullet":
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append("<li>%s</li>" % html.escape(_inline_text(text)))
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        if block.kind == "h1":
            out.append("<h1>%s</h1>" % html.escape(_inline_text(text)))
        elif block.kind == "h2":
            out.append("<h2>%s</h2>" % html.escape(_inline_text(text)))
        elif block.kind == "table":
            rows = _table_rows(text)
            if rows:
                body = "".join(
                    "<tr>%s</tr>" % "".join("<td>%s</td>" % html.escape(cell)
                                            for cell in row)
                    for row in rows)
                out.append("<table>%s</table>" % body)
            else:
                out.append(text)             # 兜底：原片段本来就是 HTML
        else:
            content = _inline_text(text)
            if content:
                out.append("<p>%s</p>" % html.escape(content))
    if in_list:
        out.append("</ul>")
    return "".join(out)


def _text_to_html(path: Path) -> str:
    """文本源 → 最小干净 HTML：md 走块解析，html 剥掉脚本后收编，其余按 pre。"""
    raw = _read_text(path)
    suffix = path.suffix.lower()
    if suffix in (".md", ".markdown"):
        body = _blocks_to_html(_text_blocks(path))
    elif suffix in (".html", ".htm"):
        # 已经是 HTML：只剥脚本和样式，其余按用户写的来——这是用户自己的
        # 文档，不是不可信网页，不做彻底消毒。
        body = re.sub(r"(?is)<(script|style)\b[^>]*>.*?</\1>", "", raw)
    else:
        body = "<pre>%s</pre>" % html.escape(raw)
    return ('<!DOCTYPE html>\n<html><head><meta charset="utf-8">'
            "<title>%s</title></head><body>%s</body></html>\n"
            % (html.escape(path.stem), body))


# ------------------------------------------------------------------ office → blocks
def _pptx_blocks(path: Path) -> list[ooxml.Block]:
    """幻灯片 → 标题 h1 + 要点 bullet。"""
    blocks: list[ooxml.Block] = []
    for index, (title, lines) in enumerate(ooxml.read_pptx(path)):
        if index:
            blocks.append(ooxml.Block("p", ""))
        blocks.append(ooxml.Block("h1", html.escape(title)))
        for line in lines:
            blocks.append(ooxml.Block("bullet", html.escape(line)))
    return blocks


def _xlsx_blocks(path: Path) -> list[ooxml.Block]:
    """工作簿 → 每表一个 h2 表名 + 一张表格块。"""
    blocks: list[ooxml.Block] = []
    for index, sheet in enumerate(ooxml.read_xlsx(path)):
        if index:
            blocks.append(ooxml.Block("p", ""))
        blocks.append(ooxml.Block("h2", html.escape(sheet.name)))
        if sheet.rows:
            blocks.append(ooxml.Block("table", _html_table(sheet.rows)))
    return blocks


def _source_blocks(source: Path, suffix: str, cancel=None) -> list[ooxml.Block]:
    """md/txt 目标的统一取材口：pdf/docx/pptx/xlsx/文本源都归一到 blocks。"""
    if suffix == "pdf":
        return _pdf_blocks(source, cancel)
    if suffix == "docx":
        blocks, _media = ooxml.read_docx(source)
        return blocks
    if suffix == "pptx":
        return _pptx_blocks(source)
    if suffix == "xlsx":
        return _xlsx_blocks(source)
    if suffix in TEXT_EXTS:
        return _text_blocks(source)
    raise ConvertError("内置引擎还不会读 .%s 文件" % suffix)


# ------------------------------------------------------------------ 结构化数据
def _load_json(path: Path) -> object:
    try:
        return json.loads(_read_text(path))
    except ValueError as exc:
        raise ConvertError("JSON 解析失败：%s" % exc) from exc


def _json_records(payload: object) -> list[dict]:
    """json → list[dict]。不是这个形状就明说，别硬转出一张谁也读不懂的表。"""
    if (not isinstance(payload, list)
            or not all(isinstance(item, dict) for item in payload)):
        raise ConvertError("JSON 需要是对象数组（[{…}, {…}]）才能转成表格")
    return payload


def _cell_text(value: object) -> str:
    """单元格统一落成字符串；嵌套结构摊成 JSON 字符串而不是 repr。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):          # bool 是 int 子类，必须先判
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def _records_to_rows(records: list[dict]) -> list[list[str]]:
    """list[dict] → 表格行：表头取所有键的并集（按首次出现顺序）。"""
    header: list[str] = []
    seen: set[str] = set()
    for record in records:
        for key in record:
            if key not in seen:
                seen.add(key)
                header.append(str(key))
    rows = [header]
    rows.extend([_cell_text(record.get(key)) for key in header]
                for record in records)
    return rows


def _rows_to_records(rows: list[list[str]]) -> list[dict]:
    """表格行 → list[dict]：第一行当表头（这是 xlsx/csv 惯例）。"""
    if not rows:
        return []
    header = rows[0]
    # 列数不齐时短行用空串补齐，保证每条记录的键和表头一致
    return [dict(zip_longest(header, row, fillvalue="")) for row in rows[1:]]


def _rows_to_csv_text(rows: list[list[str]]) -> str:
    buffer = io.StringIO()
    try:
        csv.writer(buffer, lineterminator="\n").writerows(rows)
    except csv.Error as exc:
        raise ConvertError("生成 CSV 失败：%s" % exc) from exc
    return buffer.getvalue()


def _first_sheet_rows(path: Path) -> list[list[str]]:
    """xlsx 首表的行；一个工作表都没有时 read_xlsx 自己会报错。"""
    sheets = ooxml.read_xlsx(path)
    return sheets[0].rows if sheets else []


# ------------------------------------------------------------------ 文本选项关口
def _apply_text_options(content: str, opts: TextOptions | None) -> str:
    """纯文本目标（md/txt/html/csv/json）写盘前的统一关口。

    options.apply 抛的 re.error 在这里转成 ConvertError——options 模块
    刻意不 import 转换包，把标准库异常翻译成用户能看懂的话是我们的职责。
    """
    if opts is None or not opts.is_active():
        return content
    try:
        return opts.apply(content)
    except re.error as exc:
        raise ConvertError("查找替换的正则写错了：%s" % exc) from exc


def _write_text(path: Path, content: str, opts: TextOptions | None) -> Path:
    try:
        # newline=""：内容里的换行原样落盘。默认的文本模式会把 \n 翻译成
        # \r\n，而 _read_text 是按字节解码的——一来一回 CRLF 会翻倍，
        # 处理模式的「原样写回」就成了空话；行尾想统一走 TextOptions.eol。
        path.write_text(_apply_text_options(content, opts), encoding="utf-8",
                        newline="")
    except OSError as exc:
        raise ConvertError("写文件失败：%s" % exc) from exc
    return path


# ------------------------------------------------------------------ 主入口
def convert(source: Path, target: str, out_dir: Path, *,
            quality: int | None = None, cancel=None,
            image: ImageOptions | None = None,
            text: TextOptions | None = None) -> list[Path]:
    """转一个文件，返回输出路径列表。

    `image` / `text` 是批量转换界面收集的处理选项（见 options.py）：
    image 只作用于图片类源和图片/PDF 目标，text 只作用于纯文本产出
    （md/txt/html/csv/json）。传 None 等于不处理；选项对 quality 这类
    纯编码参数没有影响。
    """
    source = Path(source)
    target = str(target or "").lower().strip()
    if not source.is_file():
        raise ConvertError("找不到这个文件：%s" % source.name)
    if not supports(source, target):
        raise ConvertError("内置引擎不支持把 .%s 转成 %s"
                           % (source.suffix.lstrip("."), target.upper()))
    out = Path(out_dir)
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConvertError("建不了输出目录：%s" % exc) from exc

    _tick(cancel)
    suffix = source.suffix.lower().lstrip(".")
    dest = out / ("%s.%s" % (source.stem, _ext(target)))
    max_bytes = image.max_bytes if image is not None else None

    try:
        # 同格式文本＝处理模式的落点：内容过 TextOptions 原样写回。刻意
        # 不走 blocks 往返——那个往返会丢空行和缩进这类「处理之外」的东西。
        # html/htm 豁免：同格式也要过 _text_to_html 的净化（剥 script/style），
        # 原样写回等于把不可信标记原样落盘。
        if (target == suffix and suffix in TEXT_EXTS
                and suffix not in ("html", "htm")):
            return [_write_text(_unique(dest), _read_text(source), text)]

        if target == "pdf":
            target_path = _unique(dest)
            if _is_image_src(suffix):
                _image_pdf(_process_image(_load_image(source), image, cancel),
                           target_path)
            else:
                _doc_pdf(_document(source), target_path)
            return [target_path]

        if target in IMAGE_TARGETS:
            if _is_image_src(suffix):
                target_path = _unique(dest)
                _save_image(_process_image(_load_image(source), image, cancel),
                            target_path, quality, max_bytes, cancel)
                return [target_path]
            if suffix == "pdf":
                return _pdf_images(source, dest, quality, cancel, image)
            return _doc_images(_document(source), _unique(dest), quality,
                               cancel, image)

        if target == "ico":
            # ico 没有质量轴也不参与 max_bytes：编码器自己只有 ≤256px 这一条规矩
            target_path = _unique(dest)
            _save_ico(_process_image(_load_image(source), image, cancel),
                      target_path)
            return [target_path]

        if target == "md" or target == "txt":
            blocks = _source_blocks(source, suffix, cancel)
            content = (_blocks_to_markdown(blocks) if target == "md"
                       else _blocks_to_text(blocks))
            return [_write_text(_unique(dest), content, text)]

        if target == "html":
            return [_write_text(_unique(dest), _text_to_html(source), text)]

        if target == "csv":
            if suffix == "xlsx":
                rows = _first_sheet_rows(source)
            else:
                rows = _records_to_rows(_json_records(_load_json(source)))
            return [_write_text(_unique(dest), _rows_to_csv_text(rows), text)]

        if target == "json":
            if suffix == "xlsx":
                payload = _rows_to_records(_first_sheet_rows(source))
            elif suffix in ("csv", "tsv"):
                payload = _rows_to_records(_csv_rows(source))
            else:
                # json → json 只做 pretty 化，结构原样保留
                payload = _load_json(source)
            content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
            return [_write_text(_unique(dest), content, text)]

        if target == "docx":
            blocks = (_pdf_blocks(source, cancel) if suffix == "pdf"
                      else _text_blocks(source))
            target_path = _unique(dest)
            ooxml.write_docx(target_path, blocks)
            return [target_path]

        if target == "xlsx":
            if suffix in ("csv", "tsv"):
                rows = _csv_rows(source)
            elif suffix == "json":
                rows = _records_to_rows(_json_records(_load_json(source)))
            else:
                rows = [[line] for line in _read_text(source).splitlines()]
            target_path = _unique(dest)
            ooxml.write_xlsx(target_path, rows)
            return [target_path]
    except ooxml.OoxmlError as exc:
        raise ConvertError(str(exc)) from exc
    except OSError as exc:
        raise ConvertError("写文件失败：%s" % exc) from exc

    raise ConvertError("内置引擎不支持这个转换：%s → %s" % (source.name, target))
