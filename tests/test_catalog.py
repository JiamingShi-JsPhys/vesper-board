"""随包插件目录：不装不出现、一键安装落到用户目录、重复装不覆盖。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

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
    """转换插件内置 Python 引擎，不该再让「点＋」顺带下载几百 MB 的外部程序。

    外部引擎只能来自插件自己声明的 ``[[requires]]``，而随包的转换插件
    故意不声明——所以安装它不会触发任何运行时下载。
    """
    convert = next(m for m in catalog.available(set())
                   if m.id == "vesper.convert")
    assert convert.requires == ()
    assert any(view.kind == "convert" for view in convert.views)


# ---------------------------------------------------------------- 插件更新
_MANIFEST = """\
id = "demo.p"
name = "演示插件"
version = "%s"
api = 1
kind = "inproc"
entry = "plugin"
"""


@pytest.fixture()
def market(tmp_path, monkeypatch, data):
    root = tmp_path / "catalog"
    item = root / "demo.p"
    item.mkdir(parents=True)
    (item / "manifest.toml").write_text(_MANIFEST % "1.0.0", encoding="utf-8")
    (item / "plugin.py").write_text("VALUE = 1\n", encoding="utf-8")
    monkeypatch.setattr(catalog, "CATALOG_DIR", root)
    return item


def _bump(item, version: str, value: int = 2):
    (item / "manifest.toml").write_text(_MANIFEST % version, encoding="utf-8")
    (item / "plugin.py").write_text("VALUE = %d\n" % value, encoding="utf-8")


def test_updates_finds_newer_catalog_version(market, data):
    installed = catalog.install(catalog.available(set())[0])
    assert catalog.updates([installed]) == []

    _bump(market, "1.1.0")
    pairs = catalog.updates([installed])
    assert len(pairs) == 1
    old, new = pairs[0]
    assert old.version == "1.0.0"
    assert new.version == "1.1.0"


def test_updates_requires_a_version_bump(market, data):
    """代码改了但版本没改，不算更新：没有可比的内容基线。"""
    installed = catalog.install(catalog.available(set())[0])
    (market / "plugin.py").write_text("VALUE = 99\n", encoding="utf-8")
    assert catalog.updates([installed]) == []


def test_update_replaces_files_and_reregisters_integrity(market, data):
    from wsdock.hub import integrity

    installed = catalog.install(catalog.available(set())[0])
    _bump(market, "1.1.0")
    _old, new = catalog.updates([installed])[0]

    updated = catalog.update(installed, new)
    target = paths.data_dir() / "plugins" / "demo.p"
    assert updated.path == target
    assert updated.version == "1.1.0"
    assert (target / "plugin.py").read_text(encoding="utf-8") == "VALUE = 2\n"
    assert integrity.verify(updated) is True
    # 备份/暂存不能留在插件目录或 .installing 里
    assert not (paths.data_dir() / ".installing" / "demo.p.backup").exists()
    assert not (paths.data_dir() / ".installing" / "demo.p.update").exists()


def test_update_rolls_back_when_integrity_record_fails(market, data, monkeypatch):
    from wsdock.hub import integrity

    installed = catalog.install(catalog.available(set())[0])
    _bump(market, "1.1.0")
    _old, new = catalog.updates([installed])[0]
    monkeypatch.setattr(catalog.integrity, "record", lambda _m: False)

    with pytest.raises(OSError):
        catalog.update(installed, new)
    target = paths.data_dir() / "plugins" / "demo.p"
    assert (target / "plugin.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert (target / "manifest.toml").read_text(encoding="utf-8").count("1.0.0") == 1
    assert integrity.verify(installed) is True


def test_update_rejects_source_outside_catalog(market, data, tmp_path):
    installed = catalog.install(catalog.available(set())[0])
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "manifest.toml").write_text(_MANIFEST % "9.0.0", encoding="utf-8")
    fake = replace(installed, version="9.0.0", path=outside)
    with pytest.raises(OSError):
        catalog.update(installed, fake)


def test_update_recovers_backup_left_by_interrupted_run(market, data):
    """上次更新死在两次改名之间：备份是唯一能用的版本，必须先还原再更新。

    旧实现会在开头 `rmtree(backup)`，等于把用户唯一能恢复的插件删掉。
    """
    installed = catalog.install(catalog.available(set())[0])
    _bump(market, "1.1.0")
    _old, new = catalog.updates([installed])[0]

    target = paths.data_dir() / "plugins" / "demo.p"
    work = paths.data_dir() / ".installing"
    work.mkdir(parents=True, exist_ok=True)
    target.rename(work / "demo.p.backup")        # 旧目录已挪走、新的还没就位
    assert not target.exists()

    updated = catalog.update(installed, new)
    assert updated.version == "1.1.0"
    assert (target / "plugin.py").read_text(encoding="utf-8") == "VALUE = 2\n"
    assert not (work / "demo.p.backup").exists()
    assert not (work / "demo.p.update").exists()


def test_all_plugin_sources_live_in_catalog():
    """仓库里的插件源码只允许出现在 `wsdock/hub/catalog` 下。

    这条是目录约定的一部分：新增插件如果放到别处，插件中心的「检查更新」
    永远看不见它。
    """
    root = Path(__file__).resolve().parents[1]
    allowed = root / "wsdock" / "hub" / "catalog"
    found = []
    for manifest in root.rglob("manifest.toml"):
        skipped = {"dist", "build", ".git", ".workbuddy", ".venv", "venv",
                   "node_modules", "site-packages"}
        if any(part in skipped for part in manifest.parts):
            continue
        if allowed not in manifest.parents:
            found.append(manifest.relative_to(root).as_posix())
    assert not found, "插件源码必须在 wsdock/hub/catalog 下：%s" % found
    assert not (allowed / "__init__.py").exists()


def _junction(link, target):
    """建一个 junction；建不出来就跳过（Windows 上不需要管理员）。"""
    import os
    import subprocess

    if os.name != "nt":
        # `cmd` 只在 Windows 上存在；不跳过的话 CI 的 ubuntu runner 会直接
        # 抛 FileNotFoundError，把「环境不支持」当成用例失败。
        pytest.skip("junction 只有 Windows 才有")
    done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                          capture_output=True, text=True, errors="replace")
    if done.returncode != 0:
        pytest.skip("这台机器建不了 junction：%s" % (done.stderr or done.stdout))


def test_unlink_link_handles_file_level_reparse_points(tmp_path):
    """文件级重解析点用 rmdir 会 ENOTDIR：要退回 unlink，否则整棵目录留着。"""
    import os

    root = tmp_path / "root"
    plugin = root / "plugin"
    plugin.mkdir(parents=True)
    (plugin / "plugin.py").write_text("x = 1", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("keep", encoding="utf-8")
    link = plugin / "linked.txt"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip("这台机器建不了文件符号链接")

    assert catalog._safe_rmtree(plugin, root) is True
    assert outside.exists()
    assert not plugin.exists()


def test_safe_rmtree_refuses_a_link_in_the_middle_of_the_path(tmp_path):
    """中间一层是链接时，名字看着在 root 里，实际删的是链接那头。"""
    root = tmp_path / "root"
    root.mkdir()
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("keep", encoding="utf-8")
    _junction(root / "sub", victim)

    catalog._safe_rmtree(root / "sub" / "keep.txt", root)

    assert (victim / "keep.txt").exists()


def test_safe_rmtree_does_not_follow_junctions(tmp_path):
    """插件目录被换成 junction 时只能摘链接，不能把目标目录一起删掉。"""
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("keep", encoding="utf-8")
    root = tmp_path / "root"
    root.mkdir()
    link = root / "plugin"
    _junction(link, victim)

    catalog._safe_rmtree(link, root)

    assert (victim / "keep.txt").exists()
    assert not link.exists()


def test_safe_rmtree_ignores_a_nested_junction(tmp_path):
    """真目录里嵌套的 junction 同样不能被穿过去。"""
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("keep", encoding="utf-8")
    root = tmp_path / "root"
    plugin = root / "plugin"
    plugin.mkdir(parents=True)
    (plugin / "plugin.py").write_text("x = 1", encoding="utf-8")
    _junction(plugin / "linked", victim)

    catalog._safe_rmtree(plugin, root)

    assert (victim / "keep.txt").exists()
    assert not plugin.exists()


def test_safe_rmtree_refuses_paths_outside_the_root(tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("keep", encoding="utf-8")
    root = tmp_path / "root"
    root.mkdir()

    catalog._safe_rmtree(victim, root)

    assert (victim / "keep.txt").exists()


def test_safe_rmtree_refuses_when_the_root_is_a_link(tmp_path):
    """`plugins/` 被换成 junction 时，名字看着还在里面，实际删的却是另一头。"""
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("keep", encoding="utf-8")
    root = tmp_path / "root"
    _junction(root, victim)
    child = root / "plugin"
    child.mkdir()
    (child / "plugin.py").write_text("x = 1", encoding="utf-8")

    catalog._safe_rmtree(child, root)

    assert (victim / "keep.txt").exists()
    assert (victim / "plugin" / "plugin.py").exists()
