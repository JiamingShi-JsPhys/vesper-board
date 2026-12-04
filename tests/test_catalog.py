"""随包插件目录：不装不出现、一键安装落到用户目录、重复装不覆盖。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from wsdock import paths, vault
from wsdock.hub import catalog


@pytest.fixture()
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "root_dir", lambda: tmp_path)
    vault.reset_cache()
    yield tmp_path
    vault.reset_cache()


def test_catalog_has_entries(data):
    items = catalog.available()
    assert items, "随包目录里至少要有一个可选插件"
    for manifest in items:
        assert manifest.path is not None
        assert manifest.id and manifest.name


def test_available_excludes_installed(data):
    ids = {m.id for m in catalog.available()}
    assert catalog.available(ids) == []


def test_install_copies_into_user_dir(data):
    manifest = catalog.available()[0]
    installed = catalog.install(manifest)
    target = paths.data_dir() / "plugins" / manifest.id
    assert installed.path == target
    assert (target / "manifest.toml").is_file()
    # 从源目录复制，不是移动
    assert manifest.path.is_dir()
    assert manifest.id not in [m.id for m in catalog.available()]


def test_install_twice_refuses(data):
    manifest = catalog.available()[0]
    catalog.install(manifest)
    with pytest.raises(FileExistsError):
        catalog.install(manifest)


def test_install_rejects_escaping_id(data):
    manifest = catalog.available()[0]
    # parse() 已经拦过这种 id；这里验证 install() 自己也不会把文件写到目录外
    with pytest.raises(OSError):
        catalog.install(replace(manifest, id="../escape"))


def test_install_leaves_nothing_besides_the_plugin(data):
    manifest = catalog.available()[0]
    catalog.install(manifest)
    plugins = paths.data_dir() / "plugins"
    # 暂存目录不能落在 plugins/ 里：它会被扫描成「已安装的插件」，
    # 卡片消失、又没有卸载按钮，等于把插件判死刑。
    assert [item.name for item in plugins.iterdir()] == [manifest.id]


def test_convert_catalog_needs_no_external_runtime():
    """转换插件内置 Python 引擎，不该再让「点＋」顺带下载 300 MB 的 Filee。

    装了 Filee 的机器仍会自动认出来（`locate` 的兜底 id），但那是可选的补充，
    不是安装前提。
    """
    convert = next(m for m in catalog.available(set())
                   if m.id == "vesper.convert")
    assert convert.requires == ()
    assert any(view.kind == "convert" for view in convert.views)
