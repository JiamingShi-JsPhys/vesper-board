"""准备插件依赖时的进度对话框。

下载 171 MB 的 Filee 要一分多钟，不能占着 UI 线程。这里把
`runtime.prepare` 放进 QThread，用模态进度条显示「已下载 / 总量」并允许
取消；取消之后线程自己收尾（下载循环里检查事件），不依赖对话框还活着。
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton,
    QProgressBar, QVBoxLayout,
)

from ..hub import runtime
from .localize import translate

log = logging.getLogger("wsdock.hub.runtime")

# 没有 parent 的线程：对话框关掉之后它还要把取消流程走完。放在模块级集合
# 里，避免 Python 侧引用被回收而 QThread 还在运行（析构运行中的线程会 abort）。
_ACTIVE: set = set()


class _Worker(QThread):
    tick = Signal(int, int)        # 已下载, 总量（0 = 未知）
    done = Signal(object)          # 可执行文件路径
    failed = Signal(str, bool)     # 消息, 是否是用户取消

    def __init__(self, requirement, cancel: threading.Event) -> None:
        super().__init__()
        self._req = requirement
        self._cancel = cancel

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:                     # noqa: D401 - Qt 入口
        try:
            path = runtime.prepare(
                self._req, on_progress=self._progress, cancel=self._cancel)
        except runtime.Cancelled:
            self.failed.emit("", True)
        except runtime.PrepareError as exc:
            # 这条以前只 emit 不写日志：下载失败在日志里一个字都没有，用户
            # 贴过来的截图也只有一个句子。
            log.warning("准备依赖 %s 失败：%s", self._req.id, exc)
            self.failed.emit(str(exc), False)
        except Exception as exc:               # noqa: BLE001 - 线程里必须兜住
            log.exception("准备运行时出现未预期的异常")
            self.failed.emit("%s: %s" % (type(exc).__name__, exc), False)
        else:
            self.done.emit(path)

    def _progress(self, done: int, total: int) -> None:
        self.tick.emit(int(done), int(total))


class _Dialog(QDialog):
    """进度 + 取消。关闭窗口等于取消，但不会立刻消失到「什么都没有」。"""

    def __init__(self, requirement, cancel: threading.Event, parent=None) -> None:
        super().__init__(parent)
        self.path: Path | None = None
        self.error = ""
        self.cancelled = False
        # 线程是否已经给出结论。窗口被外部关掉（程序退出、父窗口销毁）时
        # `exec()` 会提前返回，那时线程可能还在跑——这两种情况必须分开：
        # 一种是「用户取消了」，一种是「没人看了」，收尾动作不一样。
        self.settled = False
        self._cancel = cancel
        self._name = requirement.name

        self.setWindowTitle(translate("准备 %s" % requirement.name))
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumWidth(380)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        self._label = QLabel(translate("正在下载 %s…" % requirement.name))
        self._label.setWordWrap(True)
        layout.addWidget(self._label)
        self._bar = QProgressBar()
        self._bar.setRange(0, 0)               # 总量未知时转圈
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(8)
        layout.addWidget(self._bar)
        self._btn = QPushButton(translate("取消"))
        self._btn.clicked.connect(self.reject)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self._btn)
        layout.addLayout(row)

    def tick(self, done: int, total: int) -> None:
        if total <= 0:
            if self._bar.maximum() != 0:
                self._bar.setRange(0, 0)
            return
        if self._bar.maximum() == 0:
            self._bar.setRange(0, 1000)
        self._bar.setValue(min(1000, int(done * 1000 / total)))
        self._label.setText(translate(
            "正在下载 %s…\n%.0f / %.0f MB"
            % (self._name, done / 1048576, total / 1048576)))

    def succeeded(self, path) -> None:
        self.settled = True
        self.path = Path(path)
        self.accept()

    def failed(self, message: str, cancelled: bool) -> None:
        self.settled = True
        self.error = message
        self.cancelled = cancelled
        self.done(0)

    def reject(self) -> None:
        # 第一次点「取消」只置事件；线程收尾后由 failed() 关窗。否则窗口先
        # 消失、下载还在后台跑，用户会以为「取消了但它还在下」。
        if self.settled or self._cancel.is_set():
            # 已按过一次就等线程，别让连点把窗口关掉。
            return
        self._cancel.set()
        self._btn.setEnabled(False)
        self._label.setText(translate("正在停下…"))

    def closeEvent(self, event) -> None:       # noqa: N802 - Qt 回调
        # 线程还在跑时放行会同时留下两个麻烦：QThread 在 `_ACTIVE` 里继续
        # 下载（用户以为已经取消），以及调用方立刻返回、下一次点＋又起一个
        # 同 id 的下载。这里一律改走取消路径，等线程真的收尾。
        if self.settled:
            super().closeEvent(event)
            return
        log.info("准备 %s 的窗口被关闭，正在取消", self._name)
        event.ignore()
        self.reject()


def prepare_requirement(parent, requirement) -> Path | None:
    """模态准备一个依赖。

    成功返回可执行文件路径；用户取消返回 None（不弹提示）；失败返回 None
    并弹一条纯文本说明。
    """
    if not requirement.applies():
        box = QMessageBox(
            QMessageBox.Icon.Information, translate("这个系统用不了"),
            translate("%s 没有提供当前系统的版本。" % requirement.name),
            parent=parent)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.exec()
        return None

    cancel = threading.Event()
    dialog = _Dialog(requirement, cancel, parent)
    worker = _Worker(requirement, cancel)
    _ACTIVE.add(worker)
    _hook_quit()

    def cleanup() -> None:
        _ACTIVE.discard(worker)
        worker.deleteLater()

    worker.tick.connect(dialog.tick)
    worker.done.connect(dialog.succeeded)
    worker.failed.connect(dialog.failed)
    worker.finished.connect(cleanup)
    worker.start()
    dialog.exec()

    if dialog.path is not None:
        return dialog.path
    if not dialog.settled:
        # 窗口是被外部结束的（程序退出、父窗口销毁），不是用户取消。线程
        # 可能还在收尾：断开界面信号，让它自己走完，别在这儿弹一个没人看
        # 的错误框。
        log.info("准备 %s 的对话框提前结束，线程仍在后台收尾", requirement.id)
        _detach(worker)
        return None
    if not dialog.cancelled and dialog.error:
        box = QMessageBox(
            QMessageBox.Icon.Warning,
            translate("没能准备好 %s" % requirement.name),
            dialog.error, parent=parent)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.exec()
    return None


def _detach(worker) -> None:
    """把线程从界面上摘下来：只断界面信号，`finished` 留着做回收。"""
    for signal in (worker.tick, worker.done, worker.failed):
        try:
            signal.disconnect()
        except (RuntimeError, TypeError):
            pass


def shutdown(timeout: float = 8.0) -> None:
    """退出前尽量把下载线程停住。

    取消只在下载/解压/校验的循环里生效；线程可能正卡在一次 HTTP 读、一次
    20 秒的探测或 355 MB 的复制里。等太久会拖住退出，等到一半放手又会撞上
    ``~QThread()`` 的 abort。折中：先断信号（退出时控件树正在析构，别让跨
    线程 emit 打到半死的对象），再等 8 秒（和项目里其它后台线程一致），还
    不结束就交给进程回收。
    """
    workers = list(_ACTIVE)
    for worker in workers:
        try:
            worker.cancel()
        except RuntimeError:
            continue
        _detach(worker)
    for worker in workers:
        try:
            if worker.isRunning() and not worker.wait(int(timeout * 1000)):
                log.warning("退出时仍有依赖下载没停下，转入后台回收")
        except RuntimeError:
            continue


_HOOKED = False


def _hook_quit() -> None:
    """第一次真正下载时才接退出信号：启动路径不必关心下载线程。"""
    global _HOOKED
    if _HOOKED:
        return
    app = QApplication.instance()
    if app is not None:
        app.aboutToQuit.connect(shutdown)
        _HOOKED = True
