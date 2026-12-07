"""文档转文本 / 转 Markdown。

只做「取字」，不做版式还原：docx 的段落层级、pptx 的一页、xlsx 的一个工作表，
都只保留文字本身。想保版式应该转 PDF，那是 `format` 那边的活。

解析全部走 `ooxml`（标准库 `zipfile` + `ElementTree`），不引入 python-docx /
openpyxl——为读几个字符串多背三个依赖不划算。
"""

from __future__ import annotations

import html
import re
from pathlib import Path

from . import ooxml
from .errors import FileProcError
from .ops_general import Context, OpResult, _fail, _ok, _skip

DOC_EXTS = frozenset({"docx", "pptx", "xlsx", "xlsm"})
# 97-2003 的二进制格式（doc/ppt/xls）不是 zip，`ooxml` 读不了。单独列出来是为了
# 给一句能看懂的话，而不是抛一个「不是 zip」的底层异常。
LEGACY_EXTS = frozenset({"doc", "ppt", "xls"})

_TAG = re.compile(r"<[^>]+>")
_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.IGNORECASE | re.DOTALL)
_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.IGNORECASE | re.DOTALL)
_BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)
_BOLD = re.compile(r"</?(?:b|strong)>", re.IGNORECASE)
_ITALIC = re.compile(r"</?(?:i|em)>", re.IGNORECASE)
# `ooxml` 读回来的列表项是「普通段落 + 开头一个圆点」，没有 type 标记；
# 想把它还原成 Markdown 的 `- `，只能认这个前缀。
_BULLETS = ("• ", "· ", "▪ ", "- ", "* ")


def is_doc(path: Path) -> bool:
    return Path(path).suffix.lower().lstrip(".") in DOC_EXTS


def _cell_text(fragment: str) -> str:
    return html.unescape(_TAG.sub("", _BREAK.sub(" ", fragment))).strip()


def _inline(text: str, markup: bool = True) -> str:
    """把段落里的行内 HTML 换成 Markdown：`<b>` → `**`，`<i>` → `*`，其余标签去掉。

    `ooxml` 把加粗的标题读成 `<b>标题</b>`，直接丢进 Markdown 会原样出现尖括号。
    `markup=False` 时只去标签、不加标记——标题本来就加粗，再套一层 `**` 是噪音。
    """
    body = _BREAK.sub(" ", str(text or ""))
    body = _BOLD.sub("**" if markup else "", body)
    body = _ITALIC.sub("*" if markup else "", body)
    return html.unescape(_TAG.sub("", body)).strip()


def _block_kind(block: ooxml.Block) -> tuple[str, str]:
    """归一化段落类型：圆点开头的普通段落认成列表项。"""
    text = str(block.text or "")
    if block.kind == "p":
        stripped = text.lstrip()
        for mark in _BULLETS:
            if stripped.startswith(mark):
                return "bullet", stripped[len(mark):].strip()
    return block.kind, text.strip()


def table_rows(fragment: str) -> list[list[str]]:
    """把 `ooxml` 生成的 table 片段还原成二维字符串。"""
    rows: list[list[str]] = []
    for row in _ROW.findall(fragment or ""):
        cells = [_cell_text(cell) for cell in _CELL.findall(row)]
        if cells:
            rows.append(cells)
    return rows


