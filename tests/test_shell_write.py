"""主窗口的写操作接线：提交/下载回调、归档过滤、恢复、结果提示。"""

from __future__ import annotations

import os
from datetime import datetime, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from wsdock.models import Assignment, Snapshot


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def tmp_data(tmp_path, monkeypatch):
    from wsdock import paths
    from wsdock import vault
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "root_dir", lambda: tmp_path)
    vault.reset_cache()
    yield tmp_path
    vault.reset_cache()


def _snapshot() -> Snapshot:
    now = datetime.now()
    items = [
        Assignment(id=1, course_id=1, course_name="线性代数", title="习题集 6",
                   due_at=now + timedelta(days=2), html_url="https://canvas.example/1",
                   submitted=False, graded=False, submission_types=["online_upload"]),
        Assignment(id=2, course_id=2, course_name="写作", title="读书报告",
                   due_at=now + timedelta(days=5), html_url="https://canvas.example/2",
                   submitted=False, graded=False, submission_types=["online_upload"]),
    ]
    return Snapshot(assignments=items, user_name="李同学")


def _shell(**kwargs):
    from wsdock.settings import Settings
    from wsdock.ui import theme
    from wsdock.ui.shell import Shell
    theme.install_qss_hook()
    theme.apply_mode("dark")
    return Shell(settings=Settings.load(), **kwargs)


def test_submit_and_download_callbacks_are_forwarded(app, tmp_data, monkeypatch):
    calls = {}
    shell = _shell(on_submit=lambda a, f: calls.setdefault("submit", (a.id, f)),
                   on_download=lambda att, target:
                   calls.setdefault("download", (att.id, target)))
    snap = _snapshot()
    shell.apply_snapshot(snap)
    assignment = snap.assignments[0]
    shell._request_submit(assignment, ["C:/tmp/a.pdf"])
    assert calls["submit"] == (1, ["C:/tmp/a.pdf"])

    from PySide6.QtWidgets import QFileDialog
    from wsdock.models import Attachment
    chosen = str(tmp_data / "数据.xlsx")
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *args, **kwargs: (chosen, ""))
    shell._request_download(Attachment(id=7, name="数据.xlsx", url="https://x/f"))
    assert calls["download"] == (7, chosen)


def test_download_cancel_does_not_call_back(app, tmp_data, monkeypatch):
    seen = []
    shell = _shell(on_download=lambda att, target: seen.append(att.id))
    shell.apply_snapshot(_snapshot())

    from PySide6.QtWidgets import QFileDialog
    from wsdock.models import Attachment
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *args, **kwargs: ("", ""))
    shell._request_download(Attachment(id=7, name="数据.xlsx", url="https://x/f"))
    assert seen == []


def test_submit_result_touches_toast(app, tmp_data):
    shell = _shell()
    shell.apply_snapshot(_snapshot())
    shell.on_submit_result({"ok": True, "message": "已提交", "assignment": None})
    assert shell._toast is not None
    assert "已提交" in shell._toast.text()


def test_archive_hides_and_restore_brings_back(app, tmp_data):
    from wsdock import archive
    shell = _shell()
    snap = _snapshot()
    shell.apply_snapshot(snap)
    assert len(shell.assignments.groups) >= 1

    shell._archive(snap.assignments[0])
    assert {a.id for a in archive.entries()} == {1}
    # 归档后这条不再出现在「作业」页
    visible = [a.id for _group, items in shell.assignments.groups for a in items]
    assert 1 not in visible
    assert shell.sidebar._items["assign"].badge.text() == "1"

    shell._restore(snap.assignments[0])
    assert archive.entries() == []
    visible = [a.id for _group, items in shell.assignments.groups for a in items]
    assert 1 in visible


def test_convert_plugin_opens_convert_page(app, tmp_data):
    from wsdock.hub import catalog

    shell = _shell()
    # 随包目录里的插件要先装再启用，页面才有东西可渲染
    manifest = next(m for m in catalog.available() if m.id == "vesper.convert")
    catalog.install(manifest)
    shell.registry.set_enabled("vesper.convert", True)
    shell.registry.refresh()

    shell.open_page("plugin:vesper.convert")
    assert shell.stack.currentWidget() is shell.convert
    assert shell.convert._target.count() >= 5
    assert shell.convert._target.currentData()


def test_convert_page_falls_back_when_plugin_is_gone(app, tmp_data):
    """v7 起格式表由页面按模式内置：插件没了/坏了，表格照常可用。"""
    from wsdock.ui.pages.convert import _target_ids

    shell = _shell()
    shell.convert.set_plugin("no.such.plugin")
    for mode in ("doc", "proc", "tex"):
        shell.convert._switch_mode(mode)
        shown = [shell.convert._target.itemData(i)
                 for i in range(shell.convert._target.count())]
        # count 里含分组分隔行；目标 id 必须一个不少，缺省选中第一项
        assert [v for v in shown if v] == _target_ids(mode)
        assert shell.convert._target.currentData() == _target_ids(mode)[0]
    shell.convert._switch_mode("doc")
