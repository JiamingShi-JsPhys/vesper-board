"""导入用户插件包：正常路径 + 各种敌意压缩包。"""

from __future__ import annotations

import zipfile
from dataclasses import replace

import pytest

from wsdock import paths, vault
from wsdock.hub import importer

MANIFEST = (
    'id = "demo.imported"\n'
    'name = "示例"\n'
    'version = "1.0.0"\n'
    "api = 1\n"
    'kind = "inproc"\n'
    'entry = "plugin"\n'
    "[[views]]\n"
    'id = "v"\n'
    'title = "视图"\n'
    'kind = "list"\n'
).encode("utf-8")
PLUGIN = b"def read_view(view_id):\n    return {'items': []}\n"


@pytest.fixture()
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "root_dir", lambda: tmp_path)
    vault.reset_cache()
    yield tmp_path
    vault.reset_cache()


def _zip(path, files: dict[str, bytes]):
    with zipfile.ZipFile(path, "w") as zf:
        for name, payload in files.items():
            zf.writestr(name, payload)
    return path


def _good(path):
    return _zip(path, {"manifest.toml": MANIFEST, "plugin.py": PLUGIN})


def test_import_flat_package(data, tmp_path):
    package = importer.inspect(_good(tmp_path / "good.zip"))
    assert package.manifest.id == "demo.imported"
    installed = package.commit()
    assert installed.path == data / "plugins" / "demo.imported"
    assert (installed.path / "plugin.py").is_file()


def test_import_package_in_one_folder(data, tmp_path):
    path = _zip(tmp_path / "wrapped.zip", {
        "demo/manifest.toml": MANIFEST,
        "demo/plugin.py": PLUGIN,
    })
    package = importer.inspect(path)
    assert (package.staging / "plugin.py").is_file()
    package.commit()
    assert (data / "plugins" / "demo.imported" / "plugin.py").is_file()


@pytest.mark.parametrize("name", ["../escape.py", "/abs.py",
                                  "C:/x.py", "con.py", "tail.py."])
def test_rejects_hostile_names(data, tmp_path, name):
    path = _zip(tmp_path / "bad.zip", {
        "manifest.toml": MANIFEST, "plugin.py": PLUGIN, name: b"x"})
    with pytest.raises(importer.PluginImportError):
        importer.inspect(path)


def test_backslash_is_rejected_directly(data):
    """`zipfile` 写包时会把反斜杠规范化成 `/`，所以这条只能直接测判定函数。"""
    assert importer._bad_name("a\\b.py")


def test_rejects_missing_entry(data, tmp_path):
    path = _zip(tmp_path / "noentry.zip", {"manifest.toml": MANIFEST})
    with pytest.raises(importer.PluginImportError):
        importer.inspect(path)


def test_rejects_oversize(data, tmp_path, monkeypatch):
    monkeypatch.setattr(importer, "MAX_BYTES", 64)
    path = _zip(tmp_path / "big.zip", {
        "manifest.toml": MANIFEST, "plugin.py": PLUGIN, "blob.bin": b"x" * 128})
    with pytest.raises(importer.PluginImportError):
        importer.inspect(path)


def test_rejects_too_many_entries(data, tmp_path, monkeypatch):
    monkeypatch.setattr(importer, "MAX_ENTRIES", 2)
    path = _zip(tmp_path / "many.zip", {
        "manifest.toml": MANIFEST, "plugin.py": PLUGIN,
        "a.py": b"", "b.py": b""})
    with pytest.raises(importer.PluginImportError):
        importer.inspect(path)


def test_duplicate_id_is_refused(data, tmp_path):
    importer.inspect(_good(tmp_path / "one.zip")).commit()
    with pytest.raises(importer.PluginImportError):
        importer.inspect(_good(tmp_path / "two.zip"))


def test_discard_leaves_nothing(data, tmp_path):
    package = importer.inspect(_good(tmp_path / "good.zip"))
    staging = package.staging
    assert staging.is_dir()
    package.discard()
    assert not staging.exists()
    assert not (data / "plugins" / "demo.imported").exists()


