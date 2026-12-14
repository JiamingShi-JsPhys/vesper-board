"""文件处理页：按文件类型给操作、步骤编排、自动预览、撤销入口。

页面的价值是「不碰文件也说得清要做什么」，所以测试只覆盖状态与呈现：
加进来的文件被判成什么类型、据此给出哪些操作、步骤怎么进出、下次打开还在不在。
真正动文件的行为由 `tests/test_fileproc.py` 盯着。
"""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from wsdock import convert as cvt, paths, vault
from wsdock.settings import Settings


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path)
    vault.reset_cache()
    yield tmp_path
    vault.reset_cache()


@pytest.fixture()
def page(app, data):
    from wsdock.ui.pages.convert import ConvertPage
    widget = ConvertPage(settings=Settings())
    yield widget
    widget.shutdown()
    widget.deleteLater()


class _Registry:
    """只实现页面用到的那一个方法。"""

    def __init__(self, payload):
        self._payload = payload

    def read_view(self, plugin_id: str, view_id: str) -> dict:
        if self._payload is None:
            raise ValueError("插件坏了")
        return self._payload


def _touch(tmp_path: Path, name: str) -> Path:
    target = tmp_path / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"x")
    return target


# ------------------------------------------------------------------ 默认
def test_new_page_starts_empty(page):
    assert page._steps == []
    assert page._files == []


# ------------------------------------------------------------------ 种类
def test_file_kinds_are_detected(page, tmp_path):
    page._add_paths([_touch(tmp_path, "a.png"), _touch(tmp_path, "b.JPG"),
                     _touch(tmp_path, "c.docx"), _touch(tmp_path, "d.tex"),
                     _touch(tmp_path, "e.zip"), _touch(tmp_path, "f.xyz")])
    from wsdock.ui.pages.convert import kinds_of
    kinds = kinds_of(page._files)
    assert kinds == {"image": 2, "doc": 1, "tex": 1, "archive": 1, "other": 1}
    assert page._kinds_label.text().startswith("· 图片 2")   # 中文名，不是 kind 键


def test_a_single_kind_is_not_counted_twice(page, tmp_path):
    """「2 · 图片」就够了；再写一遍「图片 2」是把同一个数说两遍。

    计数只写数字：中英文都不用变，也就不会在英文模式里剩下「个」。
    """
    page._add_paths([_touch(tmp_path, name) for name in ("a.png", "b.jpg")])

    assert page._file_count.text() == "2"
    assert page._kinds_label.text() == "· 图片"


def test_no_files_shows_no_counts(page):
    """空着时不写「0 个」：没东西可数。"""
    assert page._file_count.text() == ""
    assert page._kinds_label.text() == ""


def test_operations_follow_the_files_present(page, tmp_path):
    from wsdock.ui.pages.convert import available_steps, kinds_of

    def names(files):
        kinds = kinds_of(files)
        return {kind for _title, steps in available_steps(kinds, len(files))
                for kind in steps}

    images = names([_touch(tmp_path, "a.png")])
    text = names([_touch(tmp_path, "b.md")])
    one = names([_touch(tmp_path, "c.txt")])
    two = names([_touch(tmp_path, "d.txt"), _touch(tmp_path, "e.txt")])
    empty = names([])

    assert "image" in images and "text_replace" not in images
    assert "text_replace" in text and "doc_to_md" not in text
    # 没有文件时只留通用操作；内容类（图片/文档/音频）一项都不出现。
    assert empty == {"rename", "zip", "tar", "dedup"}
    # 打包、判重至少要有两个对象，一个文件时不出现。
    assert not ({"zip", "tar", "dedup"} & one)
    assert {"zip", "tar", "dedup"} <= two


def test_templates_are_filtered_by_the_files_present():
    from wsdock.ui.pages.convert import templates_for

    image_ids = {item.id for item in templates_for({"image": 2}, 2)}
    text_ids = {item.id for item in templates_for({"text": 2}, 2)}
    assert "image-1mb" in image_ids and "image-1mb" not in text_ids
    assert "code-tidy" in text_ids and "code-tidy" not in image_ids
    # 「按日期归档」用的是已下线的「移动到」，不再作为预设出现。
    assert "archive-by-date" not in (image_ids | text_ids)
    # 预设只留「一步做不到」的组合：按类型整理、打包、判重、文档转文本
    # 本来就是单个步骤，再从预设里列一遍，菜单就会并排出现两个同名项。
    assert not ({"bundle", "sort-by-ext", "dedup", "doc-text"}
                & (image_ids | text_ids))
    # 一个文件都没有时不摆预设。
    assert templates_for({}, 0) == []


def test_tabs_only_list_types_that_are_present():
    from wsdock.ui.pages.convert import tab_keys

    assert [key for key, _name in tab_keys({"image": 1, "doc": 2})] == \
        ["all", "image", "doc", "tidy"]
    # 没有文件时只剩「全部」与「整理」，不摆空页签。
    assert [key for key, _name in tab_keys({})] == ["all", "tidy"]


def test_op_catalog_counts_how_many_files_a_step_touches():
    from wsdock.ui.pages.convert import op_coverage, ops_catalog

    kinds = {"image": 3, "doc": 2}
    ops = {op.kind: op for op in ops_catalog(kinds, 5)}
    assert "audio_convert" not in ops           # 这批里没有音频
    assert "doc_text" in ops                    # 有文档才出现（已合并成一条）
    assert op_coverage(ops["image"], kinds, 5) == 3
    assert op_coverage(ops["convert"], kinds, 5) == 5
    assert op_coverage(ops["rename"], kinds, 5) == 5


def test_mixed_batch_scopes_a_content_step(page, tmp_path):
    work = tmp_path / "mixed"
    work.mkdir()
    for name in ("a.jpg", "b.png", "c.docx"):
        (work / name).write_bytes(b"x")
    page._files = [work / name for name in ("a.jpg", "b.png", "c.docx")]
    page._render_files()
    page._add_step("image")
    step = page._steps[-1]
    # 加进来就只作用于图片：docx 不在范围里，行里也会显示 2/3。
    assert "jpg" in step.filter.exts and "docx" not in step.filter.exts


