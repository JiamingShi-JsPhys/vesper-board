"""转换选项（ImageOptions / TextOptions）在引擎层的落地。

全部离线：不联网、不起外部引擎进程；图片用例直接在内存里造 QImage。
覆盖：TextOptions 单测、新目标 md/txt/html/csv/json/ico、svg 源、
图片处理管线（旋转/翻转/滤镜/亮度/水印/max_bytes 压缩）、以及
image/text 选项在 runner / engine 两层的透传契约。
"""

from __future__ import annotations

import io
import json
import os
import random
import re
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from wsdock.convert import engine, native, ooxml, runner
from wsdock.convert.options import ImageOptions, TextOptions
from wsdock.convert.runner import ConvertError


@pytest.fixture(scope="module")
def qt_app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _gradient(path: Path, width: int = 320, height: int = 200) -> Path:
    """造一张平滑渐变图：渲染快、内容确定，断言尺寸和镜像都稳。"""
    from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter
    image = QImage(width, height, QImage.Format.Format_RGB32)
    painter = QPainter(image)
    grad = QLinearGradient(0, 0, width, height)
    grad.setColorAt(0.0, QColor("#f2f6ff"))
    grad.setColorAt(1.0, QColor("#25355c"))
    painter.fillRect(image.rect(), grad)
    painter.end()
    image.save(str(path))
    return path


def _noise(path: Path, side: int = 640) -> Path:
    """造一张噪点图：JPEG/PNG 都压不动，专门用来触发 max_bytes 压缩路径。"""
    from PySide6.QtGui import QImage
    rng = random.Random(7)
    image = QImage(side, side, QImage.Format.Format_RGB32)
    for y in range(side):
        for x in range(side):
            image.setPixel(x, y, 0xFF000000 | (rng.getrandbits(8) << 16)
                           | (rng.getrandbits(8) << 8) | rng.getrandbits(8))
    image.save(str(path))
    return path


# ------------------------------------------------------------------ TextOptions
def test_text_options_replace_strip_collapse_and_eol():
    opts = TextOptions(find="TODO", replace="DONE", strip_trailing=True,
                       collapse_blank=True, eol="lf")
    assert opts.apply("a TODO  \n\n\n\nb   \n") == "a DONE\n\nb\n"


def test_text_options_regex_and_crlf():
    opts = TextOptions(find=r"\d+", replace="#", regex=True, eol="crlf")
    assert opts.apply("a1b22c\nx\n") == "a#b#c\r\nx\r\n"
    with pytest.raises(re.error):
        TextOptions(find="(", replace="x", regex=True).apply("abc")


def test_options_is_active_rules():
    assert not TextOptions().is_active()
    assert TextOptions(find="x").is_active()
    assert TextOptions(eol="lf").is_active()
    # quality 是编码参数，不算处理项：只给 quality 时管线必须零开销直通
    assert not ImageOptions(quality=80).is_active()
    assert ImageOptions(max_bytes=1000).is_active()
    assert ImageOptions(rotate=90).is_active()
    assert ImageOptions(watermark="字").is_active()


# ------------------------------------------------------------------ 正则错误
def test_invalid_regex_becomes_convert_error(qt_app, tmp_path):
    source = tmp_path / "note.txt"
    source.write_text("hello\n", encoding="utf-8")
    with pytest.raises(ConvertError) as exc:
        native.convert(source, "txt", tmp_path / "out",
                       text=TextOptions(find="(", regex=True))
    assert "正则" in str(exc.value)


# ------------------------------------------------------------------ md / txt 目标
def _docx_with_numbering(path: Path) -> Path:
    """手工拼一个带 numPr（真实项目符号）的最小 docx。

    为什么不用 write_docx：它把 bullet 写成字面量「• 」前缀（见
    ooxml.write_docx），重读时按普通段落回来，触发不了 bullet 块。
    """
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="%s"><w:body>'
        '<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>'
        '</w:pPr><w:r><w:t>要点甲</w:t></w:r></w:p>'
        '<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>'
        '</w:pPr><w:r><w:t>要点乙</w:t></w:r></w:p>'
        '</w:body></w:document>' % ooxml.NS_W)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", document)
    return path


