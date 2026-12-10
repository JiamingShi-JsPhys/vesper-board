"""文件处理流水线：扫描、预览与执行、撤销、以及各种「不许做」的边界。

这份用例的重点不是「函数返回值对不对」，而是三条会直接影响用户信任的性质：

1. **预览与执行逐条一致**——两边共用一个遍历器，报告里的每一行都要对得上；
2. **写过的都能还原**——删除靠备份、改名靠记原路径、就地改写靠回覆盖；
3. **越界一律拒绝**——压缩包里的 `..`、规则文件里的 `dest`、目录当文件删。

撤销相关用例把 `paths.data_dir()` 指到临时目录：日志和备份是真实写盘的，
不能让测试往用户的数据目录里堆垃圾。
"""

from __future__ import annotations

import json
import os
import threading
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from wsdock import paths
from wsdock.convert import (REPORT_FIELDS, TEMPLATES, Filter, Step, dumps,
                            execute, export,
                            latest, listing, load_journal, loads, needs_confirm,
                            preview, remove, scan, stats, undo, writes_of)
from wsdock.convert import ooxml
from wsdock.convert.errors import FileProcError


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def qt_app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def store(tmp_path, monkeypatch):
    """回滚日志/备份落到临时目录，不碰真实数据目录。"""
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    return tmp_path / "data"


def _tree(root: Path, spec: dict[str, bytes | str]) -> Path:
    """按 `{"a.txt": "x", "sub/b.txt": b"y"}` 造一棵目录树。"""
    root.mkdir(parents=True, exist_ok=True)
    for name, content in spec.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")
    return root


def _rows(results) -> list[tuple[str, str, str, str]]:
    """报告的可比形式：来源、动作、结果、产出。"""
    return [(str(item.source), item.action, item.status, str(item.output or ""))
            for item in results]


def _journal(run):
    journal = load_journal(run.run_id)
    assert journal is not None, "回滚日志没落盘：%s" % run.run_id
    return journal


# ---------------------------------------------------------------------------
# 扫描
# ---------------------------------------------------------------------------
def test_scan_skips_noise_dirs_and_hidden_files(tmp_path):
    _tree(tmp_path, {
        ".git/config": "x",
        "node_modules/lib/index.js": "1",
        "__pycache__/a.pyc": b"\x00",
        "src/a.py": "print(1)",
        "笔记.txt": "hello",
        ".env": "SECRET=1",
        "~$草稿.docx": "x",
    })
    names = {item.name for item in scan.scan(tmp_path)}
    assert names == {"a.py", "笔记.txt"}


def test_scan_filters_by_size_pattern_and_category(tmp_path):
    _tree(tmp_path, {
        "report-1.txt": "x" * 200,
        "report-2.txt": "x",
        "photo.png": b"\x89PNG" + b"0" * 500,
        "notes.md": "# 标题",
    })
    big = {item.name for item in scan.scan(tmp_path, min_size=100)}
    assert big == {"report-1.txt", "photo.png"}

    # 通配符大小写不敏感，其余字符按字面量——把用户输入当正则跑会炸。
    matched = {item.name for item in scan.scan(tmp_path, pattern="REPORT-*")}
    assert matched == {"report-1.txt", "report-2.txt"}

    pictures = {item.name for item in scan.scan(tmp_path, category="图片")}
    assert pictures == {"photo.png"}


def test_scan_refuses_a_path_that_is_not_a_folder(tmp_path):
    with pytest.raises(scan.ScanError):
        scan.scan(tmp_path / "并不存在")


def test_summarize_counts_categories_and_bytes(tmp_path):
    _tree(tmp_path, {"a.txt": "12345", "b.png": b"0" * 7})
    summary = scan.summarize(scan.scan(tmp_path))
    assert summary["count"] == 2
    assert summary["size"] == 12
    assert summary["by_category"] == {"文本": 1, "图片": 1}


