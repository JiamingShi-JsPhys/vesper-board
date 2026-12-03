"""密钥/会话文件写入：原子替换，失败时不破坏旧内容。"""

from __future__ import annotations

import pytest

from wsdock import security


def test_save_and_load_round_trip(tmp_path):
    target = tmp_path / "cookies.bin"
    security.save_secret(target, '{"hosts": {}}')
    assert security.load_secret(target) == '{"hosts": {}}'
    assert not (tmp_path / "cookies.bin.tmp").exists()


def test_failed_replace_keeps_old_file(tmp_path, monkeypatch):
    target = tmp_path / "cookies.bin"
    security.save_secret(target, "first")

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(security.os, "replace", boom)
    with pytest.raises(OSError):
        security.save_secret(target, "second")

    assert security.load_secret(target) == "first"       # 旧内容没被截断
    assert not (tmp_path / "cookies.bin.tmp").exists()   # 临时文件清掉了


def test_stored_secret_path_falls_back_to_plain(tmp_path):
    target = tmp_path / "cookies.bin"
    plain = target.with_suffix(target.suffix + ".plain")
    plain.write_text("x", encoding="utf-8")
    assert security.stored_secret_path(target) == plain
