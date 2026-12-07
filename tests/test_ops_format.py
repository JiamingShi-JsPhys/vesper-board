"""格式转换步骤：能力表、图片/文档互转、以及「不支持就明说」。

这里只验证「产出存在、结构能被自己读回来、不该做的事会报错」。排版是否好看
属于人工验收：CI 里没有中文字体，渲染出来是方块，断言像素没有意义。
"""

from __future__ import annotations

import os
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from wsdock.convert import ooxml, ops_format
from wsdock.convert.errors import ConvertError


@pytest.fixture(scope="module")
def qt_app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _image(path: Path, width: int = 240, height: int = 160) -> Path:
    from PySide6.QtGui import QColor, QImage
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(QColor("#2f6fed"))
    image.save(str(path))
    return path


def _docx(path: Path, with_image: bool = False) -> Path:
    """手工拼一个带标题样式、加粗、表格（可选图片）的最小 docx。"""
    body = (
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>'
        '<w:r><w:t>第一章</w:t></w:r></w:p>'
        '<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>加粗的句子</w:t></w:r>'
        '<w:r><w:t>和普通文字</w:t></w:r></w:p>'
        '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>甲</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>乙</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
    )
    rels = ""
    media: dict[str, bytes] = {}
    if with_image:
        from PySide6.QtCore import QBuffer, QIODevice
        from PySide6.QtGui import QColor, QImage
        image = QImage(60, 40, QImage.Format.Format_ARGB32)
        image.fill(QColor("#cc3333"))
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        media["word/media/image1.png"] = bytes(buffer.data())
        rels = ('<Relationship Id="rId9" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                'relationships/image" Target="media/image1.png"/>')
        body += ('<w:p><w:r><w:drawing><a:blip r:embed="rId9"/></w:drawing>'
                 '</w:r></w:p>')
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="%s" xmlns:a="%s" xmlns:r="%s"><w:body>%s</w:body>'
        '</w:document>' % (ooxml.NS_W, ooxml.NS_A, ooxml.NS_R, body))
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", document)
        archive.writestr(
            "word/_rels/document.xml.rels",
            '<Relationships xmlns="%s">%s</Relationships>' % (ooxml.NS_REL, rels))
        for name, blob in media.items():
            archive.writestr(name, blob)
    return path


def _pptx(path: Path) -> Path:
    slide = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sld xmlns:p="%s" xmlns:a="%s"><p:cSld><p:spTree>'
        '<p:sp><p:nvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
        '<p:txBody><a:p><a:r><a:t>幻灯片标题</a:t></a:r></a:p></p:txBody></p:sp>'
        '<p:sp><p:txBody><a:p><a:r><a:t>第一条</a:t></a:r></a:p>'
        '<a:p><a:r><a:t>第二条</a:t></a:r></a:p></p:txBody></p:sp>'
        '</p:spTree></p:cSld></p:sld>' % (ooxml.NS_P, ooxml.NS_A))
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("ppt/slides/slide1.xml", slide)
    return path


# ------------------------------------------------------------------ 能力表
@pytest.mark.parametrize("source,target,expected", [
    ("a.png", "jpg", True),
    ("a.png", "pdf", True),
    ("a.pdf", "png", True),
    ("a.pdf", "docx", True),
    ("a.docx", "pdf", True),
    ("a.xlsx", "pdf", True),
    ("a.pptx", "pdf", True),
    ("a.md", "pdf", True),
    ("a.csv", "xlsx", True),
    ("a.mp4", "mp3", False),
    ("a.pdf", "xlsx", False),
    ("a.png", "pptx", False),
])
def test_supports_matrix(source, target, expected):
    assert ops_format.supports(source, target) is expected


# ------------------------------------------------------------------ 图片
def test_image_to_image_and_pdf(qt_app, tmp_path):
    source = _image(tmp_path / "照片.png")
    jpg = ops_format.render(source, "jpg", tmp_path / "out")[0]
    assert jpg.suffix == ".jpg" and jpg.stat().st_size > 0
    pdf = ops_format.render(source, "pdf", tmp_path / "out")[0]
    assert pdf.suffix == ".pdf" and pdf.read_bytes().startswith(b"%PDF")


