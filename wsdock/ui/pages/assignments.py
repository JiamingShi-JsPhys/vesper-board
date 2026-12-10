"""作业页：左侧分组列表，右侧详情面板。

主从布局（master-detail）替代整页内联展开：列表始终可见，详情在右栏，
底部操作条固定。这样不会出现「一条作业把整页撑长、另一块又空着」的问题。
"""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QScrollArea, QSplitter, QVBoxLayout, QWidget,
)

from ...agenda import local_due
from ...models import Assignment, AssignmentDetail, Snapshot
from .. import theme
from ..kit import CardRow, Page, _drop_layout, _hline, _label, _muted
from ..localize import localize_widget
from ..widgets import EmptyState, due_text, due_tone
from .detail import DetailPanel

GROUPS = ("今天", "明天", "7 天内", "更晚", "已交")


def group_of(assignment: Assignment, now: datetime | None = None) -> str:
    """一条作业属于哪一组。

    逾期还没交的也归「今天」：它是最该先处理的一类，`due_text` 会写明
    「已逾期 N 天」，不会误导成今天才到期。没有截止时间的归「更晚」。
    """
    now = now or datetime.now()
    if assignment.is_submitted:
        return "已交"
    due = local_due(assignment)
    if due is None:
        return "更晚"
    days = (due.date() - now.date()).days
    if days <= 0:                    # 今天到期或已逾期
        return "今天"
    if days == 1:
        return "明天"
    if days < 7:                     # 后天到第六天
        return "7 天内"
    return "更晚"


def group_items(items: list[Assignment],
                now: datetime | None = None) -> list[tuple[str, list[Assignment]]]:
    """按 `GROUPS` 的顺序分组，空组不返回；组内按截止时间升序、无截止排最后。"""
    now = now or datetime.now()
    buckets: dict[str, list[Assignment]] = {name: [] for name in GROUPS}
    for item in items:
        buckets[group_of(item, now)].append(item)
    for bucket in buckets.values():
        bucket.sort(key=lambda a: (local_due(a) is None, local_due(a) or now))
    return [(name, buckets[name]) for name in GROUPS if buckets[name]]


