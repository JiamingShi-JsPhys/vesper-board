"""转换页 v7 的逻辑层：模式设置、历史批次、命名规则与文件夹扫描。

刻意不实例化 ConvertPage：这些用例全部是纯计算，跑起来不碰 QApplication，
页面组装本身的回归由 tests/test_pages_convert.py 兜住。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from wsdock import paths, vault
from wsdock.convert import history


# ---------------------------------------------------------------- 设置
@pytest.fixture()
def data(tmp_path, monkeypatch):
    # 历史和设置都指向 tmp：转换页会顺手写这两个文件，不能漏到真实数据目录。
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "settings_file", lambda: tmp_path / "settings.json")
    vault.reset_cache()
    yield tmp_path
    vault.reset_cache()


def test_settings_convert_modes_roundtrip(data):
    from wsdock.settings import Settings

    settings = Settings()
    settings.convert_modes = {
        "doc": {"dir": "D:/out", "target": "jpg", "quality": 85,
                "rename": "suffix", "suffix": "_converted",
                "img": {"max_bytes": None}, "txt": {}},
        "text": {"target": "pdf"},
        "tex": {"target": "png"},
    }
    settings.save()

    loaded = Settings.load()
    assert loaded.convert_modes["doc"]["dir"] == "D:/out"
    assert loaded.convert_modes["doc"]["target"] == "jpg"
    assert loaded.convert_modes["tex"]["target"] == "png"


def test_settings_convert_modes_rejects_broken_types(data):
    from wsdock import vault as vault_mod
    from wsdock.settings import Settings

    # settings.json 同账户可写，怪类型必须回默认而不是把 UI 炸掉。
    monkey_payload = {"convert_modes": "不是字典"}
    vault_mod.reset_cache()
    import unittest.mock as mock

    with mock.patch.object(vault_mod, "read_json", lambda *a, **kw: monkey_payload):
        settings = Settings.load()
    assert settings.convert_modes == {}


# ---------------------------------------------------------------- 历史
def test_history_add_groups_by_batch(data):
    from pathlib import Path as _P

    # _commit_history 传来的 source 是 Path：_clean 必须收敛成 str，
    # 否则每条记录被静默丢弃、历史永远为 0（v7 真实事故）
    history.add(_P("/tmp/p.docx"), "pdf", batch_id="pathsrc")
    assert history.load()[0]["name"] == "p.docx"

    history.add("/tmp/a.docx", "pdf", batch_id="batch001", mode="文档")
    history.add("/tmp/b.docx", "pdf", batch_id="batch001", mode="文档")
    history.add("/tmp/c.txt", "docx")           # 不带批次：自成一批
    records = history.load()                     # 新的在前：c.txt 排最前
    assert records[0]["name"] == "c.txt"
    assert [r["batch_id"] for r in records[1:4]] == ["batch001", "batch001",
                                                     "pathsrc"]
    assert records[1]["mode"] == "文档"
    # 旧记录（手写的、没有批次字段）读进来也要有键，UI 分组不炸
    import json
    raw = json.loads(history.history_file().read_text(encoding="utf-8"))
    raw.append({"source": "/tmp/legacy.txt", "target": "pdf"})
    history.history_file().write_text(
        json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    for record in history.load():
        assert "batch_id" in record and "mode" in record


def test_history_remove_batch_keeps_others_and_files(data, tmp_path):
    out = tmp_path / "out" / "a.pdf"
    out.parent.mkdir()
    out.write_bytes(b"%PDF")
    history.add(tmp_path / "a.docx", "pdf", outputs=[str(out)],
                batch_id="batch001")
    history.add(tmp_path / "b.docx", "pdf", batch_id="batch002")
    history.add(tmp_path / "c.docx", "pdf", batch_id="batch002")

    removed = history.remove_batch("batch002")
    assert removed == 2
    remaining = history.load()
    assert [r["name"] for r in remaining] == ["a.docx"]
    assert out.is_file(), "remove_batch 只删记录，不删输出文件"
    assert history.remove_batch("不存在") == 0


def test_history_export_rows(data):
    history.add("/tmp/报告.docx", "pdf", outputs=["/tmp/o/报告.pdf", "/tmp/o/报告_2.pdf"],
                state="failed", error="坏文件", engine="内置引擎",
                batch_id="batch001", mode="文档·图片")
    rows = history.export_rows(history.load())
    assert rows[0] == ["时间", "批次", "模式", "源文件", "目标", "状态",
                       "引擎", "输出", "错误"]
    row = rows[1]
    assert row[1] == "batch001"
    assert row[2] == "文档·图片"
    assert row[5] == "失败"
    assert row[7] == "/tmp/o/报告.pdf ; /tmp/o/报告_2.pdf"
    assert row[8] == "坏文件"


# ---------------------------------------------------------------- 模式表
def test_mode_target_tables():
    from wsdock.ui.pages.convert import _target_ids

    doc = _target_ids("doc")
    assert doc[:4] == ["pdf", "png", "jpg", "webp"]
    assert {"md", "txt", "docx", "xlsx"} <= set(doc)
    assert "ico" in doc
    # 处理模式不换格式：下拉只有一个「保持原格式」占位，真实目标按文件后缀
    # 在建任务时解析（_effective_target）
    assert _target_ids("proc") == ["same"]
    assert set(_target_ids("tex")) == {"pdf", "png", "jpg"}
    for mode in ("doc", "proc", "tex"):
        # 目标表里不该有重复项：下拉里同一个格式出现两次没法解释
        assert len(_target_ids(mode)) == len(set(_target_ids(mode)))


def test_effective_target_per_mode(tmp_path):
    from wsdock.ui.pages.convert import _effective_target

    png = tmp_path / "a.png"
    txt = tmp_path / "b.md"
    # 转换模式：整批共用下拉里选的目标
    assert _effective_target(png, "doc", "jpg") == "jpg"
    # 处理模式：目标是文件自己的后缀（"same" 只是下拉占位）
    assert _effective_target(png, "proc", "same") == "png"
    assert _effective_target(txt, "proc", "same") == "md"
    assert _effective_target(txt, "tex", "pdf") == "pdf"


def test_mode_sources_drive_folder_scan(tmp_path):
    from wsdock.ui.pages.convert import iter_supported

    (tmp_path / "a.png").write_bytes(b"x")
    (tmp_path / "b.txt").write_text("x", encoding="utf-8")
    (tmp_path / "c.mp3").write_bytes(b"x")
    nested = tmp_path / "node_modules" / "pkg"
    nested.mkdir(parents=True)
    (nested / "d.png").write_bytes(b"x")
    hidden = tmp_path / ".git"
    hidden.mkdir()
    (hidden / "e.png").write_bytes(b"x")

    files, skipped, overflow = iter_supported([tmp_path], "doc")
    names = [p.name for p in files]
    assert names == ["a.png", "b.txt"]        # mp3 不支持；依赖/隐藏目录整个跳过
    assert skipped == 1 and overflow == 0

    files, _skipped, _overflow = iter_supported([tmp_path], "tex")
    assert files == []                        # tex 模式只收 .tex

    files, skipped, _overflow = iter_supported([tmp_path], "proc")
    assert sorted(p.name for p in files) == ["a.png", "b.txt"]
    assert skipped == 1                       # mp3 不属于处理模式


def test_iter_supported_caps_at_limit(tmp_path):
    from wsdock.ui.pages.convert import MAX_QUEUE, iter_supported

    for index in range(MAX_QUEUE + 10):
        (tmp_path / ("%03d.png" % index)).write_bytes(b"x")
    files, _skipped, overflow = iter_supported([tmp_path], "doc")
    assert len(files) == MAX_QUEUE
    assert overflow >= 1


# ---------------------------------------------------------------- 命名规则
def test_plan_names_keep_suffix_index(tmp_path):
    from wsdock.ui.pages.convert import plan_names

    files = [tmp_path / "课表截图.png", tmp_path / "笔记.md"]
    keep = plan_names(files, rule="keep", suffix="", target="jpg")
    assert [name for _src, name in keep] == ["课表截图.jpg", "笔记.jpg"]

    suffixed = plan_names(files, rule="suffix", suffix="_converted", target="jpg")
    assert suffixed[0][1] == "课表截图_converted.jpg"

    indexed = plan_names(files, rule="index", suffix="", target="jpg")
    assert [name for _src, name in indexed] == ["课表截图_1.jpg", "笔记_2.jpg"]

    # 后缀规则给了空后缀时退回原名，不该出现 "课表截图.jpg.jpg" 这种东西
    empty = plan_names(files, rule="suffix", suffix="", target="jpg")
    assert empty[0][1] == "课表截图.jpg"


def test_plan_names_resolves_conflicts_with_one(tmp_path):
    from wsdock.ui.pages.convert import plan_names

    # 两个不同的源（a.png / a.PNG）按原名转 jpg 会撞名：后者自动 (1)
    files = [tmp_path / "a.png", tmp_path / "a.PNG"]
    plan = plan_names(files, rule="keep", suffix="", target="jpg")
    assert [name for _src, name in plan] == ["a.jpg", "a (1).jpg"]

    three = plan_names(files + [tmp_path / "a.bmp"], rule="keep",
                       suffix="", target="jpg")
    assert three[2][1] == "a (2).jpg"


def test_plan_names_accepts_per_file_target(tmp_path):
    from wsdock.ui.pages.convert import plan_names

    # 处理模式：目标跟各文件后缀走（callable），批内照旧去重
    files = [tmp_path / "a.png", tmp_path / "b.md", tmp_path / "a.txt"]
    plan = plan_names(files, rule="suffix", suffix="_processed",
                      target=lambda p: p.suffix.lower().lstrip("."))
    assert [name for _src, name in plan] == ["a_processed.png",
                                             "b_processed.md",
                                             "a_processed.txt"]


# ---------------------------------------------------------------- 选项
def test_option_builders_and_summaries():
    from wsdock.convert.options import ImageOptions, TextOptions
    from wsdock.ui.pages.convert import (build_image_options, build_text_options,
                                         mode_img_summary, mode_txt_summary)

    img = build_image_options({"max_bytes": 1024 * 1024, "rotate": 90,
                               "flip": "none", "filter": "none",
                               "brightness": 100, "contrast": 100,
                               "watermark": ""}, quality=85)
    assert isinstance(img, ImageOptions)
    assert img.max_bytes == 1024 * 1024 and img.rotate == 90 and img.quality == 85
    assert img.is_active()

    plain = build_image_options({}, quality=85)
    assert not plain.is_active()          # 只设质量不算「处理」：契约要求传 None

    txt = build_text_options({"find": "x", "replace": "y", "eol": "lf"})
    assert isinstance(txt, TextOptions)
    assert txt.is_active()
    assert txt.apply("x\nx\r\n") == "y\ny\n"

    assert mode_img_summary({"max_bytes": 1024 * 1024, "rotate": 0, "flip": "none",
                             "filter": "none", "brightness": 100, "contrast": 100,
                             "watermark": ""}) == \
        "压缩 ≤1.0 MB · 水印关 · 仅对图片文件生效"
    assert mode_txt_summary({"find": "x", "strip_trailing": True}, hits=3) == \
        "替换 3 处 · 去行尾空白开"
    assert mode_txt_summary({}, hits=None) == "不处理"


def test_count_hits_reads_small_text_files(tmp_path):
    from wsdock.ui.pages.convert import count_hits

    small = tmp_path / "a.txt"
    small.write_text("x甲x甲x", encoding="utf-8")
    assert count_hits([small], {"find": "甲"}) == 2
    assert count_hits([small], {"find": "x\\d", "regex": True}) == 0
    assert count_hits([small], {"find": "(", "regex": True}) is None  # 非法正则
    assert count_hits([small], {"find": ""}) is None       # 没有查找词

    big = tmp_path / "big.txt"
    big.write_text("甲" * (3 * 1024 * 1024), encoding="utf-8")
    assert count_hits([big], {"find": "甲"}) is None       # 超 2MB 不读
