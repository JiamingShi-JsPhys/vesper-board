"""AI 助手页：自设计聊天界面，驱动本机已认证的 agent CLI。

像 Orca 一样**完全不碰 API key**：引擎是本机装好、各自完成认证的
命令行代理（codex/claude/qwen…），认证在它们的用户配置里。本页只
收集输入、组装提示（含可选系统设定与最近对话）、把引擎调用放到
后台线程、把回答按纯文本渲染——AI 输出按不可信数据对待，永不按
富文本/HTML 渲染，更不会自动执行它建议的任何动作。
"""

from __future__ import annotations

import logging
import threading

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QFont, QKeyEvent
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QScrollArea, QTextEdit, QVBoxLayout, QWidget,
)

from ...ai import (AiCancelled, AiError, SCHOOL_BASE, SCHOOL_KEY_PAGE,
                   SCHOOL_MODELS, SCHOOL_MODEL, append_message, chat, found,
                   load_config, load_sessions, new_session, remove_session,
                   run as run_cli, save_config, school_key, school_model)
from ...settings import Settings
from .. import theme
from ..kit import Card, Page, _hline, _label, _muted
from ..localize import translate
from ..widgets import EmptyState

log = logging.getLogger("wsdock.ai")

_SYSTEM_HINT = ("可选。例如：你是西湖大学的学习助手，回答简洁、"
                "用中文、给结论前先给理由。")
_SEND_LIMIT = 12                # 随提示带上的最近对话条数（引擎无会话态）


def _ghost(text: str, tip: str = ""):
    """行内小按钮：与转换页同款（灰字、悬停浅底）。"""
    from PySide6.QtWidgets import QPushButton
    button = QPushButton(text)
    button.setFont(theme.font(8.5))
    button.setFixedHeight(24)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if tip:
        button.setToolTip(tip)
    button.setStyleSheet(
        "QPushButton { color: __MUTED__; background: transparent;"
        " border: 1px solid __INK12__; border-radius: 12px; padding: 0 10px; }"
        "QPushButton:hover { color: __TEXT__; background: __INK10__; }"
        "QPushButton:disabled { color: __INK18__; border-color: __INK12__; }")
    return button


