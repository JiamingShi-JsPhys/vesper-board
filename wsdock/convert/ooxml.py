"""最小的 OOXML 读写：够用就好，不引第三方库。

两条线：

* **读**——从 `.docx` / `.xlsx` / `.pptx` 里取出段落、表格、幻灯片文字和图片。
  这些文件都是 zip + XML，用标准库就能拆；不解析样式表，也不执行任何东西。
* **写**——生成最小可用的 `.docx` / `.xlsx`。只写 Word/Excel 打开所必需的
  几个部件，不写样式表，靠直接格式（粗体、字号）表达标题。

为什么不装 `python-docx` / `openpyxl`：这两个库为了「完整支持」会带进一堆
依赖，而这里只需要「把文字和表格搬过去」。自己写还有个好处——所有输入都按
不可信文件处理，读之前就能卡住解压炸弹和超大 XML。
"""

from __future__ import annotations

import html
import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

# 单个 XML 部件 / 单个媒体文件的读取上限。正常文档远小于这些值；超了就说
# 明文件不是给人看的，直接拒绝比在内存里炸掉好。
MAX_PART = 64 * 1024 * 1024
MAX_MEDIA = 16 * 1024 * 1024
MAX_PART_COUNT = 4096

NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
NS_S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_P = "http://schemas.openxmlformats.org/presentationml/2006/main"


class OoxmlError(ValueError):
    """文件不是可读的 OOXML；消息可以直接展示给用户。"""


@dataclass
class Block:
    """文档里的一段：kind 是 h1 / h2 / p / bullet / table。"""

    kind: str
    text: str


@dataclass
class Sheet:
    name: str
    rows: list[list[str]] = field(default_factory=list)


# ------------------------------------------------------------------ 基础
def _open(path: Path) -> zipfile.ZipFile:
    try:
        archive = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise OoxmlError("不是有效的 Office 文件：%s" % exc) from exc
    if len(archive.infolist()) > MAX_PART_COUNT:
        archive.close()
        raise OoxmlError("文件里的部件数量异常，已拒绝解析")
    return archive


def _read(archive: zipfile.ZipFile, name: str) -> bytes:
    try:
        info = archive.getinfo(name)
    except KeyError:
        return b""
    if info.file_size > MAX_PART:
        raise OoxmlError("文件里的 %s 过大，已拒绝解析" % name)
    try:
        return archive.read(name)
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        raise OoxmlError("读取 %s 失败：%s" % (name, exc)) from exc


def _xml(data: bytes) -> ET.Element | None:
    if not data:
        return None
    try:
        # ElementTree 默认不解析外部实体，XXE 在这里不成立。
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise OoxmlError("XML 解析失败：%s" % exc) from exc


def _rels(archive: zipfile.ZipFile, part: str) -> dict[str, str]:
    """读某个部件的 rels：rId -> 包内路径（已相对包根解析）。"""
    folder, _, name = part.rpartition("/")
    rels_path = "%s/_rels/%s.rels" % (folder, name) if folder else "_rels/%s.rels" % name
    root = _xml(_read(archive, rels_path))
    if root is None:
        return {}
    out: dict[str, str] = {}
    for rel in root.findall("{%s}Relationship" % NS_REL):
        rid = rel.get("Id") or ""
        target = rel.get("Target") or ""
        if not rid or not target:
            continue
        if target.startswith("/"):
            out[rid] = target.lstrip("/")
            continue
        base = folder + "/" if folder else ""
        out[rid] = _normalize(base + target)
    return out


def _normalize(path: str) -> str:
    parts: list[str] = []
    for piece in path.replace("\\", "/").split("/"):
        if piece in ("", "."):
            continue
        if piece == "..":
            if parts:
                parts.pop()
            continue
        parts.append(piece)
    return "/".join(parts)


