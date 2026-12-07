"""格式转换步骤：转换在本进程里完成，不依赖任何外部可执行文件。

覆盖范围（都只用 Python 标准库 + PySide6，不需要额外装东西）：

| 源 | 可以转成 |
|---|---|
| 图片（png/jpg/webp/bmp/gif/tif/ico） | png / jpg / webp / bmp / tif / pdf |
| PDF | png / jpg / webp / docx（按页取文字） |
| txt / md / html / csv / json / 日志 | pdf / png / jpg / webp / docx / xlsx |
| docx / xlsx / pptx | pdf / png / jpg / webp |

刻意**不**做的事：音视频（mp3/mp4）、PDF 版式还原、Office 复杂排版。这些
要么需要 ffmpeg 这类外部引擎，要么需要一整套排版实现；遇到时 `supports()`
返回假，`convert()` 这一步就跳过这个文件并说明原因，而不是给一个「看起来成功」
的坏结果。

线程模型：所有函数都是同步的，由 `executor` 在工作线程里逐个调用。`cancel`
在每个文件、每一页之间检查一次，长文档也能及时停下。
"""

from __future__ import annotations

import csv
import html
import io
import logging
import re
from pathlib import Path

from PySide6.QtCore import QMarginsF, QRectF, QSize, QSizeF, Qt, QUrl
from PySide6.QtGui import (QFont, QImage, QImageReader, QImageWriter, QPageLayout,
                           QPageSize, QPainter, QPdfWriter, QTextDocument)
from PySide6.QtPdf import QPdfDocument

from . import ooxml
from .errors import Cancelled, ConvertError
from .model import human_size
from .ops_general import Context, OpResult, _fail, _ok, _skip

log = logging.getLogger("wsdock.convert")

LABEL = "内置引擎"
VERSION = "1.0.0"

IMAGE_EXTS = frozenset(
    {"png", "jpg", "jpeg", "jpe", "jfif", "webp", "bmp", "gif", "tif", "tiff", "ico"})
TEXT_EXTS = frozenset(
    {"txt", "md", "markdown", "html", "htm", "csv", "tsv", "json", "log", "rst",
     "xml", "yaml", "yml", "ini", "conf"})
OFFICE_EXTS = frozenset({"docx", "xlsx", "pptx"})
IMAGE_TARGETS = frozenset({"png", "jpg", "jpeg", "webp", "bmp", "tif", "tiff"})

# A4 @ 144 dpi；PDF 里图片和文字都用这个基准，打印出来不会糊。
_DPI = 144
_PAGE_MARGIN_MM = 14
_MAX_PDF_PAGES = 500


# ------------------------------------------------------------------ 能力表
def supports(source: Path | str, target: str) -> bool:
    src = Path(source).suffix.lower().lstrip(".")
    tgt = str(target or "").lower().strip()
    if tgt == "pdf":
        return src in IMAGE_EXTS or src in TEXT_EXTS or src in OFFICE_EXTS
    if tgt in IMAGE_TARGETS:
        return (src in IMAGE_EXTS or src == "pdf" or src in TEXT_EXTS
                or src in OFFICE_EXTS)
    if tgt == "docx":
        return src == "pdf" or src in TEXT_EXTS
    if tgt == "xlsx":
        return src in ("csv", "tsv", "txt")
    return False


def formats(target: str) -> bool:
    """有没有任意一种源能转成 target（对应外部引擎的 `formats <f>`）。"""
    tgt = str(target or "").lower().strip()
    return tgt in (IMAGE_TARGETS | {"pdf", "docx", "xlsx"})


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


def _load_image(path: Path) -> QImage:
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    if not reader.canRead():
        raise ConvertError("读不出这张图片：%s" % (reader.errorString() or path.name))
    image = reader.read()
    if image.isNull():
        raise ConvertError("图片内容为空：%s" % path.name)
    return image


def _save_image(image: QImage, dest: Path, quality: int | None) -> None:
    fmt = dest.suffix.lower().lstrip(".")
    fmt = "jpg" if fmt in ("jpeg", "jpe") else fmt
    if fmt == "jpg":
        image = _flatten(image)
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


def _xlsx_document(path: Path) -> QTextDocument:
    sheets = ooxml.read_xlsx(path)
    parts: list[str] = []
    for sheet in sheets:
        parts.append("<h3>%s</h3>" % html.escape(sheet.name))
        if not sheet.rows:
            continue
        rows = []
        for row in sheet.rows:
            cells = "".join("<td>%s</td>" % html.escape(value) for value in row)
            rows.append("<tr>%s</tr>" % cells)
        parts.append("<table border='1' cellspacing='0' cellpadding='4'>%s</table>"
                     % "".join(rows))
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
                cancel=None) -> list[Path]:
    """按页面切图：先算出总页数，再逐页平移画布。"""
    page = QSizeF(1240, 1754)             # A4 @150dpi
    doc.setPageSize(page)
    total = max(1, doc.pageCount())
    out: list[Path] = []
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
        _save_image(image, target, quality)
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