class AssignmentsPage(Page):
    """作业页：左栏列表、右栏详情；详情底部固定操作条。"""

    detail_requested = Signal(object)              # Assignment
    submit_requested = Signal(object, object)      # (Assignment, [路径])
    download_requested = Signal(object)            # Attachment
    archive_requested = Signal(object)             # Assignment
    open_url = Signal(str)
    restore_requested = Signal(object)             # 从「已归档」里恢复

    def __init__(self, parent=None) -> None:
        super().__init__("作业", "", parent)
        # 页面本身不再整体滚动：左右两栏各管各的滚动。
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.rows: list[tuple[Assignment, CardRow]] = []
        self.groups: list[tuple[str, list[Assignment]]] = []
        self._archived: list[Assignment] = []
        self._card_by_id: dict[int, CardRow] = {}
        self._selected_id: int | None = None
        self._detail_cache: dict[int, AssignmentDetail] = {}
        self._notice_cache: dict[int, tuple[str, bool | None]] = {}
        self._files_cache: dict[int, list[str]] = {}
        self.detail_panel: DetailPanel | None = None

        self._build_split()

    @property
    def expanded_id(self) -> int | None:
        """兼容旧测试/调用方：现在等价于右栏当前选中的作业。"""
        return self._selected_id

    @property
    def selected_id(self) -> int | None:
        return self._selected_id

    # ------------------------------------------------------------- 布局
    def _build_split(self) -> None:
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(10)

        self.list_scroll = QScrollArea()
        self.list_scroll.setWidgetResizable(True)
        self.list_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.list_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_scroll.setStyleSheet(theme.SCROLL_QSS)
        self.list_scroll.viewport().setStyleSheet("background: transparent;")
        self.list_content = QWidget()
        self.list_content.setStyleSheet("background: transparent;")
        self.list_body = QVBoxLayout(self.list_content)
        self.list_body.setContentsMargins(0, 0, 8, 8)
        self.list_body.setSpacing(10)
        self.list_scroll.setWidget(self.list_content)
        self.splitter.addWidget(self.list_scroll)

        self.detail_host = QWidget()
        self.detail_host.setStyleSheet("background: transparent;")
        self.detail_body = QVBoxLayout(self.detail_host)
        self.detail_body.setContentsMargins(0, 0, 0, 0)
        self.detail_body.setSpacing(0)
        self.splitter.addWidget(self.detail_host)

        self.splitter.setStretchFactor(0, 5)
        self.splitter.setStretchFactor(1, 6)
        self.splitter.setSizes([420, 540])
        self.body.addWidget(self.splitter, 1)
        self._show_placeholder()

    def _show_placeholder(self) -> None:
        _drop_layout(self.detail_body)
        self.detail_panel = None
        self.detail_body.addWidget(EmptyState("从左边选一条作业", ""))

    # ------------------------------------------------------------- 列表
    def set_archived(self, items: list[Assignment]) -> None:
        self._archived = list(items)

    def apply_snapshot(self, snap: Snapshot) -> None:
        if self.detail_panel is not None:
            self._files_cache[self.detail_panel.assignment.id] = \
                self.detail_panel.selected_files()
        _drop_layout(self.list_body)
        self.rows = []
        self._card_by_id = {}
        now = datetime.now()
        items = [a for a in snap.assignments if a.needs_submission]
        pending = [a for a in items if not a.is_submitted]
        self.groups = group_items(items, now)

        if not self.groups:
            self.subtitle.setText("待交 0 项")
            self.list_body.addWidget(EmptyState("没有待交作业", ""))
            self._render_archived()
            self.list_body.addStretch(1)
        else:
            self.subtitle.setText(self._summary(pending, now))
            for index, (name, bucket) in enumerate(self.groups):
                self._section(name, "%d 项" % len(bucket))
                for assignment in bucket:
                    self._add_card(assignment)
                if index < len(self.groups) - 1:
                    self.list_body.addWidget(_hline())
            self._render_archived()
            self.list_body.addStretch(1)

        if self._selected_id is not None and self._selected_id in self._card_by_id:
            assignment = next(a for a in items if a.id == self._selected_id)
            self._select_card(assignment)
            self._render_selected(assignment)
        else:
            self._selected_id = None
            self._show_placeholder()

    def _section(self, text: str, meta: str = "") -> None:
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(_label(text, 8.5, weight=QFont.Weight.DemiBold))
        if meta:
            row.addWidget(_muted(meta, 8))
        row.addStretch(1)
        self.list_body.addLayout(row)

    def _render_archived(self) -> None:
        if not self._archived:
            return
        self.list_body.addWidget(_hline())
        self._section("已归档", "%d 项 · 点一下恢复" % len(self._archived))
        for assignment in self._archived:
            card = CardRow(assignment.title, assignment.course_name,
                           "恢复", theme.ACCENT, interactive=True, elide=True)
            card.clicked.connect(
                lambda a=assignment: self.restore_requested.emit(a))
            self.list_body.addWidget(card)

    def _add_card(self, assignment: Assignment) -> None:
        submitted = assignment.is_submitted
        note = "已交" if submitted else due_text(assignment.due_at)
        card = CardRow(
            assignment.title,
            assignment.course_name,
            note,
            theme.TEXT_MUTED if submitted else due_tone(assignment.due_at),
            interactive=not submitted,
            chevron=not submitted,
            status_dot=not submitted,
            elide=True,
        )
        if not submitted:
            card.clicked.connect(lambda a=assignment: self._select(a))
        self.rows.append((assignment, card))
        self._card_by_id[assignment.id] = card
        self.list_body.addWidget(card)

    def _select_card(self, assignment: Assignment) -> None:
        for aid, card in self._card_by_id.items():
            card.set_selected(aid == assignment.id)

    # ------------------------------------------------------------- 详情
    def select(self, assignment: Assignment) -> None:
        """外部页面（Today）点作业时，切到这一条并展开右栏。"""
        if assignment.id in self._card_by_id:
            self._select(assignment)

    def _select(self, assignment: Assignment) -> None:
        if self._selected_id == assignment.id:
            return
        self._selected_id = assignment.id
        self._select_card(assignment)
        self._render_selected(assignment)

    def _render_selected(self, assignment: Assignment) -> None:
        if self.detail_panel is not None and self.detail_panel.assignment.id == assignment.id:
            self._files_cache[assignment.id] = self.detail_panel.selected_files()
        keep_files = list(self._files_cache.get(assignment.id, []))
        _drop_layout(self.detail_body)
        detail = self._detail_cache.get(assignment.id)
        panel = DetailPanel(assignment, detail, self.detail_host)
        panel.collapse_requested.connect(self.clear_selection)
        panel.files_changed.connect(
            lambda _n, p=panel, aid=assignment.id:
            self._files_cache.__setitem__(aid, p.selected_files()))
        panel.submit_requested.connect(self.submit_requested.emit)
        panel.download_requested.connect(self.download_requested.emit)
        panel.archive_requested.connect(self._archive_from_panel)
        panel.open_url.connect(self.open_url.emit)
        if keep_files:
            panel.add_files(keep_files)
        notice = self._notice_cache.get(assignment.id)
        if notice is not None:
            panel.set_result(notice[0], notice[1])
        self.detail_body.addWidget(panel)
        self.detail_panel = panel
        # 详情面板是点开才建的，全局扫描不会再来第二遍；英文文案必须
        # 现场补一遍（提交文件/在 Canvas 打开这些曾因此留在中文）。
        localize_widget(panel)
        if detail is None:
            self.detail_requested.emit(assignment)

    def clear_selection(self) -> None:
        self._selected_id = None
        for card in self._card_by_id.values():
            card.set_selected(False)
        self._show_placeholder()

    def collapse_detail(self) -> None:
        """兼容旧调用：收起右栏。"""
        self.clear_selection()

    def show_detail(self, detail: AssignmentDetail) -> None:
        aid = detail.assignment.id
        self._detail_cache[aid] = detail
        if self._selected_id != aid:
            return                       # 期间用户选了别的作业
        self._render_selected(detail.assignment)

    def set_submit_result(self, message: str, ok: bool) -> None:
        if self._selected_id is not None:
            self._notice_cache[self._selected_id] = (message, ok)
        if self.detail_panel is not None:
            self.detail_panel.set_busy(False)
            self.detail_panel.set_result(message, ok)

    def _archive_from_panel(self, assignment: Assignment) -> None:
        self._detail_cache.pop(assignment.id, None)
        self._notice_cache.pop(assignment.id, None)
        self._files_cache.pop(assignment.id, None)
        self.clear_selection()
        self.archive_requested.emit(assignment)

    @staticmethod
    def _summary(pending: list[Assignment], now: datetime) -> str:
        """「待交 N 项 · 最近 M 天」；逾期按 0 天算，全无截止就写「暂无截止」。"""
        if not pending:
            return "待交 0 项"
        soonest: int | None = None
        for assignment in pending:
            due = local_due(assignment)
            if due is None:
                continue
            days = max(0, (due.date() - now.date()).days)
            soonest = days if soonest is None else min(soonest, days)
        if soonest is None:
            return "待交 %d 项 · 暂无截止" % len(pending)
        return "待交 %d 项 · 最近 %d 天" % (len(pending), soonest)