def test_docx_to_markdown_and_text(qt_app, tmp_path):
    source = tmp_path / "稿子.docx"
    ooxml.write_docx(source, [
        ooxml.Block("h1", "第一章"),
        ooxml.Block("p", "正文一句。"),
        ooxml.Block("table",
                    "<table border='1' cellspacing='0' cellpadding='4'>"
                    "<tr><td>甲</td><td>乙</td></tr>"
                    "<tr><td>1</td><td>2</td></tr></table>"),
    ])
    md = native.convert(source, "md", tmp_path / "out")[0]
    text = md.read_text(encoding="utf-8")
    assert "# 第一章" in text
    assert "正文一句。" in text
    assert "| 甲 | 乙 |" in text and "|---|---|" in text
    assert "| 1 | 2 |" in text

    txt = native.convert(source, "txt", tmp_path / "out")[0]
    raw = txt.read_text(encoding="utf-8")
    assert "第一章" in raw and "正文一句。" in raw and "甲\t乙" in raw


def test_numbered_docx_bullets_become_md_list(qt_app, tmp_path):
    source = _docx_with_numbering(tmp_path / "要点.docx")
    md = native.convert(source, "md", tmp_path / "out")[0]
    text = md.read_text(encoding="utf-8")
    assert "- 要点甲" in text and "- 要点乙" in text

    txt = native.convert(source, "txt", tmp_path / "out")[0]
    assert "- 要点甲" in txt.read_text(encoding="utf-8")


def test_pdf_to_markdown_uses_page_blocks(qt_app, tmp_path, monkeypatch):
    """pdf→md 的取材口是 _pdf_blocks（getAllText 按页取文字）。

    真 PDF 的端到端在这里测不了：offscreen 平台没有字体，QTextDocument
    产出的 PDF 里根本没有文字流（getAllText 取回空）。所以打桩验证接线，
    提取质量属于人工验收——和 test_native.py 不断言渲染像素是同一个道理。
    """
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-fake")          # 不会被真读：取材已打桩
    monkeypatch.setattr(native, "_pdf_blocks",
                        lambda source, cancel: [ooxml.Block("h1", "Pulled Title"),
                                                ooxml.Block("p", "Pulled line")])
    md = native.convert(pdf, "md", tmp_path / "out")[0]
    text = md.read_text(encoding="utf-8")
    assert "# Pulled Title" in text and "Pulled line" in text


def test_pptx_and_xlsx_become_markdown(qt_app, tmp_path):
    slide = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sld xmlns:p="%s" xmlns:a="%s"><p:cSld><p:spTree>'
        '<p:sp><p:nvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
        '<p:txBody><a:p><a:r><a:t>Deck Title</a:t></a:r></a:p></p:txBody></p:sp>'
        '<p:sp><p:txBody><a:p><a:r><a:t>Point One</a:t></a:r></a:p></p:txBody>'
        '</p:sp></p:spTree></p:cSld></p:sld>' % (ooxml.NS_P, ooxml.NS_A))
    pptx = tmp_path / "deck.pptx"
    with zipfile.ZipFile(pptx, "w") as archive:
        archive.writestr("ppt/slides/slide1.xml", slide)
    text = native.convert(pptx, "md", tmp_path / "out")[0].read_text(encoding="utf-8")
    assert "# Deck Title" in text and "- Point One" in text

    book = tmp_path / "表.xlsx"
    ooxml.write_xlsx(book, [["Name", "Score"], ["Ann", "90"]])
    text2 = native.convert(book, "md", tmp_path / "out")[0].read_text(encoding="utf-8")
    assert "## Sheet1" in text2
    assert "| Name | Score |" in text2 and "| Ann | 90 |" in text2


def test_text_options_flow_into_markdown_output(qt_app, tmp_path):
    source = tmp_path / "稿子.docx"
    ooxml.write_docx(source, [ooxml.Block("p", "机密数据一条"),
                              ooxml.Block("p", "普通行")])
    md = native.convert(source, "md", tmp_path / "out",
                        text=TextOptions(find="机密", replace="***"))[0]
    content = md.read_text(encoding="utf-8")
    assert "机密" not in content and "***" in content


def test_text_options_strip_trailing_on_text_target(qt_app, tmp_path):
    source = tmp_path / "笔记.txt"
    source.write_text("尾巴行   \n第二行\t\n", encoding="utf-8")
    out = native.convert(source, "txt", tmp_path / "out",
                         text=TextOptions(strip_trailing=True))[0]
    assert out.read_text(encoding="utf-8") == "尾巴行\n第二行\n"