def test_staging_is_outside_plugins_dir(data, tmp_path):
    package = importer.inspect(_good(tmp_path / "good.zip"))
    try:
        plugins = (data / "plugins").resolve()
        assert plugins not in package.staging.resolve().parents
    finally:
        package.discard()


def test_discard_all_clears_importing(data):
    leftover = data / ".importing" / "pkg-left"
    leftover.mkdir(parents=True)
    (leftover / "x").write_text("x", encoding="utf-8")
    importer.discard_all()
    assert not leftover.exists()


# ------------------------------------------------------------- 敌意包（二）
def _encrypted(path):
    """把中央目录里的加密位打开：`writestr` 会把这个 bit 清掉，只能改字节。"""
    raw = bytearray(path.read_bytes())
    at = raw.find(b"PK\x01\x02")
    assert at >= 0
    flags = int.from_bytes(raw[at + 8:at + 10], "little") | 0x1
    raw[at + 8:at + 10] = flags.to_bytes(2, "little")
    path.write_bytes(bytes(raw))
    return path


def test_rejects_encrypted_entry(data, tmp_path):
    path = _zip(tmp_path / "enc.zip", {
        "manifest.toml": MANIFEST, "plugin.py": PLUGIN})
    with pytest.raises(importer.PluginImportError, match="加密"):
        importer.inspect(_encrypted(path))


def test_rejects_symlink_entry(data, tmp_path):
    path = tmp_path / "link.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("manifest.toml", MANIFEST)
        zf.writestr("plugin.py", PLUGIN)
        info = zipfile.ZipInfo("escape.py")
        info.external_attr = 0o120777 << 16        # 符号链接
        zf.writestr(info, b"/etc/passwd")
    with pytest.raises(importer.PluginImportError, match="符号链接"):
        importer.inspect(path)


def test_rejects_ads_name(data, tmp_path):
    path = _zip(tmp_path / "ads.zip", {
        "manifest.toml": MANIFEST, "plugin.py": PLUGIN,
        "plugin.py:hidden": b"x"})
    with pytest.raises(importer.PluginImportError, match="冒号"):
        importer.inspect(path)


def test_rejects_too_deep(data, tmp_path):
    deep = "/".join("d%d" % i for i in range(importer.MAX_DEPTH + 1)) + "/x.py"
    path = _zip(tmp_path / "deep.zip", {
        "manifest.toml": MANIFEST, "plugin.py": PLUGIN, deep: b"x"})
    with pytest.raises(importer.PluginImportError, match="层数"):
        importer.inspect(path)


def test_truncated_archive_is_reported(data, tmp_path):
    path = _good(tmp_path / "cut.zip")
    raw = path.read_bytes()
    path.write_bytes(raw[: len(raw) // 2])
    with pytest.raises(importer.PluginImportError):
        importer.inspect(path)


def test_macos_junk_does_not_break_folder_detection(data, tmp_path):
    """macOS 打的包会多一层 `__MACOSX/`，不能因此判成「两个顶层目录」。"""
    path = _zip(tmp_path / "mac.zip", {
        "demo/manifest.toml": MANIFEST,
        "demo/plugin.py": PLUGIN,
        "demo/.DS_Store": b"junk",
        "__MACOSX/demo/._manifest.toml": b"junk",
    })
    package = importer.inspect(path)
    try:
        assert package.manifest.id == "demo.imported"
        assert (package.staging / "plugin.py").is_file()
    finally:
        package.discard()


def test_commit_refuses_bad_id(data, tmp_path):
    package = importer.inspect(_good(tmp_path / "good.zip"))
    try:
        package.manifest = replace(package.manifest, id="..")
        with pytest.raises(importer.PluginImportError, match="id"):
            package.commit()
        # 一个字符都不该被搬走：暂存还在，plugins/ 下也没多出东西
        assert package.staging.is_dir()
        assert not (data / "plugins" / "demo.imported").exists()
    finally:
        package.discard()