def test_pdf_renders_one_png_per_page(qt_app, tmp_path):
    source = _image(tmp_path / "page.png")
    pdf = ops_format.render(source, "pdf", tmp_path / "out")[0]
    pages = ops_format.render(pdf, "png", tmp_path / "pages")
    assert len(pages) == 1
    assert pages[0].name == "page-001.png"
    assert pages[0].read_bytes().startswith(b"\x89PNG")


def test_same_name_never_overwrites(qt_app, tmp_path):
    source = _image(tmp_path / "同名.png")
    first = ops_format.render(source, "jpg", tmp_path / "out")[0]
    second = ops_format.render(source, "jpg", tmp_path / "out")[0]
    assert first != second
    assert second.name == "同名 (1).jpg"


# ------------------------------------------------------------------ 文档
def test_markdown_to_pdf(qt_app, tmp_path):
    source = tmp_path / "说明.md"
    source.write_text("# 标题\n\n正文\n\n- 一项\n", encoding="utf-8")
    pdf = ops_format.render(source, "pdf", tmp_path / "out")[0]
    assert pdf.stat().st_size > 0


def test_docx_reader_keeps_heading_bold_table_and_image(qt_app, tmp_path):
    blocks, media = ooxml.read_docx(_docx(tmp_path / "稿子.docx", with_image=True))
    kinds = [block.kind for block in blocks]
    assert "h1" in kinds and "table" in kinds
    assert any("<b>" in block.text for block in blocks)
    assert len(media) == 1


def test_docx_to_pdf(qt_app, tmp_path):
    source = _docx(tmp_path / "稿子.docx")
    pdf = ops_format.render(source, "pdf", tmp_path / "out")[0]
    assert pdf.stat().st_size > 0


def test_pptx_reader_extracts_title_and_lines(qt_app, tmp_path):
    slides = ooxml.read_pptx(_pptx(tmp_path / "演示.pptx"))
    assert slides == [("幻灯片标题", ["第一条", "第二条"])]


def test_csv_to_xlsx_round_trip(qt_app, tmp_path):
    source = tmp_path / "表格.csv"
    source.write_text("名字,分数\n张三,90\n李四,85\n", encoding="utf-8")
    book = ops_format.render(source, "xlsx", tmp_path / "out")[0]
    sheets = ooxml.read_xlsx(book)
    assert sheets[0].rows == [["名字", "分数"], ["张三", "90"], ["李四", "85"]]


def test_text_to_docx_and_back(qt_app, tmp_path):
    source = tmp_path / "笔记.md"
    source.write_text("# 大标题\n\n## 小标题\n\n- 要点\n", encoding="utf-8")
    docx = ops_format.render(source, "docx", tmp_path / "out")[0]
    blocks, _media = ooxml.read_docx(docx)
    assert [block.kind for block in blocks][:2] == ["h1", "h2"]
    # 项目符号写成字面量「• 」，重读时按普通段落回来，但内容不能丢。
    assert any("要点" in block.text for block in blocks)


def test_broken_ooxml_is_reported_not_raised_as_zip_error(qt_app, tmp_path):
    source = tmp_path / "坏文件.docx"
    source.write_bytes(b"not a zip")
    with pytest.raises(ConvertError) as exc:
        ops_format.render(source, "pdf", tmp_path / "out")
    assert "Office" in str(exc.value) or "XML" in str(exc.value)


# ------------------------------------------------------------------ 拒绝
def test_media_is_refused_with_a_reason(qt_app, tmp_path):
    source = _image(tmp_path / "a.png")
    with pytest.raises(ConvertError) as exc:
        ops_format.render(source, "mp3", tmp_path / "out")
    assert "不支持把" in str(exc.value)


def test_missing_source_is_refused(qt_app, tmp_path):
    with pytest.raises(ConvertError):
        ops_format.render(tmp_path / "没有.png", "jpg", tmp_path / "out")