def test_a_step_always_carries_its_own_scope(page, tmp_path):
    """范围是这一步的属性，不是「这批文件碰巧只有一种」的巧合。

    以前整批都是图片时不写范围，等于把「全部文件」记进步骤；存成预设、
    回头套到 txt 上照样放行，图片步骤就安静地跳过了（看着像没报错也没做事）。
    """
    work = tmp_path / "only"
    work.mkdir()
    for name in ("a.jpg", "b.png"):
        (work / name).write_bytes(b"x")
    page._files = [work / name for name in ("a.jpg", "b.png")]
    page._render_files()
    page._add_step("image")
    scope = page._steps[-1].filter
    assert not scope.empty()
    assert scope.matches("a.jpg", "jpg", 1)
    assert not scope.matches("计划.txt", "txt", 1)


def test_a_legacy_unscoped_preset_is_scoped_before_it_is_judged(page, tmp_path):
    """老预设（存的时候范围是空的）也要按类型补齐再判，不能直接套到 txt 上。"""
    legacy = cvt.dumps([cvt.Step("image", {"target_format": "png"})], "图片专用")
    page._settings.convert_presets = [legacy]
    page._add_paths([_touch(tmp_path, "计划.txt")])
    page._steps = []
    page._render_steps()
    page._load_preset(0)
    assert page._steps == []
    assert "不适用" in page._status.text()


def test_a_loaded_preset_carries_the_scope_into_execution(page, tmp_path):
    """装上的预设步骤要带范围：执行时按这个范围挑文件，而不是谁都能喂。"""
    legacy = cvt.dumps([cvt.Step("image", {"target_format": "png"})], "图片专用")
    page._settings.convert_presets = [legacy]
    page._add_paths([_touch(tmp_path, "a.jpg"), _touch(tmp_path, "笔记.txt")])
    page._steps = []
    page._render_steps()
    page._load_preset(0)
    step = page._steps[0]
    assert step.filter.matches("a.jpg", "jpg", 1)
    assert not step.filter.matches("笔记.txt", "txt", 1)


def test_empty_file_area_explains_how_to_start(page):
    from wsdock.ui.pages.convert import _DropHint

    page._files = []
    page._render_files()
    assert page.findChildren(_DropHint), "空着的时候要说明拖什么、点哪儿"


def test_operation_defaults_are_usable():
    from wsdock.ui.pages.convert import default_params

    assert default_params("delete") == {}
    assert default_params("convert")["target"] == "pdf"
    assert default_params("zip")["name"] == "bundle"
    assert default_params("image")["target_format"] == "jpg"


def test_drop_maps_to_the_right_target(page):
    page._steps = [cvt.Step("rename", {"prefix": "a"}), cvt.Step("copy"),
                   cvt.Step("zip")]
    page._render_steps()

    page._drop_step(0, 3)                     # 拖到末尾
    assert [step.type for step in page._steps] == ["copy", "zip", "rename"]

    page._drop_step(2, 0)                     # 拖到最前面
    assert [step.type for step in page._steps] == ["rename", "copy", "zip"]

    page._drop_step(1, 2)                     # 落在自己下面一位 = 原地不动
    assert [step.type for step in page._steps] == ["rename", "copy", "zip"]


def test_row_click_edits_and_cross_removes(page):
    from PySide6.QtWidgets import QPushButton

    from wsdock.ui.pages.convert import _StepRow

    page._steps = [cvt.Step("rename", {"prefix": "a"})]
    page._render_steps()
    row = next(r for r in page.findChildren(_StepRow) if r.index == 0)

    seen = []
    page._edit_step = lambda index: seen.append(index)
    row.edited.emit(row.index)          # 点整行 = 二次编辑
    assert seen == [0]

    # 叉号是自绘的（QPushButton 的图标在 20px 按钮里会偏），直接触发它的点击。
    row._remove.clicked.emit()
    assert page._steps == []


def test_template_replaces_steps(page):
    page._steps = []
    page._apply_template("image-1mb")
    assert [step.type for step in page._steps] == ["image"]


def test_step_can_be_removed_and_moved(page):
    page._steps = [cvt.Step("rename", {"prefix": "a"}),
                   cvt.Step("copy", {"strategy": "ext"})]
    page._render_steps()
    page._move_step(0, 1)
    assert [step.type for step in page._steps] == ["copy", "rename"]
    page._remove_step(0)
    assert [step.type for step in page._steps] == ["rename"]


def test_rule_survives_a_restart(page, data):
    page._steps = [cvt.Step("rename", {"prefix": "keep_"})]
    page._persist_rule()

    saved = Settings.load()
    assert saved.fileproc_rule

    from wsdock.ui.pages.convert import ConvertPage
    again = ConvertPage(settings=saved)
    try:
        assert [step.type for step in again._steps] == ["rename"]
        assert again._steps[0].params["prefix"] == "keep_"
    finally:
        again.shutdown()
        again.deleteLater()


def test_legacy_multi_mode_rule_is_migrated(page, data):
    from wsdock.convert.model import dumps_modes
    page._settings.fileproc_rules = dumps_modes(
        {"doc": [], "proc": [], "tex": [cvt.Step("tex", {"target": "png"})]})
    page._load_rule()
    assert [step.type for step in page._steps] == ["tex"]


def test_broken_saved_rule_falls_back_to_empty(page, data):
    page._settings.fileproc_rule = "{not json"
    page._load_rule()
    assert page._steps == []


# ------------------------------------------------------------------ 文件
def test_same_file_is_not_added_twice(page, tmp_path):
    first = _touch(tmp_path, "a.txt")
    page._add_paths([first, first])
    assert len(page._files) == 1


def test_removing_a_file_only_touches_the_list(page, tmp_path):
    target = _touch(tmp_path, "keep.txt")
    page._add_paths([target])
    page._remove_file(target)
    assert page._files == []
    assert target.is_file()


def test_clear_files_keeps_disk(page, tmp_path):
    target = _touch(tmp_path, "keep.txt")
    page._add_paths([target])
    page._clear_files()
    assert page._files == []
    assert target.is_file()