def _pdf_images(path: Path, dest: Path, quality: int | None, cancel) -> list[Path]:
    doc = _pdf_open(path)
    out: list[Path] = []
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
            _save_image(image, target, quality)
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


# ------------------------------------------------------------------ 干活的部分
def render(source: Path, target: str, out_dir: Path, *,
           quality: int | None = None, cancel=None) -> list[Path]:
    """把 `source` 转成 `target`，返回写出的文件（PDF 转图片会是一批）。"""
    source = Path(source)
    target = str(target or "").lower().strip()
    if not source.is_file():
        raise ConvertError("找不到这个文件：%s" % source.name)
    if not supports(source, target):
        raise ConvertError("不支持把 .%s 转成 %s"
                           % (source.suffix.lstrip("."), target.upper()))
    out = Path(out_dir)
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConvertError("建不了输出目录：%s" % exc) from exc

    _tick(cancel)
    suffix = source.suffix.lower().lstrip(".")
    dest = out / ("%s.%s" % (source.stem, _ext(target)))

    try:
        if target == "pdf":
            if suffix in IMAGE_EXTS:
                target_path = _unique(dest)
                _image_pdf(_load_image(source), target_path)
            else:
                target_path = _unique(dest)
                _doc_pdf(_document(source), target_path)
            return [target_path]

        if target in IMAGE_TARGETS:
            if suffix in IMAGE_EXTS:
                target_path = _unique(dest)
                _save_image(_load_image(source), target_path, quality)
                return [target_path]
            if suffix == "pdf":
                return _pdf_images(source, dest, quality, cancel)
            return _doc_images(_document(source), _unique(dest), quality, cancel)

        if target == "docx":
            blocks = (_pdf_blocks(source, cancel) if suffix == "pdf"
                      else _text_blocks(source))
            target_path = _unique(dest)
            ooxml.write_docx(target_path, blocks)
            return [target_path]

        if target == "xlsx":
            if suffix in ("csv", "tsv"):
                rows = _csv_rows(source)
            else:
                rows = [[line] for line in _read_text(source).splitlines()]
            target_path = _unique(dest)
            ooxml.write_xlsx(target_path, rows)
            return [target_path]
    except ooxml.OoxmlError as exc:
        raise ConvertError(str(exc)) from exc
    except OSError as exc:
        raise ConvertError("写文件失败：%s" % exc) from exc

    raise ConvertError("不支持这个转换：%s → %s" % (source.name, target))


# ------------------------------------------------------------------ 步骤入口
def convert(ctx: Context, src: Path, params: dict, step_id: str = "") -> OpResult:
    """流水线里的「格式转换」一步。不支持的组合直接跳过，不算失败。"""
    src = Path(src)
    target = str(params.get("target") or "pdf").lower().strip()
    if not ctx.exists(src):
        return _skip(src, "convert", "不是普通文件", step_id)
    if not supports(src, target):
        suffix = src.suffix.lstrip(".").upper() or "?"
        return _skip(src, "convert", "%s 不能转成 %s" % (suffix, target.upper()),
                     step_id)
    if ctx.dry_run:
        name = "%s.%s" % (src.stem, _ext(target))
        return _ok(src, "convert", "→ %s" % name, ctx.out_dir / name, step_id)
    raw_quality = params.get("quality")
    try:
        quality = int(raw_quality) if raw_quality else None
    except (TypeError, ValueError):
        quality = None
    try:
        outputs = render(src, target, ctx.out_dir, quality=quality,
                         cancel=ctx.cancel)
    except Cancelled:
        raise
    except ConvertError as exc:
        return _fail(src, "convert", str(exc), step_id)
    if not outputs:
        return _skip(src, "convert", "没有产出文件", step_id)
    for path in outputs:
        ctx.journal.record("write", dst=path, note="convert")
    first = outputs[0]
    detail = "→ %s" % first.name
    if len(outputs) > 1:
        detail = "→ %d 个文件（%s …）" % (len(outputs), first.name)
    try:
        detail += "（%s）" % human_size(first.stat().st_size)
    except OSError:
        pass
    return _ok(src, "convert", detail, first, step_id)
