"""Colours, fonts and small painting helpers shared by the widgets."""

from __future__ import annotations

import re

from PySide6.QtGui import QColor, QFont

# ------------------------------------------------------------------ palette
# Apple glass：近黑底、单一材质、系统蓝与 iOS 状态色。
BG_DEEP = QColor(5, 5, 6, 248)
BG_CARD = QColor(11, 11, 13, 242)
BG_ROW = QColor(255, 255, 255, 14)
BG_ROW_HOVER = QColor(255, 255, 255, 24)
BORDER = QColor(255, 255, 255, 26)
BORDER_SOFT = QColor(255, 255, 255, 15)

TEXT = QColor(245, 245, 247)
TEXT_SOFT = QColor(209, 209, 214)
TEXT_MUTED = QColor(142, 142, 147)

ACCENT = QColor(10, 132, 255)          # iOS system blue
ACCENT_2 = QColor(90, 200, 250)        # iOS system teal
DANGER = QColor(255, 69, 58)           # iOS system red
WARN = QColor(255, 159, 10)            # iOS system orange
OK = QColor(48, 209, 88)               # iOS system green

COURSE_COLORS = [
    QColor(10, 132, 255),
    QColor(48, 209, 88),
    QColor(94, 92, 230),
    QColor(255, 159, 10),
    QColor(255, 55, 95),
    QColor(100, 210, 255),
    QColor(255, 214, 10),
    QColor(191, 90, 242),
]


# ------------------------------------------------------------------ modes
DARK = {
    "BG_DEEP": QColor(5, 5, 6, 248),
    "BG_CARD": QColor(11, 11, 13, 242),
    "BG_ROW": QColor(255, 255, 255, 14),
    "BG_ROW_HOVER": QColor(255, 255, 255, 24),
    "BORDER": QColor(255, 255, 255, 26),
    "BORDER_SOFT": QColor(255, 255, 255, 15),
    "TEXT": QColor(245, 245, 247),
    "TEXT_SOFT": QColor(209, 209, 214),
    "TEXT_MUTED": QColor(142, 142, 147),
    "INK": "255,255,255",
}

LIGHT = {
    "BG_DEEP": QColor(247, 249, 252, 248),
    "BG_CARD": QColor(255, 255, 255, 250),
    "BG_ROW": QColor(20, 26, 38, 8),
    "BG_ROW_HOVER": QColor(20, 26, 38, 14),
    "BORDER": QColor(20, 26, 38, 30),
    "BORDER_SOFT": QColor(20, 26, 38, 16),
    "TEXT": QColor(26, 32, 44),
    "TEXT_SOFT": QColor(54, 64, 80),
    "TEXT_MUTED": QColor(92, 104, 122),
    "INK": "24,30,40",
}

MODE = "dark"


def system_is_light() -> bool:
    """系统是否浅色。Windows 读注册表，其它平台看 Qt 的配色提示。"""
    import sys
    if sys.platform.startswith("win"):
        try:
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return bool(value)
        except OSError:
            return False
    try:
        from PySide6.QtGui import QGuiApplication
        return QGuiApplication.styleHints().colorScheme() is not None and             str(QGuiApplication.styleHints().colorScheme()).endswith("Light")
    except Exception:
        return False


def apply_mode(mode: str = "system") -> str:
    """切换配色。返回实际生效的 'light' / 'dark'。"""
    global MODE
    mode = (mode or "system").lower()
    if mode == "system":
        mode = "light" if system_is_light() else "dark"
    palette = LIGHT if mode == "light" else DARK
    globals().update(palette)
    MODE = mode
    return mode


def apply_palette(app) -> None:
    """给没写样式的控件也配上对应的底色/文字色，浅色模式才不会一块黑一块白。"""
    from PySide6.QtGui import QPalette
    palette = QPalette()
    light = is_light()
    window = QColor(247, 249, 252) if light else QColor(10, 10, 12)
    base = QColor(255, 255, 255) if light else QColor(5, 5, 6)
    text = QColor(26, 32, 44) if light else QColor(245, 245, 247)
    palette.setColor(QPalette.ColorRole.Window, window)
    palette.setColor(QPalette.ColorRole.Base, base)
    palette.setColor(QPalette.ColorRole.AlternateBase, base)
    palette.setColor(QPalette.ColorRole.WindowText, text)
    palette.setColor(QPalette.ColorRole.Text, text)
    palette.setColor(QPalette.ColorRole.Button, window)
    palette.setColor(QPalette.ColorRole.ButtonText, text)
    palette.setColor(QPalette.ColorRole.ToolTipBase, base)
    palette.setColor(QPalette.ColorRole.ToolTipText, text)
    app.setPalette(palette)