# ------------------------------------------------------------------ 步骤说明
def test_step_note_follows_the_params():
    from wsdock.ui.pages.convert import change_note, default_params

    out = Path("/tmp/out")

    # 没编辑过就按默认值显示，而且写的是完整落点（扩展名待定就用占位符）
    assert change_note(cvt.Step("move"), out) == "→ %s" % (out / "<扩展名>")
    assert change_note(cvt.Step("zip")) == "→ bundle.zip（放输出到）"
    assert change_note(cvt.Step("convert")) == "→ PDF"
    assert "jpg" in change_note(cvt.Step("image")).lower()

    # 改过参数之后跟着变
    by_date = change_note(cvt.Step("move", {"strategy": "date"}), out)
    assert str(out / "<年>" / "<月>") in by_date
    dest = Path("/tmp/归档")
    assert change_note(cvt.Step("move", {"dest": str(dest)}), out) == "→ %s" % (dest / "<扩展名>")
    assert change_note(cvt.Step("text_replace",
                                {"find": "草稿", "replace": "终稿"})) == "草稿 → 终稿"
    assert change_note(cvt.Step("rename", {"prefix": "20_"})).startswith("前缀")
    assert change_note(cvt.Step("image", {"target_format": "png",
                                          "target_size": 1024 * 1024})).count("≤") == 1
    assert default_params("move")["strategy"] == "ext"


def test_step_row_is_icon_only_and_keeps_the_note_in_a_tooltip(page):
    from PySide6.QtWidgets import QLabel

    from wsdock.ui.pages.convert import _StepRow

    page._steps = [cvt.Step("rename", {"prefix": "2026-"})]
    page._render_steps()
    row = next(r for r in page.findChildren(_StepRow) if r.index == 0)
    # 队列里只有一个方块：图标 + 序号，不加说明文字。
    assert row.width() == 64 and row.height() == 64
    texts = [label.text() for label in row.findChildren(QLabel) if label.text()]
    assert texts == ["1"]
    assert "2026-" in row.toolTip()


# ------------------------------------------------------------------ 执行
def test_run_finishes_and_the_button_comes_back(page, app, tmp_path):
    import time

    source = _touch(tmp_path, "a.txt")
    page._add_paths([source])
    page._steps = [cvt.Step("copy", {"strategy": "ext"})]
    page._render_steps()

    page._on_start()
    assert page._start_btn.text() == "停止"

    deadline = time.time() + 8
    while page._worker is not None and time.time() < deadline:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()

    # 线程结束后必须把 _worker 清掉、按钮复原，否则页面永远停在「准备中…」。
    assert page._worker is None
    assert page._start_btn.text() == "执行"
    # 跑完回到初始状态：没有文件与步骤，按钮自然是灰的
    assert not page._start_btn.isEnabled()
    # 页头不再写结果摘要，结果在「最近执行」展开的那条详情里
    assert page.subtitle.text() == ""
    assert page._open_run is not None
    # 跑完清文件、留步骤：换一批同类文件可以直接再跑
    assert page._files == []
    assert [step.type for step in page._steps] == ["copy"]
    # 副本进的是「输出到」；只有一个文件时不再套一层「TXT」子目录
    assert (page._out_dir() / "a.txt").is_file()


# ------------------------------------------------------------------ 历史
def test_history_stays_hidden_until_there_is_a_run(page):
    assert page._history_toggle.isHidden()
    assert page._history_body.isHidden()


def test_history_record_can_be_deleted(page, tmp_path, monkeypatch):
    from wsdock.ui.pages.convert import ConvertPage

    source = _touch(tmp_path, "a.txt")
    run = cvt.execute([source], [cvt.Step("rename", {"prefix": "p_"})],
                      out_dir=tmp_path / "out")
    assert cvt.listing()

    monkeypatch.setattr(ConvertPage, "_confirm_forget", lambda self, count: True)
    page._forget_run(run.run_id)

    assert cvt.listing() == []
    assert page._history_toggle.isHidden()
    # 只删记录：改名后的文件还在，撤销入口没了
    assert (tmp_path / "p_a.txt").is_file()


def test_select_all_then_delete_the_batch(page, tmp_path, monkeypatch):
    from wsdock.ui.pages.convert import ConvertPage

    for name in ("a.txt", "b.txt"):
        cvt.execute([_touch(tmp_path, name)], [cvt.Step("copy", {"strategy": "ext"})],
                    out_dir=tmp_path / "out")
    page._render_history()

    page._toggle_all(True)
    assert len(page._picked) == 2
    assert page._forget_many.isEnabled()

    monkeypatch.setattr(ConvertPage, "_confirm_forget", lambda self, count: True)
    page._forget_selected()
    assert cvt.listing() == []
    assert page._picked == set()
    # 记录没了，但处理好的文件都还在（单个文件直接落在「输出到」里）
    assert (tmp_path / "out" / "a.txt").is_file()


def test_delete_confirm_is_silent_once_opted_out_for_today(page):
    from datetime import date

    # 勾过「今日不再弹出」之后，当天删除记录直接放行，不再弹窗。
    page._settings.fileproc_delete_quiet = date.today().isoformat()
    assert page._confirm_forget(1) is True


def test_run_rows_can_be_picked_and_opened(page, tmp_path):
    from wsdock.ui.pages.convert import _RunRow

    source = _touch(tmp_path, "a.txt")
    cvt.execute([source], [cvt.Step("rename", {"prefix": "p_"})],
                out_dir=tmp_path / "out")
    info = cvt.listing()[0]
    row = _RunRow(info)

    opened, picked = [], []
    row.opened.connect(opened.append)
    row.picked.connect(lambda rid, on: picked.append((rid, on)))

    row.opened.emit(info.run_id)
    assert opened == [info.run_id]
    row._box.setChecked(True)
    assert picked == [(info.run_id, True)]