def test_common_root_is_the_shared_parent(tmp_path):
    files = [tmp_path / "a" / "x.txt", tmp_path / "a" / "b" / "y.txt"]
    assert scan.common_root(files) == tmp_path / "a"


def test_common_root_of_nothing_is_none():
    assert scan.common_root([]) is None


@pytest.mark.skipif(os.name != "nt", reason="跨盘符只在 Windows 上成立")
def test_common_root_never_falls_back_to_a_drive_root():
    """跨盘时 `commonpath` 会退到盘根；那样「按类型整理」会把文件搬进 C:\\。"""
    assert scan.common_root([Path("C:/one/x.txt"), Path("D:/two/y.txt")]) is None


# ---------------------------------------------------------------------------
# 预览与执行
# ---------------------------------------------------------------------------
def test_preview_matches_execute_row_by_row(store, tmp_path):
    src = _tree(tmp_path / "src", {"a.txt": "hello", "b.txt": "world"})
    files = [src / "a.txt", src / "b.txt"]
    steps = [Step("rename", {"suffix": "_v1"}), Step("move", {"strategy": "ext"})]
    out = tmp_path / "out"

    plan = preview(files, steps, out_dir=out)
    # 预览不碰磁盘：原文件还在，归档目录没被创建。
    assert (src / "a.txt").is_file() and not (out / "TXT").exists()

    run = execute(files, steps, out_dir=out)
    assert _rows(plan) == _rows(run.results)
    assert len(plan) == 4                     # 2 个改名 + 2 个移动
    # 没指定目标目录时，归档落在「输出到」里，不是源文件旁边。
    assert (out / "TXT" / "a_v1.txt").is_file()
    assert (out / "TXT" / "b_v1.txt").is_file()
    assert not (src / "TXT").exists()


