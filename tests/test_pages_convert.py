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
    assert page._step_count.text() == ""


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
    # 没有任何文件时只剩整理类——不预先摆一屏用不上的选项。
    assert empty == {"rename", "move", "copy", "delete"}
    # 打包、判重至少要有两个对象，一个文件时不出现。
    assert not ({"zip", "tar", "dedup"} & one)
    assert {"zip", "tar", "dedup"} <= two


def test_templates_are_filtered_by_the_files_present():
    from wsdock.ui.pages.convert import templates_for

    image_ids = {item.id for item in templates_for({"image": 2}, 2)}
    text_ids = {item.id for item in templates_for({"text": 2}, 2)}
    assert "image-1mb" in image_ids and "image-1mb" not in text_ids
    assert "code-tidy" in text_ids and "code-tidy" not in image_ids
    # 「照片归档」只对图片有意义，别在纯文本文档里冒出来。
    assert "archive-by-date" in image_ids
    assert "archive-by-date" not in text_ids
    # 「所有文件打包」「按类型整理」至少两个文件才有意义。
    assert "bundle" not in {item.id for item in templates_for({"text": 1}, 1)}
    assert "bundle" in {item.id for item in templates_for({"text": 2}, 2)}
    assert "sort-by-ext" not in {item.id for item in templates_for({"text": 1}, 1)}
    # 一个文件都没有时不摆预设。
    assert templates_for({}, 0) == []


# ------------------------------------------------------------------ 步骤
def test_add_step_creates_a_blank_row_first(page, tmp_path):
    from wsdock.ui.pages.convert import _DraftRow

    def drafts():
        return [w for w in page.findChildren(_DraftRow) if not w.isHidden()]

    page._add_paths([_touch(tmp_path, "a.txt")])
    page._begin_step()
    assert len(page._drafts) == 1
    assert len(drafts()) == 1
    assert page._steps == []                 # 还没选，就不该有真的步骤

    page._begin_step()                       # 可以连着放好几个空白步骤
    assert len(page._drafts) == 2
    assert len(drafts()) == 2

    page._cancel_draft()
    assert len(page._drafts) == 1
    assert len(drafts()) == 1


def test_picking_an_operation_fills_the_blank_row(page, tmp_path):
    from wsdock.ui.pages.convert import _DraftRow

    page._add_paths([_touch(tmp_path, "a.txt")])
    page._begin_step()
    page._add_step("rename")

    assert [step.type for step in page._steps] == ["rename"]
    assert page._drafts == []
    assert [w for w in page.findChildren(_DraftRow) if not w.isHidden()] == []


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


def test_row_buttons_edit_and_remove(page):
    from PySide6.QtWidgets import QPushButton

    from wsdock.ui.pages.convert import _StepRow

    page._steps = [cvt.Step("rename", {"prefix": "a"})]
    page._render_steps()
    row = next(r for r in page.findChildren(_StepRow) if r.index == 0)
    buttons = {b.text(): b for b in row.findChildren(QPushButton)}

    seen = []
    page._edit_step = lambda index: seen.append(index)
    buttons["编辑"].click()
    assert seen == [0]

    buttons["×"].click()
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


def test_step_row_shows_the_note(page):
    from wsdock.ui.pages.convert import _StepRow
    from wsdock.ui.widgets import ElidedLabel

    page._steps = [cvt.Step("move", {"strategy": "date"})]
    page._render_steps()
    row = next(r for r in page.findChildren(_StepRow) if r.index == 0)
    notes = [label.text() for label in row.findChildren(ElidedLabel)]
    assert any("<年>" in text for text in notes)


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
    # 跑完回到初始状态：上一次的文件与步骤都不留
    assert page._files == []
    assert page._steps == []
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


def test_add_step_is_blocked_without_files(page, tmp_path):
    page._render_files()
    assert not page._add_step_btn.isEnabled()

    page._add_paths([_touch(tmp_path, "a.png")])
    assert page._add_step_btn.isEnabled()

    page._clear_files()
    assert not page._add_step_btn.isEnabled()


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
    chips = {row.step.type: [lab.text() for lab in row.findChildren(QLabel)
                             if lab.text() == "改"] for row in rows}
    assert chips == {"rename": ["改"], "copy": []}
    # 整句不再逐行重复
    every = [lab.text() for row in rows for lab in row.findChildren(QLabel)]
    assert "改动原文件" not in every
