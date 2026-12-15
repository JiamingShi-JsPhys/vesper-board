"""日程页：共享时间轴的周视图。

不是「每列各自堆卡片」，而是：

* 左侧一条时间刻度（每小时/半小时）；
* 右侧 7 列共用同一个 y 坐标 = (开始分钟 − 范围起点) × 像素/分钟；
* 同一时间开始的课，无论周几都落在同一条水平线上；
* 重叠课程按泳道拆分宽度，不会互相盖住。

课程来自 AMS，日程是用户自建的本地数据（虚线边框、右键可删），
两者共用同一套时间轴。
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta

from PySide6.QtCore import QDate, QRectF, Qt, QTime, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QDateEdit, QDialog, QDialogButtonBox, QFrame, QHBoxLayout,
    QLineEdit, QMenu, QMessageBox, QSizePolicy, QTimeEdit, QVBoxLayout, QWidget,
)

from ... import events as events_store
from ... import vault
from ...models import Lesson, Snapshot
from ... import timefmt
from ...timefmt import to_local
from .. import theme
from ..localize import localize_widget, translate
from ..kit import Page, _label, _muted, ams_hint
from ..widgets import ElidedLabel, EmptyState

WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

AXIS_W = 56          # 左侧时间刻度宽度
HEADER_H = 46        # 星期/日期表头高度
GAP = 6              # 列间距
PX_PER_MIN = 0.82    # 时间轴比例：约 49px/小时
MIN_BLOCK_H = 28     # 再短的课也留一行可点高度
MIN_BODY_H = 300


def _minutes(t) -> int:
    return int(t.hour) * 60 + int(t.minute)


def _tint(color: QColor, alpha: int) -> QColor:
    return QColor(color.red(), color.green(), color.blue(), alpha)


class _CourseBlock(QFrame):
    """固定几何的课程块；内容按高度逐级隐藏，不再自己撑高。"""

    def __init__(self, lesson: Lesson, start: datetime, end: datetime,
                 day_index: int, parent=None) -> None:
        super().__init__(parent)
        self.lesson = lesson
        self.start = start
        self.end = end
        self.day_index = day_index
        # 自建日程用 lesson.raw["event_id"] 标记：虚线和右键删除都靠它。
        self.event_id = str((lesson.raw or {}).get("event_id") or "")
        self.on_delete = None
        self.setObjectName("course")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        tone = theme.course_color(lesson.title)
        # 浅色模式下 30% 的底色几乎看不见，边框也要更实一点才分得清块。
        bg_alpha, edge_alpha = (44, 140) if theme.is_light() else (30, 105)
        border = "1px dashed %s" if self.event_id else "1px solid %s"
        self.setStyleSheet(
            "QFrame#course { background: %s; border: %s;"
            " border-radius: 8px; }"
            % (_css(tone, bg_alpha), border % _css(tone, edge_alpha)))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(7, 4, 7, 4)
        layout.setSpacing(1)
        self.time_label = _label(
            "%s–%s" % (start.strftime("%H:%M"), end.strftime("%H:%M")),
            7, theme.TEXT_MUTED)
        layout.addWidget(self.time_label)
        self.title_label = ElidedLabel(
            lesson.title, theme.font(8.5, QFont.Weight.DemiBold), theme.TEXT)
        layout.addWidget(self.title_label)
        self.location_label = None
        if lesson.location:
            self.location_label = ElidedLabel(
                lesson.location, theme.font(7.5), theme.TEXT_MUTED)
            layout.addWidget(self.location_label)
        layout.addStretch(1)
        tooltip = "%s %s–%s" % (lesson.title, start.strftime("%H:%M"),
                                end.strftime("%H:%M"))
        if lesson.location:
            tooltip += "\n" + lesson.location
        if lesson.teacher:
            tooltip += "\n" + lesson.teacher
        if self.event_id:
            tooltip += "\n自建日程（右键可删）"
        self.setToolTip(tooltip)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        if not self.event_id or self.on_delete is None:
            super().contextMenuEvent(event)
            return
        menu = QMenu(self)
        menu.setStyleSheet(theme.menu_qss())
        # 菜单是右键那一下才造的，全局控件树扫描（localize_widget）跑不到它：
        # 英文界面里曾经蹦出一颗中文的「删除日程」。
        action = menu.addAction(translate("删除日程"))
        chosen = menu.exec(event.globalPos())
        if chosen is action:
            self.on_delete(self.event_id)

    def fit_height(self, height: int) -> None:
        self.time_label.setVisible(height >= 34)
        if self.location_label is not None:
            self.location_label.setVisible(height >= 58)


def _css(color: QColor, alpha: int) -> str:
    return "rgba(%d,%d,%d,%d)" % (color.red(), color.green(), color.blue(), alpha)


class WeekView(QWidget):
    """七列共用一条时间轴的周视图。"""

    delete_requested = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.monday: date | None = None
        self.today_index: int | None = None
        self.day_labels: list[tuple[str, str]] = []
        self.buckets: dict[int, list[tuple[datetime, datetime, Lesson]]] = {}
        self.blocks: list[_CourseBlock] = []
        self.range_start = 8 * 60
        self.range_end = 18 * 60
        self.scale = PX_PER_MIN

    def refresh_language(self) -> None:
        """星期名是画上去的，英文层扫不到；切语言时按当前语言重算一遍。"""
        names = timefmt.weekdays()
        self.day_labels = [(names[i], label) for i, (_old, label)
                           in enumerate(self.day_labels)]
        self.update()

    # ------------------------------------------------------------- 数据
    def set_week(self, monday: date, today: date,
                 buckets: dict[int, list[tuple[datetime, datetime, Lesson]]]) -> None:
        self.monday = monday
        self.today_index = today.weekday() if monday <= today < monday + timedelta(days=7) else None
        self.day_labels = [
            (text, "%d/%d" % ((monday + timedelta(days=i)).month,
                              (monday + timedelta(days=i)).day))
            for i, text in enumerate(timefmt.weekdays())
        ]
        self.buckets = buckets

        starts = [_minutes(s.time()) for items in buckets.values()
                  for s, _e, _l in items]
        ends = [_minutes(e.time()) for items in buckets.values()
                for _s, e, _l in items]
        lo = min(starts + [8 * 60]) if starts else 8 * 60
        hi = max(ends + [18 * 60]) if ends else 18 * 60
        # 对齐到半小时，前后各留 15 分钟余量
        self.range_start = max(0, ((lo - 15) // 30) * 30)
        self.range_end = min(24 * 60, (((hi + 15 + 29) // 30) * 30))
        if self.range_end - self.range_start < 8 * 60:
            self.range_end = min(24 * 60, self.range_start + 8 * 60)

        self.scale = PX_PER_MIN
        body_h = max(MIN_BODY_H, int((self.range_end - self.range_start) * self.scale))
        self.setFixedHeight(HEADER_H + body_h + 10)
        for block in self.blocks:
            block.hide()
            block.deleteLater()
        self.blocks.clear()

        for index in range(7):
            items = buckets.get(index, [])
            for start, end, lesson in items:
                block = _CourseBlock(lesson, start, end, index, self)
                if block.event_id:
                    block.on_delete = self.delete_requested.emit
                self.blocks.append(block)
                block.show()
        self._relayout()

    # ------------------------------------------------------------- 几何
    def _columns(self) -> tuple[float, list[float]]:
        usable = max(320.0, self.width() - AXIS_W - 8.0)
        col_w = max(70.0, (usable - GAP * 6) / 7.0)
        return col_w, [AXIS_W + 2 + i * (col_w + GAP) for i in range(7)]

    def _y(self, minute: int) -> float:
        return HEADER_H + (minute - self.range_start) * self.scale

    def _relayout(self) -> None:
        if not self.buckets:
            return
        col_w, xs = self._columns()
        by_day: dict[int, list[_CourseBlock]] = {i: [] for i in range(7)}
        for block in self.blocks:
            by_day[block.day_index].append(block)

        for index, blocks in by_day.items():
            clusters: list[dict] = []
            for block in sorted(blocks, key=lambda b: (b.start, b.end)):
                start = max(self.range_start, _minutes(block.start.time()))
                end = min(self.range_end, _minutes(block.end.time()))
                if end <= start:
                    block.hide()
                    continue
                placed = False
                for cluster in clusters:
                    if start < cluster["end"]:
                        cluster["end"] = max(cluster["end"], end)
                        cluster["items"].append((start, end, block))
                        placed = True
                        break
                if not placed:
                    clusters.append({"end": end, "items": [(start, end, block)]})

            for cluster in clusters:
                lane_ends: list[int] = []
                assigned: list[tuple[int, int, int, _CourseBlock]] = []
                for start, end, block in cluster["items"]:
                    lane = next((i for i, e in enumerate(lane_ends) if e <= start), None)
                    if lane is None:
                        lane = len(lane_ends)
                        lane_ends.append(end)
                    else:
                        lane_ends[lane] = end
                    assigned.append((lane, start, end, block))
                lanes = max(1, len(lane_ends))
                inner = col_w - 4
                # 2 条重叠时用级联错位，保住可读宽度；3 条以上才平均分栏。
                if lanes <= 2:
                    offset = min(18.0, inner * 0.24)
                    width = inner - (lanes - 1) * offset
                else:
                    offset = inner / lanes
                    width = inner / lanes
                for lane, start, end, block in assigned:
                    x = xs[index] + 2 + lane * offset
                    y = self._y(start)
                    h = max(MIN_BLOCK_H, int((end - start) * self.scale) - 2)
                    block.fit_height(h)
                    block.setGeometry(round(x + 1), round(y + 1),
                                      max(24, round(width - 2)), h)
                    block.show()
                    block.raise_()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._relayout()

    # ------------------------------------------------------------- 绘制
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        col_w, xs = self._columns()
        body_top = HEADER_H
        body_bottom = self.height() - 8
        light = theme.is_light()

        # 列底
        for index, x in enumerate(xs):
            today = index == self.today_index
            rect = QRectF(x - 1, body_top, col_w + 2, body_bottom - body_top)
            painter.setBrush(
                _tint(theme.ACCENT, 20) if today
                else (QColor(255, 255, 255, 245) if light
                      else QColor(255, 255, 255, 12)))
            painter.setPen(QPen(
                _tint(theme.ACCENT, 105) if today
                else (QColor(20, 26, 38, 22) if light
                      else QColor(255, 255, 255, 18)), 1))
            painter.drawRoundedRect(rect, 10, 10)

        # 星期/日期
        for index, (weekday, day) in enumerate(self.day_labels):
            today = index == self.today_index
            x = xs[index]
            painter.setPen(QPen(theme.ACCENT if today else theme.TEXT_SOFT))
            painter.setFont(theme.font(8.5, QFont.Weight.DemiBold))
            painter.drawText(
                QRectF(x, 6, col_w, 18), Qt.AlignmentFlag.AlignHCenter,
                weekday)
            painter.setPen(QPen(theme.ACCENT if today else theme.TEXT_MUTED))
            painter.setFont(theme.font(7.5))
            painter.drawText(
                QRectF(x, 23, col_w, 16), Qt.AlignmentFlag.AlignHCenter, day)

        # 时间刻度与水平线
        first = ((self.range_start + 59) // 60) * 60
        for minute in range(first, self.range_end + 1, 60):
            y = self._y(minute)
            painter.setPen(QPen(
                QColor(20, 26, 38, 26) if light
                else QColor(255, 255, 255, 22), 1))
            painter.drawLine(round(AXIS_W - 4), round(y),
                             round(xs[-1] + col_w), round(y))
            painter.setPen(QPen(theme.TEXT_MUTED))
            painter.setFont(theme.font(7.5))
            painter.drawText(
                QRectF(0, y - 8, AXIS_W - 10, 16),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                "%02d:00" % (minute // 60))
            half = minute + 30
            if half < self.range_end:
                hy = self._y(half)
                painter.setPen(QPen(
                    QColor(20, 26, 38, 12) if light
                    else QColor(255, 255, 255, 8), 1))
                painter.drawLine(round(AXIS_W - 4), round(hy),
                                 round(xs[-1] + col_w), round(hy))

        painter.end()

    def fit_height(self, available: int) -> None:
        """把整周压进可见高度；压不下去时保留最小比例，再由页面滚动。"""
        span = max(1, self.range_end - self.range_start)
        if available <= HEADER_H + 40:
            return
        scale = (available - HEADER_H - 12) / span
        self.scale = max(0.55, min(1.0, scale))
        self.setFixedHeight(int(HEADER_H + span * self.scale + 10))
        self._relayout()


class _NowCard(QFrame):
    """课表右侧的状态卡：只显示当前/下一节的节数，不画时间线。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("nowCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(156)
        self.setStyleSheet(
            "QFrame#nowCard { background: %s; border: 1px solid %s;"
            " border-radius: 16px; }" % (theme.card_bg(), theme.card_border()))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(4)
        layout.addWidget(_muted("现在", 7.5))
        self.period = _label("—", 16, weight=QFont.Weight.DemiBold)
        layout.addWidget(self.period)
        self.meta = _muted("", 8)
        self.meta.setWordWrap(True)
        layout.addWidget(self.meta)
        self.name = _label("", 8.5)
        self.name.setWordWrap(True)
        layout.addWidget(self.name)
        self.where = _muted("", 7.5)
        self.where.setWordWrap(True)
        layout.addWidget(self.where)
        layout.addStretch(1)

    def set_lessons(self, items) -> None:
        ordered = sorted(items, key=lambda item: item[0])
        now = datetime.now()
        current = next(((i, item) for i, item in enumerate(ordered)
                        if item[0] <= now < item[1]), None)
        if current is not None:
            index, (start, end, lesson) = current
            self.period.setText("第 %d 节" % (index + 1))
            self.meta.setText("%s–%s" % (start.strftime("%H:%M"),
                                         end.strftime("%H:%M")))
            self.name.setText(lesson.title)
            self.where.setText(lesson.location or "")
            return
        later = next(((i, item) for i, item in enumerate(ordered)
                      if item[0] > now), None)
        if later is not None:
            index, (start, _end, lesson) = later
            self.period.setText("下一节")
            self.meta.setText("第 %d 节 · %s" % (index + 1, start.strftime("%H:%M")))
            self.name.setText(lesson.title)
            self.where.setText(lesson.location or "")
            return
        self.period.setText("—")
        self.meta.setText("今天没有更多课" if ordered else "今天没课")
        self.name.setText("")
        self.where.setText("")


class _EventDialog(QDialog):
    """新建日程：标题 / 日期 / 起止时间 / 地点。"""

    def __init__(self, parent=None, day: date | None = None) -> None:
        super().__init__(parent)
        # 对话框是点按钮才创建的，父级扫描盖不到这里：文案在构造时自己翻。
        self.setWindowTitle(translate("新建日程"))
        self.setModal(True)
        self.setMinimumWidth(380)
        self.setStyleSheet("QDialog { background: __CARD__; }")
        box = QVBoxLayout(self)
        box.setContentsMargins(20, 18, 20, 16)
        box.setSpacing(10)

        field_qss = (
            "QLineEdit, QDateEdit, QTimeEdit { background: __INK8__;"
            " border: 1px solid __INK16__; border-radius: 8px; padding: 0 10px;"
            " color: __TEXT__; min-height: 30px; }")

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText(translate("标题"))
        self.title_edit.setFont(theme.font(9))
        self.title_edit.setStyleSheet(field_qss)
        box.addWidget(self.title_edit)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.day_edit = QDateEdit()
        base = day or datetime.now().date()
        self.day_edit.setDate(QDate(base.year, base.month, base.day))
        self.day_edit.setCalendarPopup(True)
        self.day_edit.setDisplayFormat("yyyy-MM-dd")
        start_hour = min(21, max(8, datetime.now().hour + 1))
        self.start_edit = QTimeEdit()
        self.start_edit.setDisplayFormat("HH:mm")
        self.start_edit.setTime(QTime(start_hour, 0))
        self.end_edit = QTimeEdit()
        self.end_edit.setDisplayFormat("HH:mm")
        self.end_edit.setTime(QTime(min(23, start_hour + 1), 0))
        for widget in (self.day_edit, self.start_edit, self.end_edit):
            widget.setFont(theme.font(8.5))
            widget.setStyleSheet(field_qss)
        row.addWidget(self.day_edit, 2)
        row.addWidget(self.start_edit, 1)
        row.addWidget(self.end_edit, 1)
        box.addLayout(row)

        self.where_edit = QLineEdit()
        self.where_edit.setPlaceholderText(translate("地点"))
        self.where_edit.setFont(theme.font(9))
        self.where_edit.setStyleSheet(field_qss)
        box.addWidget(self.where_edit)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.Ok)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(
            translate("取消"))
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(
            translate("保存"))
        # 英文 "Cancel" 比「取消」宽，Qt 给的默认宽会差 6px 把末字切掉。
        for standard in (QDialogButtonBox.StandardButton.Cancel,
                         QDialogButtonBox.StandardButton.Ok):
            buttons.button(standard).setMinimumWidth(92)
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)

    def _on_accept(self) -> None:
        if not self.title_edit.text().strip():
            QMessageBox.warning(self, translate("还不能保存"),
                                translate("标题不能为空。"))
            return
        if self.start_edit.time() >= self.end_edit.time():
            QMessageBox.warning(self, translate("还不能保存"),
                                translate("结束时间要晚于开始时间。"))
            return
        self.accept()

    def values(self) -> tuple:
        day = self.day_edit.date().toPython()
        start = self.start_edit.time().toPython()
        end = self.end_edit.time().toPython()
        return (self.title_edit.text(), day, start, end,
                self.where_edit.text())