def test_preview_stops_at_the_limit(store, tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    files = []
    for index in range(10):
        item = src / ("f%d.txt" % index)
        item.write_text("x", encoding="utf-8")
        files.append(item)
    plan = preview(files, [Step("rename", {"prefix": "x_"})], out_dir=tmp_path / "out",
                   limit=3)
    assert len(plan) == 3


def test_filter_only_applies_to_its_own_step(store, tmp_path):
    root = _tree(tmp_path / "root", {"note.txt": "x", "readme.md": "x", "run.log": "x"})
    files = [root / "note.txt", root / "readme.md", root / "run.log"]
    steps = [
        Step("rename", {"prefix": "前_"}, Filter(exts=("txt", "md"))),
        Step("rename", {"suffix": "_尾"}),
    ]
    run = execute(files, steps, out_dir=tmp_path / "out")

    assert (root / "前_note_尾.txt").is_file()
    assert (root / "前_readme_尾.md").is_file()
    # 第一步没选中的文件仍然照常进入第二步。
    assert (root / "run_尾.log").is_file()
    assert len(run.results) == 5              # 2 + 3，未选中的不进报告


def test_a_step_without_matches_leaves_everything_alone(store, tmp_path):
    root = _tree(tmp_path / "root", {"a.txt": "x"})
    step = Step("rename", {"prefix": "x_"}, Filter(exts=("jpg",)))
    run = execute([root / "a.txt"], [step], out_dir=tmp_path / "out")
    assert run.results == []
    assert (root / "a.txt").is_file()


def test_execute_needs_files_and_steps(store, tmp_path):
    with pytest.raises(FileProcError):
        execute([], [Step("delete")], out_dir=tmp_path)
    with pytest.raises(FileProcError):
        execute([tmp_path / "a.txt"], [], out_dir=tmp_path)


def test_cancel_before_the_first_file_changes_nothing(store, tmp_path):
    root = _tree(tmp_path / "root", {"a.txt": "x"})
    cancel = threading.Event()
    cancel.set()
    run = execute([root / "a.txt"], [Step("rename", {"prefix": "x_"})],
                  out_dir=tmp_path / "out", cancel=cancel)
    assert run.cancelled is True
    assert run.results == []
    assert (root / "a.txt").is_file()


# ---------------------------------------------------------------------------
# 撤销
# ---------------------------------------------------------------------------
def test_rename_and_move_can_be_undone(store, tmp_path):
    src = _tree(tmp_path / "src", {"a.txt": "A", "b.txt": "B"})
    files = [src / "a.txt", src / "b.txt"]
    run = execute(files, [Step("rename", {"suffix": "_v1"}),
                          Step("move", {"strategy": "ext"})],
                  out_dir=tmp_path / "out")
    assert (tmp_path / "out" / "TXT" / "a_v1.txt").is_file()

    ok, failed, problems = undo(_journal(run))
    assert failed == 0, problems
    assert (src / "a.txt").read_text(encoding="utf-8") == "A"
    assert (src / "b.txt").read_text(encoding="utf-8") == "B"
    assert not (tmp_path / "out" / "TXT" / "a_v1.txt").exists()


def test_delete_is_recoverable_from_the_backup(store, tmp_path):
    root = _tree(tmp_path / "root", {"旧.txt": "内容"})
    target = root / "旧.txt"
    run = execute([target], [Step("delete")], out_dir=tmp_path / "out")
    assert run.changed == 1 and not target.exists()

    ok, failed, problems = undo(_journal(run))
    assert failed == 0, problems
    assert target.read_text(encoding="utf-8") == "内容"


def test_delete_refuses_a_directory(store, tmp_path):
    root = tmp_path / "root"
    folder = root / "子目录"
    folder.mkdir(parents=True)
    (folder / "a.txt").write_text("x", encoding="utf-8")
    run = execute([folder], [Step("delete")], out_dir=tmp_path / "out")
    assert run.skipped == 1
    assert folder.is_dir() and (folder / "a.txt").is_file()


def test_in_place_text_replace_keeps_the_encoding_and_can_be_undone(store, tmp_path):
    """GB18030 的文件改完还得是 GB18030，撤销要一字节不差地还原。"""
    raw = "第一行 token=abc\n第二行\n".encode("gb18030")
    root = _tree(tmp_path / "root", {})
    target = root / "老文件.txt"
    target.write_bytes(raw)

    steps = [Step("text_replace", {"find": "abc", "replace": "XYZ", "in_place": True})]
    run = execute([target], steps, out_dir=tmp_path / "out")
    assert run.changed == 1, run.results[0].detail
    assert target.read_bytes() == "第一行 token=XYZ\n第二行\n".encode("gb18030")

    ok, failed, problems = undo(_journal(run))
    assert failed == 0, problems
    assert target.read_bytes() == raw


def test_dedup_keeps_the_shallowest_copy_and_can_be_undone(store, tmp_path):
    root = _tree(tmp_path / "root", {
        "same.txt": "payload",
        "deep/copy.txt": "payload",
        "other.txt": "different",
    })
    keep = root / "same.txt"
    deep = root / "deep" / "copy.txt"
    run = execute([keep, deep, root / "other.txt"], [Step("dedup")],
                  out_dir=tmp_path / "out")

    assert run.changed == 1
    assert keep.is_file() and root.joinpath("other.txt").is_file()
    assert not deep.exists()

    ok, failed, problems = undo(_journal(run))
    assert failed == 0, problems
    assert deep.read_text(encoding="utf-8") == "payload"


# ---------------------------------------------------------------------------
# 打包 / 解压
# ---------------------------------------------------------------------------
def test_zip_and_extract_round_trip_then_undo_both_runs(store, tmp_path):
    src = _tree(tmp_path / "src", {"a.txt": "A", "sub/b.txt": "B"})
    files = [src / "a.txt", src / "sub" / "b.txt"]
    out = tmp_path / "out"

    packed = execute(files, [Step("zip", {"name": "包"})], out_dir=out)
    bundle = Path(packed.results[0].output)
    assert bundle.is_file()
    with zipfile.ZipFile(bundle) as archive:
        assert sorted(archive.namelist()) == ["a.txt", "sub/b.txt"]

    unpacked = execute([bundle], [Step("extract")], out_dir=tmp_path / "解压")
    target = tmp_path / "解压" / "包"
    assert (target / "a.txt").read_text(encoding="utf-8") == "A"
    assert (target / "sub" / "b.txt").read_text(encoding="utf-8") == "B"

    # 撤销解压：``note="dir"`` 才允许整棵删；普通 write 永远不碰目录。
    ok, failed, problems = undo(_journal(unpacked))
    assert failed == 0, problems
    assert not target.exists()

    ok, failed, problems = undo(_journal(packed))
    assert failed == 0, problems
    assert not bundle.exists()


@pytest.mark.parametrize("member,expected", [
    ("../escaped.txt", "越界"),
    ("/abs.txt", "绝对路径"),
    ("C:/abs.txt", "绝对路径"),
])
def test_extract_refuses_paths_outside_the_target(store, tmp_path, member, expected):
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as archive:
        archive.writestr(member, b"x")
    run = execute([evil], [Step("extract")], out_dir=tmp_path / "out")

    assert run.failed == 1
    assert expected in run.results[0].detail
    assert not (tmp_path / "escaped.txt").exists()
    assert not (tmp_path / "out" / "evil").exists()   # 半截目录已撤掉


def test_move_outside_the_root_is_refused(store, tmp_path):
    src = _tree(tmp_path / "src", {"a.txt": "x"})
    target = src / "a.txt"
    steps = [Step("move", {"dest": str(tmp_path / "别处")})]
    run = execute([target], steps, out_dir=tmp_path / "out")

    assert run.failed == 1
    assert "不在允许范围内" in run.results[0].detail
    assert target.is_file()


def test_move_into_the_same_directory_is_a_no_op(store, tmp_path):
    root = _tree(tmp_path / "root", {"a.txt": "x"})
    target = root / "a.txt"
    run = execute([target], [Step("move", {"strategy": "flat"})],
                  out_dir=root)
    assert run.skipped == 1
    assert target.is_file()
    assert not (root / "a (1).txt").exists()   # 不能凭 unique() 造副本


def test_a_single_file_lands_directly_in_the_output_dir(store, tmp_path):
    """只处理一个文件时不再按扩展名分小组：那层目录里只有它自己。"""
    src = _tree(tmp_path / "src", {"a.txt": "x"})
    out = tmp_path / "out"
    run = execute([src / "a.txt"], [Step("move", {"strategy": "ext"})], out_dir=out)

    assert run.changed == 1
    assert (out / "a.txt").is_file()
    assert not (out / "TXT").exists()


def test_several_files_still_get_buckets(store, tmp_path):
    """两个以上才值得分组，这条不能被「单个文件」的规则顺手改掉。"""
    src = _tree(tmp_path / "src", {"a.txt": "x", "b.txt": "y"})
    out = tmp_path / "out"
    execute([src / "a.txt", src / "b.txt"], [Step("move", {"strategy": "ext"})],
            out_dir=out)

    assert (out / "TXT" / "a.txt").is_file()
    assert (out / "TXT" / "b.txt").is_file()


# ---------------------------------------------------------------------------
# 规则文件
# ---------------------------------------------------------------------------
def test_rule_json_round_trip_keeps_filter_and_step_id():
    step = Step("text_replace", {"find": "草稿", "replace": "", "in_place": True},
                Filter(exts=("TXT", ".md"), min_size=10, name_contains="草稿"))
    name, back = loads(dumps([step], name="清理草稿"))

    assert name == "清理草稿"
    assert [item.type for item in back] == ["text_replace"]
    assert back[0].params["in_place"] is True
    assert back[0].filter.exts == ("txt", "md")      # 去掉点、去重、小写
    assert back[0].filter.min_size == 10
    assert back[0].filter.name_contains == "草稿"
    assert back[0].id == step.id


def test_unknown_step_type_is_rejected_loudly():
    with pytest.raises(ValueError, match="未知的步骤类型"):
        Step("explode", {})
    with pytest.raises(ValueError, match="未知的步骤类型"):
        loads('{"steps": [{"type": "explode"}]}')


def test_duplicate_step_ids_are_rejected():
    payload = {"steps": [{"id": "same", "type": "delete"},
                         {"id": "same", "type": "delete"}]}
    with pytest.raises(ValueError, match="重复"):
        loads(json.dumps(payload))


def test_empty_rule_is_rejected():
    with pytest.raises(ValueError, match="没有任何步骤"):
        loads('{"steps": []}')


def test_all_templates_survive_a_round_trip():
    # 预设只剩「一步做不到」的组合；单步的别名版（按类型整理 / 打包 / 判重 /
    # 文档转文本）已经删掉，否则操作列表里会并排出现两个同名项。
    assert {item.id for item in TEMPLATES} == {
        "image-1mb", "watermark", "code-tidy", "audio"}
    for item in TEMPLATES:
        _name, back = loads(dumps(list(item.steps), name=item.name))
        assert [step.type for step in back] == [step.type for step in item.steps]


# ---------------------------------------------------------------------------
# 写操作识别
# ---------------------------------------------------------------------------
def test_writes_of_flags_in_place_text_steps():
    harmless = [Step("text_replace", {"find": "a"}), Step("copy", {"strategy": "ext"})]
    assert writes_of(harmless) == []
    assert needs_confirm(harmless) is False

    risky = [Step("text_normalize", {"strip_trailing": True, "in_place": True}),
             Step("delete")]
    assert [step.type for step in writes_of(risky)] == ["text_normalize", "delete"]
    assert needs_confirm(risky) is True


# ---------------------------------------------------------------------------
# 图片 / 文档 / 编码
# ---------------------------------------------------------------------------
def _noisy_image(path: Path, width: int = 1600, height: int = 1200) -> Path:
    """造一张「不好压」的图：纯色图会轻松通过目标体积，测不出二分与缩边。"""
    from PySide6.QtGui import QColor, QImage, QPainter
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor("#204060"))
    painter = QPainter(image)
    try:
        for index in range(400):
            painter.setBrush(QColor((index * 37) % 256, (index * 91) % 256,
                                    (index * 53) % 256))
            painter.drawRect((index * 61) % (width - 100),
                             (index * 43) % (height - 80), 90, 70)
    finally:
        painter.end()
    assert image.save(str(path), "PNG")
    return path


