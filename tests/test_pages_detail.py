"""作业详情改成面板内展开：不再创建独立窗口，提交/归档不弹确认框。"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QDialog, QLabel, QMessageBox, QTextBrowser

from wsdock.ui.widgets import ElidedLabel
from wsdock.models import Assignment, AssignmentDetail, Attachment


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _assignment(aid: int = 1, submitted: bool = False) -> Assignment:
    return Assignment(
        id=aid, course_id=9, course_name="现代物理实验", title="实验报告 4",
        due_at=datetime.now(), html_url="https://canvas.example/a1",
        submitted=submitted, graded=False, submission_types=["online_upload"])


def _detail(assignment: Assignment | None = None, with_files: bool = True) -> AssignmentDetail:
    assignment = assignment or _assignment()
    return AssignmentDetail(
        assignment=assignment,
        description="写清楚误差来源，附上原始数据。",
        attachments=[Attachment(id=1, name="数据表.xlsx", size=2048,
                                url="https://canvas.example/f1")] if with_files else [],
        course_files=[],
    )


def _texts(widget) -> list[str]:
    values = [label.text() for label in widget.findChildren(QLabel)]
    values += [label.text() for label in widget.findChildren(ElidedLabel)]
    values += [browser.toPlainText() for browser in widget.findChildren(QTextBrowser)]
    return values


def test_detail_panel_is_a_widget_not_a_window(app):
    from wsdock.ui.pages.detail import DetailPanel

    panel = DetailPanel(_assignment(), _detail())
    assert isinstance(panel, DetailPanel)
    assert not isinstance(panel, QDialog)
    panel.deleteLater()


def test_detail_panel_shows_description_and_files(app):
    from wsdock.ui.pages.detail import DetailPanel

    panel = DetailPanel(_assignment(), _detail())
    texts = _texts(panel)
    assert any("写清楚误差来源" in text for text in texts)
    assert any("数据表.xlsx" in text for text in texts)
    panel.deleteLater()


def test_detail_without_files_still_renders(app):
    from wsdock.ui.pages.detail import DetailPanel

    panel = DetailPanel(_assignment(), _detail(with_files=False))
    assert any("老师没有写说明" not in text for text in _texts(panel))
    panel.deleteLater()


def test_detail_shows_available_date(app, monkeypatch):
    """Canvas 的 Available from（unlock_at）要出现在详情里，哪怕晚于截止。"""
    from wsdock.ui.pages.detail import DetailPanel

    # 固定按 UTC+8 显示，避免测试机时区不同导致断言失效；也确保详情走的是
    # to_local，而不是直接对 UTC 时间 strftime。
    def cst(dt):
        if dt is None:
            return None
        return dt.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)

    monkeypatch.setattr("wsdock.ui.pages.detail.to_local", cst)

    assignment = _assignment()
    assignment.due_at = datetime(2026, 12, 15, 15, 59, tzinfo=timezone.utc)
    assignment.available_at = datetime(2026, 12, 20, 0, 30, tzinfo=timezone.utc)
    assignment.available_until = datetime(2026, 12, 26, 15, 59, tzinfo=timezone.utc)
    panel = DetailPanel(assignment, _detail(assignment))

    texts = _texts(panel)
    assert any("开放 12-20 08:30" in text for text in texts)
    assert any("截止 12-15 23:59" in text for text in texts)
    assert any("可提交至 12-26 23:59" in text for text in texts)
    assert not panel.available_label.isHidden()
    assert not panel.until_label.isHidden()
    panel.deleteLater()


def test_detail_hides_until_date_when_it_equals_due(app):
    from wsdock.ui.pages.detail import DetailPanel

    assignment = _assignment()
    assignment.due_at = datetime(2026, 12, 26, 15, 59, tzinfo=timezone.utc)
    assignment.available_until = datetime(2026, 12, 26, 15, 59, tzinfo=timezone.utc)
    panel = DetailPanel(assignment, _detail(assignment))

    assert panel.until_label.isHidden()
    assert not any("可提交至" in text for text in _texts(panel))
    panel.deleteLater()


def test_detail_uses_available_date_from_loaded_detail(app):
    """列表快照没有 unlock_at、详情接口有时，重渲染不能把它丢掉。"""
    from wsdock.ui.pages.detail import DetailPanel

    listed = _assignment()
    loaded = _assignment()
    loaded.available_at = datetime(2026, 12, 21, 9, 0)
    detail = AssignmentDetail(assignment=loaded, description="说明")
    panel = DetailPanel(listed, detail)

    assert not panel.available_label.isHidden()
    assert "12-21 09:00" in panel.available_label.text()
    panel.deleteLater()


def test_detail_hides_available_date_when_missing(app):
    from wsdock.ui.pages.detail import DetailPanel

    panel = DetailPanel(_assignment(), _detail())
    assert panel.available_label.isHidden()
    assert panel.until_label.isHidden()
    assert not any("开放" in text for text in _texts(panel))
    panel.deleteLater()


def test_detail_files_dedupe_and_collapse(app):
    from PySide6.QtWidgets import QPushButton

    from wsdock.ui.pages.detail import DetailPanel, _DownloadRow

    assignment = _assignment()
    attachments = [
        Attachment(id=i, name="a%d.pdf" % i, size=1024, url="u%d" % i)
        for i in range(1, 5)
    ]
    course_files = [
        Attachment(id=10, name="a1.pdf", size=1024, url="u1"),   # 和附件重复
        Attachment(id=11, name="b.pdf", size=1024, url="u9"),
    ]
    detail = AssignmentDetail(assignment=assignment, description="说明",
                              attachments=attachments, course_files=course_files)
    panel = DetailPanel(assignment, detail)

    assert len(panel.findChildren(_DownloadRow)) == 4
    more = [b for b in panel.findChildren(QPushButton) if "还有" in b.text()]
    assert more and "1" in more[0].text()

    more[0].click()
    app.processEvents()
    assert len(panel.findChildren(_DownloadRow)) == 5
    panel.deleteLater()


def test_file_row_has_direct_download_button(app):
    from PySide6.QtWidgets import QPushButton

    from wsdock.ui.pages.detail import DetailPanel

    panel = DetailPanel(_assignment(), _detail())
    seen = []
    panel.download_requested.connect(seen.append)
    button = next(b for b in panel.findChildren(QPushButton) if b.text() == "下载")
    button.click()
    assert seen and seen[0].name == "数据表.xlsx"
    panel.deleteLater()


def test_submit_is_inline_and_never_opens_message_box(app, tmp_path, monkeypatch):
    from wsdock.ui.pages.detail import DetailPanel

    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: pytest.fail("提交不应弹 QMessageBox"))
    monkeypatch.setattr(QMessageBox, "information",
                        lambda *a, **k: pytest.fail("提交不应弹 QMessageBox"))

    file_path = tmp_path / "report.pdf"
    file_path.write_bytes(b"%PDF-1.4 test")

    panel = DetailPanel(_assignment(), _detail())
    panel.add_files([str(file_path)])
    assert panel.submit_btn.isEnabled()

    seen: list[tuple] = []
    panel.submit_requested.connect(lambda a, files: seen.append((a, files)))
    panel.submit_btn.click()

    assert len(seen) == 1
    assert seen[0][0].id == 1
    assert seen[0][1] == [str(file_path)]
    panel.deleteLater()


def test_archive_is_immediate_and_never_opens_message_box(app, monkeypatch):
    from wsdock.ui.pages.detail import DetailPanel

    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: pytest.fail("归档不应弹 QMessageBox"))

    panel = DetailPanel(_assignment(), _detail())
    seen: list[Assignment] = []
    panel.archive_requested.connect(seen.append)
    panel.archive_btn.click()

    assert [a.id for a in seen] == [1]
    panel.deleteLater()


def test_collapse_button_emits_collapse(app):
    from wsdock.ui.pages.detail import DetailPanel

    panel = DetailPanel(_assignment(), _detail())
    seen: list[bool] = []
    panel.collapse_requested.connect(lambda: seen.append(True))
    panel.collapse_btn.click()
    assert seen == [True]
    panel.deleteLater()