# ------------------------------------------------------------------ DOCX 读
def read_docx(path: Path) -> tuple[list[Block], dict[str, bytes]]:
    """返回 (段落块, 图片资源)。图片键是 `docimg://N`。"""
    blocks: list[Block] = []
    media: dict[str, bytes] = {}
    with _open(path) as archive:
        root = _xml(_read(archive, "word/document.xml"))
        if root is None:
            raise OoxmlError("这个 .docx 里没有正文")
        rels = _rels(archive, "word/document.xml")
        counter = {"n": 0}

        def pictures(node: ET.Element, parts: list[str]) -> None:
            for blip in node.iter("{%s}blip" % NS_A):
                rid = blip.get("{%s}embed" % NS_R) or ""
                name = rels.get(rid, "")
                if not name or not name.startswith("word/media/"):
                    continue
                key = next((k for k, v in media.items() if v == name), "")
                if not key:
                    try:
                        blob = _read(archive, name)
                    except OoxmlError:
                        continue
                    if not blob or len(blob) > MAX_MEDIA:
                        continue
                    counter["n"] += 1
                    key = "docimg://%d" % counter["n"]
                    media[key] = blob
                parts.append('<img src="%s">' % key)

        body = root.find("{%s}body" % NS_W)
        if body is None:
            raise OoxmlError("这个 .docx 里没有正文")
        for child in body:
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "p":
                blocks.append(_docx_paragraph(child, pictures))
            elif tag == "tbl":
                blocks.append(_docx_table(child, pictures))
    return blocks, media


def _docx_paragraph(node: ET.Element, pictures) -> Block:
    style = ""
    ppr = node.find("{%s}pPr" % NS_W)
    if ppr is not None:
        style_node = ppr.find("{%s}pStyle" % NS_W)
        if style_node is not None:
            style = (style_node.get("{%s}val" % NS_W) or "").lower()
    pieces: list[str] = []
    for run in node.iter("{%s}r" % NS_W):
        rpr = run.find("{%s}rPr" % NS_W)
        bold = rpr is not None and rpr.find("{%s}b" % NS_W) is not None
        italic = rpr is not None and rpr.find("{%s}i" % NS_W) is not None
        text = "".join(t.text or "" for t in run.findall("{%s}t" % NS_W))
        if run.find("{%s}br" % NS_W) is not None:
            text += "\n"
        if not text:
            pictures(run, pieces)
            continue
        escaped = html.escape(text).replace("\n", "<br>")
        if bold:
            escaped = "<b>%s</b>" % escaped
        if italic:
            escaped = "<i>%s</i>" % escaped
        pieces.append(escaped)
    text = "".join(pieces).strip()
    if style.startswith("heading1") or style == "title":
        return Block("h1", text)
    if style.startswith("heading2") or style.startswith("heading3"):
        return Block("h2", text)
    numbered = ppr is not None and ppr.find("{%s}numPr" % NS_W) is not None
    return Block("bullet" if numbered else "p", text)


def _docx_table(node: ET.Element, pictures) -> Block:
    rows: list[str] = []
    for tr in node.findall("{%s}tr" % NS_W):
        cells: list[str] = []
        for tc in tr.findall("{%s}tc" % NS_W):
            parts: list[str] = []
            for paragraph in tc.findall("{%s}p" % NS_W):
                block = _docx_paragraph(paragraph, pictures)
                if block.text:
                    parts.append(block.text)
            cells.append("<td>%s</td>" % "<br>".join(parts))
        if cells:
            rows.append("<tr>%s</tr>" % "".join(cells))
    if not rows:
        return Block("p", "")
    return Block("table", "<table border='1' cellspacing='0' cellpadding='4'>%s</table>"
                 % "".join(rows))


# ------------------------------------------------------------------ XLSX 读
def _column_index(ref: str) -> int:
    letters = re.match(r"[A-Za-z]+", ref or "")
    if not letters:
        return 0
    value = 0
    for ch in letters.group(0).upper():
        value = value * 26 + (ord(ch) - 64)
    return max(0, value - 1)


def _shared_strings(archive: zipfile.ZipFile) -> list[str]:
    root = _xml(_read(archive, "xl/sharedStrings.xml"))
    if root is None:
        return []
    out: list[str] = []
    for si in root.findall("{%s}si" % NS_S):
        out.append("".join(t.text or "" for t in si.iter("{%s}t" % NS_S)))
    return out


def _sheet_names(archive: zipfile.ZipFile) -> dict[str, str]:
    """sheet 名 -> 包内路径。拿不到就空表，调用方按文件名兜底。"""
    root = _xml(_read(archive, "xl/workbook.xml"))
    if root is None:
        return {}
    rels = _rels(archive, "xl/workbook.xml")
    out: dict[str, str] = {}
    for sheet in root.iter("{%s}sheet" % NS_S):
        name = sheet.get("name") or ""
        rid = sheet.get("{%s}id" % NS_R) or ""
        target = rels.get(rid) or ""
        if name and target:
            out[name] = target
    return out


