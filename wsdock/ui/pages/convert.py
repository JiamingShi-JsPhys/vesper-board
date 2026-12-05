"""文件转换页。

界面是宿主的：文件队列、目标格式、输出目录、进度、取消都在这里。真正碰文件
和进程的是 `wsdock.convert`，插件只提供「有哪些目标格式可选」这一份声明。
这样插件坏掉最多让这张页面变空，不会把宿主拖下水。
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from PySide6.QtCore import QThread, QTimer, Signal, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QHBoxLayout, QMessageBox,
    QPushButton, QVBoxLayout,
)

from ... import convert as convert_service, paths
from ...settings import Settings
from .. import theme
from ..kit import Card, CardRow, Page, _drop_layout, _hline, _label, _muted
from ..localize import translate
from ..widgets import EmptyState

log = logging.getLogger("wsdock.convert")

FALLBACK_TARGETS = (
    ("PDF", "pdf"), ("PNG", "png"), ("JPG", "jpg"), ("WEBP", "webp"),
    ("DOCX", "docx"), ("XLSX", "xlsx"), ("PPTX", "pptx"),
    ("MP3", "mp3"), ("MP4", "mp4"),
)
_STATE = {"wait": "等待", "running": "转换中", "done": "完成",
          "failed": "失败", "cancelled": "已取消"}
_FINISHED = ("done", "failed", "cancelled")
_ORPHANS: list = []          # 退出前没等到的线程，留给进程回收


def _size(count: int) -> str:
    value = float(max(0, count))
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            if unit == "B":
                return "%d %s" % (value, unit)
            return "%.1f %s" % (value, unit)
        value /= 1024
    return "%.1f GB" % value


def _short(path: Path, keep: int = 44) -> str:
    text = str(path)
    return text if len(text) <= keep else "…" + text[-(keep - 1):]


def _ghost(text: str, tip: str = "") -> QPushButton:
    """行内小按钮：默认灰，悬停变浅底；删除类按钮由调用方自己接信号。"""
    button = QPushButton(text)
    button.setFont(theme.font(9))
    button.setFixedHeight(24)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if tip:
        button.setToolTip(tip)
    button.setStyleSheet(
        "QPushButton { color: __MUTED__; background: transparent;"
        " border: 1px solid transparent; border-radius: 12px; padding: 0 6px; }"
        "QPushButton:hover { color: %s; background: __INK10__; }"
        "QPushButton:disabled { color: __INK18__; background: transparent; }"
        % theme.DANGER.name())
    return button


class _Worker(QThread):
    """一个后台线程跑完整个队列；进度按文件逐个发回界面。"""

    one_started = Signal(object)
    one_done = Signal(object)
    failed = Signal(str)

    def __init__(self, tool, jobs, out_dir, cancel, parent=None) -> None:
        super().__init__(parent)
        self._tool = tool
        self._jobs = jobs
        self._out_dir = out_dir
        self._cancel = cancel

    def run(self) -> None:                       # noqa: D401 - Qt 入口
        try:
            convert_service.convert_many(
                self._tool, self._jobs, self._out_dir, cancel=self._cancel,
                on_start=self.one_started.emit, on_done=self.one_done.emit)
        except Exception as exc:                 # noqa: BLE001 - 线程里必须兜住
            self.failed.emit("%s: %s" % (type(exc).__name__, exc))


class _FileRow(CardRow):
    """队列里的一行：右侧的 × 只把文件移出列表，**不删磁盘文件**。"""

    removed = Signal(object)

    def __init__(self, path: Path, meta: str, note: str,
                 note_color=None, can_remove: bool = True) -> None:
        super().__init__(path.name, meta, note=note, note_color=note_color,
                         interactive=False, elide=True)
        button = _ghost("×", "从列表移除（不会删除原文件）")
        button.setFixedWidth(26)
        button.setEnabled(can_remove)
        button.clicked.connect(lambda: self.removed.emit(path))
        self.layout().addWidget(button)


class _HistoryRow(CardRow):
    """一条历史记录：点行打开输出目录，× 只删记录。"""

    removed = Signal(str)

    def __init__(self, record: dict) -> None:
        failed = record.get("state") == "failed"
        engine = record.get("engine") or ""
        meta = "→ %s · %s%s" % (record.get("target") or "?",
                                record.get("time") or "",
                                (" · " + engine) if engine else "")
        note = "失败" if failed else "完成"
        super().__init__(str(record.get("name") or "?"), meta, note=note,
                         note_color=(theme.DANGER if failed else theme.TEXT_MUTED),
                         interactive=True, elide=True)
        if failed and record.get("error"):
            self.setToolTip(str(record["error"]))
        button = _ghost("×", "删除这条记录（不会删除输出文件）")
        button.setFixedWidth(26)
        button.clicked.connect(lambda: self.removed.emit(str(record.get("id"))))
        self.layout().addWidget(button)


class ConvertPage(Page):
    def __init__(self, registry=None, settings: Settings | None = None,
                 parent=None) -> None:
        super().__init__("文件转换", "", parent)
        self.registry = registry
        self._settings = settings or Settings.load()
        self._plugin_id = ""
        self._view_id = ""
        self._engine = None
        self._files: list[Path] = []
        self._state: dict[Path, str] = {}
        self._note: dict[Path, str] = {}
        self._worker: _Worker | None = None
        self._cancel = threading.Event()
        self._closed = False
        self._targets: list[tuple[str, str]] = list(FALLBACK_TARGETS)
        self._probed = None          # 上次探测用的 explicit 路径，避免每次导航都跑进程
        self._history: list[dict] = convert_service.history.load()

        self._add_btn = self.add_action("添加文件", self._pick_files)
        self._start_btn = self.add_action("开始", self._start_all)
        self._stop_btn = self.add_action("停止", self._stop_all)
        self._clear_btn = self.add_action("清空列表", self._clear_files)
        self._stop_btn.setEnabled(False)

        self._build()
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    # ---------------------------------------------------------------- 组装
    def _build(self) -> None:
        card = Card()
        to_row = QHBoxLayout()
        to_row.setSpacing(10)
        to_row.addWidget(_label("转为", 9), 1)
        self._target = QComboBox()
        self._target.setFont(theme.font(8.5))
        self._target.setFixedHeight(30)
        self._target.setMinimumWidth(150)
        self._target.setCursor(Qt.CursorShape.PointingHandCursor)
        self._target.setStyleSheet(
            "QComboBox { background: __INK10__; border: 1px solid __INK18__;"
            " border-radius: 15px; padding: 0 12px; color: __TEXT__; }"
            "QComboBox QAbstractItemView { background: __CARD__;"
            " color: __TEXT__; selection-background-color: __ACCENT__; }")
        self._target.currentIndexChanged.connect(self._remember_target)
        to_row.addWidget(self._target)
        card.body.addLayout(to_row)

        card.body.addWidget(_hline())

        out_row = QHBoxLayout()
        out_row.setSpacing(10)
        out_row.addWidget(_label("输出到", 9))
        self._out_label = _muted("", 8)
        out_row.addWidget(self._out_label, 1, Qt.AlignmentFlag.AlignRight)
        out_btn = QPushButton("更改")
        out_btn.setFont(theme.font(8.5))
        out_btn.setFixedHeight(28)
        out_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        out_btn.setStyleSheet(
            "QPushButton { color: __TEXT__; background: __INK10__;"
            " border: 1px solid __INK18__; border-radius: 14px;"
            " padding: 0 14px; }"
            "QPushButton:hover { background: __INK20__; }"
            "QPushButton:disabled { color: __MUTED__; }")
        out_btn.clicked.connect(self._pick_out)
        out_row.addWidget(out_btn)
        card.body.addLayout(out_row)
        self.body.addWidget(card)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(_label("文件", 8.5, weight=QFont.Weight.DemiBold))
        self._count_label = _muted("0 个", 8)
        head.addWidget(self._count_label)
        head.addStretch(1)
        self.body.addLayout(head)
        self._list_box = QVBoxLayout()
        self._list_box.setSpacing(8)
        self.body.addLayout(self._list_box)

        history_head = QHBoxLayout()
        history_head.setSpacing(8)
        history_head.addWidget(_label("历史记录", 8.5, weight=QFont.Weight.DemiBold))
        self._history_count = _muted("", 8)
        history_head.addWidget(self._history_count)
        history_head.addStretch(1)
        self._history_clear = _ghost("清空", "清空历史记录（不删除已转换的文件）")
        self._history_clear.setFixedHeight(24)
        self._history_clear.setStyleSheet(
            "QPushButton { color: __MUTED__; background: transparent;"
            " border: 1px solid __INK18__; border-radius: 12px; padding: 0 10px; }"
            "QPushButton:hover { color: __TEXT__; background: __INK10__; }"
            "QPushButton:disabled { color: __INK18__; border-color: __INK12__; }")
        self._history_clear.clicked.connect(self._clear_history)
        history_head.addWidget(self._history_clear)
        self.body.addLayout(history_head)
        self._history_box = QVBoxLayout()
        self._history_box.setSpacing(8)
        self.body.addLayout(self._history_box)

        self.body.addStretch(1)
        self._render_list()
        self._render_history()
        self._refresh_header()

    def _out_dir(self) -> Path:
        raw = (self._settings.convert_dir or "").strip()
        return Path(raw) if raw else paths.data_dir() / "Converted"

    def _save(self) -> None:
        """设置写不进磁盘不是致命错误，但不能悄无声息。"""
        try:
            self._settings.save()
        except OSError as exc:
            log.warning("转换页的设置没能保存：%s", exc)

    def _refresh_header(self) -> None:
        out_dir = self._out_dir()
        self._out_label.setText(_short(out_dir))
        self._out_label.setToolTip(str(out_dir))
        # 不能用 isRunning()：`start()` 之后到线程真正起来之间有一段空窗，
        # 用 isRunning() 判断会让「停止」在整个转换期间都点不动。
        busy = self._worker is not None
        # 没有转换程序时「开始」仍然可点：点了会解释原因并给一次重新准备的
        # 入口。禁用按钮只会让用户以为页面坏了。
        self._start_btn.setEnabled(not busy)
        self._stop_btn.setEnabled(busy)
        self._target.setEnabled(not busy)
        self._add_btn.setEnabled(not busy)
        self._clear_btn.setEnabled(bool(self._files) and not busy)
        self._history_clear.setEnabled(bool(self._history) and not busy)
        # 空闲时副标题留空：引擎名与版本只在历史记录里出现一次就够，
        # 常驻一行「内置引擎 · 1.0.0」属于没人看的说明文字。
        if not busy:
            self.subtitle.setText("")

    def _render_list(self) -> None:
        _drop_layout(self._list_box)
        self._count_label.setText("%d 个" % len(self._files))
        if not self._files:
            self._list_box.addWidget(EmptyState("还没有添加文件", ""))
            return
        can_remove = self._worker is None
        for path in self._files:
            state = self._state.get(path, "wait")
            note = self._note.get(path, "")
            try:
                size = path.stat().st_size
            except OSError as exc:
                # 文件可能在排队期间被删掉/改名；显示 0 B 什么也说明不了。
                log.warning("读不到 %s 的大小：%s", path.name, exc)
                size = 0
            label = _STATE.get(state, state)
            if note:
                label = "%s：%s" % (label, note)
            row = _FileRow(
                path, _size(size), label,
                note_color=(theme.DANGER if state == "failed"
                            else theme.TEXT_MUTED),
                can_remove=can_remove)
            row.removed.connect(self._remove_file)
            self._list_box.addWidget(row)

    def _render_history(self) -> None:
        _drop_layout(self._history_box)
        self._history_count.setText("%d 条" % len(self._history)
                                    if self._history else "")
        self._history_clear.setEnabled(bool(self._history)
                                       and self._worker is None)
        if not self._history:
            self._history_box.addWidget(EmptyState("还没有转换记录", ""))
            return
        for record in self._history:
            row = _HistoryRow(record)
            row.removed.connect(self._remove_history)
            row.clicked.connect(lambda r=record: self._open_record(r))
            self._history_box.addWidget(row)

    # ---------------------------------------------------------------- 删除
    def _remove_file(self, path) -> None:
        """把一个文件移出队列。只动列表，不动磁盘。"""
        if self._worker is not None:
            return
        try:
            target = Path(path)
        except TypeError:
            return
        if target not in self._files:
            return
        self._files.remove(target)
        self._state.pop(target, None)
        self._note.pop(target, None)
        self._render_list()
        self._refresh_header()

    def _clear_files(self) -> None:
        if self._worker is not None or not self._files:
            return
        box = QMessageBox(
            QMessageBox.Icon.Question, "清空列表",
            "把 %d 个文件移出转换列表？\n\n原文件和已经转换好的结果都不会被删除。"
            % len(self._files), parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        yes = box.addButton("清空", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not yes:
            return
        self._files.clear()
        self._state.clear()
        self._note.clear()
        self._render_list()
        self._refresh_header()

    def _remove_history(self, entry_id: str) -> None:
        self._history = convert_service.history.remove(entry_id)
        self._render_history()

    def _clear_history(self) -> None:
        if not self._history:
            return
        box = QMessageBox(
            QMessageBox.Icon.Question, "清空历史记录",
            "删除全部 %d 条转换记录？\n\n只删除记录，已经转换好的文件会保留在输出目录里。"
            % len(self._history), parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        yes = box.addButton("清空", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not yes:
            return
        self._history = convert_service.history.clear()
        self._render_history()

    def _open_record(self, record: dict) -> None:
        """点历史行：打开输出目录；输出被移走时退回源文件所在目录。"""
        candidates = [Path(item).parent for item in record.get("outputs") or []]
        candidates.append(Path(str(record.get("source") or "")).parent)
        for folder in candidates:
            try:
                if folder.is_dir():
                    QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
                    return
            except OSError:
                continue
        self._warn_plain("找不到输出位置", "这条记录里的目录已经不在了。")

    # ---------------------------------------------------------------- 插件
    def set_plugin(self, plugin_id: str, view_id: str = "") -> None:
        """切到某个插件的转换页：格式清单由插件声明，没声明就用内置的。"""
        self._plugin_id = plugin_id
        self._view_id = view_id or "convert"
        targets = list(FALLBACK_TARGETS)
        if self.registry is not None:
            try:
                payload = self.registry.read_view(plugin_id, self._view_id)
            except Exception as exc:       # noqa: BLE001 - 插件坏了不能白屏
                # 不能一声不响：格式表退回内置的，用户根本没有别的线索。
                log.warning("插件 %s 的转换视图读不出来，改用内置格式表：%s",
                            plugin_id, exc)
                payload = {}
            raw = payload.get("targets") if isinstance(payload, dict) else None
            if isinstance(raw, list) and raw:
                items = []
                for item in raw:
                    if isinstance(item, dict) and item.get("id"):
                        items.append(
                            (str(item.get("label") or item["id"]).upper(),
                             str(item["id"])))
                if items:
                    targets = items
        self._targets = targets
        self._target.blockSignals(True)
        try:
            self._target.clear()
            for label, value in targets:
                self._target.addItem(label, value)
            wanted = str(self._settings.convert_target or "")
            index = next(
                (i for i, (_l, v) in enumerate(targets) if v == wanted), 0)
            self._target.setCurrentIndex(index)
        finally:
            # 中途抛异常时若没复位，之后用户改格式就再也存不下来了，
            # 而且不会有任何报错。
            self._target.blockSignals(False)
        self._detect_engine()

    def _detect_engine(self, force: bool = False) -> None:
        explicit = (self._settings.external_engine_path or "").strip()
        # 缓存键必须带上插件 id：不同插件可以声明不同的运行时，只按路径缓存
        # 会让切到另一个插件时继续用上一个插件的引擎。
        key = (explicit, self._plugin_id or "")
        if not force and self._engine is not None and self._probed == key:
            # 探测会真的起一个子进程（最长 10 秒）。每次切页面都跑一遍，
            # 等于把 UI 线程交给一个可能卡在杀软/网络盘上的程序。
            self._refresh_header()
            return
        self._probed = key
        # select() 内部已经处理了「指定的路径坏了就退回内置引擎」；
        # 这里不再重复 find()，免得同一个 exe 被探测两遍。
        self._engine = convert_service.select(
            explicit, self._runtime_ids(), owner=self._plugin_id or "")
        self._refresh_header()
        self._render_list()

    def _requirements(self) -> tuple:
        """本条页面对应插件声明的外部程序；读不到就是空。"""
        if self.registry is None or not self._plugin_id:
            return ()
        try:
            manifests = self.registry.manifests()
        except Exception as exc:       # noqa: BLE001 - 清单坏了不该让页面崩
            log.warning("读插件清单失败：%s", exc)
            return ()
        for manifest in manifests:
            if getattr(manifest, "id", "") == self._plugin_id:
                return tuple(getattr(manifest, "requires", ()) or ())
        return ()

    def _runtime_ids(self) -> list[str]:
        """交给查找流程的运行时 id：清单说了算，没声明时是空列表。"""
        return [r.id for r in self._requirements() if getattr(r, "id", "")]

    def _missing_requirement(self):
        """当前系统适用、且还没准备好的那条依赖；没有就返回 None。"""
        try:
            from ...hub import runtime
        except Exception as exc:       # noqa: BLE001 - 导入失败按「没装」处理
            log.warning("读运行时记录失败：%s", exc)
            return None
        for requirement in self._requirements():
            if not requirement.applies():
                continue
            try:
                if runtime.executable(
                        requirement.id,
                        owner=requirement.owner or (self._plugin_id or "")) is not None:
                    continue
            except Exception as exc:   # noqa: BLE001 - 记录坏了就当没装
                log.warning("读运行时记录失败：%s", exc)
            return requirement
        return None

    def _start_blocked(self) -> None:
        """两个引擎都不可用：内置引擎加载失败（缺 Qt 组件），也没有外部引擎。"""
        box = QMessageBox(
            QMessageBox.Icon.Information, translate("转换引擎不可用"),
            translate("内置转换引擎没能加载，也没找到可用的外部引擎。\n\n"
                      "可以在「设置 → 高级 → 文件转换」里选择外部引擎程序，"
                      "或者到插件中心重装「文件转换」插件。"),
            parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        retry = box.addButton(translate("重新准备"),
                              QMessageBox.ButtonRole.AcceptRole)
        box.addButton(translate("取消"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not retry:
            return
        requirement = self._missing_requirement()
        if requirement is None:
            # 清单里没有可执行的依赖声明。此时唯一可行的恢复路径是让用户
            # 自己指定一个外部引擎，而不是叫去「重新准备」一个不存在的东西。
            self._warn_plain(
                translate("需要手动指定"),
                translate("这个插件没有声明可自动下载的依赖。可以在"
                          "「设置 → 高级 → 文件转换」里选择外部引擎程序。"))
            return
        from ..prepare import prepare_requirement
        path = prepare_requirement(self, requirement)
        if path is None:
            # 取消或已经失败：prepare_requirement 自己说明过原因，别追问第二次。
            return
        self._detect_engine(force=True)
        if self._engine is None or not self._engine.available():
            # 文件到位了却没过探测（被杀软隔离、架构不对、半截下载）。不给
            # 这一条的话，用户点完「重新准备」还是什么都发生不了。
            log.warning("依赖 %s 已准备但仍未通过探测：%s", requirement.id, path)
            self._warn_plain(
                translate("转换程序还是用不了"),
                translate("程序已经下载到 %s，但启动检测没有通过。"
                          "可能是安全软件拦截，或系统架构不匹配。" % path))

    def _warn_plain(self, title: str, text: str) -> None:
        box = QMessageBox(QMessageBox.Icon.Warning, title, text, parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.exec()

    def _pick_out(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择输出目录",
                                                  str(self._out_dir()))
        if not folder:
            return
        self._settings.convert_dir = folder
        self._save()
        self._refresh_header()

    def _remember_target(self, _index: int) -> None:
        value = self._target.currentData()
        if value:
            self._settings.convert_target = str(value)
            self._save()

    # ---------------------------------------------------------------- 队列
    def _pick_files(self) -> None:
        files, _selected = QFileDialog.getOpenFileNames(self, "选择文件")
        added = 0
        for item in files:
            path = Path(item)
            if path not in self._files:
                self._files.append(path)
                self._state[path] = "wait"
                added += 1
        if added:
            self._render_list()

    def _start_all(self) -> None:
        # 用「有没有 worker」而不是 isRunning()：上一轮线程已结束、但它的
        # `finished` 还排在事件队列里时，isRunning() 已经是 False。这时放行
        # 会造出第二个 worker，随后旧 finished 把新的当成自己收掉。
        if self._worker is not None:
            return
        if self._engine is None or not self._engine.available():
            self._start_blocked()
            return
        if not self._files:
            QMessageBox.information(self, "还没有文件",
                                    "先用「添加文件」挑几个要转换的文件。")
            return
        target = self._target.currentData()
        if not target:
            log.warning("转换页没有可用的目标格式，格式表长度 %d",
                        len(self._targets))
            return
        out_dir = self._out_dir()
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, "输出目录不可用", str(exc))
            return

        for path in self._files:
            self._state[path] = "wait"
            self._note.pop(path, None)
        self._render_list()
        self._cancel.clear()
        jobs = [convert_service.Job(source=p, target=str(target))
                for p in self._files]
        worker = _Worker(self._engine, jobs, out_dir, self._cancel, self)
        worker.one_started.connect(self._on_one_started)
        worker.one_done.connect(self._on_one)
        worker.failed.connect(self._on_failed)
        # 必须连到 Page 的绑定方法上：连裸 lambda 时 Qt 找不到接收方对象，
        # 会退化成「发信号的线程里直接执行」，那就在工作线程里碰控件了。
        worker.finished.connect(self._on_finished)
        self._worker = worker
        self.subtitle.setText("0 / %d" % len(jobs))
        worker.start()
        # 必须在 start() 之后刷新：「停止」按钮的可用性是按 worker 是否存
        # 在算的，而 worker 起来之前 isRunning() 还是 False。
        self._refresh_header()

    def _on_one_started(self, job) -> None:
        if self._closed:
            return
        source = Path(getattr(job, "source", "") or "")
        if not source.name:
            log.warning("转换进度里没有源文件：%r", job)
            return
        self._state[source] = "running"
        self._render_list()

    def _on_one(self, result: dict) -> None:
        if self._closed:
            return
        raw = result.get("source") if isinstance(result, dict) else None
        if not raw:
            # 槽对 dict 的字段没有强制约束，少一个键就 TypeError 冒进事件循环，
            # 那一行会永远停在「等待」。
            log.warning("转换结果里没有 source：%r", result)
            return
        source = Path(raw)
        state = str(result.get("state") or "failed")
        self._state[source] = state
        error = str(result.get("error") or "")
        if error:
            self._note[source] = error
        if state in ("done", "failed"):
            # 只记完成/失败；「已取消」不算一次转换，不该占一条历史。
            outputs = [str(item) for item in result.get("outputs") or []]
            engine = self._engine.label if self._engine is not None else ""
            self._history = convert_service.history.add(
                source, str(self._target.currentData() or ""),
                outputs=outputs, state=state, error=error, engine=engine)
            self._render_history()
        done = sum(1 for value in self._state.values() if value in _FINISHED)
        self.subtitle.setText("%d / %d" % (min(done, len(self._files)),
                                           len(self._files)))
        self._render_list()

    def _on_failed(self, message: str) -> None:
        """线程整体炸了：别让剩下的文件永远停在「等待」。"""
        if self._closed:
            return
        for path in self._files:
            if self._state.get(path) not in _FINISHED:
                self._state[path] = "failed"
                self._note.setdefault(path, message)
        self.subtitle.setText("")
        self._render_list()
        self._refresh_header()
        # 模态框会起一个嵌套事件循环，把排在前面的 `finished` 拉到这层栈里
        # 执行（那时 _worker 会在本函数还没返回时被清掉）。推迟一拍再弹。
        QTimer.singleShot(0, lambda: self._warn(message))

    def _warn(self, message: str) -> None:
        if self._closed:
            return
        box = QMessageBox(QMessageBox.Icon.Warning, "转换没能进行",
                          message, parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.exec()

    def _on_finished(self) -> None:
        if self._closed:
            return
        worker = self.sender()
        if worker is not None and worker is not self._worker:
            # 上一轮迟到的 finished。绝不能就此 deleteLater，那可能是正在
            # 跑的新线程（QThread 在运行中被析构会直接 abort）。
            return
        self._worker = None
        if worker is not None:
            worker.deleteLater()
        self._refresh_header()
        failed = sum(1 for value in self._state.values() if value == "failed")
        if self._files:
            self.subtitle.setText("完成 %d / %d%s" % (
                sum(1 for v in self._state.values() if v == "done"),
                len(self._files), ("，失败 %d" % failed) if failed else ""))

    def _stop_all(self) -> None:
        self._cancel.set()
        self._stop_btn.setEnabled(False)

    def shutdown(self) -> None:
        """退出前给线程一个收尾机会；收不住就交出去，别在这里卡死。"""
        self._closed = True
        self._cancel.set()
        worker = self._worker
        if worker is None:
            return
        # 先断开信号：退出流程里控件树正在析构，工作线程这时候 emit 是
        # 「另一线程 emit + 接收方析构」的并发，属于未定义行为。
        for signal in (worker.one_started, worker.one_done,
                       worker.failed, worker.finished):
            try:
                signal.disconnect()
            except (RuntimeError, TypeError):
                pass
        # 取消路径最坏是 0.25s 轮询 + 一次 3s 收尾，再留一次余量；
        # 项目里其它后台线程用的是 8s，这里对齐，别比它们更早放弃。
        if worker.isRunning() and not worker.wait(8000):
            # 转换进程还在被杀的路上。把线程从页面上摘下来，既不让析构在
            # 运行中的线程上执行，也让进程退出流程负责最后回收。
            log.warning("退出时转换线程还没停下，已转入后台回收")
            worker.setParent(None)
            _ORPHANS.append(worker)
            self._worker = None
            return
        self._worker = None
        worker.deleteLater()
