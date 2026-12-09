"""AI 助手页：学校模型（默认且唯一）的对话界面，DSH Desktop 风格。

配置（模型 / 令牌 / 系统提示）在宿主的「设置 → AI 助手」分区，本页
只负责对话：侧栏管会话，主区管消息流。发送时才读取最新配置——设置
页改完立即生效，不需要信号同步。

视觉规范取自 DSW design-platform.css（见 _palette）；AI 输出按不可信
数据渲染，永不自动执行它建议的动作。
"""

from __future__ import annotations

import logging
import threading

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor, QFont, QKeyEvent
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton,
    QScrollArea, QTextEdit, QVBoxLayout, QWidget,
)

from ...ai import (AiCancelled, AiError, SCHOOL_BASE, SCHOOL_MODEL,
                   append_message, chat, load_config, load_sessions,
                   new_session, remove_session, school_key, school_model)
from ...settings import Settings
from .. import theme
from ..kit import Page, _hline, _label, _muted
from ..localize import translate
from ..widgets import EmptyState

log = logging.getLogger("wsdock.ai")

_SEND_LIMIT = 12                # CLI 引擎随提示携带的最近对话条数


def _palette() -> dict:
    """DSW design-platform.css 的暗/亮两套色值（随主题切换）。"""
    light = theme.is_light()
    if light:
        return {
            "bg": QColor(255, 255, 255), "side": QColor(250, 250, 250),
            "bubble": QColor(237, 243, 254), "bubble_text": QColor(26, 32, 44),
            "composer": QColor(255, 255, 255),
            "text": QColor(26, 32, 44), "text2": QColor(54, 64, 80),
            "text3": QColor(92, 104, 122),
            "border": QColor(0, 0, 0, 10), "hover": QColor(0, 0, 0, 6),
            "selected": QColor(0, 0, 0, 12), "accent": QColor(86, 134, 254),
        }
    return {
        "bg": QColor(21, 21, 23), "side": QColor(35, 35, 36),
        "bubble": QColor(44, 44, 46), "bubble_text": QColor(245, 245, 247),
        "composer": QColor(44, 44, 46),
        "text": QColor(245, 245, 247), "text2": QColor(207, 211, 214),
        "text3": QColor(173, 178, 184),
        "border": QColor(255, 255, 255, 15), "hover": QColor(255, 255, 255, 10),
        "selected": QColor(255, 255, 255, 18), "accent": QColor(86, 134, 254),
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


def _prompt_with_history(system: str, history: list[dict],
                         question: str) -> str:
    """CLI 引擎无会话态：系统设定 + 最近对话随提示走。"""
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


class _StreamWorker(QThread):
    """后台线程：学校模型走流式对话，CLI 引擎走一次进程调用。"""

    delta = Signal(str)
    done = Signal(str, dict, float)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, engine: str, prompt: str, cancel,
                 *, base_url: str = "", api_key: str = "", model: str = "",
                 messages: list[dict] | None = None, parent=None) -> None:
        super().__init__(parent)
        self._engine = engine
        self._prompt = prompt
        self._cancel = cancel
        self._base = base_url
        self._key = api_key
        self._model = model
        self._messages = messages or []

    def run(self) -> None:                  # noqa: D401 - Qt 入口
        if self._engine == "school":
            self._run_school()
            return
        try:
            from ...ai import run as run_cli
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
    """侧栏会话行：标题 + 时间，选中高亮，可点选。"""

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
    """用户消息：右对齐圆角气泡（DSW specific-bubble 规范）。"""

    def __init__(self, text: str, palette: dict, parent=None) -> None:
        super().__init__(parent)
        box = QHBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.addStretch(1)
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
        body.setStyleSheet(f"color: {palette['bubble_text'].name()};")
        inner.addWidget(body)
        box.addWidget(card)


class _AssistantBlock(QWidget):
    """AI 回答：全宽纯文本（无气泡框），小字头部标注引擎。"""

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

    def append_text(self, delta: str) -> None:
        self._body.setText(self._body.text() + delta)

    def finish(self, text: str) -> None:
        self._body.setText(text)