def _prompt_with_history(system: str, history: list[dict],
                         question: str) -> str:
    """把可选系统设定、最近对话与新问题拼成一段提示。

    agent CLI 各自无会话态（每次调用都是新进程），上下文只能随提示
    走；带最近 _SEND_LIMIT 条，够了——再长该开新会话。
    """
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
    """一个后台线程跑一次引擎调用；结果用信号切回 UI 线程。

    两种引擎走不同的服务层：学校模型是流式对话（delta 逐段回调），
    CLI 引擎是一次非交互进程调用（整段返回）。
    """

    delta = Signal(str)
    done = Signal(str, dict, float)          # 全文, usage, 秒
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
            text, elapsed = run(self._engine, self._prompt,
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
    """三行输入框：Enter 发送，Shift+Enter 换行。"""

    send_requested = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (
                event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.send_requested.emit()
            return
        super().keyPressEvent(event)


class _Bubble(QFrame):
    """一条消息：头部（角色 · 时间）+ 正文。正文永远按纯文本渲染。"""

    def __init__(self, role: str, text: str, *, engine: str = "",
                 streaming: bool = False, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("bubble")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        who = "我" if role == "user" else (
            "AI · %s" % engine if engine else "AI")
        box = QVBoxLayout(self)
        box.setContentsMargins(12, 8, 12, 8)
        box.setSpacing(4)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(_label(who, 8, weight=QFont.Weight.DemiBold))
        head.addStretch(1)
        box.addLayout(head)
        self._body = QLabel(text or ("…" if streaming else ""))
        self._body.setTextFormat(Qt.TextFormat.PlainText)
        self._body.setWordWrap(True)
        self._body.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        self._body.setFont(theme.font(8.5))
        box.addWidget(self._body)

    def append_text(self, delta: str) -> None:
        self._body.setText(self._body.text() + delta)

    def finish(self, text: str) -> None:
        self._body.setText(text)


class AiChatPage(Page):
    """AI 助手：驱动本机 agent CLI 的对话页（宿主实现，插件只声明视图）。"""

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
        self._stream_bubble: _Bubble | None = None
        self._stream_text = ""
        self._build()
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    # ---------------------------------------------------------------- 组装
    def _build(self) -> None:
        self._new_btn = self.add_action("新会话", self._new_session)
        self._stop_btn = self.add_action("停止", self._stop)
        self._stop_btn.setEnabled(False)

        card = Card()
        card.body.addWidget(self._build_session_row())
        card.body.addWidget(_hline())
        card.body.addWidget(self._build_engine_rows())
        self.body.addWidget(card)

        self.body.addWidget(self._build_transcript())
        self.body.addWidget(self._build_input())

        self._render_sessions()
        self._load_engine_widgets()
        self._render_transcript()
        self._refresh_engine_status()

    def _build_session_row(self) -> QWidget:
        row = QHBoxLayout()
        row.setSpacing(8)
        self._session_combo = QComboBox()
        self._session_combo.setFont(theme.font(8.5))
        self._session_combo.setFixedHeight(30)
        self._session_combo.currentIndexChanged.connect(
            lambda _i, pg=self: pg._on_session_changed())
        row.addWidget(self._session_combo, 1)
        self._del_session_btn = _ghost("删除", "删除当前会话及其全部消息")
        self._del_session_btn.clicked.connect(self._delete_session)
        row.addWidget(self._del_session_btn)
        holder = QWidget()
        holder.setLayout(row)
        return holder

    def _build_engine_rows(self) -> QWidget:
        box = QVBoxLayout()
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)

        erow = QHBoxLayout()
        erow.setSpacing(10)
        elabel = _label("引擎", 9)
        elabel.setFixedWidth(72)
        erow.addWidget(elabel, 0, Qt.AlignmentFlag.AlignVCenter)
        controls = QHBoxLayout()
        controls.setSpacing(8)
        self._engine_combo = QComboBox()
        self._engine_combo.setFont(theme.font(8.5))
        self._engine_combo.setFixedHeight(30)
        # 默认引擎：学校模型（校园网/VPN 内可达）。CLI 引擎是可选补充。
        self._engine_combo.addItem("学校模型", "school")
        for engine in found():
            self._engine_combo.addItem(engine["label"], engine["id"])
        self._engine_combo.currentIndexChanged.connect(
            lambda _i, pg=self: pg._on_engine_changed())
        controls.addWidget(self._engine_combo, 1)
        self._test_btn = _ghost("测试", "发一条最小消息验证引擎可用")
        self._test_btn.clicked.connect(self._test_engine)
        controls.addWidget(self._test_btn)
        erow.addLayout(controls, 1)
        box.addLayout(erow)

        # ---- 学校模型专属：模型选择 + NewAPI 令牌（学校自动发放）
        self._school_rows = QWidget()
        sbox = QVBoxLayout(self._school_rows)
        sbox.setContentsMargins(0, 0, 0, 0)
        sbox.setSpacing(0)

        mrow = QHBoxLayout()
        mrow.setSpacing(10)
        mlabel = _label("模型", 9)
        mlabel.setFixedWidth(72)
        mrow.addWidget(mlabel, 0, Qt.AlignmentFlag.AlignVCenter)
        self._school_model_combo = QComboBox()
        self._school_model_combo.setFont(theme.font(8.5))
        self._school_model_combo.setFixedHeight(30)
        for model in SCHOOL_MODELS:
            # 官方目录：模型 id + 官方名（Westlake DeepSeek V4.1 Flash …）
            self._school_model_combo.addItem(
                "%s · %s" % (model["id"], model["name"]), model["id"])
        self._school_model_combo.currentIndexChanged.connect(
            lambda _i, pg=self: pg._on_school_changed())
        mrow.addWidget(self._school_model_combo, 1)
        sbox.addLayout(mrow)

        krow = QHBoxLayout()
        krow.setSpacing(10)
        klabel = _label("令牌", 9)
        klabel.setFixedWidth(72)
        krow.addWidget(klabel, 0, Qt.AlignmentFlag.AlignVCenter)
        self._school_key_edit = QLineEdit()
        self._school_key_edit.setFont(theme.font(8.5))
        self._school_key_edit.setFixedHeight(30)
        self._school_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._school_key_edit.setPlaceholderText(
            "学校 NewAPI 令牌（粘贴一次，加密保存）")
        self._school_key_edit.editingFinished.connect(
            lambda pg=self: pg._on_school_changed())
        krow.addWidget(self._school_key_edit, 1)
        self._get_key_btn = _ghost("获取令牌",
                                   "打开学校的发钥页面，需校园网/VPN 与校内登录")
        self._get_key_btn.clicked.connect(self._open_key_page)
        krow.addWidget(self._get_key_btn)
        sbox.addLayout(krow)
        box.addWidget(self._school_rows)

        srow2 = QHBoxLayout()
        srow2.setSpacing(10)
        slabel2 = _label("系统提示", 9)
        slabel2.setFixedWidth(72)
        srow2.addWidget(slabel2, 0, Qt.AlignmentFlag.AlignVCenter)
        self._system_edit = QLineEdit()
        self._system_edit.setFont(theme.font(8.5))
        self._system_edit.setFixedHeight(30)
        self._system_edit.setPlaceholderText(_SYSTEM_HINT)
        self._system_edit.editingFinished.connect(
            lambda pg=self: pg._on_system_changed())
        srow2.addWidget(self._system_edit, 1)
        box.addLayout(srow2)

        note = _muted("学校模型走 hpc-api.westlake.edu.cn，校园网/VPN 内可达；"
                      "本应用不保存、也不需要任何商业密钥。CLI 引擎的登录在"
                      "它们自己的配置里。", 8)
        note.setWordWrap(True)
        box.addWidget(note)

        holder = QWidget()
        holder.setLayout(box)
        return holder

    def _build_transcript(self) -> QWidget:
        self._transcript_host = QWidget()
        self._transcript_box = QVBoxLayout(self._transcript_host)
        self._transcript_box.setContentsMargins(0, 0, 0, 0)
        self._transcript_box.setSpacing(8)
        self._transcript_box.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(self._transcript_host)
        scroll.setMinimumHeight(220)
        scroll.setStyleSheet("background: transparent;")
        self._scroll = scroll
        return scroll

    def _build_input(self) -> QWidget:
        box = QVBoxLayout()
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(6)
        self._input = _ChatInput()
        self._input.setFont(theme.font(8.5))
        self._input.setFixedHeight(68)
        self._input.setPlaceholderText(
            translate("问点什么…（Enter 发送，Shift+Enter 换行）"))
        self._input.setStyleSheet(
            "QTextEdit { background: __INK8__; border: 1px solid __INK18__;"
            " border-radius: 10px; padding: 6px 10px; color: __TEXT__; }")
        self._input.send_requested.connect(self._send)
        box.addWidget(self._input)
        row = QHBoxLayout()
        row.setSpacing(8)
        self._status = _muted("", 8)
        row.addWidget(self._status, 1)
        self._send_btn = self._pill("发送", self._send, primary=True)
        row.addWidget(self._send_btn)
        box.addLayout(row)
        holder = QWidget()
        holder.setLayout(box)
        return holder

    def _pill(self, text: str, slot, primary: bool = False):
        from PySide6.QtWidgets import QPushButton
        btn = QPushButton(text)
        btn.setFont(theme.font(8.5))
        btn.setFixedHeight(30)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if primary:
            btn.setStyleSheet(
                "QPushButton { color: white; background: %s;"
                % theme.ACCENT.name()
                + " border: none; border-radius: 15px; padding: 0 18px; }"
                "QPushButton:hover { background: %s; }" % theme.accent_hover()
                + "QPushButton:disabled { background: __INK18__;"
                " color: __TEXT__; }")
        else:
            btn.setStyleSheet(
                "QPushButton { color: __TEXT__; background: __INK10__;"
                " border: 1px solid __INK18__; border-radius: 15px;"
                " padding: 0 14px; }"
                "QPushButton:hover { background: __INK20__; }")
        btn.clicked.connect(slot)
        return btn

    def _set_status(self, text: str, warn: bool = False) -> None:
        self._status.setText(text)
        self._status.setStyleSheet(
            "color: %s;" % (theme.WARN.name() if warn
                            else theme.TEXT_MUTED.name()))

    # ------------------------------------------------------------ 引擎
    def _refresh_engine_status(self) -> None:
        """回填持久化的引擎选择与学校配置。which 是纯内存操作，不阻塞。"""
        self._engine_combo.blockSignals(True)
        try:
            wanted = str(self._cfg.get("engine") or "school")
            index = next((i for i in range(self._engine_combo.count())
                          if self._engine_combo.itemData(i) == wanted), 0)
            self._engine_combo.setCurrentIndex(index)
        finally:
            self._engine_combo.blockSignals(False)
        school = self._cfg.get("school") or {}
        self._school_key_edit.setText(str(school.get("key") or ""))
        model = str(school.get("model") or SCHOOL_MODEL)
        sindex = next((i for i in range(self._school_model_combo.count())
                       if self._school_model_combo.itemData(i) == model), 0)
        self._school_model_combo.setCurrentIndex(sindex)
        self._system_edit.setText(str(self._cfg.get("system_prompt") or ""))
        self._update_school_rows()
        self._render_sessions()

    def _update_school_rows(self) -> None:
        self._school_rows.setVisible(
            str(self._engine_combo.currentData() or "") == "school")

    def _on_engine_changed(self) -> None:
        if self._closed:
            return
        self._cfg["engine"] = str(self._engine_combo.currentData() or "school")
        save_config(self._cfg)
        self._update_school_rows()

    def _on_school_changed(self) -> None:
        if self._closed:
            return
        school = self._cfg.setdefault("school", {})
        school["key"] = self._school_key_edit.text().strip()
        school["model"] = str(self._school_model_combo.currentData()
                              or SCHOOL_MODEL)
        save_config(self._cfg)

    def _open_key_page(self) -> None:
        """打开学校的发钥页面：学校 SSO 登录后自动发放 NewAPI 令牌。"""
        from PySide6.QtGui import QDesktopServices, QUrl
        QDesktopServices.openUrl(QUrl(SCHOOL_KEY_PAGE))
        self._set_status("浏览器已打开发钥页：登录后复制令牌，粘贴到上面。")

    def _on_system_changed(self) -> None:
        if self._closed:
            return
        self._cfg["system_prompt"] = self._system_edit.text().strip()
        save_config(self._cfg)

    def _load_engine_widgets(self) -> None:
        """把持久化的引擎选择回填；构建与切换时各调一次。"""
        self._system_edit.setText(str(self._cfg.get("system_prompt") or ""))

    def _test_engine(self) -> None:
        engine = str(self._engine_combo.currentData() or "school")
        if self._worker is not None:
            return
        if engine == "school":
            key = school_key(self._cfg)
            if not key:
                self._set_status("先点「获取令牌」粘贴学校令牌", warn=True)
                return
            self._test_btn.setEnabled(False)
            self._set_status("测试中…（发一条最小消息）")
            self._run_school([{"role": "user", "content": "只回复两个字符：OK"}],
                             on_done=lambda text, secs, pg=self: pg._on_test_ok(
                                 text, secs),
                             on_fail=lambda msg, pg=self: pg._on_test_fail(msg))
            return
        self._test_btn.setEnabled(False)
        self._set_status("测试中…（发一条最小消息）")
        self._run_cli(engine, "只回复两个字符：OK",
                      on_done=lambda text, secs, pg=self: pg._on_test_ok(
                          text, secs),
                      on_fail=lambda msg, pg=self: pg._on_test_fail(msg))

    def _on_test_ok(self, text: str, secs: float) -> None:
        self._test_btn.setEnabled(True)
        self._set_status("引擎正常 · %.1f 秒 · 回复：%s"
                         % (secs, text[:40]))

    def _on_test_fail(self, message: str) -> None:
        self._test_btn.setEnabled(True)
        self._set_status(message, warn=True)

    # ------------------------------------------------------------ 会话
    def _render_sessions(self) -> None:
        self._session_combo.blockSignals(True)
        try:
            self._session_combo.clear()
            if not self._sessions:
                self._session_combo.addItem(translate("（还没有会话）"), "")
            for session in self._sessions:
                count = len(session.get("messages", []))
                self._session_combo.addItem(
                    "%s · %d 条" % (session.get("title", "新会话"), count),
                    session.get("id"))
            index = next((i for i in range(self._session_combo.count())
                          if self._session_combo.itemData(i) == self._session_id),
                         0)
            self._session_combo.setCurrentIndex(index)
        finally:
            self._session_combo.blockSignals(False)
        self._del_session_btn.setEnabled(bool(self._sessions))

    def _on_session_changed(self) -> None:
        self._session_id = str(self._session_combo.currentData() or "")
        self._render_transcript()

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

    # ------------------------------------------------------------ 气泡流
    def _render_transcript(self) -> None:
        _drop_children(self._transcript_box)
        session = self._current_session()
        if not session or not session.get("messages"):
            self._transcript_box.addWidget(EmptyState(
                translate("还没有对话"), translate("问点什么，Enter 发送")))
        for message in session.get("messages", []):
            bubble = _Bubble(message.get("role", "assistant"),
                             message.get("content", ""),
                             engine=message.get("model", ""))
            self._transcript_box.addWidget(bubble)
        self._transcript_box.addStretch(1)
        self._scroll_to_bottom()

    def _append_bubble(self, role: str, text: str, *,
                       engine: str = "", streaming: bool = False) -> _Bubble:
        bubble = _Bubble(role, text, engine=engine, streaming=streaming)
        self._transcript_box.insertWidget(self._transcript_box.count() - 1,
                                          bubble)
        self._scroll_to_bottom()
        return bubble

    def _scroll_to_bottom(self) -> None:
        bar = self._scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    # ------------------------------------------------------------ 发送
    def _send(self) -> None:
        if self._worker is not None:
            return
        engine = str(self._engine_combo.currentData() or "school")
        text = self._input.toPlainText().strip()
        if not text:
            return
        if not self._session_id:
            self._new_session()

        if engine == "school":
            key = school_key(self._cfg)
            if not key:
                self._set_status("先点「获取令牌」粘贴学校令牌（只粘贴一次）",
                                 warn=True)
                return
            model = school_model(self._cfg)
        else:
            model = ""

        # 用户消息先落会话与气泡
        self._sessions = append_message(self._sessions, self._session_id,
                                        "user", text)
        session = self._current_session()
        self._append_bubble("user", text)
        self._input.clear()
        self._stream_text = ""
        self._stream_bubble = self._append_bubble("assistant", "",
                                                  engine=_engine_label(engine),
                                                  streaming=True)
        self._cancel = threading.Event()
        self._send_btn.setEnabled(False)
        self._stop_btn.setEnabled(True)

        if engine == "school":
            # 学校模型是真对话接口：系统提示 + 完整历史直接进 messages
            messages = []
            system = str(self._cfg.get("system_prompt") or "").strip()
            if system:
                messages.append({"role": "system", "content": system})
            for message in session.get("messages", [])[-20:]:
                messages.append({"role": message.get("role"),
                                 "content": message.get("content", "")})
            self._set_status("正在思考…（学校模型 · %s）" % model)
            self._run_school(messages, key, model,
                             on_done=lambda t, s, pg=self: pg._on_done(t, s),
                             on_fail=lambda msg, pg=self: pg._on_failed(msg))
            return

        # CLI 引擎无会话态：提示 = 系统设定 + 最近对话 + 新问题
        self._set_status("正在思考…（%s · 可能要几十秒）"
                         % _engine_label(engine))
        prompt = _prompt_with_history(
            str(self._cfg.get("system_prompt") or ""),
            session.get("messages", [])[:-1], text)
        self._run_cli(engine, prompt,
                      on_done=lambda t, s, pg=self: pg._on_done(t, s),
                      on_fail=lambda msg, pg=self: pg._on_failed(msg))

    def _run_school(self, prompt_or_messages, key: str, model: str, *,
                    on_done, on_fail) -> None:
        """学校模型：messages 形式（真对话接口，流式增量实时上屏）。"""
        self._cancel = threading.Event()
        self._worker = _StreamWorker("school", "", self._cancel,
                                     base_url=SCHOOL_BASE, api_key=key,
                                     model=model,
                                     messages=prompt_or_messages, parent=self)
        self._worker.delta.connect(
            lambda d, pg=self: pg._on_delta(d))
        self._worker.done.connect(
            lambda text, usage, secs, pg=self, cb=on_done: cb(text, secs))
        self._worker.failed.connect(
            lambda msg, pg=self, cb=on_fail: cb(msg))
        self._worker.cancelled.connect(
            lambda pg=self: pg._on_cancelled())
        self._worker.finished.connect(
            lambda pg=self: pg._on_worker_finished())
        self._worker.start()

    def _run_cli(self, engine: str, prompt: str, *, on_done, on_fail) -> None:
        """CLI 引擎：一次非交互进程调用，整段返回。"""
        self._cancel = threading.Event()
        self._worker = _StreamWorker(engine, prompt, self._cancel, parent=self)
        self._worker.done.connect(
            lambda text, secs, pg=self, cb=on_done: cb(text, secs))
        self._worker.failed.connect(
            lambda msg, pg=self, cb=on_fail: cb(msg))
        self._worker.cancelled.connect(
            lambda pg=self: pg._on_cancelled())
        self._worker.finished.connect(
            lambda pg=self: pg._on_worker_finished())
        self._worker.start()

    def _on_done(self, content: str, secs: float) -> None:
        if self._closed:
            return
        engine = _engine_label(str(self._engine_combo.currentData() or ""))
        self._sessions = append_message(self._sessions, self._session_id,
                                        "assistant", content, model=engine)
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
        self._send_btn.setEnabled(True)
        self._stop_btn.setEnabled(False)

    def _stop(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
        self._set_status("正在取消…")

    # ------------------------------------------------------------ 插件接入
    def set_plugin(self, plugin_id: str, view_id: str = "") -> None:
        """与转换页同款的接入点：路由只把 id 递过来，页面不依赖它。"""
        self._plugin_id = plugin_id
        self._view_id = view_id or "chat"

    def shutdown(self) -> None:
        self._closed = True
        if self._cancel is not None:
            self._cancel.set()


def _engine_label(engine_id: str) -> str:
    return "学校模型" if engine_id == "school" else next(
        (e["label"] for e in found() if e["id"] == engine_id), engine_id)


def _drop_children(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.deleteLater()
        elif item.layout() is not None:
            _drop_children(item.layout())