class AgendaPage(Page):
    """日程页：AMS 课程 + 本地自建日程，共用一条时间轴。"""

    def __init__(self, parent=None) -> None:
        super().__init__("日程", "", parent)
        self.view: WeekView | None = None
        self.monday: date | None = None
        self._snapshot: Snapshot | None = None
        self.add_action("＋ 新建日程", self._new_event)

    def apply_snapshot(self, snap: Snapshot) -> None:
        self._snapshot = snap
        self._render()

    def _render(self) -> None:
        snap = self._snapshot or Snapshot()
        self.clear()
        self.view = None
        lessons = [l for l in (snap.lessons_week or snap.lessons)
                   if l.start is not None]
        today = datetime.now().date()
        monday = today - timedelta(days=today.weekday())
        self.monday = monday

        buckets: dict[int, list[tuple[datetime, datetime, Lesson]]] = {
            i: [] for i in range(7)
        }
        for lesson in lessons:
            start = to_local(lesson.start) or lesson.start
            offset = (start.date() - monday).days
            if not (0 <= offset < 7):
                continue
            end = to_local(lesson.end) or lesson.end
            if end is None or end <= start:
                end = start + timedelta(minutes=90)
            buckets[offset].append((start, end, lesson))

        for event in self._events():
            start, end = event.start_at(), event.end_at()
            offset = (start.date() - monday).days
            if not (0 <= offset < 7):
                continue
            lesson = Lesson(title=event.title, start=start, end=end,
                            location=event.location,
                            raw={"event_id": event.id})
            buckets[offset].append((start, end, lesson))

        total = sum(len(items) for items in buckets.values())
        today_count = len(buckets[today.weekday()])
        self.subtitle.setText("本周 %d 项 · 今天 %d 项" % (total, today_count))
        problem = events_store.read_error()
        if problem:
            # 「读不出来」和「没有日程」必须长得不一样，否则用户会以为日程丢了
            # 然后重建一遍，把磁盘上还能救的数据覆盖掉。
            note = _label("自建日程%s" % problem, 8, theme.WARN)
            note.setWordWrap(True)
            self.body.addWidget(note)
        if total == 0:
            # 「拉不到课表」和「本周真的没安排」不是一回事：以前两种都写
            # 「本周没有安排」，周五打开时看着一切正常，其实一节课都没拿到。
            if self._snapshot is not None and not snap.ams_ok:
                self.body.addWidget(EmptyState(ams_hint(snap.ams_error), ""))
            else:
                self.body.addWidget(EmptyState("本周没有安排", ""))
            self.body.addStretch(1)
            return

        view = WeekView()
        view.set_week(monday, today, buckets)
        view.delete_requested.connect(self._delete_event)
        self.view = view
        now_card = _NowCard()
        now_card.set_lessons(sorted(buckets[today.weekday()], key=lambda item: item[0]))
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        row.setAlignment(Qt.AlignmentFlag.AlignTop)
        row.addWidget(view, 1)
        row.addWidget(now_card, 0, Qt.AlignmentFlag.AlignTop)
        self.body.addLayout(row, 1)
        QTimer.singleShot(0, self._fit_view)

    @staticmethod
    def _events() -> list:
        try:
            return events_store.load_events()
        except Exception as exc:      # noqa: BLE001 - 读不出来不该让整页空掉
            logging.getLogger("wsdock.courses").warning(
                "读取日程失败：%s", exc, exc_info=True)
            return []

    def _new_event(self) -> None:
        # 槽函数里抛异常会被 Qt 直接丢掉，界面上只表现为「点了没反应」。
        # 1.3.6 就栽在这里：localize_widget 忘了 import，点按钮什么都不会发生。
        try:
            self._open_event_dialog()
        except Exception as exc:                # noqa: BLE001 - 兜住整条链路
            logging.getLogger("wsdock.courses").error(
                "新建日程失败：%s", exc, exc_info=True)
            QMessageBox.warning(self, translate("没能新建日程"),
                                translate("打开新建日程窗口时出错，请重试。"))

    def _open_event_dialog(self) -> None:
        today = datetime.now().date()
        dialog = _EventDialog(self, today)
        # 对话框是点按钮才创建的，全局 localize 扫描不会经过它；
        # 标题栏/占位文字/按钮都要在这里现场补翻译。
        localize_widget(dialog)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            events_store.add_event(*dialog.values())
        except (ValueError, OSError, vault.VaultError) as exc:
            QMessageBox.warning(self, translate("没能保存"), str(exc))
            return
        self._render()

    def refresh_language(self) -> None:
        """切语言时把自绘的星期名重算一遍（其余文字英文层会处理）。"""
        view = getattr(self, "view", None)
        if view is not None:
            view.refresh_language()
        self.update()

    def _delete_event(self, event_id: str) -> None:
        try:
            removed = events_store.remove_event(event_id)
        except (OSError, ValueError, vault.VaultError) as exc:
            QMessageBox.warning(self, translate("没能删除"), str(exc))
            return
        if not removed:
            # 已经不存在了（另一个窗口删过、或者读不出来）：说一声，
            # 别让用户对着一张没变化的页面以为右键没生效。
            QMessageBox.information(self, translate("没有删除"),
                                    translate("这条日程已经不在了。"))
        self._render()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        QTimer.singleShot(0, self._fit_view)

    def _fit_view(self) -> None:
        if self.view is None:
            return
        available = self.scroll.viewport().height() - 12
        if available > 200:
            self.view.fit_height(available)
