"""消息页：通知 / 公告 / 成绩 / 邮件，带「已读」与按渠道筛选。

条目来自一次快照：``snap.notices``（Canvas 归公告，其余归通知）和
``snap.grades``（归成绩）。通知按时间倒序排在最前，成绩排在最后。

已读状态只记 uid、只走 ``vault`` 加密落盘（AAD ``msg:read``），文件里没有标题。
密钥丢了或者文件写不进去时退回内存集合——界面照常能用，不因为存储失败而崩。

页面本身不联网：邮件标签只给一个按钮，由用户自己点开网页版邮箱。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QButtonGroup, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QVBoxLayout, QWidget,
)

from ... import paths, vault
from ...models import CourseGrade, Snapshot
from ..localize import translate
from .. import theme
from ..kit import CardRow, Page, _drop_layout, _hline, _label, _muted
from ..localize import localize_widget
from ..widgets import EmptyState

READ_FILE = "msg_read.json"
READ_AAD = "msg:read"
MAIL_URL = "https://mail.westlake.edu.cn"

TABS = (
    ("all", "全部"),
    ("notice", "通知"),
    ("announce", "公告"),
    ("grade", "成绩"),
    ("mail", "邮件"),
)

# 与 shell.py 的标签实现逐字一致：选中 = ACCENT 文字 + 2px 下划线。
TAB_QSS = (
    "QPushButton { color: __SOFT__; background: transparent;"
    " border: none; border-bottom: 2px solid transparent;"
    " padding: 6px 9px; }"
    "QPushButton:hover { color: __TEXT__; }"
    "QPushButton:checked { color: __ACCENT__;"
    " border-bottom: 2px solid __ACCENT__; }")

PILL_QSS = (
    "QPushButton { color: __TEXT__; background: __INK10__;"
    " border: 1px solid __INK18__; border-radius: 13px; padding: 0 12px; }"
    "QPushButton:hover { background: __INK20__; }")


# ------------------------------------------------------------------ 条目
@dataclass
class _Item:
    uid: str
    kind: str                 # notice / announce / grade
    title: str
    meta: str
    note: str
    url: str
    posted: datetime | None
    body: str = ""
    grades: list = field(default_factory=list)


def _stamp(posted: datetime | None) -> float | None:
    """比较用的时间戳；弃掉溢出/越界的坏时间，而不是让排序崩掉。"""
    if posted is None:
        return None
    try:
        return posted.timestamp()
    except (OSError, OverflowError, ValueError):
        return None


def _when(posted: datetime | None) -> str:
    return posted.strftime("%m-%d %H:%M") if posted else ""


def _score_note(grade: CourseGrade) -> str:
    """右侧那一行：没成绩就直说，别显示成「当前 —」像是没拉到数据。"""
    return "暂无成绩" if grade.current is None else "当前 %.1f" % grade.current


def _build_items(snap: Snapshot) -> list[_Item]:
    notices: list[_Item] = []
    for notice in snap.notices or []:
        kind = "announce" if notice.source == "canvas" else "notice"
        # 这行是列表里的灰字，在控件树之外拼好之后才 setText；英文层扫不到
        # 拼装过程，所以在这里就把频道名翻掉。
        channel = translate("Canvas 公告" if kind == "announce" else "AMS 通知")
        meta = " · ".join(part for part in (channel, notice.course) if part)
        notices.append(_Item(
            uid=str(notice.uid),
            kind=kind,
            title=notice.title or "无标题",
            meta=meta,
            note=_when(notice.posted_at),
            url=notice.url or "",
            posted=notice.posted_at,
            body=notice.body or "",
        ))
    # 时间倒序；没有时间的通知排在有时间的那批之后。
    notices.sort(key=lambda item: (
        _stamp(item.posted) is None,
        -(_stamp(item.posted) or 0.0),
    ))

    items: list[_Item] = []
    seen: set[str] = set()
    for item in notices:
        if item.uid in seen:
            continue
        seen.add(item.uid)
        items.append(item)

    # 成绩没有发布时间，整批排在最后；用课程 id 做稳定的合成 uid。
    for grade in snap.grades or []:
        uid = "grade:%s" % grade.course_id
        if uid in seen:
            continue
        seen.add(uid)
        items.append(_Item(
            uid=uid,
            kind="grade",
            title=grade.name,
            meta="成绩",
            note=_score_note(grade),
            url="",
            posted=None,
            grades=list(grade.items or []),
        ))
    return items


def _add_state_dot(row: CardRow, unread: bool) -> None:
    """在卡片最左侧放 6px 的位置：未读画蓝点，已读留一个透明的同宽占位。

    占位让已读/未读条目的文字起始位置对齐，不会因为少了一个点而左右跳。
    """
    slot = QLabel(row)
    slot.setFixedSize(6, 6)
    slot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
    if unread:
        slot.setObjectName("unreadDot")
        slot.setStyleSheet(
            "background: %s; border-radius: 3px;" % theme.ACCENT.name())
    else:
        slot.setObjectName("readSlot")
        slot.setStyleSheet("background: transparent;")
    row.layout().insertWidget(0, slot, 0, Qt.AlignmentFlag.AlignVCenter)


# ------------------------------------------------------------------ 页面
class MessagesPage(Page):
    open_url = Signal(str)
    unread_changed = Signal(int)

    def __init__(self, parent=None) -> None:
        super().__init__("消息", "", parent)
        self._snapshot: Snapshot | None = None
        self._items: list[_Item] = []
        self._visible: list[_Item] = []
        self._rows: dict[str, CardRow] = {}
        self._tab = "all"
        self._read: set[str] = self._load_read()
        self._expanded_uid: str | None = None
        self.detail_panel = None
        self._mail_button: QPushButton | None = None

        self._mark_all_button = self.add_action("全部标为已读", self._mark_all_read)

        bar = QHBoxLayout()
        bar.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._tabs: dict[str, QPushButton] = {}
        for key, text in TABS:
            btn = QPushButton(text)
            btn.setCheckable(True)
            btn.setFont(theme.font(8.5))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(TAB_QSS)
            btn.setChecked(key == "all")
            btn.clicked.connect(lambda _=False, k=key: self._select(k))
            self._group.addButton(btn)
            bar.addWidget(btn)
            self._tabs[key] = btn
        bar.addStretch(1)
        self.body.addLayout(bar)
        self.body.addWidget(_hline())

        self.feed = QVBoxLayout()
        self.feed.setSpacing(8)
        self.body.addLayout(self.feed)
        self.body.addStretch(1)

        self._render()

    # -------------------------------------------------------------- 已读存储
    def _read_path(self):
        return paths.data_dir() / READ_FILE

    def _load_read(self) -> set[str]:
        try:
            stored = vault.read_json(READ_AAD, self._read_path(), [])
        except Exception:            # 密钥不可用 / 目录读不了：当作全未读
            return set()
        if not isinstance(stored, list):
            return set()
        return {uid for uid in stored if isinstance(uid, str)}

    def _save_read(self) -> None:
        try:
            vault.write_json(READ_AAD, self._read_path(), sorted(self._read))
        except Exception:            # 写不进去就只留内存状态，页面不能因此崩
            pass

    # -------------------------------------------------------------- 对外
    def unread_counts(self) -> dict[str, int]:
        counts = {key: 0 for key, _ in TABS}
        for item in self._items:
            if item.uid in self._read:
                continue
            counts["all"] += 1
            if item.kind in counts:
                counts[item.kind] += 1
        return counts

    def unread_count(self, key: str) -> int:
        return self.unread_counts().get(key, 0)

    def apply_snapshot(self, snap: Snapshot | None) -> None:
        self._snapshot = snap
        self._items = _build_items(snap) if snap is not None else []
        self._render()

    # -------------------------------------------------------------- 交互
    def _select(self, key: str) -> None:
        if key not in self._tabs:
            return
        self._tab = key
        self._expanded_uid = None
        for tab_key, btn in self._tabs.items():
            btn.setChecked(tab_key == key)
        self._render()

    def _activate(self, item: _Item) -> None:
        changed = item.uid not in self._read
        if changed:
            self._read.add(item.uid)
            self._save_read()
        self._expanded_uid = None if self._expanded_uid == item.uid else item.uid
        self._render()

    def _mark_all_read(self) -> None:
        pending = [item.uid for item in self._items if item.uid not in self._read]
        if not pending:
            return
        self._read.update(pending)
        self._save_read()
        self._render()

    def _collapse_detail(self) -> None:
        self._expanded_uid = None
        self._render()

    def _build_detail(self, item: _Item) -> QFrame:
        """消息/成绩的展开区：先给完整内容，再给「在浏览器打开」。"""
        frame = QFrame()
        frame.setObjectName("msgDetail")
        frame.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        frame.setStyleSheet(
            "QFrame#msgDetail { background: %s; border: 1px solid %s;"
            " border-radius: 18px; }" % (theme.card_bg(), theme.card_border()))
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        title = _label(item.title, 10, weight=QFont.Weight.DemiBold)
        title.setWordWrap(True)
        head.addWidget(title, 1)
        close = QPushButton("收起")
        close.setFont(theme.font(8))
        close.setFixedHeight(26)
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.setStyleSheet(PILL_QSS)
        close.clicked.connect(self._collapse_detail)
        head.addWidget(close)
        layout.addLayout(head)

        meta = _muted(item.meta, 8)
        meta.setWordWrap(True)
        layout.addWidget(meta)
        layout.addWidget(_hline())

        if item.kind == "grade":
            if not item.grades:
                layout.addWidget(_muted("这门课还没有分项成绩。", 8.5))
            else:
                # 一门课可能有 20+ 次作业/测验：给分项一个自己的滚动区，
                # 不让它把整页撑得老长。
                scroll = QScrollArea()
                scroll.setWidgetResizable(True)
                scroll.setFrameShape(QFrame.Shape.NoFrame)
                scroll.setStyleSheet(theme.SCROLL_QSS)
                scroll.setMaximumHeight(320)
                holder = QWidget()
                holder.setStyleSheet("background: transparent;")
                box = QVBoxLayout(holder)
                box.setContentsMargins(0, 0, 4, 0)
                box.setSpacing(6)
                for grade in item.grades:
                    row = QHBoxLayout()
                    row.setSpacing(8)
                    row.addWidget(_label(grade.name, 8.5), 1)
                    score = "—" if grade.score is None else ("%g" % grade.score)
                    if grade.points:
                        score += " / %g" % grade.points
                    row.addWidget(_label(score, 8.5, theme.TEXT_SOFT))
                    if grade.graded_at:
                        row.addWidget(_muted(grade.graded_at.strftime("%m-%d"), 7.5))
                    box.addLayout(row)
                box.addStretch(1)
                scroll.setWidget(holder)
                layout.addWidget(scroll)
        else:
            body = QLabel(item.body.strip() or "这条消息没有正文。")
            body.setWordWrap(True)
            body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            body.setFont(theme.font(9))
            body.setStyleSheet(
                "color: %s; background: transparent;" % theme.TEXT_SOFT.name())
            layout.addWidget(body)
            if item.url:
                open_btn = QPushButton("在浏览器打开")
                open_btn.setFont(theme.font(8))
                open_btn.setFixedHeight(26)
                open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                open_btn.setStyleSheet(
                    "QPushButton { color: white; background: %s; border: none;"
                    " border-radius: 13px; padding: 0 14px; }"
                    "QPushButton:hover { background: %s; }"
                    % (theme.ACCENT.name(), theme.accent_hover()))
                open_btn.clicked.connect(
                    lambda _checked=False, u=item.url: self.open_url.emit(u))
                row = QHBoxLayout()
                row.addWidget(open_btn)
                row.addStretch(1)
                layout.addLayout(row)
        return frame

    def _open_mail(self) -> None:
        QDesktopServices.openUrl(QUrl(MAIL_URL))

    # -------------------------------------------------------------- 绘制
    def _render(self) -> None:
        self._render_feed()
        # 行和详情面板每次都是现场重建（切换分类/点开/已读都会重来），
        # 全局 localize 扫描不会跟着跑：英文文案必须在这里补一遍。
        localize_widget(self)

    def _render_feed(self) -> None:
        _drop_layout(self.feed)
        self._rows = {}
        self._visible = []
        self._mail_button = None
        self.detail_panel = None

        counts = self.unread_counts()
        self._update_tabs(counts)
        self.unread_changed.emit(counts.get("all", 0))

        if self._tab == "mail":
            self._render_mail()
            return

        if self._snapshot is None:
            self.feed.addWidget(EmptyState("还没同步", ""))
            return

        shown = [i for i in self._items
                 if self._tab == "all" or i.kind == self._tab]
        self._visible = shown
        if not shown:
            self.feed.addWidget(EmptyState("这一类还没有内容", ""))
            return

        for item in shown:
            # 课程名可能很长：标题必须省略，否则整行比页面还宽，
            # 右侧的「当前 93.7」会被挤出可视区（看起来就像没拉到成绩）。
            note_color = theme.TEXT_SOFT if item.kind == "grade" else None
            row = CardRow(item.title, item.meta, item.note,
                          note_color, elide=True)
            _add_state_dot(row, item.uid not in self._read)
            row.clicked.connect(lambda it=item: self._activate(it))
            self._rows[item.uid] = row
            self.feed.addWidget(row)
            if item.uid == self._expanded_uid:
                self.detail_panel = self._build_detail(item)
                self.feed.addWidget(self.detail_panel)

    def _update_tabs(self, counts: dict[str, int]) -> None:
        for key, text in TABS:
            self._tabs[key].setText("%s %d" % (text, counts.get(key, 0)))

    def _render_mail(self) -> None:
        self.feed.addWidget(EmptyState("邮箱在网页版打开", ""))
        button = QPushButton("打开网页版邮箱")
        button.setFont(theme.font(8))
        button.setFixedHeight(26)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setStyleSheet(PILL_QSS)
        button.clicked.connect(self._open_mail)
        self._mail_button = button

        line = QHBoxLayout()
        line.addStretch(1)
        line.addWidget(button)
        line.addStretch(1)
        self.feed.addLayout(line)