# ------------------------------------------------------------------ html 目标
def test_markdown_to_minimal_html(qt_app, tmp_path):
    source = tmp_path / "说明.md"
    source.write_text("# 标题\n\n## 小节\n\n- 甲\n- 乙\n\n正文<script>x</script>\n",
                      encoding="utf-8")
    out = native.convert(source, "html", tmp_path / "out")[0]
    text = out.read_text(encoding="utf-8")
    assert "<h1>标题</h1>" in text and "<h2>小节</h2>" in text
    assert "<ul><li>甲</li><li>乙</li></ul>" in text
    # 正文里的脚本字面量必须原样转义，绝不能变成真标签
    assert "<p>正文&lt;script&gt;x&lt;/script&gt;</p>" in text
    assert "<script" not in text


def test_html_source_keeps_markup_but_strips_script(qt_app, tmp_path):
    source = tmp_path / "页.html"
    source.write_text("<p>正文</p><script>alert(1)</script><style>.x{}</style>",
                      encoding="utf-8")
    out = native.convert(source, "html", tmp_path / "out")[0]
    text = out.read_text(encoding="utf-8")
    assert "alert" not in text and ".x{}" not in text
    assert "<p>正文</p>" in text


# ------------------------------------------------------------------ csv / json 目标
def test_json_to_xlsx_and_back(qt_app, tmp_path):
    source = tmp_path / "数据.json"
    records = [{"名字": "张三", "分数": 90}, {"名字": "李四", "分数": 85}]
    source.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")

    book = native.convert(source, "xlsx", tmp_path / "out")[0]
    sheets = ooxml.read_xlsx(book)
    assert sheets[0].rows == [["名字", "分数"], ["张三", "90"], ["李四", "85"]]

    back = native.convert(book, "json", tmp_path / "out")[0]
    text = back.read_text(encoding="utf-8")
    # xlsx 单元格都是字符串：数值回来时变 "90"，结构不丢
    assert json.loads(text) == [{"名字": "张三", "分数": "90"},
                                {"名字": "李四", "分数": "85"}]
    assert "\n  " in text                 # pretty 缩进真的在


def test_json_to_csv_unions_record_keys(qt_app, tmp_path):
    source = tmp_path / "记录.json"
    source.write_text('[{"a": 1, "b": 2}, {"a": 3, "c": 4}]', encoding="utf-8")
    out = native.convert(source, "csv", tmp_path / "out")[0]
    assert out.read_text(encoding="utf-8") == "a,b,c\n1,2,\n3,,4\n"


def test_xlsx_first_sheet_to_csv_and_json(qt_app, tmp_path):
    book = tmp_path / "表.xlsx"
    ooxml.write_xlsx(book, [["h1", "h2"], ["v1", "v2"], ["v3", ""]])

    csv_out = native.convert(book, "csv", tmp_path / "out")[0]
    assert csv_out.read_text(encoding="utf-8") == "h1,h2\nv1,v2\nv3,\n"

    json_out = native.convert(book, "json", tmp_path / "out")[0]
    assert json.loads(json_out.read_text(encoding="utf-8")) == [
        {"h1": "v1", "h2": "v2"}, {"h1": "v3", "h2": ""}]


# ------------------------------------------------------------------ 能力表
@pytest.mark.parametrize("source,target,expected", [
    ("a.docx", "md", True),
    ("a.docx", "txt", True),
    ("a.pptx", "md", True),
    ("a.xlsx", "md", True),
    ("a.pdf", "md", True),
    ("a.md", "md", True),
    ("a.csv", "txt", True),
    ("a.md", "html", True),
    ("a.txt", "html", True),
    ("a.log", "html", True),
    ("a.xlsx", "csv", True),
    ("a.json", "csv", True),
    ("a.xlsx", "json", True),
    ("a.csv", "json", True),
    ("a.tsv", "json", True),
    ("a.json", "json", True),
    ("a.json", "xlsx", True),
    ("a.png", "ico", True),
    ("a.png", "md", False),
    ("a.docx", "csv", False),
    ("a.docx", "json", False),
    ("a.png", "html", False),
])
def test_new_target_support_matrix(source, target, expected):
    assert native.supports(source, target) is expected


def test_formats_includes_new_targets():
    for target in ("md", "txt", "html", "csv", "json", "ico", "png", "pdf"):
        assert native.formats(target)
    assert not native.formats("exe")


# ------------------------------------------------------------------ 图片管线
def test_jpeg_respects_max_bytes(qt_app, tmp_path):
    source = _noise(tmp_path / "噪点.png")
    out = native.convert(source, "jpg", tmp_path / "out",
                         image=ImageOptions(max_bytes=50000))[0]
    assert out.suffix == ".jpg"
    assert out.stat().st_size <= 50000