def test_image_is_compressed_under_the_target_size(qt_app, store, tmp_path):
    source = _noisy_image(tmp_path / "照片.png")
    target = 200 * 1024
    steps = [Step("image", {"target_format": "jpg", "target_size": target})]
    run = execute([source], steps, out_dir=tmp_path / "out")

    assert run.changed == 1, run.results[0].detail
    produced = Path(run.results[0].output)
    assert produced.suffix == ".jpg"
    assert produced.stat().st_size <= target
    assert source.read_bytes().startswith(b"\x89PNG")   # 原图不动


def _docx(path: Path) -> Path:
    """最小 docx：标题、加粗句、一条项目符号、一张两列表格。"""
    body = (
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>'
        '<w:r><w:t>第一章</w:t></w:r></w:p>'
        '<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>加粗的句子</w:t></w:r>'
        '<w:r><w:t>和普通文字</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>• 要点一</w:t></w:r></w:p>'
        '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>甲</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>乙</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
    )
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="%s" xmlns:a="%s" xmlns:r="%s">'
                '<w:body>%s</w:body></w:document>'
                % (ooxml.NS_W, ooxml.NS_A, ooxml.NS_R, body))
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", document)
    return path


def test_doc_to_markdown_keeps_the_structure(qt_app, store, tmp_path):
    source = _docx(tmp_path / "讲义.docx")
    run = execute([source], [Step("doc_to_md")], out_dir=tmp_path / "out")
    assert run.changed == 1, run.results[0].detail

    text = Path(run.results[0].output).read_text(encoding="utf-8")
    assert text.startswith("# 第一章")        # 标题不再带 ** 或 <b>
    assert "<b>" not in text and "**加粗的句子**" in text
    assert "- 要点一" in text                 # 圆点段落还原成列表项
    assert "| 甲 | 乙 |" in text              # 表格还在