def is_light() -> bool:
    return MODE == "light"


def nav_text() -> str:
    """侧栏未选中项的文字色：深色模式浅灰，浅色模式深灰。"""
    return "rgba(56,68,86,215)" if is_light() else "rgba(200,210,226,190)"


def ink(alpha: int) -> str:
    """深色模式是白，浅色模式是近黑——就是原来那些 rgba(255,255,255,N)。"""
    return "rgba(%s,%d)" % (globals().get("INK", DARK["INK"]), alpha)


_INK_TOKEN = re.compile(r"__INK(\d+)__")


def render_qss(qss: str) -> str:
    """把样式表里的 __INK16__ / __TEXT__ 换成当前配色的颜色。"""
    if qss is None:
        return qss
    if "__NAV__" in qss:
        qss = qss.replace("__NAV__", nav_text())
    if "__TEXT__" in qss:
        qss = qss.replace("__TEXT__", TEXT.name())
    if "__CARD__" in qss:
        qss = qss.replace("__CARD__", BG_CARD.name())
    if "__MUTED__" in qss:
        qss = qss.replace("__MUTED__", TEXT_MUTED.name())
    if "__SOFT__" in qss:
        qss = qss.replace("__SOFT__", TEXT_SOFT.name())
    if "__ACCENT__" in qss:
        qss = qss.replace("__ACCENT__", ACCENT.name())
    if "__WARN__" in qss:
        qss = qss.replace("__WARN__", WARN.name())
    if "__INK" in qss:
        qss = _INK_TOKEN.sub(lambda m: ink(int(m.group(1))), qss)
    return qss


_QSS_HOOKED = False


def install_qss_hook() -> None:
    """让所有 setStyleSheet 自动过一遍 render_qss，浅色/深色切换才不用改每个控件。"""
    global _QSS_HOOKED
    if _QSS_HOOKED:
        return
    from PySide6.QtWidgets import QWidget
    original = QWidget.setStyleSheet

    def patched(self, sheet):  # noqa: ANN001
        original(self, render_qss(sheet) if isinstance(sheet, str) else sheet)

    QWidget.setStyleSheet = patched
    _QSS_HOOKED = True


def card_bg() -> str:
    """卡片底色：深色是一层薄白玻璃，浅色是纯白——靠明度差分层，不靠描边。"""
    return "#ffffff" if is_light() else "rgba(255,255,255,0.055)"


def card_border() -> str:
    return "rgba(20,26,38,0.07)" if is_light() else "rgba(255,255,255,0.08)"


def glass_bg(alpha: int = 16) -> str:
    """侧栏 / 浮层的玻璃材质；Qt 没有 backdrop-filter，用半透明白 + 细描边模拟。"""
    if is_light():
        return "rgba(255,255,255,225)"
    return "rgba(255,255,255,0.%02d)" % max(1, min(alpha, 99))


def page_colors() -> tuple[QColor, QColor]:
    """窗口底色：Apple 式的近黑画布，顶部只留一层很轻的光。"""
    if is_light():
        return QColor("#fbfcfe"), QColor("#eef2f8")
    return QColor("#0b0b0e"), QColor("#050506")


