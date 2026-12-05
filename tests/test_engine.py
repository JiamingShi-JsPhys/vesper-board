"""引擎路由：只有「用户显式指定的路径」才配全走外部引擎。

插件运行时补上来的可执行文件只是补充，不能因为路径非空就改变路由。
"""

from __future__ import annotations

from pathlib import Path

from wsdock.convert import engine


def _fake(tmp_path: Path, name: str = "engine.exe") -> Path:
    path = tmp_path / name
    path.write_bytes(b"MZ")
    return path


def test_explicit_path_prefers_external(monkeypatch, tmp_path):
    exe = _fake(tmp_path)
    monkeypatch.setattr(engine.locate, "find", lambda *a, **k: (exe, "1.0.0"))

    picked = engine.select(str(exe))

    assert picked.prefer_external is True
    assert picked.label == "外部引擎"
    assert picked.path == exe


def test_runtime_fallback_is_not_treated_as_explicit(monkeypatch, tmp_path):
    exe = _fake(tmp_path, "runtime.exe")
    monkeypatch.setattr(engine.locate, "find", lambda *a, **k: (exe, "1.0.0"))

    picked = engine.select(str(tmp_path / "missing.exe"))

    assert picked.prefer_external is False
    assert picked.label == "内置引擎 + 外部引擎"


def test_no_external_engine_uses_builtin(monkeypatch):
    monkeypatch.setattr(engine.locate, "find", lambda *a, **k: (None, ""))

    picked = engine.select()

    assert picked.prefer_external is False
    assert picked.label == "内置引擎"
