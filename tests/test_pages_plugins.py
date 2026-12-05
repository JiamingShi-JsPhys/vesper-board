"""插件中心：检查更新把「目录里更新的插件」反映到列表里。

这一层不碰磁盘：`catalog.updates()` 的行为由 `test_catalog.py` 钉住，这里只
看页面有没有把结果说出来、卡片是不是按版本对渲染。
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    instance = QApplication.instance() or QApplication([])
    yield instance


@pytest.fixture()
def page(app):
    from wsdock.ui import theme
    from wsdock.ui.shell import PluginsPage

    theme.install_qss_hook()
    widget = PluginsPage()
    yield widget
    widget.close()
    widget.deleteLater()


def _manifest(tmp_path, version: str, name: str = "文件转换"):
    from wsdock.hub.manifest import PluginManifest

    return PluginManifest(id="vesper.convert", name=name, version=version,
                          path=tmp_path)


def test_check_updates_reports_a_newer_catalog_version(page, tmp_path, monkeypatch):
    from wsdock.ui import shell

    old = _manifest(tmp_path, "1.0.0")
    new = _manifest(tmp_path, "1.1.0")
    monkeypatch.setattr(page, "installed", lambda: [old])
    monkeypatch.setattr(shell.catalog, "updates", lambda installed: [(old, new)])
    monkeypatch.setattr(shell.catalog, "available", lambda ids: [])

    page._check_updates()

    assert "1 个" in page._check_note
    assert page.findChildren(shell.QFrame, "ucard")


def test_check_updates_says_up_to_date_when_versions_match(page, tmp_path, monkeypatch):
    from wsdock.ui import shell

    only = _manifest(tmp_path, "1.0.0")
    monkeypatch.setattr(page, "installed", lambda: [only])
    monkeypatch.setattr(shell.catalog, "updates", lambda installed: [])
    monkeypatch.setattr(shell.catalog, "available", lambda ids: [])

    page._check_updates()

    assert page._check_note == shell.translate("插件已是最新版本")
    assert not page.findChildren(shell.QFrame, "ucard")


def test_updated_manifest_overrides_what_the_registry_reports(page, tmp_path, monkeypatch):
    """文件已经换新、模块还是旧的：列表要显示新版本，否则用户以为没更新成。"""
    old = _manifest(tmp_path, "1.0.0")
    new = _manifest(tmp_path, "1.1.0")

    class _Registry:
        """只回一份旧清单：不依赖这台机器上真的装过插件。"""

        def manifests(self):
            return [old]

    monkeypatch.setattr(page, "registry", _Registry())
    page._updated[new.id] = new
    assert page.installed()[0].version == "1.1.0"


def test_pending_restart_is_shown_on_the_update_card(page, tmp_path, monkeypatch):
    from wsdock.ui import shell

    new = _manifest(tmp_path, "1.0.0")
    page._updated[new.id] = new
    page._pending_restart.add(new.id)
    monkeypatch.setattr(page, "installed", lambda: [new])
    monkeypatch.setattr(shell.catalog, "updates", lambda installed: [])
    monkeypatch.setattr(shell.catalog, "available", lambda ids: [])

    page.refresh()

    texts = [label.text() for label in page.findChildren(shell.QLabel)]
    assert any("重启后生效" in text for text in texts)