def _md_table(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    if not width:
        return ""
    padded = [row + [""] * (width - len(row)) for row in rows]
    lines = ["| " + " | ".join(padded[0]) + " |",
             "| " + " | ".join(["---"] * width) + " |"]
    for row in padded[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 各种格式取字
# ---------------------------------------------------------------------------
def _docx_plain(path: Path) -> str:
    blocks, _media = ooxml.read_docx(path)
    out: list[str] = []
    for block in blocks:
        if block.kind == "table":
            for row in table_rows(block.text):
                out.append("\t".join(row))
            out.append("")
            continue
        kind, text = _block_kind(block)
        if not text:
            continue
        out.append(("- " if kind == "bullet" else "") + _inline(text, markup=False))
    return "\n".join(out).strip()


def _docx_markdown(path: Path) -> str:
    blocks, _media = ooxml.read_docx(path)
    out: list[str] = []
    for block in blocks:
        if block.kind == "table":
            rows = [[_inline(cell) for cell in row]
                    for row in table_rows(block.text)]
            table = _md_table(rows)
            if table:
                out.extend(["", table, ""])
            continue
        kind, raw = _block_kind(block)
        if not raw:
            continue
        if kind == "h1":
            out.extend(["", "# " + _inline(raw, markup=False), ""])
        elif kind == "h2":
            out.extend(["", "## " + _inline(raw, markup=False), ""])
        elif kind == "bullet":
            out.append("- " + _inline(raw))
        else:
            out.extend([_inline(raw), ""])
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def _pptx_pages(path: Path) -> list[tuple[str, list[str]]]:
    return ooxml.read_pptx(path)


def _xlsx_sheets(path: Path) -> list[ooxml.Sheet]:
    return ooxml.read_xlsx(path)


# ---------------------------------------------------------------------------
# 对外：整篇文本 / 整篇 Markdown
# ---------------------------------------------------------------------------
def plain_text(path: Path) -> str:
    path = Path(path)
    ext = path.suffix.lower().lstrip(".")
    if ext in LEGACY_EXTS:
        raise FileProcError("%s 是 97-2003 二进制格式，请先另存为 .%sx"
                            % (path.name, ext))
    if ext == "docx":
        return _docx_plain(path)
    if ext == "pptx":
        parts: list[str] = []
        for index, (title, lines) in enumerate(_pptx_pages(path), 1):
            parts.append("--- 第 %d 页%s ---"
                         % (index, ("：" + title) if title else ""))
            parts.extend(lines)
            parts.append("")
        return "\n".join(parts).strip()
    if ext in ("xlsx", "xlsm"):
        parts = []
        for sheet in _xlsx_sheets(path):
            parts.append("=== %s ===" % sheet.name)
            for row in sheet.rows:
                parts.append("\t".join(row))
            parts.append("")
        return "\n".join(parts).strip()
    raise FileProcError("不支持提取文字的格式：.%s" % ext)


def markdown(path: Path) -> str:
    path = Path(path)
    ext = path.suffix.lower().lstrip(".")
    if ext in LEGACY_EXTS:
        raise FileProcError("%s 是 97-2003 二进制格式，请先另存为 .%sx"
                            % (path.name, ext))
    if ext == "docx":
        return _docx_markdown(path)
    if ext == "pptx":
        parts: list[str] = []
        for index, (title, lines) in enumerate(_pptx_pages(path), 1):
            parts.append("## %d. %s" % (index, title or "（无标题）"))
            parts.append("")
            parts.extend(("- " + line) for line in lines)
            parts.append("")
        return re.sub(r"\n{3,}", "\n\n", "\n".join(parts)).strip()
    if ext in ("xlsx", "xlsm"):
        parts: list[str] = []
        for sheet in _xlsx_sheets(path):
            parts.extend(["", "## %s" % sheet.name, ""])
            table = _md_table([list(row) for row in sheet.rows])
            if table:
                parts.append(table)
        return re.sub(r"\n{3,}", "\n\n", "\n".join(parts)).strip()
    raise FileProcError("不支持转 Markdown 的格式：.%s" % ext)


# ---------------------------------------------------------------------------
# 步骤入口
# ---------------------------------------------------------------------------
def _emit(ctx: Context, src: Path, params: dict, step_id: str, action: str,
          suffix: str, render) -> OpResult:
    src = Path(src)
    if not ctx.exists(src):
        return _skip(src, action, "不是普通文件", step_id)
    ext = src.suffix.lower().lstrip(".")
    if ext in LEGACY_EXTS:
        return _skip(src, action, "97-2003 二进制格式，请先另存为新格式", step_id)
    if ext not in DOC_EXTS:
        return _skip(src, action, "不是 Word / PowerPoint / Excel 文件", step_id)

    dest = ctx.unique(ctx.out_dir / (src.stem + suffix))
    if ctx.dry_run:
        return _ok(src, action, "→ %s" % dest.name, dest, step_id)
    try:
        content = render(src)
        if not content.strip():
            return _skip(src, action, "没提取到文字（可能是纯图片）", step_id)
        ctx.out_dir.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
    except (ooxml.OoxmlError, FileProcError, OSError, ValueError) as exc:
        try:
            if dest.exists():
                dest.unlink()
        except OSError:
            pass
        return _fail(src, action, str(exc), step_id)
    ctx.journal.record("write", dst=dest, note="doc")
    return _ok(src, action, "%d 字 → %s" % (len(content), dest.name), dest, step_id)


def to_text(ctx: Context, src: Path, params: dict, step_id: str = "") -> OpResult:
    return _emit(ctx, src, params, step_id, "doc_to_text", ".txt", plain_text)


def to_md(ctx: Context, src: Path, params: dict, step_id: str = "") -> OpResult:
    return _emit(ctx, src, params, step_id, "doc_to_md", ".md", markdown)