def test_doc_to_text_refuses_a_legacy_binary_format(store, tmp_path):
    source = tmp_path / "旧稿.doc"
    source.write_bytes(b"not a zip")
    run = execute([source], [Step("doc_to_text")], out_dir=tmp_path / "out")
    assert run.skipped == 1
    assert "另存为新格式" in run.results[0].detail


def test_text_encoding_writes_utf8_with_a_bom(store, tmp_path):
    root = _tree(tmp_path / "root", {})
    source = root / "旧编码.txt"
    # 9 字节（奇数）——utf-16 解码会因长度不对失败，否则探测会误判成 utf-16。
    source.write_bytes("中文内容\n".encode("gb18030"))

    steps = [Step("text_encoding", {"encoding": "utf-8", "bom": True})]
    run = execute([source], steps, out_dir=tmp_path / "out")
    assert run.changed == 1, run.results[0].detail

    produced = tmp_path / "out" / source.name
    assert produced.read_bytes().startswith(b"\xef\xbb\xbf")
    assert produced.read_text(encoding="utf-8-sig") == "中文内容\n"
    assert source.read_bytes() == "中文内容\n".encode("gb18030")


def test_text_steps_skip_binary_content(store, tmp_path):
    root = _tree(tmp_path / "root", {})
    source = root / "其实是二进制.txt"
    source.write_bytes(b"\x00\x01\x02" + b"\x00" * 40)
    steps = [Step("text_replace", {"find": "a", "replace": "b"})]
    run = execute([source], steps, out_dir=tmp_path / "out")
    assert run.failed == 1
    assert "二进制" in run.results[0].detail


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------
def test_report_export_writes_bom_csv_and_readable_json(store, tmp_path):
    root = _tree(tmp_path / "root", {"a.txt": "x"})
    run = execute([root / "a.txt"], [Step("rename", {"prefix": "前_"})],
                  out_dir=tmp_path / "out")
    assert run.changed == 1

    csv_path = export(run.results, tmp_path / "报告.csv", meta={"root": "x"})
    raw = csv_path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")            # Excel 双击不乱码
    assert raw.decode("utf-8-sig").splitlines()[0] == "序号,来源,动作,结果,说明,产出"

    json_path = export(run.results, tmp_path / "报告.json", meta={"root": "x"})
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["format"] == "vesper-fileproc-report"
    assert payload["meta"] == {"root": "x"}
    # JSON 的键固定是英文（一份报告不该因为界面语言换一套字段名），值照旧
    assert payload["rows"][0]["action"] == "重命名"
    assert set(payload["rows"][0]) == set(REPORT_FIELDS)