def test_no_files_means_no_operations(page):
    """没加文件就不列操作；那块位置用虚线占位撑着，版面不至于塌。"""
    from PySide6.QtCore import QCoreApplication, QEvent

    from wsdock.ui.pages.convert import _OpTile

    page._files = []
    page._render_files()
    # 目录是重建出来的，旧卡片走 deleteLater；测试里要把删除事件排空再看。
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert page.findChildren(_OpTile) == []
    assert not page._panes_host.isHidden()          # 操作位还在，只是换成占位
    assert page._stack.currentWidget() is page._empty_ops_page

    # 教程要讲「操作都列在这里」，那会儿临时摆出来，且只摆通用操作。
    page._catalog_forced = True
    page._render_catalog()
    page._render_steps()
    tiles = page.findChildren(_OpTile)
    assert tiles, "教程期间得有操作可指"
    assert all(not tile.op.exts for tile in tiles)
    assert page._stack.currentWidget() is page._catalog_page
    page._catalog_forced = False


def test_catalog_lists_only_usable_operations(page, tmp_path):
    from wsdock.ui.pages.convert import _OpTile

    page._add_paths([_touch(tmp_path, "a.jpg")])
    kinds = {tile.op.kind for tile in page.findChildren(_OpTile)}
    assert {"image", "convert"} <= kinds
    assert "audio_convert" not in kinds
    # 移动 / 复制 / 删除 已经交还给资源管理器
    assert not ({"move", "copy", "delete"} & kinds)


def test_clicking_a_tile_opens_the_config_page(page, tmp_path):
    from wsdock.ui.pages.convert import _DetailPage, _OpTile

    page._add_paths([_touch(tmp_path, "a.jpg")])
    tile = next(item for item in page.findChildren(_OpTile)
                if item.op.kind == "image")
    tile.picked.emit(tile.op.kind)
    # 统一路径：先入队，再在设置区打开它（不再分「直接加」和「要设置」）。
    assert [step.type for step in page._steps] == ["image"]
    assert page._stack.currentWidget() is page._detail_page
    assert page.findChildren(_DetailPage)
    assert page._editing == 0


def test_tour_appears_once_then_stays_out_of_the_way(page):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication

    from wsdock.ui.pages.convert import _Coach

    # 教程等页面真正显示、布好局才出现——构造时控件还没有几何。
    page.resize(980, 760)
    page.show()
    QApplication.processEvents()
    page._show_tour()
    coaches = page.findChildren(_Coach)
    assert len(coaches) == 1
    coach = coaches[0]
    # 框必须真的套在「＋文件」上：坐标走过一次全局换算，别退回页面本地坐标。
    hole = coach._target_rect()
    assert hole is not None
    target = page._add_btn
    center = target.mapToGlobal(target.rect().center())
    assert hole.contains(coach.mapFromGlobal(center))
    # 教程始终是完整五步（没文件时目录与「存为预设」也会临时摆出来）
    assert len(page._tour_steps()) == 5
    for _ in range(len(page._tour_steps())):
        coach._go(1)
    assert page.findChildren(_Coach) == []
    assert page._settings.convert_tour_seen is True

    # 需要时还能从页面顶部的「用法」再看一遍
    page._show_tour(force=True)
    assert page.findChildren(_Coach)


def test_no_standing_explainer_text_on_the_page(page):
    from PySide6.QtWidgets import QLabel

    page._close_tour()
    texts = [label.text() for label in page.findChildren(QLabel)]
    assert not any("点操作加入队列" in text for text in texts)
    assert not any("不上传" in text for text in texts)


def test_package_is_one_entry_with_the_format_inside(page, tmp_path):
    """打包只剩一条：选 tar.gz 才落成 tar 步骤，format 本身不写进步骤参数。"""
    from wsdock.ui.pages.convert import _DetailPage, _OpTile

    page._add_paths([_touch(tmp_path, "a.jpg"), _touch(tmp_path, "b.jpg")])
    packages = [item for item in page.findChildren(_OpTile)
                if item.op.kind == "package"]
    assert len(packages) == 1

    packages[0].picked.emit("package")
    page.findChildren(_DetailPage)[0].submitted.emit(
        "package", {"format": "tar", "name": "bundle"})
    assert [step.type for step in page._steps] == ["tar"]
    assert page._steps[0].params == {"name": "bundle"}

    # 回头再改：格式从步骤类型回填成 tar.gz
    page._edit_step(0)
    panel = page.findChildren(_DetailPage)[0]
    assert panel._inputs["format"][1].currentData() == "tar"


def test_one_round_trip_from_tile_to_settings_and_back(page, tmp_path):
    """统一路径：点操作 → 入队并开设置 → 完成回到目录 → 点方块又能回去改。"""
    from wsdock.ui.pages.convert import _DetailPage, _OpTile, _StepRow

    page._add_paths([_touch(tmp_path, "a.jpg")])
    tile = next(item for item in page.findChildren(_OpTile)
                if item.op.kind == "image")
    tile.picked.emit(tile.op.kind)
    detail = page.findChildren(_DetailPage)[0]
    detail.submitted.emit("image", {"target_format": "png"})

    assert page._stack.currentWidget() is page._catalog_page
    assert page._editing is None
    assert [step.params.get("target_format") for step in page._steps] == ["png"]

    row = page.findChildren(_StepRow)[0]
    row.edited.emit(0)
    assert page._stack.currentWidget() is page._detail_page
    assert page._editing == 0


def test_param_free_tile_takes_the_same_path(page, tmp_path):
    from wsdock.ui.pages.convert import _DetailPage, _OpTile

    page._add_paths([_touch(tmp_path, "a.jpg"), _touch(tmp_path, "b.jpg")])
    tile = next(item for item in page.findChildren(_OpTile)
                if item.op.kind == "package")
    tile.picked.emit(tile.op.kind)
    # 打包默认落成 zip，但仍然走同一个设置页（格式就在这一页选）。
    assert [step.type for step in page._steps] == ["zip"]
    assert page.findChildren(_DetailPage)