def menu_qss() -> str:
    """QMenu 的显式配色。

    Windows 11 的 Qt 样式在浅色应用配色下仍会用系统深色来画菜单文字，
    结果是白字 + 浅底（截图里几乎看不见）。这里把背景/文字/选中态全部
    写死成当前主题的颜色，不依赖 style 对 palette 的解释。
    """
    text = TEXT.name()
    muted = TEXT_MUTED.name()
    hover = accent_rgba(0.14) if is_light() else "rgba(255,255,255,0.10)"
    return (
        "QMenu { background: %s; color: %s; border: 1px solid %s;"
        " border-radius: 10px; padding: 6px; }"
        "QMenu::item { padding: 6px 26px 6px 30px; border-radius: 6px; color: %s; }"
        "QMenu::item:selected { background: %s; color: %s; }"
        "QMenu::item:disabled { color: %s; }"
        "QMenu::separator { height: 1px; background: %s; margin: 5px 8px; }"
        % (card_bg(), text, card_border(), text, hover, text, muted, card_border())
    )


def course_color(seed: int | str) -> QColor:
    key = str(seed)
    value = sum((i + 1) * ord(ch) for i, ch in enumerate(key))
    return COURSE_COLORS[value % len(COURSE_COLORS)]


# 全局字号挡位：界面里所有文字都从 font() 取字体，改这一个系数就能整体缩放。
# 「小」就是原来的设计尺寸，升级后观感不变；中/大按比例放大。
FONT_SCALES = {"small": 1.0, "medium": 1.15, "large": 1.3}
FONT_SCALE = 1.0


def set_font_scale(name: str) -> float:
    """设置挡位并返回实际系数。未知值按「小」处理。"""
    global FONT_SCALE
    FONT_SCALE = FONT_SCALES.get(str(name or "small"), 1.0)
    return FONT_SCALE


def font(size: float = 9, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    f = QFont()
    # Apple 式拉丁字形优先，中文交给雅黑/系统字体兜底。
    try:
        f.setFamilies(["Segoe UI Variable", "SF Pro Display", "Helvetica Neue",
                       "Microsoft YaHei UI", "Noto Sans SC", "Noto Sans"])
    except Exception:
        f.setFamily("Microsoft YaHei UI")
    size = float(size) * FONT_SCALE
    try:
        f.setPointSizeF(size)
    except Exception:
        f.setPointSize(int(round(size)))
    f.setWeight(weight)
    f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    return f


def rgba(color: QColor, alpha: int) -> str:
    return f"rgba({color.red()},{color.green()},{color.blue()},{alpha})"


def accent_rgba(alpha: float) -> str:
    """系统蓝 + 0..1 透明度；输出 0..255 整数 alpha，避免 Qt 对浮点 alpha 的截断。"""
    value = max(0, min(255, int(round(255 * float(alpha)))))
    return rgba(ACCENT, value)


def accent_hover() -> str:
    """主按钮悬停色；集中一处，别在各页面散落 #3395ff。"""
    return "#3395ff"


# --------------------------------------------------------------------- QSS
SCROLL_QSS = """
QScrollArea { background: transparent; border: none; }
QScrollBar:vertical {
    background: transparent; width: 5px; margin: 2px 0 2px 0;
}
QScrollBar::handle:vertical {
    background: __INK30__; border-radius: 3px; min-height: 28px;
}
QScrollBar::handle:vertical:hover { background: __INK60__; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
"""

BUTTON_QSS = """
QPushButton {
    color: __TEXT__;
    background: __INK16__;
    border: 1px solid __INK28__;
    border-radius: 15px;
    padding: 5px 12px;
}
QPushButton:hover { background: __INK30__; }
QPushButton:pressed { background: __INK12__; }
QPushButton:disabled { color: __MUTED__; }
QPushButton#primary {
    background: __ACCENT__;
    border: none;
    color: white;
    font-weight: 600;
}
QPushButton#primary:hover { background: %s; }
""" % accent_hover()


# ------------------------------------------------------------------ 8pt 栅格
# 间距与圆角只从这两组里取。写 5、7、9 这种数，页面看着「差一点」却说不出
# 差在哪——通常就是节奏没落在同一套步进上。
SPACE = (0, 4, 8, 12, 16, 24, 32, 48)
RADIUS = (4, 8, 12, 16)


def snap(value: float) -> int:
    """把间距吸到栅格上：就近取，正好在中间时取小的那个。"""
    return min(SPACE, key=lambda item: (abs(item - value), item))


def snap_radius(value: float) -> int:
    return min(RADIUS, key=lambda item: (abs(item - value), item))
