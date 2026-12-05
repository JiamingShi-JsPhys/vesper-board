"""引擎路由：内置引擎优先，只有它不支持的格式才交给插件运行时。"""

from __future__ import annotations

from pathlib import Path

from wsdock.convert import engine


def _fake(tmp_path: Path, name: str = "engine.exe") -> Path:
    path = tmp_path / name
    path.write_bytes(b"MZ")
    return path


def test_runtime_engine_is_reported_but_not_preferred(monkeypatch, tmp_path):
    exe = _fake(tmp_path, "runtime.exe")
    monkeypatch.setattr(engine.locate, "find", lambda *a, **k: (exe, "1.0.0"))

    picked = engine.select(["demo"], owner="plugin.demo")

    assert picked.path == exe
    assert picked.label == "内置引擎 + 外部引擎"
    assert picked.kind == "hybrid"


def test_select_forwards_runtime_ids_and_owner(monkeypatch):
    seen: dict[str, object] = {}

    def fake_find(runtime_ids=(), owner=""):
        seen["args"] = (tuple(runtime_ids), owner)
        return None, ""

    monkeypatch.setattr(engine.locate, "find", fake_find)
    picked = engine.select(["demo"], owner="plugin.demo")

    assert seen["args"] == (("demo",), "plugin.demo")
    assert picked.label == "内置引擎"


def test_no_external_engine_uses_builtin(monkeypatch):
    monkeypatch.setattr(engine.locate, "find", lambda *a, **k: (None, ""))

    picked = engine.select()

    assert picked.external is None
    assert picked.label == "内置引擎"
