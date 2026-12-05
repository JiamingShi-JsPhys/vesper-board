"""外部引擎定位：只认「用户显式指定」与「插件清单声明的运行时」。

这里不测 `version` 的真实子进程（那需要平台相关的可执行文件），只把
`run_capture` 换成桩，确认输出不合法时不会把候选当成可用引擎。
"""

from __future__ import annotations

from pathlib import Path

from wsdock.convert import locate


def _exe(tmp_path: Path, name: str = "engine.exe") -> Path:
    path = tmp_path / name
    path.write_bytes(b"MZ")
    return path


def test_relative_explicit_path_is_ignored(tmp_path, monkeypatch):
    """相对路径会随工作目录漂移，只接受绝对路径。"""
    target = _exe(tmp_path)
    monkeypatch.chdir(tmp_path)
    assert locate.candidates(target.name) == []
    assert locate.candidates(str(target)) == [target]


def test_path_lookup_is_not_used(tmp_path, monkeypatch):
    """PATH 上有同名程序也不自动拿来跑。"""
    _exe(tmp_path, "engine")
    monkeypatch.setenv("PATH", str(tmp_path))
    assert locate.candidates() == []


def test_runtime_candidate_forwards_owner(tmp_path, monkeypatch):
    """运行时目录可以共享，但查找时必须把插件 id 带下去做声明者校验。"""
    target = _exe(tmp_path, "runtime.exe")
    seen: dict[str, tuple[str, str]] = {}

    def fake_executable(req_id: str, owner: str = ""):
        seen["call"] = (req_id, owner)
        return target

    from wsdock.hub import runtime
    monkeypatch.setattr(runtime, "executable", fake_executable)

    assert locate.candidates("", ["demo"], owner="plugin.demo") == [target]
    assert seen["call"] == ("demo", "plugin.demo")


def test_version_probe_rejects_non_version_output(monkeypatch, tmp_path):
    target = _exe(tmp_path)

    class Proc:
        returncode = 0
        stdout = b"x" * 200
        stderr = b""

    monkeypatch.setattr(locate, "run_capture", lambda *a, **k: Proc())
    assert locate.version(target) == ""
