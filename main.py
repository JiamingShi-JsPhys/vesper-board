"""Westlake Dock — a floating ball for Canvas homework and AMS timetable."""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import (QCoreApplication, QEvent, QLockFile, QPoint, QRect,
                            QRectF, QSize, Qt, QTimer, Signal)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtGui import (
    QAction, QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QApplication, QMenu, QSystemTrayIcon, QWidget,
)

from wsdock import agenda as agenda_mod
from wsdock import archive, paths, reminders, security, vault
from wsdock import i18n
from wsdock.timefmt import fmt_relative
from wsdock.i18n import set_language, t
from wsdock import autostart as autostart_mod
from wsdock import session as session_store
from wsdock.models import Assignment, Snapshot
from wsdock.schedule import badge_left, human_left, in_quiet_hours
from wsdock.settings import Settings
from wsdock.ui import theme
from wsdock.ui.ball import Ball
from wsdock.ui.localize import localize_widget, translate
from wsdock.worker import Worker

log = logging.getLogger("wsdock")

# ------------------------------------------------------------ 启动可观测性
# 打包成窗口程序后 stderr 是 None：启动早期一旦抛异常，traceback 无处可去，
# 用户看到的就是「双击快捷方式没反应」。这里把阶段和耗时即时写到明文文件，
# 只记阶段名与毫秒，不写路径、课程名等用户内容。
_BOOT_T0 = time.perf_counter()
_BOOT_TRACE: list[tuple[str, float]] = []
_BOOT_FILE_OPENED = False


def _boot_dir() -> Path:
    """诊断文件目录。务必是数据目录的兄弟——见 ``paths.boot_dir()``。

    这里以前直接拼 ``LOCALAPPDATA/VesperBoard``，正好就是数据目录：启动
    第一行就把 root 建出来，``data_dir()`` 的迁移分支再也进不去，800 ms 后
    旧目录会被当成残留删掉——升级用户的设置、令牌、会话全没了。
    """
    return paths.boot_dir()


def _write_private(path: Path, text: str, append: bool = False) -> None:
    """以 0600 写诊断文件，且不跟随符号链接。

    诊断文件里有 traceback（可能带家目录路径、URL 里的工单号），不该让同机
    其他账户读到。``O_NOFOLLOW`` 是为了别被人预先放一个软链、让我们替他往
    别的文件里追加。
    """
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    flags |= os.O_APPEND if append else os.O_TRUNC
    fd = os.open(path, flags, 0o600)
    try:
        if hasattr(os, "fchmod"):
            try:
                os.fchmod(fd, 0o600)    # 已经存在的旧文件也收紧
            except OSError:
                pass
        with os.fdopen(fd, "w", encoding="utf-8", errors="backslashreplace") as fh:
            fh.write(text)
        fd = -1                         # fdopen 接管了，别重复 close
    finally:
        if fd >= 0:
            os.close(fd)


def _boot_mark(stage: str) -> None:
    global _BOOT_FILE_OPENED
    cost = (time.perf_counter() - _BOOT_T0) * 1000
    _BOOT_TRACE.append((stage, cost))
    try:
        path = _boot_dir() / "boot-trace.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        first = not _BOOT_FILE_OPENED
        if first:
            # 第二个实例（双击了两次、又被单实例检查挡回去）不能把第一个实例
            # 的轨迹截掉——卡住的时候这份记录正是要看的。只在文件过大时轮换。
            try:
                if path.stat().st_size > 64 * 1024:
                    path.unlink()
            except OSError:
                pass
        text = ""
        if first:
            text += "\n===== %s  pid=%d =====\n" % (
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"), os.getpid())
        text += "%s  %8.0f ms  %s\n" % (
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"), cost, stage)
        _write_private(path, text, append=True)
        _BOOT_FILE_OPENED = True
    except (OSError, ValueError):      # 目录名异常（含 NUL）时 open 会抛 ValueError
        pass


def _boot_summary() -> str:
    return "\n".join("%8.0f ms  %s" % (cost, stage) for stage, cost in _BOOT_TRACE)


def _message_box(title: str, text: str, flags: int = 0x10) -> None:
    """不依赖 Qt 的兜底弹窗；启动失败时 Qt 可能根本没起来。"""
    if sys.platform.startswith("win"):
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, text, title, flags)
            return
        except Exception:              # noqa: BLE001 - 弹不出来也不能再崩
            return
    # 非 Windows 没有 MessageBox：借系统自带对话框，能弹就弹，弹不出来只留 stderr。
    import shutil as _shutil
    import subprocess as _subprocess
    candidates = [
        ["zenity", "--error", "--title", title, "--text", text],
        ["kdialog", "--title", title, "--error", text],
    ]
    if sys.platform == "darwin":
        candidates.insert(0, ["osascript", "-e",
                              'display alert "%s" message "%s" as critical'
                              % (title, text.replace('"', "'"))])
    for cmd in candidates:
        if not _shutil.which(cmd[0]):
            continue
        try:
            _subprocess.run(cmd, check=False, timeout=60)
            return
        except (OSError, _subprocess.SubprocessError):
            continue


def _headless() -> bool:
    """自检/控制台模式：这时候弹模态框会把脚本挂住，只留日志即可。"""
    return (os.environ.get("VESPER_NO_DIALOG") == "1"
            or any(flag in sys.argv for flag in ("--hub-check", "--login-check")))


def _notify_startup_failure(message: str) -> None:
    """把启动失败摆到用户面前。

    只有**已经存在**一个 QApplication 时才用 Qt 弹框：自己新建 QApplication
    在 Qt 初始化失败之后会直接把进程 abort（0xC0000409），用户连兜底提示都
    看不到——正好和这个函数的目的相反。
    """
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        app = QApplication.instance()
        if not isinstance(app, QApplication):
            raise RuntimeError("no gui app yet")
        QMessageBox.critical(None, "晚星看板", message)
        return
    except Exception:                  # noqa: BLE001 - Qt 起不来时继续走兜底
        pass
    _message_box("晚星看板", message)


def _redact_paths(text: str) -> str:
    """抹掉家目录与用户名，再交给统一的敏感信息脱敏。

    traceback 里会有绝对路径、URL 里的工单号；诊断文件要发给开发者，
    不该顺手把这些带出去。
    """
    for raw, repl in ((str(Path.home()), "~"),
                      (os.environ.get("USERNAME") or "", "<user>")):
        if raw:
            try:
                text = text.replace(raw, repl)
            except Exception:          # noqa: BLE001
                pass
    try:
        from wsdock.redact import redact_sensitive_data
        return redact_sensitive_data(text)
    except Exception:                  # noqa: BLE001
        return text


def _startup_crash(exc: BaseException) -> None:
    import traceback

    detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    # traceback 里会有绝对路径，带上用户名；诊断文件不该把这些原样摊在磁盘上。
    detail = _redact_paths(detail)
    # 窗口程序里 stderr 是 None，print 会抛 AttributeError；开发机/控制台版
    # 则应该看得到完整 traceback，不能只躺在加密日志里。
    try:
        if sys.stderr is not None:
            print(detail, file=sys.stderr)
    except Exception:                  # noqa: BLE001
        pass
    _boot_mark("启动失败：%s" % type(exc).__name__)
    target: Path | None = None
    try:
        target = _boot_dir() / "startup-error.log"
        target.parent.mkdir(parents=True, exist_ok=True)
        _write_private(target, "%s\n\n%s\n\n启动轨迹：\n%s\n" % (
            datetime.now().isoformat(timespec="seconds"), detail, _boot_summary()))
    except (OSError, ValueError):
        target = None
    if _headless():
        return                         # 自检脚本不该被模态框挂住
    message = ("晚星看板没能启动。\n\n%s: %s\n\n诊断文件：%s\n"
               "请把诊断文件发给开发者，或稍后重试。"
               % (type(exc).__name__, exc, target or "（写入失败）"))
    _notify_startup_failure(message)


def _warn_unreachable() -> None:
    """已有实例但唤醒通道连不上：多半是旧进程还卡在启动里。"""
    _message_box(
        "晚星看板",
        "晚星看板已经在运行，但没能把窗口叫到前面。\n\n"
        "请再等十几秒（第一次启动要准备数据），然后点一次快捷方式；"
        "如果仍然没有反应，在任务管理器里结束 VesperBoard.exe 后重新打开。",
        0x40)


def _deferred_cleanup() -> None:
    """删除旧缓存/旧数据目录放在首屏之后。

    ``rmtree`` 一个几万文件的 Chromium 缓存目录在 Windows 上要几十秒；放在
    QApplication 之前会把「窗口出现」整段挡住，用户以为程序没启动。
    """
    try:
        for gone in paths.purge_web_dirs():
            logging.getLogger("wsdock.privacy").info("已清理浏览器缓存目录：%s", gone.name)
    except Exception:                  # noqa: BLE001 - 后台清理失败不能影响使用
        logging.getLogger("wsdock.privacy").warning("清理浏览器缓存目录失败", exc_info=True)
    try:
        legacy = paths.purge_legacy_dir()
        if legacy is not None:
            logging.getLogger("wsdock.privacy").info(
                "已清理改名前的数据目录：%s", legacy.name)
    except Exception:                  # noqa: BLE001 - 同上
        logging.getLogger("wsdock.privacy").warning("清理旧数据目录失败", exc_info=True)
    _boot_mark("后台清理完成")


# 静默续期：页面/校验停住这么久就认为「需要人工输密码」；整条 SSO 链
# （Canvas → IAM → Canvas → AMS）实测能到 40 秒，硬上限留足两分钟。
SILENT_IDLE = 30.0
SILENT_MAX = 120.0
RELIGIN_FAIL_COOLDOWN = 15 * 60          # 失败后 15 分钟内不再反复开隐藏窗


# --------------------------------------------------------------- window level
# SetWindowPos 的 hWndInsertAfter：置顶层 / 普通层顶端 / 普通层底端
_LEVEL_INSERT = {"top": -1, "normal": -2, "desktop": 1}
_SETPOS_FLAGS = 0x0001 | 0x0002 | 0x0010          # NOSIZE | NOMOVE | NOACTIVATE


def set_native_level(widget, level: str) -> None:
    """把窗口放进指定层级。

    Windows 上 Qt 的 ``WindowStaysOnTopHint`` 只在创建窗口那一刻生效；悬浮球
    运行中切到「普通窗口层 / 贴桌面」之后，旁边这些附属小窗还带着置顶样式，
    气泡就会压在所有窗口上面——层级看起来「和球不一样」。这些窗口每次显示
    前都要按球当前所在的层重新摆一次。
    """
    level = level if level in _LEVEL_INSERT else "top"
    if not sys.platform.startswith("win"):
        try:
            widget.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, level == "top")
            if widget.isVisible():
                widget.show()
        except Exception:
            pass
        return
    try:
        import ctypes
        u32 = ctypes.windll.user32
        # 64 位下 HWND 是 8 字节：不声明 argtypes 会被 ctypes 截成 int32，
        # SetWindowPos 静默失败。这段和 Dock._set_native_level 原本是同一份。
        u32.SetWindowPos.argtypes = (
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
        )
        u32.SetWindowPos.restype = ctypes.c_bool
        hwnd = ctypes.c_void_p(int(widget.winId()) & 0xFFFFFFFFFFFFFFFF)
        target = ctypes.c_void_p(_LEVEL_INSERT[level] & 0xFFFFFFFFFFFFFFFF)
        u32.SetWindowPos(hwnd, target, 0, 0, 0, 0, _SETPOS_FLAGS)
    except Exception:
        pass