def test_queue_rail_stays_as_long_as_there_are_files(page, tmp_path):
    """队列栏常驻：不因为没步骤就收起来，只在空着时换成虚线空位。"""
    page._files = []
    page._steps = []
    page._render_steps()
    assert not page._rail.isHidden()
    assert not page._rail_empty.isHidden()      # 空的时候有话说，不是一块光板

    page._add_paths([_touch(tmp_path, "a.txt")])
    assert not page._panes_host.isHidden()
    assert not page._rail.isHidden()
    assert not page._rail_empty.isHidden()

    page._steps = [cvt.Step("package", {"format": "zip"})]
    page._render_steps()
    assert not page._rail.isHidden()
    assert page._rail_empty.isHidden()          # 有步骤了就把空位让出来


# ------------------------------------------------------------------ 插件
def test_plugin_targets_are_used(page):
    page.registry = _Registry({"targets": [{"id": "pdf", "label": "PDF"},
                                           {"id": "webp", "label": "WEBP"}]})
    page.set_plugin("vesper.convert", "convert")
    assert [value for _label, value in page._targets] == ["pdf", "webp"]


def test_broken_plugin_view_falls_back(page):
    page.registry = _Registry(None)
    page.set_plugin("vesper.convert", "convert")
    assert page._targets == [("PDF", "pdf")]


# ------------------------------------------------------------------ 收尾
def test_shutdown_without_a_run_is_safe(page):
    page.shutdown()
    assert page._closed is True


def test_out_dir_defaults_under_data(page, data):
    assert page._out_dir() == Path(data) / "Processed"

def test_step_note_names_the_file_when_there_is_only_one():
    """单个文件不分目录，注释直接写到文件：不必猜它最后落在哪个子目录里。"""
    from wsdock.ui.pages.convert import change_note

    out = Path("/tmp/out")
    step = cvt.Step("move", {"strategy": "ext"})

    assert change_note(step, out, 1, "讲义.pdf") == "→ %s" % (out / "讲义.pdf")
    # 两个以上仍是分组占位
    assert "<扩展名>" in change_note(step, out, 3, "")
    # 指定了目标目录也一样：单个文件写到文件名
    assert change_note(step, out, 1, "a.txt").endswith("a.txt")


def test_write_steps_are_marked_once_in_the_head_not_per_row(page, tmp_path):
    """「会改动原文件」只在抬头说一句，行内只留一个标记。"""
    from PySide6.QtWidgets import QLabel

    from wsdock.ui.pages.convert import _StepRow

    page._add_paths([_touch(tmp_path, "a.txt")])
    page._steps = [cvt.Step("rename", {"prefix": "p_"}), cvt.Step("copy")]
    page._render_steps()

    assert page._write_hint.text() == "· 1 步会改动原文件"
    assert not page._write_hint.isHidden()

    rows = page.findChildren(_StepRow)
    assert len(rows) == 2
    # 队列里只有图标：既没有「改」小牌，也没有整句——两处都收进设置页与抬头。
    every = [lab.text() for row in rows for lab in row.findChildren(QLabel)]
    assert "改" not in every
    assert not any("改动原文件" in text for text in every)


def test_layout_values_stay_on_the_8pt_grid():
    """F1：间距与圆角只从设计令牌里取，别再冒出 5 / 7 / 9 这种数。"""
    import re
    from pathlib import Path as _Path

    from wsdock.ui import theme
    from wsdock.ui.pages import convert as mod

    src = _Path(mod.__file__).read_text(encoding="utf-8")
    spacing = {int(v) for v in re.findall(r"setSpacing\((\d+)\)", src)}
    margins = {int(v) for raw in re.findall(r"setContentsMargins\(([\d, ]+)\)", src)
               for v in raw.split(",")}
    radii = {int(v) for v in re.findall(r"border-radius: (\d+)px", src)}
    assert spacing <= set(theme.SPACE), spacing - set(theme.SPACE)
    assert margins <= set(theme.SPACE), margins - set(theme.SPACE)
    assert radii <= set(theme.RADIUS), radii - set(theme.RADIUS)


def test_paste_adds_files_from_the_clipboard(page, tmp_path):
    from PySide6.QtCore import QMimeData, QUrl
    from PySide6.QtWidgets import QApplication

    work = tmp_path / "paste"
    work.mkdir()
    target = work / "a.txt"
    target.write_bytes(b"x")
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(target))])
    QApplication.clipboard().setMimeData(mime)

    page._files = []
    page._render_files()
    page._paste()
    assert [item.name for item in page._files] == ["a.txt"]


def test_run_panel_lists_each_file_and_offers_retry():
    from pathlib import Path as _Path

    from wsdock.convert import Progress
    from wsdock.convert.ops_general import OpResult
    from wsdock.ui.pages.convert import _RunPanel

    good, bad = _Path("C:/tmp/good.jpg"), _Path("C:/tmp/bad.jpg")
    panel = _RunPanel()
    panel.start([good, bad])
    panel.mark(Progress(step_index=0, step_count=1, done=1, total=2,
                        result=OpResult(source=good, action="copy",
                                        status="success")))
    panel.mark(Progress(step_index=0, step_count=1, done=2, total=2,
                        result=OpResult(source=bad, action="copy",
                                        status="failed", detail="被占用")))
    panel.finish()
    assert panel._rows[str(good)][1].text() == "完成"
    assert panel._rows[str(bad)][1].text() == "失败"
    # 有失败项才给重试，且按钮上带数量。
    assert not panel._retry_btn.isHidden()
    assert "1" in panel._retry_btn.text()


def test_ago_speaks_in_relative_terms():
    """记录行上的时间是「多久以前」，不是一串时间戳。"""
    from datetime import datetime, timedelta

    from wsdock.ui.pages.convert import _ago

    now = datetime.now()

    def ago(delta):
        return (now - delta).isoformat(timespec="seconds")

    assert _ago(ago(timedelta(seconds=5))) == "刚刚"
    assert _ago(ago(timedelta(minutes=12))) == "12 分钟前"
    assert _ago(ago(timedelta(days=1))) == "昨天"
    # 时钟被往回拨、日志写坏了，都不许出现负数或者崩掉。
    assert _ago((now + timedelta(minutes=5)).isoformat(timespec="seconds")) == "刚刚"
    assert _ago("") == "—" and _ago("这不是时间") == "—"