def read_xlsx(path: Path, max_rows: int = 5000, max_cols: int = 80) -> list[Sheet]:
    with _open(path) as archive:
        shared = _shared_strings(archive)
        names = _sheet_names(archive)
        parts = [name for name in archive.namelist()
                 if re.match(r"xl/worksheets/sheet\d+\.xml$", name)]
        if not parts:
            raise OoxmlError("这个 .xlsx 里没有工作表")
        parts.sort(key=lambda value: int(re.search(r"(\d+)",
                                                   value.rsplit("/", 1)[-1]).group(1)))
        by_part = {part: name for name, part in names.items()}
        out: list[Sheet] = []
        for part in parts:
            root = _xml(_read(archive, part))
            if root is None:
                continue
            rows: list[list[str]] = []
            data = root.find("{%s}sheetData" % NS_S)
            if data is None:
                continue
            for row in data.findall("{%s}row" % NS_S):
                if len(rows) >= max_rows:
                    break
                values: dict[int, str] = {}
                for cell in row.findall("{%s}c" % NS_S):
                    index = _column_index(cell.get("r") or "")
                    if index >= max_cols:
                        continue
                    kind = cell.get("t") or ""
                    if kind == "inlineStr":
                        text = "".join(
                            t.text or "" for t in cell.iter("{%s}t" % NS_S))
                    else:
                        value = cell.find("{%s}v" % NS_S)
                        raw = value.text if value is not None else ""
                        if kind == "s" and raw:
                            try:
                                text = shared[int(raw)]
                            except (ValueError, IndexError):
                                text = ""
                        else:
                            text = raw or ""
                    values[index] = text
                if not values:
                    continue
                width = max(values) + 1
                rows.append([values.get(i, "") for i in range(width)])
            out.append(Sheet(by_part.get(part, part.rsplit("/", 1)[-1]), rows))
    return out


# ------------------------------------------------------------------ PPTX 读
def read_pptx(path: Path) -> list[tuple[str, list[str]]]:
    """返回 [(标题, [正文行])]。排版信息丢掉，只保留文字。"""
    with _open(path) as archive:
        parts = [name for name in archive.namelist()
                 if re.match(r"ppt/slides/slide\d+\.xml$", name)]
        if not parts:
            raise OoxmlError("这个 .pptx 里没有幻灯片")
        parts.sort(key=lambda value: int(re.search(r"(\d+)",
                                                   value.rsplit("/", 1)[-1]).group(1)))
        slides: list[tuple[str, list[str]]] = []
        for part in parts:
            root = _xml(_read(archive, part))
            if root is None:
                continue
            title = ""
            lines: list[str] = []
            for shape in root.iter("{%s}sp" % NS_P):
                body = shape.find("{%s}txBody" % NS_P)
                if body is None:
                    continue
                placeholder = ""
                ph = shape.find(".//{%s}nvSpPr/{%s}nvPr/{%s}ph"
                                % (NS_P, NS_P, NS_P))
                if ph is not None:
                    placeholder = ph.get("type") or ""
                texts = []
                for paragraph in body.findall("{%s}p" % NS_A):
                    text = "".join(t.text or "" for t in paragraph.iter("{%s}t" % NS_A))
                    if text.strip():
                        texts.append(text.strip())
                if not texts:
                    continue
                if placeholder in ("title", "ctrTitle") and not title:
                    title = texts[0]
                    lines.extend(texts[1:])
                else:
                    lines.extend(texts)
            slides.append((title or "第 %d 页" % (len(slides) + 1), lines))
    return slides


# ------------------------------------------------------------------ DOCX 写
_CONTENT_TYPES_DOCX = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""

_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""