class AiChatPage(Page):
    """AI 助手：学校模型对话页（宿主实现，插件只声明视图）。

    配置在宿主「设置 → AI 助手」；本页缺令牌时发 open_settings 信号，
    由外壳把用户带到设置页。
    """

    open_settings = Signal()

    def __init__(self, registry=None, settings: Settings | None = None,
                 parent=None) -> None:
        super().__init__("AI 助手", "", parent)
        self.registry = registry
        self._settings = settings or Settings.load()
        self._plugin_id = ""
        self._sessions = load_sessions()
        self._session_id = self._sessions[0]["id"] if self._sessions else None
        self._worker: _StreamWorker | None = None
        self._cancel: threading.Event | None = None
        self._closed = False
        self._stream_bubble: _AssistantBlock | None = None
        self._stream_text = ""
        self._rows: dict[str, _SessionRow] = {}
        self._build()
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    # ---------------------------------------------------------------- 组装
    def _build(self) -> None:
        self._new_btn = self.add_action("新会话", self._new_session)
        self._stop_btn = self.add_action("停止", self._stop)
        self._stop_btn.setEnabled(False)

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
        box.setContentsMargins(10, 10, 10, 10)
        box.setSpacing(6)

        new_btn = QPushButton("＋ 新会话")
        new_btn.setFont(theme.font(8.5))
        new_btn.setFixedHeight(34)
        new_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        new_btn.setStyleSheet(
            "QPushButton { color: %s; background: %s;"
            " border: 1px solid %s; border-radius: 10px; }"
            "QPushButton:hover { background: %s; }"
            % (pal["text"].name(), pal["composer"].name(),
               pal["border"].name(), pal["hover"].name()))
        new_btn.clicked.connect(self._new_session)
        box.addWidget(new_btn)

        head = QHBoxLayout()
        head.setSpacing(6)
        self._session_count = _muted(translate("会话"), 8)
        head.addWidget(self._session_count)
        head.addStretch(1)
        self._del_btn = _ghost(translate("删除"), translate(
            "删除当前会话及其全部消息"))
        self._del_btn.setEnabled(False)
        self._del_btn.clicked.connect(self._delete_session)
        head.addWidget(self._del_btn)
        box.addLayout(head)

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

        box.addWidget(_hline())
        hint = _muted("模型与令牌在「设置 → AI 助手」里配置。", 8)
        hint.setWordWrap(True)
        box.addWidget(hint)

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
        top.setContentsMargins(16, 10, 16, 10)
        top.setSpacing(10)
        self._title_label = QLabel("")
        self._title_label.setFont(theme.font(9, QFont.Weight.DemiBold))
        self._title_label.setStyleSheet(f"color: {pal['text'].name()};")
        top.addWidget(self._title_label, 1)
        self._model_chip = _muted("", 8)
        top.addWidget(self._model_chip)
        box.addLayout(top)
        box.addWidget(_hline())

        self._transcript_host = QWidget()
        self._transcript_box = QVBoxLayout(self._transcript_host)
        self._transcript_box.setContentsMargins(16, 16, 16, 16)
        self._transcript_box.setSpacing(12)
        self._transcript_box.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(self._transcript_host)
        scroll.setStyleSheet("background: transparent;")
        self._scroll = scroll
        box.addWidget(scroll, 1)

        composer = QFrame()
        composer.setObjectName("composer")
        composer.setStyleSheet(
            "QFrame#composer { background: %s; border: 1px solid %s;"
            " border-radius: 16px; }"
            % (pal["composer"].name(), pal["border"].name()))
        cbox = QVBoxLayout(composer)
        cbox.setContentsMargins(12, 10, 12, 10)
        cbox.setSpacing(6)
        self._input = _ChatInput()
        self._input.setFont(theme.font(8.5))
        self._input.setFixedHeight(54)
        self._input.setPlaceholderText(
            translate("给 AI 发消息… Enter 发送"))
        self._input.setStyleSheet(
            "QTextEdit { background: transparent; border: none;"
            " color: %s; }" % pal["text"].name())
        self._input.send_requested.connect(self._send)
        cbox.addWidget(self._input)
        crow = QHBoxLayout()
        crow.setSpacing(6)
        crow.addStretch(1)
        self._send_btn = QPushButton("↑")
        self._send_btn.setFixedSize(36, 36)
        self._send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._send_btn.setFont(theme.font(9, QFont.Weight.DemiBold))
        self._send_btn.setStyleSheet(
            "QPushButton { color: white; background: %s; border: none;"
            " border-radius: 18px; }"
            "QPushButton:hover { background: %s; }"
            % (pal["accent"].name(), QColor(104, 148, 254).name()))
        self._send_btn.clicked.connect(self._send)
        crow.addWidget(self._send_btn)
        cbox.addLayout(crow)
        card_holder = QWidget()
        card_holder.setLayout(cbox)
        box.addWidget(card_holder)

        self._status = QLabel("")
        self._status.setFont(theme.font(7.5))
        self._status.setStyleSheet(f"color: {pal['text3'].name()};")
        status_row = QHBoxLayout()
        status_row.setContentsMargins(16, 4, 16, 6)
        status_row.addWidget(self._status, 1)
        box.addLayout(status_row)
        return pane

    # ------------------------------------------------------------ 会话
    def _render_sessions(self) -> None:
        pal = _palette()
        _drop_children(self._session_list)
        self._rows.clear()
        for session in self._sessions:
            row = _SessionRow(session.get("id", ""),
                              session.get("title", "新会话"),
                              session.get("created", ""), pal)
            row.selected.connect(self._select_session)
            self._session_list.insertWidget(
                self._session_list.count() - 1, row)
            self._rows[session.get("id", "")] = row
            if session.get("id") == self._session_id:
                row.set_selected(True, pal)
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
        self._model_chip.setText(
            "学校模型 · %s" % school_model(load_config()))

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
            QMessageBox.Icon.Question, "删除会话",
            "删除「%s」和它的全部消息？删除后无法恢复。"
            % (session or {}).get("title", "新会话"), parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        yes = box.addButton("删除", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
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
                self._transcript_box.addWidget(_AssistantBlock(
                    message.get("content", ""),
                    message.get("model") or "学校模型", pal))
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
        if self._worker is not None:
            return
        text = self._input.toPlainText().strip()
        if not text:
            return
        if not self._session_id:
            self._new_session()
        # 每次发送都读最新配置：设置页改完立即生效，无需信号同步。
        cfg = load_config()
        key = school_key(cfg)
        model = school_model(cfg)
        if not key:
            self._set_status("学校令牌还没配置——正在打开「设置 → AI 助手」。",
                             warn=True)
            self.open_settings.emit()
            return

        self._sessions = append_message(self._sessions, self._session_id,
                                        "user", text)
        self._append_user(text)
        self._input.clear()
        self._stream_text = ""
        self._stream_bubble = self._append_assistant("学校模型 · %s" % model)
        self._cancel = threading.Event()
        self._new_btn.setEnabled(False)
        self._send_btn.setText("■")
        self._send_btn.setStyleSheet(
            "QPushButton { color: white; background: %s; border: none;"
            " border-radius: 18px; font-size: 10px; }"
            % theme.DANGER.name())
        self._set_status("正在思考…（学校模型 · %s）" % model)

        messages = []
        system = str(cfg.get("system_prompt") or "").strip()
        if system:
            messages.append({"role": "system", "content": system})
        for message in self._current_session().get("messages", [])[-20:]:
            messages.append({"role": message.get("role"),
                             "content": message.get("content", "")})
        self._cancel = threading.Event()
        self._worker = _StreamWorker("school", "", self._cancel,
                                     base_url=SCHOOL_BASE, api_key=key,
                                     model=model, messages=messages,
                                     parent=self)
        self._worker.delta.connect(lambda d, pg=self: pg._on_delta(d))
        self._worker.done.connect(
            lambda t, u, s, pg=self: pg._on_done(t, s))
        self._worker.failed.connect(lambda m, pg=self: pg._on_failed(m))
        self._worker.cancelled.connect(lambda pg=self: pg._on_cancelled())
        self._worker.finished.connect(
            lambda pg=self: pg._on_worker_finished())
        self._worker.start()

    def _on_delta(self, delta: str) -> None:
        if self._closed or self._stream_bubble is None:
            return
        self._stream_text += delta
        self._stream_bubble.append_text(delta)
        self._scroll_to_bottom()

    def _on_done(self, content: str, secs: float) -> None:
        if self._closed:
            return
        self._sessions = append_message(self._sessions, self._session_id,
                                        "assistant", content,
                                        model="学校模型")
        if self._stream_bubble is not None:
            self._stream_bubble.finish(content)
            self._stream_bubble = None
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
        pal = _palette()
        self._send_btn.setText("↑")
        self._send_btn.setStyleSheet(
            "QPushButton { color: white; background: %s; border: none;"
            " border-radius: 18px; }"
            "QPushButton:hover { background: %s; }"
            % (pal["accent"].name(), QColor(104, 148, 254).name()))
        self._stop_btn.setEnabled(False)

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
    return "学校模型" if engine_id == "school" else engine_id


def _drop_children(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.deleteLater()
        elif item.layout() is not None:
            _drop_children(item.layout())