def test_history_rows_show_relative_time_with_aligned_column(page, tmp_path):
    from PySide6.QtWidgets import QLabel

    from wsdock.ui.pages.convert import _RunRow, _ago

    source = _touch(tmp_path, "a.txt")
    cvt.execute([source], [cvt.Step("rename", {"prefix": "p_"})],
                out_dir=tmp_path / "out")
    info = cvt.listing()[0]
    page._render_history()
    rows = page._history_body.findChildren(_RunRow)
    assert rows
    texts = [item.text() for item in rows[0].findChildren(QLabel)]
    assert _ago(info.created) in texts
    assert info.when not in texts          # 绝对时刻退回 tooltip
    stamp = next(item for item in rows[0].findChildren(QLabel)
                 if item.text() == _ago(info.created))
    assert stamp.toolTip() == info.created.replace("T", " ")
    # 字宽随内容变，但列宽固定：否则右边的路径起点会参差不齐。
    assert stamp.minimumWidth() == stamp.maximumWidth() > 0


def test_rename_asks_for_the_name_and_hides_the_rest(page):
    """基本区只留一个输入框：叫什么。前后缀、正则都收进「其他选项」。"""
    from wsdock.ui.pages.convert import advanced_fields, basic_fields

    assert [field.key for field in basic_fields("rename")] == ["name"]
    hidden = [field.key for field in advanced_fields("rename")]
    assert "prefix" in hidden and "suffix" in hidden and "regex" in hidden


def test_removing_the_last_file_clears_the_queue(page, tmp_path):
    """文件全撤了就清空队列：留着步骤会出现「操作对不上这批文件」。"""
    first, second = _touch(tmp_path, "a.txt"), _touch(tmp_path, "b.txt")
    page._add_paths([first, second])
    page._steps = [cvt.Step("package", {"format": "zip"}),
                   cvt.Step("rename", {"name": "x"})]
    page._render_steps()

    page._remove_file(first)            # 还剩一个：队列不动
    assert page._steps and page._files

    page._remove_file(second)           # 一个都不剩：连着队列一起清
    assert page._files == []
    assert page._steps == []
    assert not page._rail_empty.isHidden()


def test_clearing_all_files_clears_the_queue(page, tmp_path):
    page._add_paths([_touch(tmp_path, "a.txt")])
    page._steps = [cvt.Step("copy")]
    page._render_steps()
    page._clear_files()
    assert page._files == [] and page._steps == []


def test_steps_that_only_fit_the_removed_kind_leave_the_queue(page, tmp_path):
    """只对图片生效的步骤：图片撤了，它就该自己退场，通用步骤留着。"""
    from wsdock.convert.model import Filter

    jpg, txt = _touch(tmp_path, "a.jpg"), _touch(tmp_path, "b.txt")
    page._add_paths([jpg, txt])
    page._steps = [
        cvt.Step("image", {"target_format": "png"},
                 Filter(exts=("jpg", "jpeg", "png"))),
        cvt.Step("package", {"format": "zip"}),
    ]
    page._render_steps()
    page._remove_file(jpg)
    assert [step.type for step in page._steps] == ["package"]


def test_stale_step_shrinks_out_before_it_is_dropped(page, tmp_path, app):
    """移除是「先缩掉再删」，不是瞬间消失：动画期间队列里还看得见它。"""
    import time

    from PySide6.QtWidgets import QApplication

    from wsdock.convert.model import Filter

    page.resize(980, 760)
    page.show()
    QApplication.processEvents()
    jpg, txt = _touch(tmp_path, "a.jpg"), _touch(tmp_path, "b.txt")
    page._add_paths([jpg, txt])
    page._steps = [cvt.Step("image", {"target_format": "png"},
                            Filter(exts=("jpg", "png"))),
                   cvt.Step("package", {"format": "zip"})]
    page._render_steps()
    QApplication.processEvents()

    page._remove_file(jpg)
    assert len(page._steps) == 2          # 动画刚开始，还没真删

    deadline = time.time() + 3
    while page._pruning and time.time() < deadline:
        QApplication.processEvents()
        time.sleep(0.02)
    QApplication.processEvents()
    assert not page._pruning
    assert [step.type for step in page._steps] == ["package"]


# ------------------------------------------------------------------ 预设
def test_saving_the_queue_as_a_preset(page, monkeypatch):
    import wsdock.ui.pages.convert as mod

    page._steps = [cvt.Step("package", {"format": "zip"}),
                   cvt.Step("rename", {"name": "季度"})]
    page._render_steps()
    monkeypatch.setattr(mod, "_ask_name", lambda *a, **k: "我的流程")
    page._save_preset()

    saved = page._settings.convert_presets
    assert len(saved) == 1
    name, steps = cvt.loads(saved[0])
    assert name == "我的流程"
    assert [step.type for step in steps] == ["package", "rename"]
    # 参数跟着一起存：套回来才是同一条流水线
    assert steps[1].params["name"] == "季度"


def test_empty_queue_is_not_worth_saving(page, monkeypatch):
    import wsdock.ui.pages.convert as mod

    page._steps = []
    calls = []
    monkeypatch.setattr(mod, "_ask_name",
                        lambda *a, **k: calls.append(1) or "x")
    page._save_preset()
    assert calls == []                       # 连名字都不问
    assert page._settings.convert_presets == []


def test_applying_a_preset_replaces_the_queue(page, monkeypatch):
    import wsdock.ui.pages.convert as mod

    raw = cvt.dumps([cvt.Step("zip"), cvt.Step("copy")], "归档")
    page._settings.convert_presets = [raw]
    page._steps = [cvt.Step("rename", {"name": "旧的"})]
    page._render_steps()
    monkeypatch.setattr(mod, "_ask", lambda *a, **k: True)
    page._apply_preset(raw)
    assert [step.type for step in page._steps] == ["zip", "copy"]


def test_forgetting_a_preset_leaves_the_queue_alone(page, monkeypatch):
    import wsdock.ui.pages.convert as mod

    keep = cvt.dumps([cvt.Step("zip")], "留着")
    drop = cvt.dumps([cvt.Step("copy")], "删掉")
    page._settings.convert_presets = [keep, drop]
    page._steps = [cvt.Step("rename", {"name": "q"})]
    page._render_steps()
    monkeypatch.setattr(mod, "_ask", lambda *a, **k: True)
    page._forget_preset(drop)
    assert page._settings.convert_presets == [keep]
    assert [step.type for step in page._steps] == ["rename"]