def place_above(widget, anchor) -> None:
    """把 ``widget`` 插到 ``anchor`` 的上一层（同一个 Z 序带内）。

    「普通窗口层」下不能直接 raise_()：那会把气泡抬到当前正在用的窗口上面，
    即使球本身被那个窗口挡住了。插到球的正上方才和球的层级一致。
    """
    if sys.platform.startswith("win"):
        try:
            import ctypes
            u32 = ctypes.windll.user32
            u32.SetWindowPos.argtypes = (
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
            )
            u32.SetWindowPos.restype = ctypes.c_bool
            hwnd = ctypes.c_void_p(int(widget.winId()) & 0xFFFFFFFFFFFFFFFF)
            after = ctypes.c_void_p(int(anchor.winId()) & 0xFFFFFFFFFFFFFFFF)
            u32.SetWindowPos(hwnd, after, 0, 0, 0, 0, _SETPOS_FLAGS)
            return
        except Exception:
            pass
    widget.raise_()


class BallPopup(QWidget):
    """贴在悬浮球旁边的小窗口：层级跟着球走。

    三个子类（toast / 悬停条 / 对话气泡）以前都是「永远置顶」，球切到普通
    或桌面层后它们仍然压在别的窗口上面。现在统一走 :meth:`present`。
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._ball_level = "top"
        self._anchor = None

    def set_anchor(self, widget) -> None:
        self._anchor = widget

    def set_ball_level(self, level: str) -> None:
        self._ball_level = level if level in _LEVEL_INSERT else "top"
        if self._ball_level == "desktop":
            # 贴桌面层的气泡只会藏在所有窗口后面；直接不显示，免得闪一下。
            self.hide()
        elif self.isVisible():
            set_native_level(self, self._ball_level)
            self._place()

    def _place(self) -> None:
        if self._ball_level == "normal" and self._anchor is not None:
            place_above(self, self._anchor)
        else:
            self.raise_()

    def present(self) -> None:
        if self._ball_level == "desktop":
            self.hide()
            return
        set_native_level(self, self._ball_level)
        self.show()
        # show() 可能让窗口回到创建时的层级；显示后再摆一次，最后才抬到球上面。
        set_native_level(self, self._ball_level)
        self._place()


# --------------------------------------------------------------------- toast
class Toast(BallPopup):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._text = ""
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self.setFont(theme.font(8.5))

    def show_text(self, text: str, near: QRect, msec: int = 2600) -> None:
        self._text = text
        from PySide6.QtGui import QFontMetrics
        width = QFontMetrics(self.font()).horizontalAdvance(text) + 28
        self.setFixedSize(max(140, width), 38)
        x = near.center().x() - self.width() // 2
        y = near.top() - self.height() - 10
        screen = self.screen().availableGeometry() if self.screen() else None
        if screen:
            x = max(screen.left() + 8, min(x, screen.right() - self.width() - 8))
            if y < screen.top():
                y = near.bottom() + 10
        self.move(x, y)
        self.present()
        self._timer.start(msec)

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(theme.BG_CARD)
        painter.setPen(QPen(theme.BORDER, 1))
        painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 12, 12)
        painter.setPen(QPen(theme.TEXT))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._text)


class HoverTip(BallPopup):
    """The strip that slides out of the ball on hover (beacon-style)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFont(theme.font(8.5))
        self._text = ""
        self._tail_right = True

    def show_text(self, text: str, anchor) -> None:
        if not text:
            self.hide()
            return
        self._text = text
        from PySide6.QtGui import QFontMetrics
        width = QFontMetrics(self.font()).horizontalAdvance(text) + 30
        self.setFixedSize(max(150, width), 36)
        screen = self.screen().availableGeometry() if self.screen() else None
        x = anchor.left() - self.width() - 8
        self._tail_right = True
        if screen and x < screen.left() + 6:
            x = anchor.right() + 8                 # ball is on the left edge
            self._tail_right = False
        y = anchor.center().y() - self.height() // 2
        if screen:
            x = max(screen.left() + 6, min(x, screen.right() - self.width() - 6))
            y = max(screen.top() + 6, min(y, screen.bottom() - self.height() - 6))
        self.move(x, y)
        self.present()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        tail = 9
        body = self.rect().adjusted(0, 0, -1, -1)
        if self._tail_right:
            body.setRight(body.right() - tail)
        else:
            body.setLeft(body.left() + tail)

        path = QPainterPath()
        path.addRoundedRect(QRectF(body), 12, 12)
        tip = QPainterPath()
        mid = body.center().y()
        if self._tail_right:
            tip.moveTo(body.right(), mid - 6)
            tip.lineTo(body.right() + tail, mid)
            tip.lineTo(body.right(), mid + 6)
        else:
            tip.moveTo(body.left(), mid - 6)
            tip.lineTo(body.left() - tail, mid)
            tip.lineTo(body.left(), mid + 6)
        tip.closeSubpath()
        path = path.united(tip)

        painter.setPen(QPen(theme.BORDER, 1))
        painter.setBrush(theme.BG_CARD)
        painter.drawPath(path)
        painter.setPen(QPen(theme.TEXT))
        painter.drawText(body, Qt.AlignmentFlag.AlignCenter, self._text)



class SpeechBubble(BallPopup):
    """人物旁边的小对话气泡：刷新时说「让我看看…」，更新完说结果。

    自动消失（默认 4.5 秒），点一下也会收起；不抢焦点、不挡鼠标。
    """

    TAIL = 9
    HEIGHT = 34

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFont(theme.font(8.5))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._tail = "bottom"
        self._text = ""
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self.setFixedSize(160, self.HEIGHT)

    def say(self, text: str, anchor, seconds: float = 4.5) -> None:  # noqa: C901
        text = (text or "").strip()
        if not text:
            return
        self._text = text
        from PySide6.QtGui import QFontMetrics
        width = QFontMetrics(self.font()).horizontalAdvance(text) + 28
        width = max(84, min(240, width))
        self.setFixedSize(width + 2, self.HEIGHT + self.TAIL)

        screen = self.screen().availableGeometry() if self.screen() else None
        x = anchor.center().x() - self.width() // 2
        y = anchor.top() - self.height() - 4
        self._tail = "bottom"
        if screen and y < screen.top() + 4:
            y = anchor.bottom() + 4
            self._tail = "top"
        if screen:
            x = max(screen.left() + 4, min(x, screen.right() - self.width() - 4))
            y = max(screen.top() + 4, min(y, screen.bottom() - self.height() - 4))
        self.move(x, y)
        self.update()
        self.present()
        self._timer.start(int(seconds * 1000))

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.hide()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        tail = self.TAIL
        body = self.rect().adjusted(0, 0, -1, -1)
        if self._tail == "bottom":
            body.setBottom(body.bottom() - tail)
        else:
            body.setTop(body.top() + tail)

        path = QPainterPath()
        path.addRoundedRect(QRectF(body), 12, 12)
        tip = QPainterPath()
        mid = body.center().x()
        if self._tail == "bottom":
            tip.moveTo(mid - 6, body.bottom())
            tip.lineTo(mid, body.bottom() + tail)
            tip.lineTo(mid + 6, body.bottom())
        else:
            tip.moveTo(mid - 6, body.top())
            tip.lineTo(mid, body.top() - tail)
            tip.lineTo(mid + 6, body.top())
        tip.closeSubpath()
        path = path.united(tip)

        painter.setPen(QPen(theme.BORDER, 1))
        painter.setBrush(theme.BG_CARD)
        painter.drawPath(path)
        painter.setPen(QPen(theme.TEXT))
        painter.drawText(body.adjusted(10, 0, -10, 0),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter,
                         self._text)