def test_stats_counts_statuses_and_output_bytes(store, tmp_path):
    src = _tree(tmp_path / "src", {"a.txt": "12345", "b.txt": "67"})
    run = execute([src / "a.txt", src / "b.txt"],
                  [Step("rename", {"suffix": "_v1"})], out_dir=tmp_path / "out")
    summary = stats(run.results)
    assert summary["rows"] == 2
    assert summary["success"] == 2 and summary["failed"] == 0
    assert summary["outputs"] == 2 and summary["bytes"] == 7


def test_recent_runs_can_be_listed_and_removed(store, tmp_path):
    root = _tree(tmp_path / "root", {"a.txt": "x", "b.txt": "y"})
    first = execute([root / "a.txt"], [Step("rename", {"prefix": "一_"})],
                    out_dir=tmp_path / "out")
    second = execute([root / "b.txt"], [Step("rename", {"prefix": "二_"})],
                     out_dir=tmp_path / "out")

    assert {item.run_id for item in listing()} == {first.run_id, second.run_id}
    assert latest() in {first.run_id, second.run_id}
    assert all(item.changes == 1 for item in listing())

    remove(second.run_id)
    assert second.run_id not in {item.run_id for item in listing()}
    assert load_journal(second.run_id) is None


# ---------------------------------------------------------------------------
# TeX 与多模式规则
# ---------------------------------------------------------------------------
def test_tex_step_skips_cleanly_without_an_engine(store, tmp_path, monkeypatch):
    """没装 TeX 不是失败：说清缺什么，别把整批标红。"""
    from wsdock.convert import ops_tex

    monkeypatch.setattr(ops_tex, "engine", lambda: None)
    source = _tree(tmp_path / "src", {"讲义.tex": "\\documentclass{article}"}) / "讲义.tex"
    run = execute([source], [Step("tex", {"target": "pdf"})], out_dir=tmp_path / "out")

    assert run.skipped == 1
    assert "xelatex" in run.results[0].detail
    assert run.failed == 0