def test_preset_list_skips_broken_entries(page):
    good = cvt.dumps([cvt.Step("zip")], "归档")
    page._settings.convert_presets = [good, "这不是 JSON"]
    assert page._presets() == [("归档", good)]


def test_preset_bar_is_gone_until_there_are_files(page, tmp_path):
    """没文件就没得套：整条翻页收起，别摆一个点了没反应的控件。"""
    page._settings.convert_presets = [cvt.dumps([cvt.Step("zip")], "归档")]
    page._files = []
    page._render_steps()
    assert page._preset_bar.isHidden()

    page._add_paths([_touch(tmp_path, "a.txt")])
    assert not page._preset_bar.isHidden()
    assert page._preset_bar.isEnabled()

    page._clear_files()                          # 又撤光了：条跟着回去
    assert page._preset_bar.isHidden()


def test_preset_that_fits_no_file_is_refused(page, tmp_path):
    from wsdock.convert.model import Filter

    page._settings.convert_presets = [
        cvt.dumps([cvt.Step("image", {"target_format": "png"},
                            Filter(exts=("jpg", "png")))], "图片专用")]
    page._add_paths([_touch(tmp_path, "笔记.txt")])
    page._steps = []
    page._render_steps()
    page._load_preset(0)
    assert page._steps == []                     # 一步都落不到这批文件
    assert "不适用" in page._status.text()


def test_partially_fitting_preset_loads_with_a_warning(page, tmp_path):
    from wsdock.convert.model import Filter

    page._settings.convert_presets = [
        cvt.dumps([cvt.Step("rename", {"name": "x"}),
                   cvt.Step("image", {"target_format": "png"},
                            Filter(exts=("jpg", "png")))], "混合")]
    page._add_paths([_touch(tmp_path, "笔记.txt")])
    page._steps = []
    page._render_steps()
    page._load_preset(0)
    assert [step.type for step in page._steps] == ["rename", "image"]
    assert not page._status.isHidden()
    assert "不起作用" in page._status.text()


# ------------------------------------------------------------------ 预设页 / 自定义页
def test_the_pager_keeps_a_custom_page_to_come_back_to(page, tmp_path):
    """第 1 页永远是「自定义」：翻进预设再翻回来，自己那条队列还在。"""
    page._settings.convert_presets = [cvt.dumps([cvt.Step("zip")], "归档")]
    page._add_paths([_touch(tmp_path, "a.txt")])
    page._steps = [cvt.Step("rename", {"name": "mine"})]
    page._render_steps()
    assert page._preset_bar._label.text() == "1/2"      # 自定义是第 1 页

    page._load_preset(0)
    assert page._preset_index == 0
    assert [step.type for step in page._steps] == ["zip"]
    assert page._preset_bar._label.text() == "2/2"

    page._back_to_custom()
    assert page._preset_index is None
    assert [step.type for step in page._steps] == ["rename"]
    assert page._steps[0].params["name"] == "mine"      # 参数也原样回来
    assert page._preset_bar._label.text() == "1/2"


def test_one_button_is_save_or_delete_depending_on_the_page(page, tmp_path):
    page._settings.convert_presets = [cvt.dumps([cvt.Step("zip")], "归档")]
    page._add_paths([_touch(tmp_path, "a.txt")])
    page._steps = [cvt.Step("rename", {"name": "mine"})]
    page._render_steps()
    assert page._preset_action.text() == "存为预设"

    page._load_preset(0)
    assert page._preset_action.text() == "删除预设"      # 同一个位置换了身份

    page._back_to_custom()
    assert page._preset_action.text() == "存为预设"


def test_the_header_shows_the_name_without_a_prefix(page, tmp_path):
    """标题就是名字本身：不加「预设」两个字，和「队列」一样侧栏居中。"""
    from PySide6.QtCore import Qt

    page._settings.convert_presets = [cvt.dumps([cvt.Step("zip")], "讲座归档")]
    page._add_paths([_touch(tmp_path, "a.txt")])
    page._steps = [cvt.Step("rename", {"name": "mine"})]
    page._render_steps()
    assert page._rail_title.text() == "队列"
    assert page._rail_title.width() == 96

    page._load_preset(0)
    assert page._rail_title.text() == "讲座归档"
    assert page._rail_title.width() == 96
    assert page._rail_title.alignment() & Qt.AlignmentFlag.AlignHCenter
    assert "讲座归档" in page._rail_title.toolTip()


def test_a_long_preset_name_is_elided_not_overflowed(page, tmp_path):
    page._settings.convert_presets = [
        cvt.dumps([cvt.Step("zip")], "讲座归档（含讲义、录音与板书照片）")]
    page._add_paths([_touch(tmp_path, "a.txt")])
    page._steps = [cvt.Step("rename", {"name": "mine"})]
    page._render_steps()
    page._load_preset(0)
    assert page._rail_title.width() == 96
    assert page._rail_title.text().endswith("…")
    assert "板书照片" in page._rail_title.toolTip()   # 全名留在悬停里


def test_deleting_a_preset_moves_on_to_the_next_one(page, tmp_path, monkeypatch):
    import wsdock.ui.pages.convert as mod

    first = cvt.dumps([cvt.Step("zip")], "第一条")
    second = cvt.dumps([cvt.Step("copy")], "第二条")
    page._settings.convert_presets = [first, second]
    page._add_paths([_touch(tmp_path, "a.txt")])
    page._steps = [cvt.Step("rename", {"name": "mine"})]
    page._render_steps()
    page._load_preset(0)
    monkeypatch.setattr(mod, "_ask", lambda *a, **k: True)

    page._forget_preset(first)
    assert [raw for _name, raw in page._presets()] == [second]
    assert page._preset_index == 0
    assert [step.type for step in page._steps] == ["copy"]   # 顺延到第二条

    # 自定义那一页没被这条预设顶掉
    page._back_to_custom()
    assert [step.type for step in page._steps] == ["rename"]