_DOC_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>"""


def write_docx(path: Path, blocks: list[Block]) -> None:
    """写一个只有段落的最小 .docx；标题用加粗 + 大字号直接格式化。"""
    body: list[str] = []
    for block in blocks:
        if not block.text and block.kind != "table":
            continue
        if block.kind == "table":
            table = _html_table_to_docx(block.text)
            if table:
                body.append(table)
            continue
        props = ""
        ppr = ""
        text = block.text
        if block.kind == "h1":
            props = '<w:rPr><w:b/><w:sz w:val="36"/></w:rPr>'
            ppr = '<w:pPr><w:pStyle w:val="Heading1"/></w:pPr>'
        elif block.kind == "h2":
            props = '<w:rPr><w:b/><w:sz w:val="28"/></w:rPr>'
            ppr = '<w:pPr><w:pStyle w:val="Heading2"/></w:pPr>'
        elif block.kind == "bullet":
            text = "• " + text
        runs = _inline_runs(text, props)
        body.append("<w:p>%s%s</w:p>" % (ppr, "".join(runs)))
    body.append(
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134"/></w:sectPr>')
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="%s"><w:body>%s</w:body></w:document>'
        % (NS_W, "".join(body)))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _CONTENT_TYPES_DOCX)
        archive.writestr("_rels/.rels", _RELS)
        archive.writestr("word/_rels/document.xml.rels", _DOC_RELS)
        archive.writestr("word/document.xml", document)
    path.write_bytes(buffer.getvalue())


_TAG_RE = re.compile(r"(</?b>|</?i>|<br\s*/?>)")


def _inline_runs(text: str, base_props: str) -> list[str]:
    out: list[str] = []
    bold = italic = 0
    props = base_props
    for piece in _TAG_RE.split(text):
        if piece == "<b>":
            bold += 1
            continue
        if piece == "</b>":
            bold = max(0, bold - 1)
            continue
        if piece == "<i>":
            italic += 1
            continue
        if piece == "</i>":
            italic = max(0, italic - 1)
            continue
        if piece.startswith("<br"):
            out.append("<w:r><w:br/></w:r>")
            continue
        if not piece:
            continue
        marks = ""
        if bold:
            marks += "<w:b/>"
        if italic:
            marks += "<w:i/>"
        run_props = "<w:rPr>%s</w:rPr>" % marks if marks else props
        out.append('<w:r>%s<w:t xml:space="preserve">%s</w:t></w:r>'
                   % (run_props, xml_escape(piece)))
    return out


def _html_table_to_docx(fragment: str) -> str:
    """把 read_docx 产出的简单表格片段转成 Word 表格（只认 tr/td）。"""
    rows = re.findall(r"<tr>(.*?)</tr>", fragment, re.S)
    out: list[str] = []
    for row in rows:
        cells = re.findall(r"<td>(.*?)</td>", row, re.S)
        if not cells:
            continue
        out.append("<w:tr>%s</w:tr>" % "".join(
            '<w:tc><w:p><w:r><w:t xml:space="preserve">%s</w:t></w:r></w:p></w:tc>'
            % xml_escape(re.sub(r"<[^>]+>", "", cell))
            for cell in cells))
    if not out:
        return ""
    return ('<w:tbl><w:tblPr><w:tblBorders>'
            '<w:top w:val="single" w:sz="4"/><w:bottom w:val="single" w:sz="4"/>'
            '<w:left w:val="single" w:sz="4"/><w:right w:val="single" w:sz="4"/>'
            '<w:insideH w:val="single" w:sz="4"/><w:insideV w:val="single" w:sz="4"/>'
            '</w:tblBorders></w:tblPr>%s</w:tbl>' % "".join(out))


# ------------------------------------------------------------------ XLSX 写
_CONTENT_TYPES_XLSX = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
</Types>"""

_BOOK = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
         '<workbook xmlns="%s" xmlns:r="%s"><sheets>'
         '<sheet name="Sheet1" sheetId="1" r:id="rId1"/>'
         '</sheets></workbook>' % (NS_S, NS_R))

_BOOK_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
</Relationships>"""


def _col_name(index: int) -> str:
    value = index + 1
    out = ""
    while value:
        value, rest = divmod(value - 1, 26)
        out = chr(65 + rest) + out
    return out


def write_xlsx(path: Path, rows: list[list[str]]) -> None:
    """写一个单表的最小 .xlsx；所有单元格都是内联字符串。"""
    body: list[str] = []
    for r, row in enumerate(rows[:100000], start=1):
        cells = []
        for c, value in enumerate(row[:256]):
            ref = "%s%d" % (_col_name(c), r)
            cells.append('<c r="%s" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>'
                         % (ref, xml_escape(str(value))))
        body.append('<row r="%d">%s</row>' % (r, "".join(cells)))
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="%s"><sheetData>%s</sheetData></worksheet>'
        % (NS_S, "".join(body)))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _CONTENT_TYPES_XLSX)
        archive.writestr("_rels/.rels", _RELS)
        archive.writestr("xl/workbook.xml", _BOOK)
        archive.writestr("xl/_rels/workbook.xml.rels", _BOOK_RELS)
        archive.writestr("xl/worksheets/sheet1.xml", sheet)
    path.write_bytes(buffer.getvalue())
