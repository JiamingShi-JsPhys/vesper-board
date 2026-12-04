"""密钥/会话文件写入：原子替换，失败时不破坏旧内容。"""

from __future__ import annotations

import os
import stat

import pytest

from wsdock import security


def _leftover_tmp(tmp_path):
    # 临时文件名带 pid（cookies.bin.<pid>.tmp），按固定名字断言只会恒真。
    return sorted(p.name for p in tmp_path.glob("*.tmp"))


def test_save_and_load_round_trip(tmp_path):
    target = tmp_path / "cookies.bin"
    security.save_secret(target, '{"hosts": {}}')
    assert security.load_secret(target) == '{"hosts": {}}'
    assert _leftover_tmp(tmp_path) == []


def test_failed_replace_keeps_old_file(tmp_path, monkeypatch):
    target = tmp_path / "cookies.bin"
    security.save_secret(target, "first")

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(security.os, "replace", boom)
    with pytest.raises(OSError):
        security.save_secret(target, "second")

    assert security.load_secret(target) == "first"       # 旧内容没被截断
    assert _leftover_tmp(tmp_path) == []                 # 临时文件清掉了


def test_private_file_is_created_with_owner_only_permissions(tmp_path):
    """权限必须在**创建时**就是 0600，不能等写完再 chmod。

    「先 open 再 chmod」之间有一小段窗口，同机其他用户能读到主密钥。
    """
    target = tmp_path / "key.bin"
    security.write_private_file(target, b"secret")
    assert target.read_bytes() == b"secret"
    assert _leftover_tmp(tmp_path) == []
    if os.name == "posix":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_private_file_leaves_no_tmp_when_write_fails(tmp_path, monkeypatch):
    target = tmp_path / "key.bin"

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(security.os, "replace", boom)
    with pytest.raises(OSError):
        security.write_private_file(target, b"secret")
    assert _leftover_tmp(tmp_path) == []
    assert not target.exists()


def test_stored_secret_path_falls_back_to_plain(tmp_path):
    target = tmp_path / "cookies.bin"
    plain = target.with_suffix(target.suffix + ".plain")
    plain.write_text("x", encoding="utf-8")
    assert security.stored_secret_path(target) == plain
