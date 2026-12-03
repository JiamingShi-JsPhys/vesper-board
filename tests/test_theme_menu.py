"""菜单配色：浅色/深色下都必须用当前主题的文字色。"""

from __future__ import annotations

from wsdock.ui import theme


def test_menu_qss_light_uses_dark_text():
    theme.apply_mode("light")
    qss = theme.menu_qss()
    assert theme.TEXT.name() in qss
    assert "color: #ffffff" not in qss.lower()   # 不能留下白字
    assert theme.card_bg() in qss


def test_menu_qss_dark_still_readable():
    theme.apply_mode("dark")
    qss = theme.menu_qss()
    assert theme.TEXT.name() in qss
    assert "QMenu::item:selected" in qss
