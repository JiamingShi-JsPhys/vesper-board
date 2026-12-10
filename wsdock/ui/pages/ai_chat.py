"""AI 助手页：Orca 式本机 AI CLI + 学校模型，UI 按 DeepSeek Harness
Web UI 的源码模式实现（packages/client/ui-chat）。

从 harness 源码移植的交互模式：
* 双栏：左侧会话侧栏（新会话、按时间分组的会话列表：今天/昨天/更早），
  右侧对话区（居中 748px 内容列）；
* 消息流：用户消息右对齐 specific-bubble 气泡（max-width 70%，
  radius 16，padding 10×16），AI 回答全宽纯文本 + 操作行（复制/重试），
  流间距 4/12px；
* 作曲家卡：悬浮圆角卡（specific-input-major），无边框自动增高输入，
  底部行：引擎/模型选择 + 圆形发送键（发送中变停止）；
* 状态指标行（StatsPills 语义）：耗时 / tokens。

引擎（像 Orca 一样不碰密钥）：学校模型（hpc-api 网关，令牌在设置页
配置一次）+ 本机已登录的 agent CLI（codex/claude/qwen）。
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from datetime import datetime

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor, QFont, QKeyEvent
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFrame, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QScrollArea, QTextEdit, QVBoxLayout, QWidget,
)

from ...ai import (AiCancelled, AiError, SCHOOL_BASE, SCHOOL_MODELS,
                   append_message, chat, found, load_config, load_sessions,
                   new_session, remove_session, run as run_cli, save_config,
                   school_key, school_model)
from ...settings import Settings
from .. import theme
from ..kit import Page, _label, _muted
from ..localize import translate
from ..widgets import EmptyState

log = logging.getLogger("wsdock.ai")

_SEND_LIMIT = 12
_COLUMN_WIDTH = 748          # --dsh-chat-content-width
_AUTO_GROW_MAX = 120         # 作曲家输入的最大高度


def _palette() -> dict:
    """cc-haha 极简黑白双主题（globals.css 实测值：纯白/哑光炭黑）。"""
    light = theme.is_light()
    if light:
        return {
            "bg": QColor(255, 255, 255), "side": QColor(255, 255, 255),
            "bubble": QColor(245, 245, 245),
            "composer": QColor(255, 255, 255),
            "text": QColor(26, 28, 31), "text2": QColor(26, 28, 31),
            "text3": QColor(102, 102, 102),
            "border": QColor(232, 232, 232), "hover": QColor(0, 0, 0, 5),
            "selected": QColor(0, 0, 0, 9), "accent": QColor(1, 105, 204),
            "accent_hover": QColor(1, 105, 204),
        }
    return {
        "bg": QColor(24, 24, 24), "side": QColor(24, 24, 24),
        "bubble": QColor(43, 43, 43), "composer": QColor(43, 43, 43),
        "text": QColor(223, 223, 223), "text2": QColor(223, 223, 223),
        "text3": QColor(150, 150, 150),
        "border": QColor(43, 43, 43), "hover": QColor(255, 255, 255, 6),
        "selected": QColor(255, 255, 255, 10),
        "accent": QColor(51, 156, 255), "accent_hover": QColor(51, 156, 255),
    }


def _ghost(text: str, tip: str = ""):
    button = QPushButton(text)
    button.setFont(theme.font(8.5))
    button.setFixedHeight(26)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if tip:
        button.setToolTip(tip)
    button.setStyleSheet(
        "QPushButton { color: __TEXT__; background: transparent;"
        " border: 1px solid __INK12__; border-radius: 13px; padding: 0 12px; }"
        "QPushButton:hover { background: __INK10__; }"
        "QPushButton:disabled { color: __INK18__; border-color: __INK12__; }")
    return button


def _engine_options() -> list[tuple[str, str]]:
    """作曲家模型选择器的选项：(显示, engine_id, model)。学校模型在前，
    第一行跟随设置页当前配置的模型，不与目录行重复。"""
    cfg_model = school_model(load_config())
    others = [m["id"] for m in SCHOOL_MODELS if m["id"] != cfg_model]
    options = [(f"学校模型 · {cfg_model}", "school", cfg_model)]
    options += [(f"学校模型 · {m}", "school", m) for m in others]
    for engine in found():
        options.append((engine["label"], engine["id"], ""))
    return options


def _prompt_with_history(system: str, history: list[dict],
                         question: str) -> str:
    parts = []
    if system.strip():
        parts.append("[系统设定]\n" + system.strip())
    recent = [m for m in history if m.get("role") in ("user", "assistant")]
    if recent:
        lines = ["[此前对话]"]
        for m in recent[-_SEND_LIMIT:]:
            who = "我" if m.get("role") == "user" else "AI"
            lines.append(f"{who}：{str(m.get('content', '')).strip()}")
        parts.append("\n".join(lines))
    parts.append(question.strip())
    return "\n\n".join(parts)


def _day_bucket(ts: str) -> str:
    """会话时间戳 → 今天/昨天/更早（harness use-calendar-day 语义）。"""
    day = ts.split(" ")[0] if ts else ""
    today = datetime.now().strftime("%m-%d")
    if day == today:
        return translate("今天")
    from datetime import timedelta
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%m-%d")
    if day == yesterday:
        return translate("昨天")
    return translate("更早")


class _StreamWorker(QThread):
    """后台线程：学校模型流式对话 / CLI 会话化子进程（Orca 逻辑）。"""

    delta = Signal(str)
    done = Signal(str, dict, float)
    failed = Signal(str)
    cancelled = Signal()
    session_ref_ready = Signal(str)

    def __init__(self, engine: str, prompt: str, cancel,
                 *, base_url: str = "", api_key: str = "", model: str = "",
                 messages: list[dict] | None = None, session_ref: str = "",
                 parent=None) -> None:
        super().__init__(parent)
        self._engine = engine
        self._prompt = prompt
        self._cancel = cancel
        self._base = base_url
        self._key = api_key
        self._model = model
        self._messages = messages or []
        self._session_ref = session_ref

    def run(self) -> None:                  # noqa: D401 - Qt 入口
        if self._engine == "school":
            self._run_school()
            return
        try:
            from ...ai import engines as ai_engines
            if ai_engines.supports_sessions(self._engine):
                result = ai_engines.run_session(
                    self._engine, self._prompt,
                    session_ref=self._session_ref, cancel=self._cancel,
                    on_text=lambda d: self.delta.emit(d))
                self.session_ref_ready.emit(result.get("session_ref", ""))
                self.done.emit(result.get("text", ""),
                               result.get("usage") or {},
                               float(result.get("elapsed") or 0.0))
                return
            text, elapsed = run_cli(self._engine, self._prompt,
                                    cancel=self._cancel)
            self.done.emit(text, {}, elapsed)
        except AiCancelled:
            self.cancelled.emit()
        except AiError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:            # noqa: BLE001 - 线程里必须兜住
            log.exception("AI 引擎调用出现未预期异常")
            self.failed.emit("%s: %s" % (type(exc).__name__, exc))

    def _run_school(self) -> None:
        try:
            result = chat(self._base, self._key, self._model,
                          self._messages, cancel=self._cancel,
                          on_delta=lambda d: self.delta.emit(d))
            self.done.emit(result.get("content", ""),
                           result.get("usage") or {},
                           float(result.get("elapsed") or 0.0))
        except AiCancelled:
            self.cancelled.emit()
        except AiError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:            # noqa: BLE001 - 线程里必须兜住
            log.exception("学校模型调用出现未预期异常")
            self.failed.emit("%s: %s" % (type(exc).__name__, exc))


class _ChatInput(QTextEdit):
    send_requested = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (
                event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.send_requested.emit()
            return
        super().keyPressEvent(event)


class _SessionRow(QFrame):
    selected = Signal(str)

    def __init__(self, session_id: str, title: str, ts: str,
                 palette: dict, parent=None) -> None:
        super().__init__(parent)
        self.session_id = session_id
        self.setObjectName("sessionRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 6, 10, 6)
        row.setSpacing(8)
        self._title = QLabel(title)
        self._title.setFont(theme.font(8.5))
        self._title.setStyleSheet(f"color: {palette['text'].name()};")
        self._ts = QLabel(ts)
        self._ts.setFont(theme.font(7.5))
        self._ts.setStyleSheet(f"color: {palette['text3'].name()};")
        row.addWidget(self._title, 1)
        row.addWidget(self._ts)
        self.setStyleSheet(
            "QFrame#sessionRow { border-radius: 8px; }"
            "QFrame#sessionRow:hover { background: %s; }"
            % palette["hover"].name(QColor.HexArgb))

    def set_selected(self, on: bool, palette: dict) -> None:
        self.setStyleSheet(
            "QFrame#sessionRow {{ background: {}; border-radius: 8px; }}"
            "QFrame#sessionRow:hover {{ background: {}; }}"
            .format(palette["selected"].name(QColor.HexArgb)
                    if on else "transparent",
                    palette["hover"].name(QColor.HexArgb)))
        f = self._title.font()
        f.setWeight(QFont.Weight.DemiBold if on else QFont.Weight.Normal)
        self._title.setFont(f)


class _UserBubble(QFrame):
    def __init__(self, text: str, palette: dict, parent=None) -> None:
        super().__init__(parent)
        row = QVBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.setAlignment(Qt.AlignmentFlag.AlignRight)
        card = QFrame()
        card.setMaximumWidth(520)
        card.setStyleSheet(
            "background: %s; border-radius: 16px;" % palette["bubble"].name())
        inner = QVBoxLayout(card)
        inner.setContentsMargins(16, 10, 16, 10)
        body = QLabel(text)
        body.setTextFormat(Qt.TextFormat.PlainText)
        body.setWordWrap(True)
        body.setFont(theme.font(8.5))
        body.setStyleSheet(f"color: {palette['text'].name()};")
        inner.addWidget(body)
        row.addWidget(card)


class _AssistantBlock(QWidget):
    def __init__(self, text: str, engine_label: str, palette: dict,
                 parent=None) -> None:
        super().__init__(parent)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(2)
        head = QLabel(engine_label)
        head.setFont(theme.font(7.5))
        head.setStyleSheet(f"color: {palette['text3'].name()};")
        box.addWidget(head)
        self._body = QLabel(text or "…")
        self._body.setTextFormat(Qt.TextFormat.PlainText)
        self._body.setWordWrap(True)
        self._body.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        self._body.setFont(theme.font(8.5))
        self._body.setStyleSheet(f"color: {palette['text'].name()};")
        box.addWidget(self._body)
        acts = QHBoxLayout()
        acts.setSpacing(10)
        self._copy = QLabel(translate("复制"))
        self._copy.setFont(theme.font(7.5))
        self._copy.setStyleSheet(f"color: {palette['text3'].name()};")
        self._copy.setCursor(Qt.CursorShape.PointingHandCursor)
        acts.addWidget(self._copy)
        acts.addStretch(1)
        box.addLayout(acts)

    def append_text(self, delta: str) -> None:
        self._body.setText(self._body.text() + delta)

    def finish(self, text: str) -> None:
        self._body.setText(text)


class AiChatPage(Page):
    """AI 助手：左会话栏 + 右对话界面（DeepSeek Harness Web 模式）。"""

    open_settings = Signal()

    def __init__(self, registry=None, settings: Settings | None = None,
                 parent=None) -> None:
        super().__init__("AI 助手", "", parent)
        self.registry = registry
        self._settings = settings or Settings.load()
        self._plugin_id = ""
        self._cfg = load_config()
        self._sessions = load_sessions()
        self._session_id = self._sessions[0]["id"] if self._sessions else None
        self._worker: _StreamWorker | None = None
        self._cancel: threading.Event | None = None
        self._closed = False
        self._stream_bubble: _AssistantBlock | None = None
        self._stream_text = ""
        self._rows: dict[str, _SessionRow] = {}
        self._queued: list[str] = []
        # 发起本次请求时锁定的会话与引擎标签：回答回来时用户可能已经
        # 切走会话/换过引擎，按快照落账才不会串。
        self._active_session_id: str | None = None
        self._active_label = ""
        self._build()
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    # ---------------------------------------------------------------- 组装
    def _build(self) -> None:
        split = QHBoxLayout()
        split.setContentsMargins(0, 0, 0, 0)
        split.setSpacing(0)
        split.addWidget(self._build_sidebar(), 0)
        split.addWidget(self._build_chat_pane(), 1)
        holder = QWidget()
        holder.setLayout(split)
        holder.setStyleSheet("background: transparent;")
        self.body.addWidget(holder, 1)

        self._render_sessions()
        self._render_transcript()
        self._update_title()

    def _build_sidebar(self) -> QWidget:
        pal = _palette()
        side = QFrame()
        side.setFixedWidth(248)
        side.setStyleSheet(f"background: {pal['side'].name()};"
                           f"border-right: 1px solid {pal['border'].name()};")
        box = QVBoxLayout(side)
        box.setContentsMargins(10, 12, 10, 12)
        box.setSpacing(8)

        new_btn = QPushButton("＋ " + translate("新会话"))
        new_btn.setFont(theme.font(8.5))
        new_btn.setFixedHeight(36)
        new_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        new_btn.setStyleSheet(
            "QPushButton { color: %s; background: %s;"
            " border: 1px solid %s; border-radius: 10px; }"
            "QPushButton:hover { background: %s; }"
            % (pal["text"].name(), pal["composer"].name(),
               pal["border"].name(), pal["hover"].name()))
        new_btn.clicked.connect(self._new_session)
        self._new_btn = new_btn
        box.addWidget(new_btn)

        self._session_count = _muted(translate("会话"), 8)
        self._session_count.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        count_row = QHBoxLayout()
        count_row.setContentsMargins(4, 6, 4, 2)
        count_row.addWidget(self._session_count)
        count_row.addStretch(1)
        self._del_btn = _ghost(translate("删除"), translate(
            "删除当前会话及其全部消息"))
        self._del_btn.setEnabled(False)
        self._del_btn.clicked.connect(self._delete_session)
        count_row.addWidget(self._del_btn)
        box.addLayout(count_row)

        list_scroll = QScrollArea()
        list_scroll.setWidgetResizable(True)
        list_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        list_scroll.setStyleSheet("background: transparent;")
        list_host = QWidget()
        list_host.setStyleSheet("background: transparent;")
        self._session_list = QVBoxLayout(list_host)
        self._session_list.setContentsMargins(0, 0, 0, 0)
        self._session_list.setSpacing(2)
        self._session_list.addStretch(1)
        list_scroll.setWidget(list_host)
        box.addWidget(list_scroll, 1)

        bottom = _muted(translate("模型与令牌在「设置 → AI 助手」里配置。"), 8)
        bottom.setWordWrap(True)
        box.addWidget(bottom)

        self._session_list_host = list_host
        return side

    def _build_chat_pane(self) -> QWidget:
        pal = _palette()
        pane = QWidget()
        pane.setStyleSheet(f"background: {pal['bg'].name()};")
        box = QVBoxLayout(pane)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)

        top = QHBoxLayout()
        top.setContentsMargins(18, 12, 18, 10)
        top.setSpacing(10)
        self._title_label = QLabel("")
        self._title_label.setFont(theme.font(9, QFont.Weight.DemiBold))
        self._title_label.setStyleSheet(f"color: {pal['text'].name()};")
        top.addWidget(self._title_label, 1)
        self._engine_chip = _muted("", 8)
        top.addWidget(self._engine_chip)
        self._test_btn = _ghost(translate("测试"), translate(
            "发一条最小消息验证引擎可用"))
        self._test_btn.clicked.connect(self._test_engine)
        top.addWidget(self._test_btn)
        box.addLayout(top)
        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background: {pal['border'].name()};")
        box.addWidget(sep)

        self._transcript_host = QWidget()
        self._transcript_box = QVBoxLayout(self._transcript_host)
        self._transcript_box.setContentsMargins(0, 0, 0, 0)
        self._transcript_box.setSpacing(12)
        self._transcript_box.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(self._transcript_host)
        scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QWidget#transcriptHost { max-width: %dpx; }" % _COLUMN_WIDTH)
        self._transcript_host.setObjectName("transcriptHost")
        self._scroll = scroll
        box.addWidget(scroll, 1)

        composer = QFrame()
        composer.setObjectName("composer")
        composer.setStyleSheet(
            "QFrame#composer { background: %s; border: 1px solid %s;"
            " border-radius: 16px; }"
            % (pal["composer"].name(), pal["border"].name()))
        cbox = QVBoxLayout(composer)
        cbox.setContentsMargins(14, 10, 14, 10)
        cbox.setSpacing(6)
        self._input = _ChatInput()
        self._input.setFont(theme.font(8.5))
        self._input.setFixedHeight(44)
        self._input.setPlaceholderText(translate("给 AI 发消息…"))
        self._input.setStyleSheet(
            "QTextEdit { background: transparent; border: none;"
            " color: %s; }" % pal["text"].name())
        self._input.textChanged.connect(self._autogrow_input)
        self._input.send_requested.connect(self._send)
        cbox.addWidget(self._input)
        crow = QHBoxLayout()
        crow.setSpacing(8)
        self._engine_combo = QComboBox()
        self._engine_combo.setFont(theme.font(8))
        self._engine_combo.setFixedHeight(26)
        self._engine_combo.setStyleSheet(
            "QComboBox { color: %s; background: transparent; border: none; }"
            % pal["text2"].name())
        self._engine_combo.currentIndexChanged.connect(
            lambda _i, pg=self: pg._on_engine_changed())
        self._refresh_engine_options()
        crow.addWidget(self._engine_combo)
        crow.addStretch(1)
        self._send_btn = QPushButton("↑")
        self._send_btn.setFixedSize(34, 34)
        self._send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._send_btn.setFont(theme.font(9, QFont.Weight.DemiBold))
        self._send_btn.setStyleSheet(
            "QPushButton { color: white; background: %s; border: none;"
            " border-radius: 17px; }"
            "QPushButton:hover { background: %s; }"
            % (pal["accent"].name(), pal["accent_hover"].name()))
        self._send_btn.clicked.connect(self._on_send_clicked)
        crow.addWidget(self._send_btn)
        cbox.addLayout(crow)
        card_holder = QWidget()
        card_holder.setLayout(cbox)
        card_holder.setMaximumWidth(_COLUMN_WIDTH + 16)
        card_holder.setStyleSheet("background: transparent;")
        card_row = QHBoxLayout()
        card_row.setContentsMargins(18, 8, 18, 0)
        card_row.addWidget(card_holder, 1)
        box.addLayout(card_row)

        self._status = QLabel("")
        self._status.setFont(theme.font(7.5))
        self._status.setStyleSheet(f"color: {pal['text3'].name()};")
        status_row = QHBoxLayout()
        status_row.setContentsMargins(22, 2, 22, 8)
        status_row.addWidget(self._status, 1)
        box.addLayout(status_row)
        return pane

    def _autogrow_input(self) -> None:
        """输入随内容增高（harness 作曲家行为），到上限后内部滚动。"""
        lines = self._input.toPlainText().count("\n") + 1
        self._input.setFixedHeight(min(44 + (lines - 1) * 20, _AUTO_GROW_MAX))

    def _engine_from_index(self, index: int) -> tuple[str, str]:
        """下拉索引 → (engine_id, model)。模型名来自 itemData，不解析文案
        （模型名里也可能有「·」；found() 为空时只剩学校行也能解析）。"""
        data = self._engine_combo.itemData(index)
        if isinstance(data, tuple) and len(data) == 2:
            return str(data[0]), str(data[1])
        return "school", school_model(load_config())

    def _refresh_engine_options(self) -> None:
        """按最新配置重建下拉。设置页改过模型/令牌后，重进 AI 页时
        下拉必须跟上——不然第一行永远发构建时的旧模型。CLI 引擎的
        选择是页内临时的：还在就保留，不在就回到跟随配置的第一行。"""
        combo = self._engine_combo
        keep = self._engine_from_index(combo.currentIndex())
        combo.blockSignals(True)
        combo.clear()
        for label, eid, model in _engine_options():
            combo.addItem(label, (eid, model))
        index = 0
        if keep[0] != "school":
            index = next((i for i in range(combo.count())
                          if combo.itemData(i) == keep), 0)
        combo.blockSignals(False)
        combo.setCurrentIndex(index)
        self._update_title()

    def showEvent(self, event) -> None:         # noqa: N802 - Qt 入口
        super().showEvent(event)
        if not self._closed:
            self._refresh_engine_options()

    def _on_engine_changed(self) -> None:
        if self._closed:
            return
        engine, model = self._engine_from_index(
            self._engine_combo.currentIndex())
        if engine != "school":
            # CLI 引擎的选择只在页内生效；把 school.model 抹成空字符串
            # 等于偷偷清掉用户在设置页配好的模型。
            self._update_title()
            return
        cfg = load_config()
        if cfg.get("engine") != "school" or cfg.get("school", {}).get(
                "model") != model:
            cfg["engine"] = "school"
            cfg.setdefault("school", {})["model"] = model
            save_config(cfg)
        self._update_title()

    def _on_send_clicked(self) -> None:
        """发送键双态：空闲是发送，忙时是停止（Enter 仍走 _send 排队）。"""
        if self._worker is not None:
            self._stop()
            return
        self._send()

    def _update_title(self) -> None:
        session = self._current_session()
        self._title_label.setText(
            (session or {}).get("title", "") or translate("新会话"))
        _engine, model = self._engine_from_index(
            self._engine_combo.currentIndex())
        self._engine_chip.setText("学校模型 · %s" % model
                                  if _engine == "school"
                                  else _engine_label(_engine))

    def _test_engine(self) -> None:
        if self._closed or self._worker is not None:
            return
        engine, model = self._engine_from_index(
            self._engine_combo.currentIndex())
        cfg = load_config()
        if engine == "school":
            key = school_key(cfg)
            if not key:
                self._set_status("学校令牌还没配置——正在打开「设置 → AI 助手」。",
                                 warn=True)
                self.open_settings.emit()
                return
        self._test_btn.setEnabled(False)
        self._set_status("测试中…")
        self._dispatch(engine, model, "只回复两个字符：OK",
                       on_done=lambda t, s, pg=self: pg._on_test_ok(t, s),
                       on_fail=lambda m, pg=self: pg._on_test_fail(m))

    def _on_test_ok(self, text: str, secs: float) -> None:
        self._test_btn.setEnabled(True)
        self._set_status("引擎正常 · %.1f 秒 · 回复：%s" % (secs, text[:40]))

    def _on_test_fail(self, message: str) -> None:
        self._test_btn.setEnabled(True)
        self._set_status(message, warn=True)

    # ------------------------------------------------------------ 会话
    def _render_sessions(self) -> None:
        """按时间分组的会话列表（今天 / 昨天 / 更早）。"""
        pal = _palette()
        _drop_children(self._session_list)
        self._rows.clear()
        buckets: dict[str, list[dict]] = {}
        for session in self._sessions:
            buckets.setdefault(_day_bucket(session.get("created", "")),
                               []).append(session)
        for header in (translate("今天"), translate("昨天"), translate("更早")):
            items = buckets.get(header) or []
            if not items:
                continue
            cap = _muted(header, 8)
            cap.setStyleSheet(f"color: {pal['text3'].name()};")
            self._session_list.addWidget(cap)
            for session in items:
                row = _SessionRow(session.get("id", ""),
                                  session.get("title", "新会话"),
                                  session.get("created", ""), pal)
                row.selected.connect(self._select_session)
                self._session_list.addWidget(row)
                self._rows[session.get("id", "")] = row
                if session.get("id") == self._session_id:
                    row.set_selected(True, pal)
        self._session_list.addStretch(1)
        self._session_count.setText(
            translate("会话") + " · %d" % len(self._sessions))
        self._del_btn.setEnabled(bool(self._sessions))
        self._update_title()

    def _select_session(self, session_id: str) -> None:
        if session_id == self._session_id:
            return
        self._session_id = session_id
        pal = _palette()
        for sid, row in self._rows.items():
            row.set_selected(sid == self._session_id, pal)
        self._render_transcript()

    def _update_title(self) -> None:
        session = self._current_session()
        self._title_label.setText(
            (session or {}).get("title", "") or translate("新会话"))
        _engine, model = self._engine_from_index(
            self._engine_combo.currentIndex())
        self._engine_chip.setText(
            "学校模型 · %s" % model if _engine == "school"
            else _engine_label(_engine))

    def _new_session(self) -> None:
        self._sessions, session = new_session(self._sessions)
        self._session_id = session["id"]
        self._render_sessions()
        self._render_transcript()

    def _delete_session(self) -> None:
        if not self._session_id:
            return
        session = next((s for s in self._sessions
                        if s.get("id") == self._session_id), None)
        box = QMessageBox(
            QMessageBox.Icon.Question, translate("删除会话"),
            translate("删除「%s」和它的全部消息？删除后无法恢复。")
            % (session or {}).get("title", "新会话"), parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        yes = box.addButton(translate("删除"), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(translate("取消"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not yes:
            return
        self._sessions = remove_session(self._sessions, self._session_id)
        self._session_id = self._sessions[0]["id"] if self._sessions else None
        if not self._sessions:
            self._sessions, session = new_session(self._sessions)
            self._session_id = session["id"]
        self._render_sessions()
        self._render_transcript()

    def _current_session(self) -> dict:
        return next((s for s in self._sessions
                     if s.get("id") == self._session_id),
                    self._sessions[0] if self._sessions else None) or {}

    # ------------------------------------------------------------ 消息流
    def _render_transcript(self) -> None:
        pal = _palette()
        # 转写重建会连流式气泡一起删掉：引用必须放手，不然 worker 的
        # 下一个增量就打在一个已销毁的控件上。
        self._stream_bubble = None
        _drop_children(self._transcript_box)
        session = self._current_session()
        if not session or not session.get("messages"):
            self._transcript_box.addWidget(EmptyState(
                translate("还没有对话"), translate("问点什么，Enter 发送")))
        for message in session.get("messages", []):
            if message.get("role") == "user":
                self._transcript_box.addWidget(
                    _UserBubble(message.get("content", ""), pal))
            else:
                block = _AssistantBlock(message.get("content", ""),
                                        message.get("model") or "学校模型",
                                        pal)
                self._transcript_box.addWidget(block)
        self._transcript_box.addStretch(1)
        self._scroll_to_bottom()

    def _append_user(self, text: str) -> None:
        self._transcript_box.addWidget(_UserBubble(text, _palette()))
        self._scroll_to_bottom()

    def _append_assistant(self, engine_label: str) -> _AssistantBlock:
        block = _AssistantBlock("", engine_label, _palette())
        self._transcript_box.addWidget(block)
        self._scroll_to_bottom()
        return block

    def _scroll_to_bottom(self) -> None:
        bar = self._scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    # ------------------------------------------------------------ 发送
    def _send(self) -> None:
        if self._closed:
            return
        if self._worker is not None:
            # Orca 队列语义：agent 忙时消息排队，本轮结束自动发出
            queued = self._input.toPlainText().strip()
            if queued:
                self._input.clear()
                self._set_status("已排队（当前回答完成后发送）")
                self._queued.append(queued)
            return
        engine, model = self._engine_from_index(
            self._engine_combo.currentIndex())
        text = self._input.toPlainText().strip()
        if not text:
            return
        if not self._session_id:
            self._new_session()
        cfg = load_config()
        if engine == "school":
            key = school_key(cfg)
            if not key:
                self._set_status("学校令牌还没配置——正在打开「设置 → AI 助手」。",
                                 warn=True)
                self.open_settings.emit()
                return

        self._sessions = append_message(self._sessions, self._session_id,
                                        "user", text)
        self._append_user(text)
        self._input.clear()
        self._input.setFixedHeight(44)
        self._stream_text = ""
        label = ("学校模型 · %s" % model if engine == "school"
                 else _engine_label(engine))
        self._active_label = label
        self._stream_bubble = self._append_assistant(label)
        self._cancel = threading.Event()
        self._new_btn.setEnabled(False)
        self._test_btn.setEnabled(False)
        self._send_btn.setText("■")
        self._send_btn.setStyleSheet(
            "QPushButton { color: white; background: %s; border: none;"
            " border-radius: 17px; font-size: 10px; }"
            % theme.DANGER.name())
        self._set_status("正在思考…")
        self._dispatch(engine, model, text,
                       on_done=lambda t, s, pg=self: pg._on_done(t, s),
                       on_fail=lambda m, pg=self: pg._on_failed(m))

    def _dispatch(self, engine: str, model: str, text: str, *,
                  on_done, on_fail) -> None:
        """按引擎分发：学校模型走 messages（完整历史），CLI 拼提示。"""
        self._cancel = threading.Event()
        self._active_session_id = self._session_id
        self._active_label = ("学校模型 · %s" % model if engine == "school"
                              else _engine_label(engine))
        cfg = load_config()
        if engine == "school":
            messages = []
            system = str(cfg.get("system_prompt") or "").strip()
            if system:
                messages.append({"role": "system", "content": system})
            for message in self._current_session().get("messages", [])[-20:]:
                messages.append({"role": message.get("role"),
                                 "content": message.get("content", "")})
            self._worker = _StreamWorker("school", "", self._cancel,
                                         base_url=SCHOOL_BASE,
                                         api_key=school_key(cfg), model=model,
                                         messages=messages, parent=self)
            self._worker.delta.connect(
                lambda d, pg=self: pg._on_delta(d))
        else:
            # CLI 会话化（Orca 逻辑）：带上上一轮的 session_ref（resume），
            # 流式增量回调，完成后把新 ref 存回会话
            prompt = _prompt_with_history(
                str(cfg.get("system_prompt") or ""),
                self._current_session().get("messages", [])[:-1], text)
            refs = (self._current_session().get("refs") or {})
            self._worker = _StreamWorker(engine, prompt, self._cancel,
                                         session_ref=str(refs.get(engine, "")),
                                         parent=self)
            self._worker.delta.connect(
                lambda d, pg=self: pg._on_delta(d))
            self._worker.done.connect(
                lambda t, u, s, pg=self, cb=on_done: cb(t, s))
            self._worker.session_ref_ready.connect(
                lambda ref, pg=self: pg._store_session_ref(engine, ref))
        self._worker.done.connect(
            lambda t, u, s, pg=self, cb=on_done: cb(t, s))
        self._worker.failed.connect(
            lambda msg, pg=self, cb=on_fail: cb(msg))
        self._worker.cancelled.connect(lambda pg=self: pg._on_cancelled())
        self._worker.finished.connect(
            lambda pg=self: pg._on_worker_finished())
        self._worker.start()

    def _store_session_ref(self, engine: str, ref: str) -> None:
        """把 CLI 的会话 id 存进**发起请求**的会话——下一轮用它 resume
        （Orca 的会话延续逻辑：CLI 进程管状态，UI 只存引用）。完成信号
        到达时用户可能已切到别的会话，必须用 dispatch 时的快照。"""
        if not ref or self._closed:
            return
        session_id = self._active_session_id or self._session_id
        if not session_id:
            return
        for session in self._sessions:
            if session.get("id") == session_id:
                refs = dict(session.get("refs") or {})
                refs[engine] = ref
                session["refs"] = refs
        from ...ai import history as ai_history
        ai_history.save_sessions(self._sessions)

    def _on_delta(self, delta: str) -> None:
        if self._closed or self._stream_bubble is None:
            return
        self._stream_text += delta
        self._stream_bubble.append_text(delta)
        self._scroll_to_bottom()

    def _on_done(self, content: str, secs: float) -> None:
        if self._closed:
            return
        sid = self._active_session_id or self._session_id
        label = self._active_label or "学校模型"
        self._sessions = append_message(self._sessions, sid, "assistant",
                                        content, model=label)
        if self._stream_bubble is not None:
            self._stream_bubble.finish(content)
            self._stream_bubble = None
        elif self._session_id == sid:
            # 中途切走又切回来的情况：气泡已经没了，重挂最终回答
            self._render_transcript()
        self._set_status("完成 · %.1f 秒" % secs)
        self._render_sessions()

    def _on_failed(self, message: str) -> None:
        if self._closed:
            return
        if self._stream_bubble is not None:
            self._stream_bubble.finish(self._stream_text or "（失败）")
            self._stream_bubble = None
        self._set_status(message, warn=True)

    def _on_cancelled(self) -> None:
        if self._closed:
            return
        if self._stream_bubble is not None:
            self._stream_bubble.finish(self._stream_text or "（已取消）")
            self._stream_bubble = None
        self._set_status("已取消")

    def _on_worker_finished(self) -> None:
        if self._worker is not None:
            self._worker.deleteLater()
            self._worker = None
        self._cancel = None
        self._new_btn.setEnabled(True)
        self._test_btn.setEnabled(True)
        pal = _palette()
        self._send_btn.setText("↑")
        self._send_btn.setStyleSheet(
            "QPushButton { color: white; background: %s; border: none;"
            " border-radius: 17px; }"
            "QPushButton:hover { background: %s; }"
            % (pal["accent"].name(), pal["accent_hover"].name()))
        self._flush_queued()

    def _flush_queued(self) -> None:
        """Orca 队列语义：忙时排进来的消息在本轮结束后自动发出。"""
        if self._closed or not self._queued:
            return
        text = self._queued.pop(0)
        self._input.setPlainText(text)
        self._send()

    def _stop(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
        self._set_status("正在取消…")

    def _set_status(self, text: str, warn: bool = False) -> None:
        pal = _palette()
        self._status.setText(text)
        self._status.setStyleSheet(
            "color: %s;" % (theme.WARN.name() if warn
                            else pal["text3"].name()))

    # ------------------------------------------------------------ 插件接入
    def set_plugin(self, plugin_id: str, view_id: str = "") -> None:
        self._plugin_id = plugin_id
        self._view_id = view_id or "chat"

    def shutdown(self) -> None:
        self._closed = True
        if self._cancel is not None:
            self._cancel.set()


def _engine_label(engine_id: str) -> str:
    return next((e["label"] for e in found() if e["id"] == engine_id),
                engine_id)


def _drop_children(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.deleteLater()
        elif item.layout() is not None:
            _drop_children(item.layout())
