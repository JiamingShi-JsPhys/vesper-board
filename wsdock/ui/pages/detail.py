"""作业详情：在作业列表里展开，不再另开窗口。

展开后依次是：说明正文、附件 / 课程文件、文件选择与提交、底部动作条。
提交和归档都不再弹确认框——按钮本身就是确认；归档后可在「已归档」里恢复。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QHBoxLayout, QPushButton, QScrollArea, QTextBrowser,
    QVBoxLayout, QWidget,
)

from ...models import Assignment, AssignmentDetail
from ...timefmt import to_local
from .. import theme
from ..kit import _label, _muted, _hline
from ..localize import translate
from ..widgets import DropArea, ElidedLabel


def _size_text(path: Path) -> str:
    try:
        size = path.stat().st_size
    except OSError:
        return ""
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size / 1024 / 1024:.1f} MB"


def _clear(layout) -> None:  # noqa: ANN001
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            break
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.deleteLater()
        elif item.layout() is not None:
            _clear(item.layout())


class _DownloadRow(QFrame):
    """附件/课程文件：文件名 + 大小 + 明确的「下载」胶囊按钮。"""

    def __init__(self, item, on_download, parent=None) -> None:
        super().__init__(parent)
        self.item = item
        self.setObjectName("fileDownload")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "QFrame#fileDownload { background: transparent;"
            " border: none; border-bottom: 1px solid __INK12__; }"
            "QFrame#fileDownload:hover { background: __INK6__; }")
        row = QHBoxLayout(self)
        row.setContentsMargins(2, 6, 2, 6)
        row.setSpacing(10)
        name = ElidedLabel(item.name, theme.font(9), theme.TEXT)
        name.setToolTip(str(item.name))
        row.addWidget(name, 1)
        if item.size_text:
            row.addWidget(_muted(item.size_text, 7.5))
        btn = QPushButton("下载")
        btn.setFont(theme.font(8))
        btn.setFixedHeight(24)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setStyleSheet(
            "QPushButton { color: __ACCENT__; background: %s;"
            " border: 1px solid %s; border-radius: 12px; padding: 0 12px; }"
            "QPushButton:hover { background: %s; }"
            % (theme.accent_rgba(0.10), theme.accent_rgba(0.28),
               theme.accent_rgba(0.22)))
        btn.clicked.connect(lambda _checked=False, it=item: on_download(it))
        row.addWidget(btn)


class _FileRow(QFrame):
    """已选文件：文件名 + 大小 + 删除。"""

    remove_requested = Signal(object)

    def __init__(self, path: Path, parent=None) -> None:
        super().__init__(parent)
        self.path = Path(path)
        self.setObjectName("fileRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(38)
        self.setStyleSheet(
            "QFrame#fileRow { background: __INK8__; border: 1px solid __INK14__;"
            " border-radius: 8px; }")
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 4, 6, 4)
        row.setSpacing(8)

        name = ElidedLabel(self.path.name, theme.font(8.5), theme.TEXT)
        name.setToolTip(str(self.path))
        row.addWidget(name, 1)
        size = _muted(_size_text(self.path), 7.5)
        row.addWidget(size)

        remove = QPushButton("×")
        remove.setFixedSize(22, 22)
        remove.setCursor(Qt.CursorShape.PointingHandCursor)
        remove.setToolTip("移除这个文件")
        remove.setStyleSheet(
            "QPushButton { color: __TEXT__; background: transparent; border: none;"
            " font-size: 15px; }"
            "QPushButton:hover { background: __INK26__; border-radius: 11px; }")
        remove.clicked.connect(lambda: self.remove_requested.emit(self))
        row.addWidget(remove)


class DetailPanel(DropArea):
    """作业列表里的一块展开区；不是独立窗口。"""

    open_url = Signal(str)
    submit_requested = Signal(object, object)      # (assignment, [路径])
    download_requested = Signal(object)            # Attachment
    archive_requested = Signal(object)             # Assignment
    collapse_requested = Signal()
    files_changed = Signal(int)

    def __init__(self, assignment: Assignment, detail: AssignmentDetail | None = None,
                 parent=None) -> None:
        super().__init__(parent)
        # 详情接口里的 assignment 可能带着比列表更新的 unlock_at；重渲染时
        # 不能因为列表快照旧就把它丢掉。
        self.assignment = detail.assignment if detail is not None else assignment
        self.detail = detail
        self._files: list[str] = []
        self._file_rows: list[_FileRow] = []
        self._busy = False
        self._submitted = assignment.is_submitted

        self.setObjectName("detailPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "QWidget#detailPanel { background: %s; border: 1px solid %s;"
            " border-radius: 18px; }" % (theme.card_bg(), theme.card_border()))
        self.files_dropped.connect(self.add_files)
        self.setAcceptDrops(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(9)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.title_label = _label(assignment.title, 11, weight=QFont.Weight.DemiBold)
        self.title_label.setWordWrap(True)
        head.addWidget(self.title_label, 1)
        self.collapse_btn = QPushButton("收起")
        self.collapse_btn.setFont(theme.font(8))
        self.collapse_btn.setFixedHeight(26)
        self.collapse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.collapse_btn.setToolTip("收起详情")
        self.collapse_btn.setStyleSheet(
            "QPushButton { color: __TEXT__; background: __INK10__;"
            " border: 1px solid __INK18__; border-radius: 13px; padding: 0 12px; }"
            "QPushButton:hover { background: __INK20__; }")
        self.collapse_btn.clicked.connect(self.collapse_requested.emit)
        head.addWidget(self.collapse_btn)
        root.addLayout(head)

        self.meta_label = _muted(self._meta_text(), 8.5)
        self.meta_label.setWordWrap(True)
        root.addWidget(self.meta_label)
        # Canvas 的「Available from」(unlock_at) 单独一行：它可以晚于截止时间，
        # 塞进上面那行会把「课程 · 截止 …」挤成一长串。
        self.available_label = _muted("", 8.5)
        self.available_label.setWordWrap(True)
        self.available_label.setVisible(False)
        root.addWidget(self.available_label)
        # Canvas 的 lock_at（「Available until」）常常比 due 晚几天，这才是
        # 学生真正能交作业的最后时刻；与截止时间相同的时候不重复显示。
        self.until_label = _muted("", 8.5)
        self.until_label.setWordWrap(True)
        self.until_label.setVisible(False)
        root.addWidget(self.until_label)
        self._refresh_meta()
        root.addWidget(_hline())

        # 正文/文件/选文件区单独滚动，底部操作条固定在面板底部。
        self.body_scroll = QScrollArea()
        self.body_scroll.setWidgetResizable(True)
        self.body_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.body_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body_scroll.setStyleSheet(theme.SCROLL_QSS)
        self.body_scroll.viewport().setStyleSheet("background: transparent;")
        self.body_widget = QWidget()
        self.body_widget.setStyleSheet("background: transparent;")
        self.content = QVBoxLayout(self.body_widget)
        self.content.setContentsMargins(0, 0, 6, 0)
        self.content.setSpacing(8)
        self.body_scroll.setWidget(self.body_widget)
        root.addWidget(self.body_scroll, 1)

        root.addWidget(_hline())
        self.footer = QHBoxLayout()
        self.footer.setSpacing(8)
        root.addLayout(self.footer)
        self._render()

    # ------------------------------------------------------------- 内容
    def _meta_text(self) -> str:
        bits = [self.assignment.course_name]
        due = to_local(self.assignment.due_at)
        if due:
            bits.append("截止 %s" % due.strftime("%m-%d %H:%M"))
        else:
            bits.append("无截止时间")
        return " · ".join(x for x in bits if x)

    def _refresh_meta(self) -> None:
        self.meta_label.setText(self._meta_text())
        available = to_local(self.assignment.available_at)
        self.available_label.setText(
            "开放 %s" % available.strftime("%m-%d %H:%M")
            if available is not None else "")
        self.available_label.setVisible(available is not None)

        due = to_local(self.assignment.due_at)
        until = to_local(self.assignment.available_until)
        # 与截止时间是同一刻（Canvas 常把两者设成一样）就不再多写一行。
        # 只把「晚不到一分钟」视为重复：until 比 due 早时要照常显示，
        # 那才是真正更严格的关闭时间。
        redundant = (
            due is not None and until is not None
            and 0 <= (until - due).total_seconds() < 60)
        self.until_label.setText(
            "可提交至 %s" % until.strftime("%m-%d %H:%M")
            if until is not None and not redundant else "")
        self.until_label.setVisible(until is not None and not redundant)

    def set_detail(self, detail: AssignmentDetail) -> None:
        self.detail = detail
        self.assignment = detail.assignment
        self.title_label.setText(detail.assignment.title)
        self._refresh_meta()
        self._files.clear()
        self._file_rows.clear()
        self._render()

    def set_loading(self, assignment: Assignment) -> None:
        self.assignment = assignment
        self.detail = None
        self.title_label.setText(assignment.title)
        self._refresh_meta()
        self._render()

    def _render(self) -> None:
        _clear(self.content)
        _clear(self.footer)
        self._body = None
        self.add_file_btn = None
        self.submit_btn = None
        self.archive_btn = None
        self.status = None
        self.files_box = None

        if self.detail is None:
            loading = _muted("正在加载详情…", 8.5)
            loading.setContentsMargins(0, 6, 0, 6)
            self.content.addWidget(loading)
            self.content.addStretch(1)
            self._build_actions()
            self._refresh_submit()
            return

        detail = self.detail
        body = QTextBrowser()
        body.setOpenExternalLinks(False)
        body.setOpenLinks(False)
        body.setPlainText(detail.description.strip() or "老师没有写说明。")
        body.setStyleSheet(
            "QTextBrowser { background: transparent; border: none; color: %s; }"
            % theme.TEXT_SOFT.name())
        body.setFont(theme.font(9))
        body.setMinimumHeight(80)
        body.setMaximumHeight(190)
        self._body = body
        self.content.addWidget(body)
        QTimer.singleShot(0, lambda b=body: self._fit_body(b))

        seen_files: set[tuple[str, str]] = set()
        for title, items in (("附件", detail.attachments), ("课程文件", detail.course_files)):
            unique = []
            for item in items or []:
                key = (str(item.name or ""), str(item.url or ""))
                if key in seen_files:
                    continue
                seen_files.add(key)
                unique.append(item)
            if unique:
                self._file_section(title, unique)

        if detail.error:
            err = _muted(detail.error, 8)
            err.setWordWrap(True)
            self.content.addWidget(err)

        if self.assignment.can_upload:
            self._build_submit()
        else:
            hint = _muted("这个作业只能在 Canvas 网页里提交。", 8)
            hint.setWordWrap(True)
            self.content.addWidget(hint)

        self.content.addStretch(1)
        self._build_actions()
        self._refresh_submit()

    def _file_row(self, item) -> _DownloadRow:
        return _DownloadRow(item, self.download_requested.emit)

    def _file_section(self, title: str, items: list) -> None:
        """默认只露 3 个文件，其余折叠；同一文件在附件/课程文件里只出现一次。"""
        self.content.addWidget(_label(title, 8.5, weight=QFont.Weight.DemiBold))
        box = QWidget()
        box.setStyleSheet("background: transparent;")
        rows = QVBoxLayout(box)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(0)
        for item in items[:3]:
            rows.addWidget(self._file_row(item))
        self.content.addWidget(box)
        rest = items[3:]
        if not rest:
            return
        more = QPushButton("还有 %d 个文件 · 展开" % len(rest))
        more.setFont(theme.font(7.5))
        more.setFixedHeight(26)
        more.setCursor(Qt.CursorShape.PointingHandCursor)
        more.setStyleSheet(
            "QPushButton { color: __MUTED__; background: __INK8__;"
            " border: 1px dashed __INK18__; border-radius: 8px; padding: 0 10px; }"
            "QPushButton:hover { color: __TEXT__; background: __INK14__; }")
        self.content.addWidget(more, 0, Qt.AlignmentFlag.AlignLeft)

        def expand(_checked=False, button=more, layout=rows, pending=list(rest)):
            for item in pending:
                layout.addWidget(self._file_row(item))
            button.hide()
            button.deleteLater()

        more.clicked.connect(expand)

    def _build_submit(self) -> None:
        self.content.addWidget(_label("提交文件", 8.5, weight=QFont.Weight.DemiBold))

        self.files_box = QVBoxLayout()
        self.files_box.setContentsMargins(0, 0, 0, 0)
        self.files_box.setSpacing(5)
        self.content.addLayout(self.files_box)
        for path in self._files:
            self._add_file_row(Path(path))

        row = QHBoxLayout()
        row.setSpacing(8)
        self.add_file_btn = QPushButton("添加文件")
        self.add_file_btn.setFont(theme.font(8))
        self.add_file_btn.setFixedHeight(30)
        self.add_file_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_file_btn.setStyleSheet(
            "QPushButton { color: __ACCENT__; background: transparent;"
            " border: 1px dashed __INK30__; border-radius: 8px; padding: 0 14px; }"
            "QPushButton:hover { background: %s; border-color: %s; }"
            % (theme.accent_rgba(24 / 255), theme.accent_rgba(120 / 255)))
        self.add_file_btn.clicked.connect(self._pick_files)
        row.addWidget(self.add_file_btn)
        hint = _muted("也可以把文件拖进来。提交会覆盖旧提交。", 7.5)
        hint.setWordWrap(True)
        row.addWidget(hint, 1)
        self.content.addLayout(row)

        self.status = _muted("", 8)
        self.status.setWordWrap(True)
        self.content.addWidget(self.status)

    def _build_actions(self) -> None:
        actions = self.footer
        self.archive_btn = self._pill("归档", self._on_archive)
        self.archive_btn.setToolTip("归档后可随时恢复")
        actions.addWidget(self.archive_btn)
        actions.addStretch(1)

        if self.assignment.html_url:
            actions.addWidget(self._pill(
                "在 Canvas 打开",
                lambda: self.open_url.emit(self.assignment.html_url)))

        if self.assignment.can_upload:
            self.submit_btn = QPushButton("提交文件")
            self.submit_btn.setFont(theme.font(8.5))
            self.submit_btn.setFixedHeight(30)
            self.submit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.submit_btn.setStyleSheet(
                "QPushButton { color: white; background: %s;" % theme.ACCENT.name() +
                " border: none; border-radius: 15px; padding: 0 18px; }"
                "QPushButton:hover { background: %s; }" % theme.accent_hover() +
                "QPushButton:disabled { background: __INK18__; color: __TEXT__; }")
            self.submit_btn.clicked.connect(self._on_submit)
            actions.addWidget(self.submit_btn)

    def _pill(self, text: str, slot) -> QPushButton:
        btn = QPushButton(text)
        btn.setFont(theme.font(8.5))
        btn.setFixedHeight(30)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setStyleSheet(
            "QPushButton { color: __TEXT__; background: __INK10__;"
            " border: 1px solid __INK18__; border-radius: 15px; padding: 0 14px; }"
            "QPushButton:hover { background: __INK20__; }")
        btn.clicked.connect(slot)
        return btn

    def _fit_body(self, body) -> None:
        """说明区按内容高度收缩；长说明仍限制在 190 px 内自己滚动。"""
        if body is None:
            return
        width = max(240, body.viewport().width() - 4)
        body.document().setTextWidth(width)
        height = body.document().size().height() + 14
        body.setFixedHeight(int(min(190, max(80, height))))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit_body(getattr(self, "_body", None))

    # ------------------------------------------------------------- 文件
    def _add_file_row(self, path: Path) -> None:
        if self.files_box is None:
            return
        row = _FileRow(path, self)
        row.remove_requested.connect(self._remove_file)
        self.files_box.addWidget(row)
        self._file_rows.append(row)

    def add_files(self, paths) -> None:
        """拖拽或「添加文件」都走这里；测试也直接调它。"""
        added = 0
        for raw in paths:
            try:
                path = Path(raw)
            except TypeError:
                continue
            if not path.is_file():
                continue
            key = str(path.resolve())
            if key in self._files:
                continue
            self._files.append(key)
            self._add_file_row(Path(key))
            added += 1
        if added:
            self._refresh_submit()
            self.files_changed.emit(len(self._files))

    def selected_files(self) -> list[str]:
        return list(self._files)

    def _remove_file(self, row: _FileRow) -> None:
        key = str(row.path)
        if key in self._files:
            self._files.remove(key)
        if row in self._file_rows:
            self._file_rows.remove(row)
        row.hide()
        row.deleteLater()
        self._refresh_submit()
        self.files_changed.emit(len(self._files))

    def _pick_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "选择要提交的文件")
        if files:
            self.add_files(files)

    def _refresh_submit(self) -> None:
        if self.submit_btn is None:
            return
        count = len(self._files)
        self.submit_btn.setEnabled(count > 0 and not self._busy)
        # 这个按钮的文案随文件数动态重设，扫描追不上：这里直接按当前
        # 语言翻（「重新提交（2 个）」这类拼串也走模式表）。
        if self._submitted:
            self.submit_btn.setText(translate("重新提交")
                                    + ("（%d 个）" % count if count else ""))
        elif count:
            self.submit_btn.setText(translate("提交 %d 个文件") % count)
        else:
            self.submit_btn.setText(translate("提交文件"))

    # ------------------------------------------------------------- 动作
    def _on_submit(self) -> None:
        if not self._files or self.submit_btn is None:
            return
        self.submit_requested.emit(self.assignment, list(self._files))

    def _on_archive(self) -> None:
        # 不弹确认：归档可在「已归档」里一键恢复
        self.archive_requested.emit(self.assignment)

    # ------------------------------------------------------------- 状态
    def set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        if self.add_file_btn is not None:
            self.add_file_btn.setEnabled(not busy)
        for row in self._file_rows:
            row.setEnabled(not busy)
        self._refresh_submit()
        if busy:
            self.set_result("正在上传…", None)

    def set_result(self, text: str, ok: bool | None = None) -> None:
        if self.status is None:
            return
        color = theme.TEXT_MUTED
        if ok is True:
            color = theme.OK
            self._submitted = True
        elif ok is False:
            color = theme.DANGER
        self.status.setStyleSheet("background: transparent; color: %s;" % color.name())
        self.status.setText(text)
        self._refresh_submit()
