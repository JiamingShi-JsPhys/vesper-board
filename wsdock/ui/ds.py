"""VesperBoard 界面设计语言（从文件处理页提炼，全 APP 共用）。

这里只放**跨页面复用**的视觉常量与工厂：字段 QSS（含弹层）、操作卡、
分类强调色。页面私有的样式留在各自文件里——只有第二个页面要用时才
上移（先两家共用，再谈统一）。

色板规则（globals.ink 体系之外）：
* 分类强调色（tint）：同一类内容永远是同一个颜色，卡片和行都对得上；
* glyph_ink：浅色模式下实色图标往文字色压 40%，保证 3:1 对比度；
* 弹层必须显式样式化——不写的话亮色页面会开出系统暗色菜单（真实事故）。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QLabel

from . import theme

# 动作行 / 行内控件的标准高度
H_ACTION = 28
H_INLINE = 24

# 字段控件 QSS：输入框 + 弹层一体。所有页面的下拉都用这一份，
# 弹层（QAbstractItemView）不样式化就会在亮色页面开出暗色菜单。
FIELD_QSS = (
    "QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {"
    " background: __INK8__; border: 1px solid __INK18__; border-radius: 8px;"
    " padding: 0 8px; color: __TEXT__; }"
    "QComboBox:hover, QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {"
    " border-color: __INK30__; }"
    "QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {"
    " border-color: __ACCENT__; }"
    "QComboBox QAbstractItemView {"
    " background: __CARD__; color: __TEXT__; border: 1px solid __INK18__;"
    " selection-background-color: __ACCENT__; selection-color: white; }"
)


def glyph_ink(tint: QColor) -> QColor:
    """浅色模式下图标实色往文字色压 40%：13% 色底在白底上只有约 1.6:1，
    混完约 4:1，过得了图标 3:1 线，色相还认得出。"""
    if not theme.is_light():
        return tint
    base = theme.TEXT
    return QColor(int(tint.red() * 0.6 + base.red() * 0.4),
                  int(tint.green() * 0.6 + base.green() * 0.4),
                  int(tint.blue() * 0.6 + base.blue() * 0.4))


def apply_field_qss(widget) -> None:
    """给输入类控件挂统一的字段样式（含主题化弹层）。"""
    widget.setStyleSheet(FIELD_QSS)


def action_card(*, object_name: str = "actionCard", hover: bool = True,
                parent=None):
    """操作卡：hover 反馈的圆角卡（文件处理页的动作卡同款骨架）。

    返回 QFrame，内容由调用方填——卡片只负责壳：圆角、描边、hover。
    """
    from PySide6.QtWidgets import QFrame
    card = QFrame(parent)
    card.setObjectName(object_name)
    card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    hover_rule = (f"QFrame#{object_name}:hover {{ background: __INK14__;"
                  f" border-color: __INK26__; }}" if hover else "")
    card.setStyleSheet(
        f"QFrame#{object_name} {{ background: __INK6__;"
        f" border: 1px solid __INK10__; border-radius: 12px; }}"
        + hover_rule)
    return card


def badge(text: str, palette_color: QColor) -> QLabel:
    """圆角小徽标（数量 / 状态），文件处理页的覆盖数徽章同款。"""
    label = QLabel(text)
    label.setFont(theme.font(9, QFont.Weight.DemiBold))
    label.setStyleSheet(
        "QLabel { color: __MUTED__; background: __INK8__;"
        " border-radius: 8px; padding: 4px 8px; }")
    return label