def test_png_respects_max_bytes_by_downscaling(qt_app, tmp_path):
    source = _gradient(tmp_path / "大图.png", 1500, 1500)
    assert source.stat().st_size > 120000     # 前提：原图确实超预算
    out = native.convert(source, "png", tmp_path / "out",
                         image=ImageOptions(max_bytes=120000))[0]
    assert out.stat().st_size <= 120000


def test_rotate_swaps_dimensions(qt_app, tmp_path):
    source = _gradient(tmp_path / "横图.png", 320, 200)
    out = native.convert(source, "png", tmp_path / "out",
                         image=ImageOptions(rotate=90))[0]
    from PySide6.QtGui import QImage
    image = QImage(str(out))
    assert (image.width(), image.height()) == (200, 320)


def test_flip_mirrors_pixels(qt_app):
    from PySide6.QtGui import QImage
    image = QImage(4, 2, QImage.Format.Format_RGB32)
    for x in range(4):
        for y in range(2):
            image.setPixel(x, y, 0xFF000000 | ((x + 1) * 40 << 16))
    flipped = native._process_image(image, ImageOptions(flip="h"))
    assert flipped.pixelColor(0, 0).rgb() == image.pixelColor(3, 0).rgb()
    assert flipped.pixelColor(3, 1).rgb() == image.pixelColor(0, 1).rgb()


def test_gray_filter_makes_channels_equal(qt_app):
    from PySide6.QtGui import QColor, QImage
    image = QImage(8, 8, QImage.Format.Format_ARGB32)
    image.fill(QColor("#3a7bd5"))
    gray = native._process_image(image, ImageOptions(filter="gray"))
    color = gray.pixelColor(3, 3)
    assert color.red() == color.green() == color.blue()


def test_levels_lut_brightens_and_clamps(qt_app):
    from PySide6.QtGui import QColor, QImage
    image = QImage(2, 1, QImage.Format.Format_ARGB32)
    image.setPixel(0, 0, QColor(100, 100, 100).rgb())
    image.setPixel(1, 0, QColor(200, 200, 200).rgb())
    up = native._process_image(image, ImageOptions(brightness=150))
    assert up.pixelColor(0, 0).red() == 150   # 100 × 1.5
    assert up.pixelColor(1, 0).red() == 255   # 200 × 1.5 → 截到 255


def test_watermark_changes_encoded_output(qt_app, tmp_path):
    source = _gradient(tmp_path / "w.png", 320, 200)
    plain = native.convert(source, "jpg", tmp_path / "out")[0]
    marked = native.convert(source, "jpg", tmp_path / "out2",
                            image=ImageOptions(watermark="VesperBoard"))[0]
    assert plain.read_bytes() != marked.read_bytes()
    from PySide6.QtGui import QImage
    assert not QImage(str(marked)).isNull()


def test_ico_output_exists_and_is_capped_at_256(qt_app, tmp_path):
    small = _gradient(tmp_path / "s.png", 240, 160)
    out = native.convert(small, "ico", tmp_path / "out")[0]
    assert out.is_file() and out.stat().st_size > 0

    big = _gradient(tmp_path / "b.png", 512, 300)
    out2 = native.convert(big, "ico", tmp_path / "out")[0]
    from PySide6.QtGui import QImage
    image = QImage(str(out2))
    assert (image.width(), image.height()) == (256, 150)


def test_svg_source_renders_into_image_pipeline(qt_app, tmp_path):
    pytest.importorskip("PySide6.QtSvg")
    source = tmp_path / "icon.svg"
    source.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48">'
        '<rect width="48" height="48" fill="#3a7"/></svg>', encoding="utf-8")
    assert native.supports(source, "png")
    out = native.convert(source, "png", tmp_path / "out")[0]
    assert out.read_bytes().startswith(b"\x89PNG")
    from PySide6.QtGui import QImage
    image = QImage(str(out))
    # 48 < 128：按两倍尺寸渲染，免得图标小到看不清
    assert (image.width(), image.height()) == (96, 96)


# ------------------------------------------------------------------ 选项透传
class _RecordingEngine:
    """记录 convert 收到哪些选项的桩引擎。"""

    kind = "native"

    def __init__(self) -> None:
        self.seen: dict[str, object] = {}

    def convert(self, job, out_dir, *, quality=None, cancel=None,
                image=None, text=None):
        self.seen = {"image": image, "text": text, "quality": quality}
        return [Path(out_dir) / (Path(job.source).stem + "." + job.target)]