def test_deleting_the_last_preset_returns_to_your_own_queue(
        page, tmp_path, monkeypatch):
    import wsdock.ui.pages.convert as mod

    raw = cvt.dumps([cvt.Step("zip")], "唯一一条")
    page._settings.convert_presets = [raw]
    page._add_paths([_touch(tmp_path, "a.txt")])
    page._steps = [cvt.Step("rename", {"name": "mine"})]
    page._render_steps()
    page._load_preset(0)
    monkeypatch.setattr(mod, "_ask", lambda *a, **k: True)

    page._forget_preset(raw)
    assert page._presets() == []
    assert page._preset_index is None
    # 回到自己那条队列，而不是把被删掉的预设留在原地
    assert [step.type for step in page._steps] == ["rename"]


def test_editing_a_loaded_preset_turns_it_into_your_own_queue(page, tmp_path):
    page._settings.convert_presets = [cvt.dumps([cvt.Step("zip")], "归档")]
    page._add_paths([_touch(tmp_path, "a.txt")])
    page._steps = [cvt.Step("rename", {"name": "mine"})]
    page._render_steps()
    page._load_preset(0)

    page._drop_preset_mark()                     # 相当于改了参数
    assert page._preset_index is None
    assert page._preset_action.text() == "存为预设"
    page._back_to_custom()                       # 已经在自己这页了：什么都不做
    assert [step.type for step in page._steps] == ["zip"]


def test_the_tour_card_widens_so_english_buttons_are_not_squeezed(page):
    """英文的三颗按钮比中文宽，卡片要跟着长，不能把字压到按钮外面。

    以前卡片写死 360：“Don't show again” 需要 210px，布局只给 66px，
    字被切掉，看着就是「按钮叠在一起」。
    """
    from PySide6.QtWidgets import QApplication

    from wsdock import i18n

    page.resize(980, 760)
    # 页面一显示就会自动开教程（首次进入）；这里先把它标记成「看过了」，
    # 免得 processEvents 时先弹出一个中文的，后面再开就变成空操作。
    page._settings.convert_tour_seen = True
    page.show()
    QApplication.processEvents()
    i18n.set_language("en")
    try:
        page._show_tour(force=True)
        coach = page._tour
        assert coach is not None
        # 新建的教程树要自己补翻译，否则英文界面里会冒出中文按钮
        assert coach._prev.text() == "Back"
        assert coach._skip.text() == "Don't show again"
        for _ in range(len(page._tour_steps())):
            for button in (coach._prev, coach._skip, coach._next):
                if button.isVisible():
                    assert button.width() >= button.sizeHint().width()
            coach._go(1)
        # 卡片至少装得下底排。不写死「大于 360」：macOS 的系统字体更窄，
        # 英文在那边 360 就够，只有 Windows 才会撑到 550。
        assert coach._card.width() >= coach._foot.sizeHint().width() + 32
    finally:
        i18n.set_language("zh")
        page._close_tour()


def test_preset_action_rail_fits_the_english_label(app, data):
    """英文的 Save as preset 比「存为预设」长：侧栏要跟着撑开，不能切字。"""
    from wsdock import i18n
    from wsdock.settings import Settings
    from wsdock.ui.pages.convert import ConvertPage

    i18n.set_language("en")
    page = ConvertPage(settings=Settings())
    try:
        page._style_preset_action(False)
        page.show()
        app.processEvents()
        button = page._preset_action
        assert button.text() == "Save as preset"
        # 真正会切字的是「按钮实际宽度 < 文字宽度 + 左右 padding」，
        # 所以按字宽判，而不是只看栏宽。
        need = button.fontMetrics().horizontalAdvance(button.text()) + 24
        assert button.width() >= need, (
            "按钮 %dpx 装不下 %dpx 的文字，两端会被裁"
            % (button.width(), need))
    finally:
        page.shutdown()
        i18n.set_language("zh")


def test_ask_name_dialog_is_translated(app, monkeypatch):
    """命名弹窗是点按钮才现造的，必须现场翻译正文与「取消 / 保存」。"""
    from PySide6.QtWidgets import QDialog, QLabel, QPushButton

    from wsdock import i18n
    from wsdock.ui.pages.convert import _ask_name

    seen = {}

    def fake_exec(box):
        seen["title"] = box.windowTitle()
        seen["labels"] = [w.text() for w in box.findChildren(QLabel)]
        seen["buttons"] = [b.text() for b in box.findChildren(QPushButton)]
        return QDialog.DialogCode.Rejected

    i18n.set_language("en")
    monkeypatch.setattr(QDialog, "exec", fake_exec)
    try:
        assert _ask_name(None, "存为预设", "给这条队列起个名字", "预设 1") == ""
    finally:
        i18n.set_language("zh")

    assert seen["title"] == "Save as preset"
    assert "Name this queue" in seen["labels"]
    assert "Save" in seen["buttons"] and "Cancel" in seen["buttons"]


def test_out_row_fits_english_labels(app, data):
    """"输出到 / 更改…" 的英文比中文宽：标签和按钮都不能被压到切字。"""
    from wsdock import i18n
    from wsdock.settings import Settings
    from wsdock.ui.pages.convert import ConvertPage

    i18n.set_language("en")
    page = ConvertPage(settings=Settings())
    page.resize(1160, 760)
    page.show()
    app.processEvents()
    try:
        from PySide6.QtWidgets import QLabel

        labels = [w for w in page.findChildren(QLabel) if w.text() == "Output"]
        assert labels, "英文界面里找不到 Output 标签"
        for out_label in labels:
            assert out_label.width() >= out_label.fontMetrics().horizontalAdvance(
                "Output") + 2, "「输出到」标签被压窄"
        button = page._out_btn
        assert button.text() == "Change…"
        assert button.width() + 2 >= button.sizeHint().width(), (
            "更改按钮 %dpx < sizeHint %dpx" % (button.width(),
                                               button.sizeHint().width()))
    finally:
        page.shutdown()
        i18n.set_language("zh")