def test_tex_step_refuses_non_tex_files(store, tmp_path):
    source = _tree(tmp_path / "src", {"笔记.txt": "x"}) / "笔记.txt"
    run = execute([source], [Step("tex", {"target": "pdf"})], out_dir=tmp_path / "out")
    assert run.skipped == 1
    assert "不是 TeX 文档" in run.results[0].detail


def test_multi_mode_rules_round_trip():
    from wsdock.convert.model import dumps_modes, loads_modes

    text = dumps_modes({"doc": [Step("convert", {"target": "pdf"})],
                        "proc": [],
                        "tex": [Step("tex", {"target": "png"})]})
    back = loads_modes(text)

    assert [step.type for step in back["doc"]] == ["convert"]
    assert back["proc"] == []              # 空步骤是有意义的状态，要能存住
    assert back["tex"][0].params["target"] == "png"


def test_multi_mode_rules_reject_broken_payloads():
    from wsdock.convert.model import loads_modes

    with pytest.raises(ValueError):
        loads_modes("{not json")
    with pytest.raises(ValueError):
        loads_modes('{"modes": {}}')
    with pytest.raises(ValueError):
        loads_modes('{"modes": {"doc": {}}}')


# ---------------------------------------------------------------------------
# 重命名：默认问「叫什么」
# ---------------------------------------------------------------------------
def test_rename_takes_the_name_you_type(store, tmp_path):
    src = _tree(tmp_path / "src", {"a.txt": "A"})
    execute([src / "a.txt"], [Step("rename", {"name": "季度总结"})],
            out_dir=tmp_path / "out")
    assert (src / "季度总结.txt").is_file()
    assert not (src / "a.txt").exists()


def test_rename_keeps_the_original_with_a_placeholder(store, tmp_path):
    src = _tree(tmp_path / "src", {"a.txt": "A"})
    execute([src / "a.txt"], [Step("rename", {"name": "{name}_备份"})],
            out_dir=tmp_path / "out")
    assert (src / "a_备份.txt").is_file()


def test_rename_does_not_double_the_extension(store, tmp_path):
    src = _tree(tmp_path / "src", {"a.txt": "A"})
    execute([src / "a.txt"], [Step("rename", {"name": "报告.txt"})],
            out_dir=tmp_path / "out")
    assert (src / "报告.txt").is_file()
    assert not (src / "报告.txt.txt").exists()


def test_rename_still_honours_the_old_prefix_rule(store, tmp_path):
    """老规则（前缀/后缀）继续跑：填了新文件名才走整名替换。"""
    src = _tree(tmp_path / "src", {"a.txt": "A"})
    execute([src / "a.txt"], [Step("rename", {"prefix": "p_", "suffix": "_x"})],
            out_dir=tmp_path / "out")
    assert (src / "p_a_x.txt").is_file()