# --------------------------------------------------------------------- icons
def make_icon(size: int = 64) -> QIcon:
    # 有官方图标就用它（assets/app_icon.png），没有就退回代码画的圆球
    icon_path = paths.bundle_dir() / "assets" / "app_icon.png"
    if icon_path.exists():
        source = QPixmap(str(icon_path))
        if not source.isNull():
            icon = QIcon()
            for side in (16, 24, 32, 48, 64, 128, 256):
                icon.addPixmap(source.scaled(side, side,
                                             Qt.AspectRatioMode.KeepAspectRatio,
                                             Qt.TransformationMode.SmoothTransformation))
            return icon
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pad = size * 0.06
    rect = pixmap.rect().toRectF().adjusted(pad, pad, -pad, -pad)
    gradient = QLinearGradient(0, rect.top(), 0, rect.bottom())
    gradient.setColorAt(0, QColor(86, 158, 255))
    gradient.setColorAt(1, QColor(44, 96, 214))
    painter.setBrush(gradient)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(rect)
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(int(size * 0.42))
    font.setWeight(QFont.Weight.DemiBold)
    painter.setFont(font)
    painter.setPen(QPen(QColor(255, 255, 255, 245)))
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "V")
    painter.end()
    return QIcon(pixmap)


# ----------------------------------------------------------------------- app
class Dock(QWidget):
    def __init__(self, settings: Settings):
        super().__init__()
        self.setWindowFlags(Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.settings = settings

        self.ball = Ball()
        self.ball.set_skin(getattr(settings, "pet_skin", ""))
        self.ball.set_pet_size(int(getattr(settings, "pet_size", 92) or 92))
        self.ball.set_glow(bool(getattr(settings, "pet_glow", False)))
        self.ball.set_badge(bool(getattr(settings, "show_badge", False)))
        self.shell = None                     # 看板窗口，第一次要用时再建
        self._snapshot = None
        self.toast = Toast()
        self.tip = HoverTip()
        self.bubble = SpeechBubble()
        # 三个附属小窗都插到球的上一层；球切层级时它们跟着走。
        for _popup in (self.toast, self.tip, self.bubble):
            _popup.set_anchor(self.ball)
        self._speech_key = ""
        self._speech_at = 0.0
        self._first_snap = True
        self.worker = Worker(settings)
        self._seen_ids: set[int] | None = None
        self._notified: set[int] = set()
        self._class_seen: set[tuple] = set()
        self._focus: dict | None = None
        self._busy = False
        self._ball_offset = None
        self._syncing = False      # 防止「人物跟面板」「面板跟人物」互相触发
        self._reminder_timer = QTimer(self)
        self._reminder_timer.setInterval(30_000)
        self._reminder_timer.timeout.connect(self._check_scheduled_reminders)
        self._in_class = False
        self._relogin_window = None
        self._last_relogin = 0.0
        # 静默续期失败后先冷一会儿：IAM 那边已经要求输密码时，每 5 分钟
        # 重新开一个隐藏窗既没用又会反复弹提示。
        self._relogin_block_until = 0.0
        self._relogin_reason = ""
        # 进度看门狗：页面/校验一直有变化就继续等；停住不动才收窗口。
        self._silent_deadline = 0.0
        self._silent_timer = QTimer(self)
        self._silent_timer.setSingleShot(True)
        self._silent_timer.timeout.connect(self._silent_stalled)
        self._focus_timer = QTimer(self)
        self._focus_timer.setInterval(1000)
        self._focus_timer.timeout.connect(self._tick_focus)
        # 设置落盘 / worker 重载都走 400ms 防抖：拖一次大小滑块会发几十次
        # changed，以前每次都 AES-GCM 写盘 + 重新拉数据（审计 O4）。
        self._settings_timer = QTimer(self)
        self._settings_timer.setSingleShot(True)
        self._settings_timer.setInterval(400)
        self._settings_timer.timeout.connect(self._flush_settings)

        self._wire()
        self._reminder_timer.start()
        self._place_ball()
        self._build_tray()

    # ------------------------------------------------------------------ setup
    def _wire(self) -> None:
        self.ball.clicked.connect(self._toggle_panel)
        self.ball.moved.connect(self._follow_pet)
        self.ball.moved.connect(self._place_bubble)
        self.ball.context_requested.connect(self._show_menu)
        self.ball.hover_in.connect(self._show_hover)
        self.ball.hover_out.connect(self._hide_hover)

        self.worker.snapshot.connect(self._on_snapshot)
        self.worker.busy.connect(self._on_busy)
        self.worker.submitted.connect(self._on_submitted)
        self.worker.downloaded.connect(self._on_downloaded)
        self.worker.log.connect(self._append_log)
        self.worker.auth_expired.connect(self._on_auth_expired)

    # ------------------------------------------------------------ 看板窗口
    def _ensure_shell(self) -> "Shell":
        """看板窗口只建一次；数据、写操作、登录都接在 Dock 上。"""
        if getattr(self, "shell", None) is None:
            from wsdock.ui.shell import Shell
            self.shell = Shell(on_refresh=self.worker.kick,
                               on_detail=self.worker.request_detail,
                               on_submit=self.worker.request_submit,
                               on_download=self.worker.request_download,
                               settings=self.settings)
            self.shell.login_requested.connect(self._on_shell_login)
            self.shell.settings_changed.connect(self._on_settings_changed)
            self.shell.export_requested.connect(self._export_ics)
            self.worker.detail_ready.connect(self.shell.show_detail)
            self.worker.submitted.connect(self.shell.on_submit_result)
            self.worker.downloaded.connect(self.shell.on_download_result)
            if self._snapshot is not None:
                self.shell.apply_snapshot(self._snapshot)
        return self.shell

    def _toggle_panel(self) -> None:
        """点球 / 托盘 / 快捷方式：总是把主窗口叫到最前，不再第二次点击就收起。"""
        self.show_main()

    def show_main(self) -> None:
        shell = self._ensure_shell()
        # 被最小化时必须 showNormal；普通 show() 不会把它从任务栏还原。
        if shell.isMinimized():
            shell.showNormal()
        else:
            shell.show()
        # 窗口被拖到屏幕外时也拉回来
        try:
            screen = QApplication.screenAt(shell.frameGeometry().center())                 or QApplication.primaryScreen()
        except Exception:
            screen = QApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            if not area.intersects(shell.frameGeometry()):
                shell.move(area.center() - shell.rect().center())
        shell.raise_()
        shell.activateWindow()
        # 从后台进程/托盘唤醒时，Qt 的 activateWindow 有时会被 Windows 前台锁挡掉。
        if sys.platform.startswith("win"):
            try:
                import ctypes
                u32 = ctypes.windll.user32
                u32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
                u32.ShowWindow.restype = ctypes.c_bool
                u32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
                u32.SetForegroundWindow.restype = ctypes.c_bool
                u32.BringWindowToTop.argtypes = [ctypes.c_void_p]
                u32.BringWindowToTop.restype = ctypes.c_bool
                hwnd = ctypes.c_void_p(int(shell.winId()))
                # Qt 不知道窗口被系统隐藏时，show() 可能不会真的 ShowWindow；
                # SW_RESTORE 同时处理最小化和“外部隐藏”。
                u32.ShowWindow(hwnd, 9)
                u32.SetForegroundWindow(hwnd)
                u32.BringWindowToTop(hwnd)
            except Exception:
                pass
        # 置顶层才需要把球重新提到最前；普通 / 贴桌面模式下球应当留在
        # 主窗口后面，否则打开看板时球又会跳出来挡住内容。
        if (self.settings.window_level or "top") == "top":
            self.ball.raise_()

    def _place_ball(self) -> None:
        screen = QApplication.primaryScreen().availableGeometry()
        if self.settings.ball_x is not None and self.settings.ball_y is not None:
            x, y = self.settings.ball_x, self.settings.ball_y
        else:
            x = screen.right() - self.ball.width() - 24
            y = screen.center().y() - self.ball.height() // 2
        x = max(screen.left(), min(x, screen.right() - self.ball.width()))
        y = max(screen.top(), min(y, screen.bottom() - self.ball.height()))
        self.ball.move(x, y)

    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(make_icon(), self)
        self.tray.setToolTip("晚星看板 · Vesper Board")
        menu = QMenu()
        act_open = QAction("打开看板窗口", self)
        act_open.triggered.connect(self._toggle_panel)
        self.act_ball = QAction("显示悬浮球", self)
        self.act_ball.setCheckable(True)
        self.act_ball.setChecked(bool(getattr(self.settings, "show_ball", True)))
        self.act_ball.triggered.connect(self._on_toggle_ball)
        act_refresh = QAction("立即刷新", self)
        act_refresh.triggered.connect(self.worker.kick)
        act_settings = QAction("设置…", self)
        act_settings.triggered.connect(self._open_settings)
        act_quit = QAction("退出", self)
        act_quit.triggered.connect(self.shutdown)
        menu.addAction(act_open)
        menu.addAction(self.act_ball)
        menu.addAction(act_refresh)
        menu.addSeparator()
        menu.addAction(act_settings)
        menu.addSeparator()
        self.level_actions = {}
        for key, label in (("top", "置顶显示"),
                           ("normal", "普通窗口层"),
                           ("desktop", "贴桌面（不挡窗口）")):
            act = QAction(label, self)
            act.setCheckable(True)
            act.triggered.connect(lambda _checked=False, k=key: self._apply_level(k))
            menu.addAction(act)
            self.level_actions[key] = act
        menu.addSeparator()
        menu.addAction(act_quit)
        menu.aboutToShow.connect(self._sync_level_actions)
        menu.setStyleSheet(theme.menu_qss())
        localize_widget(menu)
        self._tray_menu = menu
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self._toggle_panel() if reason == QSystemTrayIcon.ActivationReason.Trigger else None
        )
        self.tray.show()

    def start(self) -> None:
        # 正常应用的主窗口先起来；悬浮球只是旁边的附件。
        shell = self._ensure_shell()
        shell.show()
        shell.raise_()
        shell.activateWindow()
        logging.getLogger("wsdock.perf").info(
            "主窗口: visible=%s size=%s title=%s hwnd=%s",
            shell.isVisible(), shell.size(), shell.windowTitle(), int(shell.winId()))

        self.ball.set_skin(getattr(self.settings, "pet_skin", ""))
        self.ball.set_pet_size(int(getattr(self.settings, "pet_size", 92) or 92))
        self._apply_level(self.settings.window_level or "top", persist=False)
        self._apply_ball_visibility()
        force_setup = "--setup" in sys.argv
        if force_setup or not session_store.has_any_canvas_auth():
            self._open_settings(first_run=True)
            if not self.settings.first_run_done:
                # 第一次用：直接把登录窗叫出来，之后靠保存的会话启动
                self.settings.first_run_done = True
                try:
                    self.settings.save()
                except OSError:
                    pass
                QTimer.singleShot(900, self._on_login_requested)
        # AMS 会话缺失或过期都不必在这里开窗：worker 每次采集都会先试
        # `wsdock.sso.renew_ams()`——AMS 的 /sso/login 是纯 HTTP 的 CAS 换票，
        # 只要 IAM 的 usk 还在，0.3 秒就能拿回新 SESSION（实测 2026-12-04）。
        # 只有连 IAM 会话也没了，才会发 auth_expired 走到 _on_auth_expired。
        self.worker.start()

    # ---------------------------------------------------------------- actions
    # ------------------------------------------------------- 定时提醒
    def _on_scheduled_remind(self, assignment, minutes: int) -> None:
        when = datetime.now() + timedelta(minutes=max(1, int(minutes)))
        reminders.add(assignment.id, assignment.title, when)
        if not autostart_mod.is_enabled():
            try:
                autostart_mod.set_enabled(True)
                self.toast.show_text(t("toast.autostart_on"), self.ball.frameGeometry(), 4200)
            except OSError:
                pass
        self.toast.show_text(t("toast.remind_set") % when.strftime("%m-%d %H:%M"),
                             self.ball.frameGeometry())
        if not self._reminder_timer.isActive():
            self._reminder_timer.start()

    def _on_scheduled_remind_at(self, assignment, when) -> None:
        """右键里自己挑的日期时间，直接按那个时间点提醒。"""
        reminders.add(assignment.id, assignment.title, when)
        if not autostart_mod.is_enabled():
            try:
                autostart_mod.set_enabled(True)
                self.toast.show_text(t("toast.autostart_on"), self.ball.frameGeometry(), 4200)
            except OSError:
                pass
        self.toast.show_text(t("toast.remind_set") % when.strftime("%m-%d %H:%M"),
                             self.ball.frameGeometry())
        if not self._reminder_timer.isActive():
            self._reminder_timer.start()

    def _check_scheduled_reminders(self) -> None:
        for item in reminders.due():
            if self._quiet_now():
                continue
            self.tray.showMessage(t("tray.reminder"), item["title"],
                                  QSystemTrayIcon.MessageIcon.Information, 10000)
            self.toast.show_text("%s · %s" % (t("tray.reminder"), item["title"]),
                                 self.ball.frameGeometry(), 4200)
            reminders.remove(item["id"])

    def _follow_pet(self) -> None:
        """拖着人物走：没有面板了，球就是唯一的悬浮件。"""
        pass

    # ------------------------------------------------------------ reminders
    @staticmethod
    def _active(snap: Snapshot) -> list[Assignment]:
        """归档过的作业不再参与任何提醒、计数和角标。"""
        ids = archive.ids()
        return [a for a in snap.assignments if a.id not in ids]

    def _check_reminders(self, snap: Snapshot) -> None:
        """New homework and anything due within two hours."""
        now = datetime.now()
        active = self._active(snap)
        current = {a.id for a in active if not a.is_submitted}
        first_run = self._seen_ids is None
        new_ids = current - (self._seen_ids or set())
        self._seen_ids = current

        if not first_run and not self._quiet_now():
            for assignment in active:
                if assignment.id in new_ids and not assignment.is_reminder:
                    self.tray.showMessage(
                        "新作业", "%s · %s" % (assignment.course_name, assignment.title),
                        QSystemTrayIcon.MessageIcon.Information, 6000,
                    )
                    break

        for assignment in active:
            if assignment.is_submitted or assignment.is_reminder or assignment.due_at is None:
                continue
            due = assignment.due_at
            if due.tzinfo:
                due = due.astimezone().replace(tzinfo=None)
            left = (due - now).total_seconds()
            if 0 < left <= 7200 and assignment.id not in self._notified:
                if self._quiet_now():
                    continue
                self._notified.add(assignment.id)
                self.tray.showMessage(
                    "即将截止",
                    "%s · 还剩 %d 分钟" % (assignment.title, max(1, int(left // 60))),
                    QSystemTrayIcon.MessageIcon.Warning, 8000,
                )

    # ------------------------------------------------------- 提醒时间窗
    def _quiet_now(self) -> bool:
        """勿扰时段内不弹任何提示（数字照常更新）。"""
        start = int(getattr(self.settings, "quiet_start", 23) or 0)
        end = int(getattr(self.settings, "quiet_end", 7) or 0)
        return in_quiet_hours(datetime.now().hour, start, end)

    def _check_class_reminders(self, snap: Snapshot) -> None:
        """开课前 N 分钟提醒一次，同一节课只提醒一次。"""
        if not getattr(self.settings, "class_reminders", True):
            return
        minutes = max(1, int(getattr(self.settings, "class_remind_minutes", 10)))
        now = datetime.now()
        today = now.date().isoformat()
        self._class_seen = {k for k in self._class_seen if k[0] == today}
        for lesson in snap.lessons:
            start = lesson.start
            if start is None:
                continue
            if start.tzinfo:
                start = start.astimezone().replace(tzinfo=None)
            left = (start - now).total_seconds()
            if not 0 < left <= minutes * 60:
                continue
            key = (start.date().isoformat(), start.strftime("%H:%M"), lesson.title)
            if key in self._class_seen:
                continue
            self._class_seen.add(key)
            if self._quiet_now():
                continue
            where = lesson.location or lesson.title
            text = "%s · %d 分钟后上课" % (where, max(1, int(left // 60)))
            self.tray.showMessage("快上课了", text, QSystemTrayIcon.MessageIcon.Information, 8000)
            self.toast.show_text(text, self.ball.frameGeometry())

    def _maybe_daily_brief(self, snap: Snapshot) -> None:
        """每天第一条早报：今天几节课、几个待交、最近一件是什么。"""
        if not getattr(self.settings, "daily_brief", True):
            return
        now = datetime.now()
        if now.hour < 7 or self._quiet_now():
            return
        day = now.date().isoformat()
        if getattr(self.settings, "last_brief_day", "") == day:
            return
        if not snap.canvas_ok and not snap.ams_ok:
            return
        parts = []
        if snap.ams_ok:
            parts.append(translate("今天 %d 节课")
                         % len([l for l in snap.lessons if l.start]))
        pending = [a for a in self._active(snap) if not a.is_submitted and not a.is_reminder]
        if snap.canvas_ok:
            parts.append(translate("%d 个待交") % len(pending))
        if not parts:
            return
        text = " · ".join(parts)
        soon = self._next_due_text(pending, now)
        if soon:
            text += translate("，最近一件 ") + soon
        self.settings.last_brief_day = day
        try:
            self.settings.save()
        except OSError:
            pass
        self.tray.showMessage("早上好", text, QSystemTrayIcon.MessageIcon.Information, 10000)
        self.toast.show_text(text, self.ball.frameGeometry())

    @staticmethod
    def _next_due_text(pending, now: datetime) -> str:
        due = None
        title = ""
        for assignment in pending:
            if assignment.due_at is None:
                continue
            d = assignment.due_at
            if d.tzinfo:
                d = d.astimezone().replace(tzinfo=None)
            if due is None or d < due:
                due, title = d, assignment.title
        if due is None:
            return ""
        return "%s（%s）" % (title, human_left((due - now).total_seconds()))

    def _pending_count(self, snap: Snapshot) -> tuple[int, bool]:
        """(还要交几件，24 小时内有没有急件)。原来在 Panel 里，搬到这。"""
        if not snap:
            return 0, False
        items = self._active(snap)
        now = datetime.now()
        built = agenda_mod.build(items, now)
        return built.actionable, built.urgent

    def _hover_summary(self) -> str:
        """球悬停条的一句摘要：在上课 / 下一节 / 下一件要交的。"""
        snap = self._snapshot
        if not snap:
            return ""
        if snap.ams_ok and snap.lessons:
            now = datetime.now()
            for lesson in snap.lessons:
                if lesson.start and lesson.end and lesson.start <= now <= lesson.end:
                    where = f" · {lesson.location}" if lesson.location else ""
                    return t("hover.in_class") % (lesson.start.strftime("%H:%M"),
                                                  lesson.end.strftime("%H:%M"), where)
            upcoming = [l for l in snap.lessons if l.start and l.start > now]
            if upcoming:
                nxt = upcoming[0]
                return t("hover.next_class") % (nxt.start.strftime("%H:%M"), nxt.title)
        active = self._active(snap)
        active.sort(key=lambda a: (a.due_at is None, a.due_at or datetime.now()))
        if active and not active[0].is_submitted:
            item = active[0]
            when = fmt_relative(item.due_at) if item.due_at else t("time.nodeadline")
            return f"下一件 {when} · {item.title}"
        return ""

    def _badge_text(self, snap: Snapshot) -> str | None:
        """角标口径：默认是待交数量；选了 due 就显示离最近截止还有多久。"""
        if getattr(self.settings, "badge_mode", "count") != "due":
            return None
        now = datetime.now()
        due = None
        for assignment in self._active(snap):
            if assignment.is_submitted or assignment.is_reminder or assignment.due_at is None:
                continue
            d = assignment.due_at
            if d.tzinfo:
                d = d.astimezone().replace(tzinfo=None)
            if due is None or d < due:
                due = d
        if due is None:
            return None
        text = badge_left((due - now).total_seconds())
        if text != getattr(self, "_last_badge", None):
            self._last_badge = text
            logging.getLogger("wsdock.perf").info("角标：%s", text)
        return text

    # ---------------------------------------------------------------- focus
    # ---------------------------------------------------- silent re-login
    def _on_auth_expired(self, which: str) -> None:
        """会话彻底失效——worker 的 HTTP 续期已经试过并且失败了。

        worker 每次采集都会先走 ``wsdock.sso.renew_ams()``（AMS 的 /sso/login
        是纯 HTTP 的 CAS 换票，只要 IAM 的 usk 还在就必然成功）。信号能走到
        这里，说明 IAM 会话本身也过期了——隐藏窗再怎么跑也变不出密码，直接
        开一个可见的登录窗让用户输一次，别再让他对着「没反应」猜。
        """
        now = time.time()
        if now < self._relogin_block_until:
            return
        if now - self._last_relogin < 300:
            return
        self._last_relogin = now
        # 谁过期就开谁的登录窗：AMS 过期却开 Canvas 窗时，Canvas 靠着还有效
        # 的 cookie 自动通过，IAM 的 usk 与 AMS 的 SESSION 一点没刷新，
        # 五分钟后 worker 再次报 AMS 失效——表现就是「登录窗反复弹」。
        mode = which if which in ("canvas", "ams") else "canvas"
        self._silent_relogin(mode, which, visible=True)

    def _silent_relogin(self, mode: str = "canvas", reason: str = "",
                        visible: bool = False) -> None:
        if self._relogin_window is not None:
            return
        if time.time() < self._relogin_block_until:
            return
        try:
            from wsdock.ui.login import LoginWindow
        except Exception as exc:
            logging.getLogger("wsdock.perf").warning(
                "续期窗口不可用：%s", exc, exc_info=True)
            return
        window = LoginWindow(mode)
        if not visible:
            # 后台续期：能跑就静默跑完，不抢焦点。
            # 连 IAM 都过期时改开可见窗口，用户得自己输密码。
            window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.succeeded.connect(self._on_silent_login)
        # 页面每到一步就重新计时；整条链只要还在动，就不要在半路掐掉。
        window.progress.connect(self._touch_silent_login)
        window.incomplete.connect(self._on_silent_incomplete)
        window.finished.connect(lambda _result, w=window: self._end_silent_login(w))
        self._relogin_window = window
        self._relogin_reason = reason or mode
        self._silent_deadline = time.monotonic() + SILENT_MAX
        window.show()          # visible=False 时 WA_DontShowOnScreen：不可见、不抢焦点
        self._set_login_refreshing(True)
        logging.getLogger("wsdock.perf").info(
            "%s续期（Canvas 入口，因 %s 过期）…",
            "可见" if visible else "静默", self._relogin_reason)
        self._silent_timer.start(int(SILENT_IDLE * 1000))

    def _touch_silent_login(self) -> None:
        """登录链有进展：把「卡住」的计时往后推。"""
        if self._relogin_window is None:
            return
        if time.monotonic() >= self._silent_deadline:
            self._silent_stalled()
            return
        self._silent_timer.start(int(SILENT_IDLE * 1000))

    def _silent_stalled(self) -> None:
        """隐藏窗停在 IAM 登录页：这一步没有密码过不去，交给用户。"""
        window = self._relogin_window
        if window is None:
            return
        logging.getLogger("wsdock.perf").info(
            "静默续期停住（%s），需要用户重新登录", self._relogin_reason)
        self._relogin_block_until = time.time() + RELIGIN_FAIL_COOLDOWN
        self._notify_relogin_needed()
        self._end_silent_login(window)

    def _on_silent_incomplete(self) -> None:
        """Canvas 续上了，但 AMS 那段没等到——同样得让用户知道。"""
        if time.time() < self._relogin_block_until:
            return
        self._relogin_block_until = time.time() + RELIGIN_FAIL_COOLDOWN
        self._notify_relogin_needed()

    def _notify_relogin_needed(self) -> None:
        text = t("toast.relogin_needed")
        try:
            self.toast.show_text(text, self.ball.frameGeometry(), 7000)
        except Exception:                       # 窗口正在销毁时忽略
            pass
        tray = getattr(self, "tray", None)
        if tray is not None:
            try:
                tray.showMessage(t("tray.relogin"), text,
                                 QSystemTrayIcon.MessageIcon.Information, 8000)
            except Exception:
                pass

    def _on_silent_login(self, mode: str, payload: dict) -> None:
        self._on_login_payload(mode, payload)

    def _on_login_payload(self, mode: str, payload: dict) -> None:
        """登录窗成功后的唯一落盘入口——可见登录和静默续期都走这里。

        之前可见登录只 kick 了 worker，没有把新 cookie 写进 canvas_session.bin /
        ams_session.bin，worker 继续拿旧会话请求，就表现为「重新登录了还是断」。
        """
        cookies = (payload or {}).get("cookies") or {}
        if cookies:
            if mode == "ams":
                session_store.save_ams_cookies(cookies)
            else:
                session_store.save_cookies(cookies)
        # 续上了就把失败冷却清掉，下次再掉线还能立刻重试。
        self._relogin_block_until = 0.0
        self._last_relogin = time.time()
        self._set_login_refreshing(False)
        self.worker.kick()

    def _set_login_refreshing(self, refreshing: bool) -> None:
        shell = getattr(self, "shell", None)
        if shell is not None and hasattr(shell, "set_login_refreshing"):
            shell.set_login_refreshing(refreshing)

    def _end_silent_login(self, window) -> None:
        # 先摘掉引用再 close()：close 会触发 finished，避免在收尾里绕回来。
        if self._relogin_window is window:
            self._relogin_window = None
            self._silent_timer.stop()
            self._set_login_refreshing(False)
        try:
            window.close()
        except RuntimeError:                    # 已经被 Qt 回收
            pass

    def _on_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        self._refresh_ball_mode()
        if getattr(self, "shell", None) is not None:
            self.shell.set_busy(self._busy)
        if busy:
            self._say("refresh", t("say.refresh"), 8.0)

    def _refresh_ball_mode(self) -> None:
        was = self.ball.current_state()
        if self._busy:
            self.ball.set_mode("syncing")
        elif self._in_class:
            self.ball.set_mode("class")
        else:
            self.ball.set_mode("idle")
        if not self._busy and self._in_class and was != "class":
            self._say("class", t("say.class"), 5.0)

    def _remind(self, assignment) -> None:
        title = assignment.title
        QTimer.singleShot(30 * 60 * 1000, lambda: self.tray.showMessage(
            "提醒", title, QSystemTrayIcon.MessageIcon.Information, 10000))
        self.toast.show_text(t("toast.reminded") % title, self.ball.frameGeometry())

    def _start_focus(self, assignment) -> None:
        self._focus = {"title": assignment.title,
                       "ends": datetime.now() + timedelta(minutes=25)}
        self._focus_timer.start()
        self.toast.show_text("专注开始 · 25 分钟", self.ball.frameGeometry())

    def _focus_text(self) -> str:
        if not self._focus:
            return ""
        left = int((self._focus["ends"] - datetime.now()).total_seconds())
        left = max(0, left)
        return "专注 %02d:%02d · %s" % (left // 60, left % 60, self._focus["title"])

    def _tick_focus(self) -> None:
        if not self._focus:
            self._focus_timer.stop()
            return
        if (self._focus["ends"] - datetime.now()).total_seconds() > 0:
            return
        title = self._focus["title"]
        self._focus = None
        self._focus_timer.stop()
        self.tray.showMessage("专注结束", "%s · 25 分钟到了" % title,
                              QSystemTrayIcon.MessageIcon.Information, 8000)

    # ---------------------------------------------------------------- export
    def _export_ics(self) -> None:
        from wsdock.ics import build_ics

        snap = self._snapshot
        if snap is None:
            self.toast.show_text("还没有数据，先刷新一次", self.ball.frameGeometry())
            return
        lessons = snap.lessons_week or snap.lessons
        text = build_ics(lessons, snap.assignments)
        target = Path.home() / "Downloads" / "VesperBoard" / "vesper-board.ics"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        except OSError as exc:
            self.toast.show_text("导出失败：%s" % exc, self.ball.frameGeometry())
            return
        self.toast.show_text("已导出 %s" % target.name, self.ball.frameGeometry())
        self.tray.showMessage("已导出课表", str(target),
                              QSystemTrayIcon.MessageIcon.Information, 6000)

    def _show_menu(self, pos: QPoint) -> None:
        self._tray_menu.popup(pos)

    def _on_snapshot(self, snap: Snapshot) -> None:
        self._snapshot = snap
        now = datetime.now()
        self._in_class = any(
            lesson.start and lesson.end and lesson.start <= now <= lesson.end
            for lesson in snap.lessons
        )
        self._refresh_ball_mode()
        self._check_reminders(snap)
        self._check_class_reminders(snap)
        self._maybe_daily_brief(snap)
        if getattr(snap, "user_name", "") and snap.user_name != getattr(self.settings, "user_name", ""):
            self.settings.user_name = snap.user_name
            try:
                self.settings.save()
            except OSError:
                pass
        if getattr(self, "shell", None) is not None:
            self.shell.apply_snapshot(snap)
        count, urgent = self._pending_count(snap)
        self.ball.set_state(count, urgent, snap.canvas_ok, self._badge_text(snap))
        tip = "晚星看板 · Vesper Board"
        if snap.canvas_ok:
            tip += translate(" · 要交 %d 项") % count
        if snap.ams_ok and snap.lessons:
            tip += translate(" · 今天 %d 节课") % len(snap.lessons)
        self.ball.setToolTip(tip)
        self.tray.setToolTip(tip)
        self._speak_snapshot(snap, count, urgent)

    def _on_submitted(self, result: dict) -> None:
        # 提交成功与否都留一行日志，出问题时能直接看到 Canvas 的原话
        self._append_log("提交结果：%s" % result.get("message", ""))
        if result.get("ok"):
            self.worker.kick()
        message = result.get("message", "完成")
        self.toast.show_text(message, self.ball.frameGeometry(),
                             msec=4200 if result.get("ok") else 6000)
        if self.shell is None or not self.shell.isVisible():
            self.tray.showMessage("Vesper Board", message, QSystemTrayIcon.MessageIcon.Information, 4000)

    def _on_downloaded(self, result: dict) -> None:
        message = result.get("message", "完成")
        self.toast.show_text(message, self.ball.frameGeometry(),
                             msec=4200 if result.get("ok") else 6000)
        if self.shell is None or not self.shell.isVisible():
            self.tray.showMessage("Vesper Board", message,
                                  QSystemTrayIcon.MessageIcon.Information, 4000)

    def _open_settings(self, first_run: bool = False) -> None:
        """设置就是看板窗口里的设置页。"""
        shell = self._ensure_shell()
        shell.open_page("settings")
        shell.show()
        shell.raise_()
        shell.activateWindow()

    def _on_shell_login(self, mode: str) -> None:
        """从主窗口点登录：开一个看得见的登录窗，成功后立刻刷新。"""
        try:
            from wsdock.ui.login import LoginWindow
        except Exception:
            return
        self._cancel_silent_login()
        window = LoginWindow(mode)
        window.succeeded.connect(self._on_login_payload)
        window.show()
        window.raise_()
        self._shell_login = window

    def _on_login_requested(self) -> None:
        """从球/托盘点登录：直接开登录窗，成功后刷新。"""
        try:
            from wsdock.ui.login import LoginWindow
        except Exception:
            return
        self._cancel_silent_login()
        window = LoginWindow("canvas")
        window.succeeded.connect(self._on_login_payload)
        window.show()
        window.raise_()
        self._shell_login = window

    def _cancel_silent_login(self) -> None:
        """用户主动点登录时，先收掉后台那个不可见的续期窗，避免两个登录窗打架。"""
        window = self._relogin_window
        if window is None:
            return
        self._end_silent_login(window)

    def _on_settings_changed(self) -> None:
        # 落盘和 worker 重载合并到 400ms 后执行；拖动过程中只做便宜的即时预览。
        self._settings_timer.start()
        # 语言切换和换主题一样走整窗重建：界面文字在控件创建时写死，
        # 只靠 localize 扫描盖不住点开才建的对话框和详情面板。
        before_lang = getattr(self, "_active_lang", i18n.LANG)
        self._active_lang = i18n.LANG
        self.ball.set_skin(getattr(self.settings, "pet_skin", ""))
        self.ball.set_pet_size(int(getattr(self.settings, "pet_size", 92) or 92))
        self.ball.set_glow(bool(getattr(self.settings, "pet_glow", False)))
        self.ball.set_badge(bool(getattr(self.settings, "show_badge", False)))
        self._apply_ball_visibility()
        before = theme.MODE
        before_scale = theme.FONT_SCALE
        theme.apply_mode(getattr(self.settings, "theme_mode", "system"))
        theme.set_font_scale(getattr(self.settings, "font_size", "small"))
        theme.apply_palette(QApplication.instance())
        if getattr(self, "_tray_menu", None) is not None:
            # 托盘菜单是常驻对象，换主题后要重新套一遍配色；语言同理。
            self._tray_menu.setStyleSheet(theme.menu_qss())
            localize_widget(self._tray_menu)
        if self.shell is not None:
            if (theme.MODE != before or theme.FONT_SCALE != before_scale
                    or i18n.LANG != before_lang):
                # 颜色和字号都在控件创建时写进了 QSS / QFont，只能整窗重建。
                # 语言同理：重建后所有页面按新语言重新构建。
                QTimer.singleShot(0, self._rebuild_shell)
            else:
                self.shell.update()
        self._apply_level(self.settings.window_level or "top", persist=False)

    def _flush_settings(self) -> None:
        """一次设置变更的收尾：落盘 + 让 worker 用新设置重拉。"""
        try:
            self.settings.save()
        except OSError:
            pass
        self.worker.reload(self.settings)
        self.worker.kick()

    def _rebuild_shell(self) -> None:
        was_open = self.shell is not None and self.shell.isVisible()
        # 换主题会重建整窗；重建后回到用户原来那一页，而不是甩回「今天」。
        key = "today"
        section = ""
        if self.shell is not None:
            key = getattr(self.shell, "_current_key", "today") or "today"
            if key == "settings":
                section = self.shell.settings_page.current_section()
            self.shell.hide()
            self.shell.deleteLater()
            self.shell = None
        if was_open:
            shell = self._ensure_shell()
            shell.show()
            shell.raise_()
            shell.activateWindow()
            if key != "today":
                shell.open_page(key)
                if key == "settings" and section:
                    shell.settings_page.show_section(section)

    def _on_submit_confirmed(self, assignment, paths) -> None:
        files = paths if isinstance(paths, (list, tuple)) else [paths]
        self.toast.show_text("正在上传…", self.ball.frameGeometry())
        self.worker.request_submit(assignment, list(files))

    def _open_url(self, url: str) -> None:
        """Only ever hand http(s) URLs to the shell — never file:, javascript: etc."""
        if not url:
            return
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        parsed = QUrl(url)
        if parsed.scheme() not in ("http", "https") or not parsed.host():
            self._append_log(f"拒绝打开非 http(s) 链接：{url[:60]}")
            return
        QDesktopServices.openUrl(parsed)

    @staticmethod
    def _append_log(message: str) -> None:
        log.info(message)
        # 日志统一走 VaultLogHandler（密文落盘），不再手动 open("a") 写明文

    # ------------------------------------------------------------------ close
    # ------------------------------------------------------------ z-order
    def _sync_level_actions(self) -> None:
        if hasattr(self, "act_ball"):
            self.act_ball.setChecked(bool(getattr(self.settings, "show_ball", True)))
        current = self.settings.window_level or "top"
        for key, action in self.level_actions.items():
            action.setChecked(key == current)

    def _apply_level(self, level: str, persist: bool = True) -> None:
        """top = always on top, normal = ordinary window, desktop = bottom layer."""
        level = level if level in ("top", "normal", "desktop") else "top"
        self.settings.window_level = level
        if persist:
            try:
                self.settings.save()
            except OSError:
                pass
        self._set_native_level(self.ball, level)
        # 气泡 / 悬停条 / toast 不跟着切层的话，球在「普通窗口层」时它们
        # 仍然是 HWND_TOPMOST，会压住用户正在用的窗口。
        for popup in (self.tip, self.toast, self.bubble):
            popup.set_ball_level(level)

    def _on_toggle_ball(self, checked: bool) -> None:
        self.settings.show_ball = bool(checked)
        try:
            self.settings.save()
        except OSError:
            pass
        self._apply_ball_visibility()

    def _apply_ball_visibility(self) -> None:
        show = bool(getattr(self.settings, "show_ball", True))
        level = self.settings.window_level or "top"
        if show:
            self.ball.show()
            self._set_native_level(self.ball, level)
            for popup in (self.tip, self.toast, self.bubble):
                popup.set_ball_level(level)
        else:
            self.ball.hide()
            for popup in (self.tip, self.toast, self.bubble):
                popup.hide()
        if hasattr(self, "act_ball"):
            self.act_ball.setChecked(show)

    @staticmethod
    def _set_native_level(widget, level: str) -> None:
        set_native_level(widget, level)

    # -------------------------------------------------------------- hover
    def _show_hover(self) -> None:
        text = self._focus_text() or self._hover_summary()
        self.tip.show_text(text, self.ball.frameGeometry())

    def _hide_hover(self) -> None:
        self.tip.hide()

    def eventFilter(self, obj, event):  # noqa: N802
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------- speech
    def _say(self, key: str, text: str, seconds: float = 6.0) -> None:
        """人物说一句话。同一句 45 秒内不重复，看板窗口开着时不打扰。"""
        if self.shell is not None and self.shell.isVisible():
            return
        now = time.time()
        if key and key == self._speech_key and now - self._speech_at < 45:
            return
        self._speech_key = key
        self._speech_at = now
        self.bubble.say(text, self.ball.frameGeometry(), seconds)

    def _speak_snapshot(self, snap: Snapshot, count: int, urgent: bool) -> None:
        # 第一次刷新完先打个招呼，保证一打开就能看到人物说话
        if self._first_snap:
            self._first_snap = False
            if snap.canvas_ok:
                line = t("say.hello") % count if count else t("say.done")
                self._say("hello", line, 8.0)
                return
        if not snap.canvas_ok and snap.canvas_error:
            self._say("error", t("say.error"), 6.0)
            return
        if count <= 0:
            self._say("done", t("say.done"), 5.0)
            return
        if urgent:
            self._say("urgent", t("say.urgent") % count, 5.0)
            return
        nxt = self._hover_summary()
        if nxt:
            self._say("next", nxt, 5.0)

    def _place_bubble(self) -> None:
        if self.bubble.isVisible():
            self.bubble.say(self.bubble._text, self.ball.frameGeometry(), 2.5)

    def shutdown(self) -> None:
        self.settings.ball_x = self.ball.x()
        self.settings.ball_y = self.ball.y()
        try:
            self.settings.save()
        except OSError:
            pass
        if not self.worker.stop():
            # 线程还在收尾：保留引用，别让 QThread 在运行中被回收；
            # 进程退出时由系统回收，好过强行 terminate 留下半个加密文件。
            _ORPHAN_WORKERS.append(self.worker)
        self.tray.hide()
        QApplication.quit()


# 退出流程中还在收尾的工作线程（避免 QThread 被提前析构）
_ORPHAN_WORKERS: list = []


_MUTEX = None


def _instance_name() -> str:
    """单实例的名字。

    开发时可以并开一个实例（VESPER_INSTANCE=dev）；打包后只允许自检模式用它，
    否则设置一个环境变量就能让第二个实例和正式实例共用同一个数据目录——
    两个进程同时写加密日志/迁移目录，谁也不知道会剩下什么。
    """
    override = os.environ.get("VESPER_INSTANCE") or ""
    if override and (not getattr(sys, "frozen", False) or _headless()):
        return override
    return paths.APP_NAME


def already_running() -> bool:
    """单实例。

    Windows 上用命名互斥量：QLockFile 靠锁文件的 mtime + PID 判断，实测出现过
    两个进程同时认为自己持有锁（旧进程被认定成 stale），结果桌面上并排两个球、
    一个还是旧代码。
    """
    global _MUTEX
    if _MUTEX or globals().get("_LOCK"):
        # 本次进程已经拿到锁。再建一个同名互斥量/锁文件会得到「已存在」，
        # 把自己误判成「已有实例」。
        return False

    name = _instance_name()

    if sys.platform.startswith("win"):
        try:
            import ctypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateMutexW.restype = ctypes.c_void_p
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            # CreateMutexW 成功时不会清零 last error，必须先自己置 0，
            # 否则读到上一次调用残留的 ERROR_ALREADY_EXISTS（183）会误判。
            ctypes.set_last_error(0)
            handle = k32.CreateMutexW(None, False, name)
            already = ctypes.get_last_error() == 183   # ERROR_ALREADY_EXISTS
            if not handle:
                raise OSError(ctypes.get_last_error())
            if already:
                k32.CloseHandle(handle)                # 别人创建的，别持有
                return True
            _MUTEX = handle                            # 进程存活期间一直持有
            return False
        except Exception:
            pass
    # 锁放在数据目录的父级：这里还没决定是否要迁移/创建数据目录
    lock_dir = paths.root_dir().parent
    try:
        lock_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        import tempfile
        lock_dir = Path(tempfile.gettempdir())
    lock = QLockFile(str(lock_dir / ("%s.lock" % name)))
    lock.setStaleLockTime(30_000)
    if not lock.tryLock(100):
        return True
    globals()["_LOCK"] = lock          # keep the lock alive for the process
    return False


def _activate_name() -> str:
    suffix = _instance_name() if _instance_name() != paths.APP_NAME else ""
    return "VesperBoard-activate" + (("-" + suffix) if suffix else "")


def _activate_existing(attempts: int = 6, timeout_ms: int = 400) -> bool:
    """第二个实例启动时，让已经在跑的那个把主窗口叫到前面。

    第一个实例从「单实例检查」到 ``server.listen()`` 之间要建目录、迁移数据、
    起 Qt；冷启动叠上杀软扫描常常超过一秒。只连一次就判失败，会把「正在正常
    启动」误报成「卡死了，去任务管理器结束它」——用户恰恰是因为点了没反应才
    会点第二次。所以这里按几百毫秒一轮重试，总共等三秒多再下结论。
    """
    for attempt in range(attempts):
        sock = QLocalSocket()
        sock.connectToServer(_activate_name())
        if sock.waitForConnected(timeout_ms):
            try:
                sock.write(b"show\n")
                sock.flush()
                sock.waitForBytesWritten(timeout_ms)
            finally:
                sock.disconnectFromServer()
            return True
        sock.abort()
        if attempt + 1 < attempts:
            time.sleep(0.25)          # 还没进事件循环，直接 sleep 没问题
    return False


def _ensure_core_app():
    """单实例分支用的轻量 app：已有任意 app 对象就别再建。

    QCoreApplication 与 QApplication 共存会让 Qt 直接 abort，所以测试必须能
    把这个函数整体打桩掉——否则一个用例建了 core app，同进程后面所有 UI
    用例都会无 traceback 地硬崩。返回的对象要由调用方持有，否则会被回收。
    """
    app = QCoreApplication.instance()
    if app is None:
        app = QCoreApplication(sys.argv[:1])
    return app


def _accept_activate(server, dock) -> None:
    logging.getLogger("wsdock.perf").info("收到快捷方式唤醒")
    while server.hasPendingConnections():
        conn = server.nextPendingConnection()
        if conn is None:
            break
        try:
            conn.readAll()
        except Exception:
            pass
        conn.disconnectFromServer()
        conn.deleteLater()
    dock.show_main()


def main() -> int:
    """唯一入口：任何启动期异常都要让用户看见，而不是静默消失。"""
    _boot_mark("进程启动")
    try:
        return _main()
    except (SystemExit, KeyboardInterrupt):
        raise                           # Ctrl-C 不是启动失败，别变成模态框
    except BaseException as exc:       # noqa: BLE001 - 启动失败必须留痕
        _startup_crash(exc)
        return 1


def _main() -> int:
    _boot_mark("单实例检查")
    # 单实例检查必须在任何 paths.data_dir() 之前：日志、迁移都会碰数据目录，
    # 两个实例并发迁移会互相踩 staging。
    if already_running():
        # 轻量 core app 只用来发唤醒消息，不碰数据目录/日志/迁移。
        # 引用必须活到函数返回，否则 QLocalSocket 用到时 app 已被回收。
        core = _ensure_core_app()
        _boot_mark("检测到已有实例")
        if not _activate_existing():
            # 旧实例可能卡在启动里还没建唤醒通道，重试过仍然连不上才提示。
            _warn_unreachable()
            return 2                # 和「已成功唤起」区分开，脚本才判得出
        return 0

    # 日志也加密：dock.log 里会出现课程名、作业标题——这些同样是用户数据。
    # 出问题时用「设置 → 高级 → 导出诊断日志」解出一份明文。
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[vault.VaultLogHandler()],
    )
    for gone in paths.purge_plain_cookies():
        logging.getLogger("wsdock.privacy").info("已清理明文 cookie：%s", gone.name)
    # 浏览器缓存与改名前的数据目录可能有几万个文件，留到首屏之后再删
    # （见 _deferred_cleanup）：启动时 rmtree 会把窗口出现整段挡住。
    _boot_mark("日志就绪")
    # 旧版本留下的明文数据：原地转成密文（日志整份重封）
    data = paths.data_dir()
    for key, fname in (("settings", "settings.json"), ("archived", "archived.json"),
                       ("reminders", "reminders.json")):
        if vault.migrate_plaintext(key, data / fname):
            logging.getLogger("wsdock.privacy").info("已加密旧明文文件：%s", fname)
    if vault.migrate_log(paths.log_file()):
        logging.getLogger("wsdock.privacy").info("已把旧明文日志重新封装")

    # 密钥保护强度不能含糊：Linux 没有 Secret Service 时只能退到 0600 明文，
    # 它挡不住同一用户下的其它程序。明确写进日志，避免用户以为各平台等价。
    try:
        protection = vault.key_protection()
        if protection == "plaintext":
            logging.getLogger("wsdock.privacy").warning(
                "主密钥以明文保存在 key.plain（0600）：只能防其他系统用户，"
                "不能防同一账户下的恶意程序；建议安装并启用系统凭据服务")
        elif protection == "unreadable":
            # 「读不出来」既可能是磁盘错误，也可能是钥匙串临时不可用。
            # 这时**不会**重建密钥（重建等于把已有数据永久锁死），但用户
            # 需要知道「设置/会话暂时读不到」是这件事造成的，而不是数据丢了。
            logging.getLogger("wsdock.privacy").error(
                "主密钥文件存在但读不出来（磁盘错误或系统凭据服务不可用）。"
                "本次不会重建密钥，已保存的设置与会话暂时无法解密；"
                "请检查磁盘与凭据服务后重启")
        elif protection == "none":
            import shutil as _shutil
            if not sys.platform.startswith("win") and _shutil.which("secret-tool") is None:
                logging.getLogger("wsdock.privacy").warning(
                    "未检测到系统凭据服务（secret-tool）；首次保存数据时将退到"
                    "0600 明文主密钥")
    except Exception as exc:                      # noqa: BLE001 - 诊断失败不该拦住启动
        logging.getLogger("wsdock.privacy").warning(
            "检查主密钥保护方式失败：%s", exc, exc_info=True)

    if "--hub-check" in sys.argv:
        # 命令行自检：列出已加载的插件与视图，顺带读一次第一个视图。
        # Windows 控制台默认 cp1252，插件名可能是中文；先切到 UTF-8，避免
        # 自检本身因为打印崩掉。
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
        from wsdock.hub import ActionGate, AuthBroker, CookieAuth, HubRegistry, catalog

        broker = AuthBroker(cookie=CookieAuth((
            "canvas.westlake.edu.cn", "ams.westlake.edu.cn", "iam.westlake.edu.cn")))
        registry = HubRegistry(broker, ActionGate())
        for manifest in registry.manifests():
            print("plugin %-18s %s" % (manifest.id, manifest.name))
        views = registry.views()
        for view in views:
            print("view   %-18s %-10s %s" % (view["plugin"], view["id"], view["title"]))
        if views:
            try:
                payload = registry.read_view(views[0]["plugin"], views[0]["id"])
                print("read   %-18s %d 项" % (views[0]["id"], len(payload.get("items") or [])))
            except Exception as exc:
                print("read_view failed:", exc)
        else:
            print("view   （没有已加载的插件；下面的随包插件待在插件中心安装）")
        installed = {m.id for m in registry.manifests()}
        for manifest in catalog.available(installed):
            print("avail  %-18s %s" % (manifest.id, manifest.name))
        return 0

    _t0 = time.perf_counter()
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontCreateNativeWidgetSiblings, True)
    try:                                  # 让通知以"Vesper Board"的身份弹出
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("VesperBoard.1")
    except Exception:
        pass
    app = QApplication(sys.argv)
    _boot_mark("Qt 就绪")
    app.setQuitOnLastWindowClosed(False)
    app.aboutToQuit.connect(lambda: paths.purge_web_dirs())
    app.setApplicationName("VesperBoard")
    theme.install_qss_hook()
    app.setApplicationDisplayName("Vesper Board")
    app.setWindowIcon(make_icon())

    settings = Settings.load()
    _boot_mark("设置就绪")
    set_language(getattr(settings, "language", "zh"))
    theme.apply_mode(getattr(settings, "theme_mode", "system"))
    theme.set_font_scale(getattr(settings, "font_size", "small"))
    theme.apply_palette(app)

    if "--login-check" in sys.argv:
        # 打包环境下排查"点登录没反应"用：构造一个隐藏的登录窗，把结果写进日志
        try:
            from wsdock.ui.login import LoginWindow
            probe = LoginWindow("canvas", seed=False)
            probe.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            probe.show()
            ok = probe.isVisible()
            probe.close()
            logging.getLogger("wsdock.login").info("登录窗自检：%s", "通过" if ok else "窗口未显示")
        except Exception as exc:
            import traceback
            logging.getLogger("wsdock.login").error(
                "登录窗自检失败：%s\n%s", exc, traceback.format_exc())
        return 0
    logging.getLogger("wsdock.perf").info(
        "启动配置：语言设置=%s 实际=%s 角标=%s 形象=%s 归档=%d",
        getattr(settings, "language", "?"), i18n.LANG,
        getattr(settings, "badge_mode", "?"), getattr(settings, "pet_skin", "") or "默认",
        len(archive.ids()),
    )
    logging.getLogger("wsdock.perf").info("启动: Qt 就绪 %.0f ms", (time.perf_counter() - _t0) * 1000)
    if "--window" in sys.argv:
        # 只开主窗口（排查界面用）；不建悬浮球，避免挡住截图。
        # 它自己起一个 worker，和悬浮球走同一条 Canvas / AMS 通路，不碰令牌。
        from wsdock.ui.shell import Shell
        from wsdock.worker import Worker

        worker = Worker(settings)
        window = Shell(on_refresh=worker.kick, on_detail=worker.request_detail,
                       on_submit=worker.request_submit,
                       on_download=worker.request_download, settings=settings)
        worker.snapshot.connect(window.apply_snapshot)
        worker.detail_ready.connect(window.show_detail)
        worker.submitted.connect(window.on_submit_result)
        worker.downloaded.connect(window.on_download_result)
        worker.busy.connect(window.set_busy)      # 调试窗也要有「刷新中…」

        def _open_login(mode: str) -> None:
            from wsdock.ui.login import LoginWindow
            login = LoginWindow(mode, parent=window)

            def _save(login_mode, payload):
                cookies = (payload or {}).get("cookies") or {}
                if cookies:
                    if login_mode == "ams":
                        session_store.save_ams_cookies(cookies)
                    else:
                        session_store.save_cookies(cookies)
                worker.kick()

            login.succeeded.connect(_save)
            login.show()
            login.raise_()
            window._login = login          # 保住引用，别被回收

            # 关窗后放开：留着的话每次登录都会多一个登录窗对象和它的计时器。
            # （profile 本身是进程内单例，不会因为窗口回收而失效。）
            def _release(*_args, w=window, current=login):
                if getattr(w, "_login", None) is current:
                    w._login = None

            login.finished.connect(_release)

        window.login_requested.connect(_open_login)
        worker.log.connect(lambda text: logging.getLogger("wsdock.worker").info("%s", text))
        app.aboutToQuit.connect(worker.stop)
        worker.start()
        window.show()
        _boot_mark("主窗口显示")
        # 首屏已经出来了，再删旧缓存/旧目录：不让 rmtree 挡着窗口出现。
        QTimer.singleShot(800, _deferred_cleanup)
        return app.exec()

    dock = Dock(settings)
    # 本地唤醒通道：之后点快捷方式/再次启动时，由第二个实例通知这里 show_main。
    server = QLocalServer()
    QLocalServer.removeServer(_activate_name())
    listening = server.listen(_activate_name())
    logging.getLogger("wsdock.perf").info("唤醒通道: %s", listening)
    if listening:
        dock._server = server
        server.newConnection.connect(lambda s=server, d=dock: _accept_activate(s, d))
    logging.getLogger("wsdock.perf").info("启动: Dock 构建 %.0f ms", (time.perf_counter() - _t0) * 1000)
    dock.show()
    dock.start()
    _boot_mark("悬浮球就绪")
    logging.getLogger("wsdock.perf").info("启动: 全部就绪 %.0f ms", (time.perf_counter() - _t0) * 1000)
    # 首屏已经出来了，再删旧缓存/旧目录：不让 rmtree 挡着窗口出现。
    QTimer.singleShot(800, _deferred_cleanup)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