def test_runner_forwards_options_to_engine_objects(tmp_path):
    image, text = ImageOptions(rotate=90), TextOptions(eol="lf")
    job = runner.Job(tmp_path / "a.png", "png")

    one = _RecordingEngine()
    runner.convert_one(one, job, tmp_path / "out", image=image, text=text)
    assert one.seen == {"image": image, "text": text, "quality": None}

    many = _RecordingEngine()
    runner.convert_many(many, [job], tmp_path / "out", image=image, text=text)
    assert many.seen == {"image": image, "text": text, "quality": None}


def test_external_tool_path_ignores_image_and_text(monkeypatch, tmp_path):
    """外部程序路径：image/text 必须被忽略，转换照常走子进程契约。"""
    source = tmp_path / "a.png"
    source.write_bytes(b"fake")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "a.pdf").write_bytes(b"%PDF-fake")
    job = runner.Job(source, "pdf")
    seen: dict[str, list[str]] = {}

    class _Proc:
        def __init__(self, args, **kwargs):
            seen["args"] = [str(a) for a in args]
            self.stdout = io.BytesIO(json.dumps({
                "files": [{"source": str(source), "state": "done",
                           "outputs": ["a.pdf"]}]}).encode("utf-8"))
            self.stderr = io.BytesIO(b"")
            self.returncode = 0
            self.pid = 0

        def poll(self):
            return 0

        def communicate(self, timeout=None):
            return self.stdout.read(), self.stderr.read()

    class _DummyJobObject:
        def assign(self, process):
            pass

        def terminate(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(runner, "_JobObject", _DummyJobObject)
    monkeypatch.setattr(runner.subprocess, "Popen", _Proc)

    outputs = runner.convert_one(
        str(tmp_path / "engine.exe"), job, out_dir,
        image=ImageOptions(rotate=90), text=TextOptions(eol="lf"))
    assert outputs == [out_dir / "a.pdf"]
    assert "convert" in seen["args"] and "--to" in seen["args"]


def test_hybrid_passes_options_to_routed_engine(tmp_path, monkeypatch):
    hybrid = engine.HybridEngine(engine.NativeEngine(), None)
    recorded: dict[str, object] = {}

    def fake_convert(job, out_dir, *, quality=None, cancel=None,
                     image=None, text=None):
        recorded.update(image=image, text=text)
        return []

    monkeypatch.setattr(hybrid.builtin, "convert", fake_convert)
    job = runner.Job(tmp_path / "a.txt", "txt")
    hybrid.convert(job, tmp_path / "out", image="IMG", text="TXT")
    assert recorded == {"image": "IMG", "text": "TXT"}


def test_native_engine_applies_image_options(qt_app, tmp_path):
    source = _gradient(tmp_path / "e.png", 320, 200)
    eng = engine.NativeEngine()
    outs = eng.convert(runner.Job(source, "png"), tmp_path / "out",
                       image=ImageOptions(rotate=90))
    from PySide6.QtGui import QImage
    image = QImage(str(outs[0]))
    assert (image.width(), image.height()) == (200, 320)


def test_same_ext_text_passthrough(qt_app, tmp_path):
    """处理模式的落点：txt→txt / md→md 过 TextOptions 原样写回，不走 blocks
    往返（往返会丢空行——这里用连续两个空行当哨兵）。"""
    from wsdock import convert
    from wsdock.convert.options import TextOptions

    src = tmp_path / "note.txt"
    src.write_text("hello world\n\n\n尾行  \n", encoding="utf-8")
    opts = TextOptions(find="world", replace="VOID", collapse_blank=True,
                       strip_trailing=True)
    out = convert.convert_one(convert.select(), convert.runner.Job(src, "txt"),
                              tmp_path / "out", text=opts)
    assert out[0].read_text(encoding="utf-8") == "hello VOID\n\n尾行\n"
    assert out[0] != src, "处理模式的产物不该覆盖源文件"

    md = tmp_path / "doc.md"
    md.write_text("# 标题\n\n\n\n正文\n", encoding="utf-8")
    out_md = convert.convert_one(convert.select(), convert.runner.Job(md, "md"),
                                 tmp_path / "out",
                                 text=TextOptions(collapse_blank=True))
    assert out_md[0].read_text(encoding="utf-8") == "# 标题\n\n正文\n"
