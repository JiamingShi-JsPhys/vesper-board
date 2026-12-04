"""设置页：四段导航、开关/下拉持久化、账号状态。"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from wsdock import paths, session as session_store
from wsdock.settings import Settings


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    instance = QApplication.instance() or QApplication([])
    yield instance


@pytest.fixture()
def data_root(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "root_dir", lambda: tmp_path)
    return tmp_path


@pytest.fixture()
def page(app, data_root):
    from wsdock.ui import theme
    from wsdock.ui.pages.settings import SettingsPage
    theme.install_qss_hook()
    theme.apply_mode("dark")
    widget = SettingsPage(Settings())
    yield widget
    widget._save_timer.stop()
    widget.close()
    widget.deleteLater()


def test_version_ordering_handles_prereleases():
    """预发布列车要能逐级提示，也要能提示正式版。"""
    from wsdock.ui.pages.settings import _version_tuple

    assert _version_tuple("v1.1.0-beta.3") < _version_tuple("v1.1.0-beta.4")
    assert _version_tuple("v1.1.0-beta.4") < _version_tuple("v1.1.0")
    assert _version_tuple("v1.1.0") < _version_tuple("v1.1.1")
    assert _version_tuple("v1.1.0-beta.3") < _version_tuple("v1.1.0")


def test_prerelease_numbers_compare_numerically_not_lexically():
    from wsdock.ui.pages.settings import _version_tuple

    assert _version_tuple("1.1.0-beta.9") < _version_tuple("1.1.0-beta.10")


def test_current_version_is_semver_shaped_and_matches_version_json():
    """版本号只有两个落点：代码常量与 version.json，不能漂移。"""
    import json
    import re
    from pathlib import Path

    from wsdock.version import VERSION

    assert re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?", VERSION), VERSION
    raw = json.loads((Path(__file__).resolve().parents[1] / "version.json")
                     .read_text(encoding="utf-8"))
    assert raw["version"] == VERSION


def test_sections_and_no_nested_sidebar(page):
    from wsdock.ui.pages.settings import SECTIONS

    assert page.stack.count() == len(SECTIONS)
    assert [b.text() for b in page._segments.buttons()] == list(SECTIONS)
    # 不再嵌入旧设置页，也就没有第二层左栏
    assert not hasattr(page, "embedded")


def test_switch_toggles_setting_and_emits_changed(page):
    seen = []
    page.changed.connect(lambda: seen.append(True))
    assert page.settings.pet_glow is False
    page.glow_switch.click()
    assert page.settings.pet_glow is True
    assert seen


def test_combo_changes_layer(page):
    index = page.level.findData("normal")
    assert index >= 0
    page.level.setCurrentIndex(index)
    assert page.settings.window_level == "normal"


def test_account_status_reflects_local_sessions(page, monkeypatch):
    monkeypatch.setattr(session_store, "has_any_canvas_auth", lambda: True)
    monkeypatch.setattr(session_store, "has_ams_session", lambda: False)
    page.refresh()
    assert "Canvas" in page.account_title.text()
    assert page.login_btn.text()


def test_all_signals_exist(page):
    for name in ("changed", "logged_in", "logged_out",
                 "export_requested", "language_changed"):
        assert hasattr(page, name)


def test_ball_can_be_hidden_independently(page):
    assert page.settings.show_ball is True
    page.ball_switch.click()
    assert page.settings.show_ball is False


def test_show_section_jumps_to_account(page):
    page.show_section("account")
    assert page.stack.currentIndex() == 2
    assert page._segments.button(2).isChecked()

    page.show_section("advanced")
    assert page.stack.currentIndex() == 4
    assert page._segments.button(4).isChecked()

    page.show_section("no-such-section")     # 不认识就回常规，不崩
    assert page.stack.currentIndex() == 0
    assert page.current_section() == "general"


def test_theme_choice_is_applied_by_host_not_inside_the_page(page):
    """页面自己先 apply_mode 的话，Dock 就比较不出模式变化、不会重建窗口，
    深色模式写死的白字会留在浅色背景上。"""
    from wsdock.ui import theme

    before = theme.MODE
    target = "light" if before == "dark" else "dark"
    page.theme_box.setCurrentIndex(page.theme_box.findData(target))
    assert page.settings.theme_mode == target
    assert theme.MODE == before          # 还没切；等 Dock 统一处理
