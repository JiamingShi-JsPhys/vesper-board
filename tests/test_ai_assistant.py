"""AI 助手（Orca 式引擎）：探测、调用与怪癖重试、会话历史、页面装配。"""

from __future__ import annotations

import os
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from wsdock import paths, vault


@pytest.fixture()
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path)
    vault.reset_cache()
    yield tmp_path
    vault.reset_cache()


# ---------------------------------------------------------------- 引擎探测
def test_found_filters_by_path(monkeypatch):
    from wsdock.ai import engines

    installed = {"codex": "C:/x/codex.cmd", "claude": "C:/x/claude.cmd"}
    monkeypatch.setattr(engines.shutil, "which",
                        lambda cmd: installed.get(cmd))
    monkeypatch.setattr(engines, "_orca_agent_ids", lambda: [])
    found = engines.found()
    assert sorted(e["id"] for e in found) == ["claude", "codex"]
    assert found[0]["path"] == "C:/x/claude.cmd"


def test_version_of_returns_empty_on_failure(monkeypatch):
    from wsdock.ai import engines

    monkeypatch.setattr(engines.shutil, "which", lambda cmd: "C:/x/codex.cmd")
    monkeypatch.setattr(engines.subprocess, "run",
                        lambda *a, **kw: (_ for _ in ()).throw(OSError("x")))
    assert engines.version_of("codex") == ""


# ---------------------------------------------------------------- 调用
class _FakeProcess:
    """communicate 返回预设结果；(out, err, rc) 由调用方逐次给出。"""

    def __init__(self, argv, out, err, rc):
        self.returncode = None

        def communicate(timeout=None):
            return out.encode("utf-8"), err.encode("utf-8")

        self.communicate = communicate
        self._out = (out, err, rc)
        self.returncode = rc

    def kill(self):
        pass


def _install_engine_popen(monkeypatch, calls: list, outputs: list):
    """替换 Popen：只截获引擎自己的调用——paths 的后台 ACL 加固线程会
    起 icacls，那类无关调用直接放行成功，免得污染计数。"""
    from wsdock.ai import engines

    known_cmds = ("codex", "claude", "qwen", "opencode", "dsh", "kimi")

    def fake_popen(argv, **kw):
        joined = " ".join(str(a) for a in argv)
        calls.append((list(argv), kw.get("cwd")))
        if not any(name in joined for name in known_cmds):
            return _FakeProcess(argv, "OK", "", 0)
        out, err, rc = outputs.pop(0) if outputs else ("OK", "", 0)
        return _FakeProcess(argv, out, err, rc)

    monkeypatch.setattr(engines.subprocess, "Popen", fake_popen)


def test_run_success(monkeypatch):
    from wsdock.ai import engines

    calls: list = []
    monkeypatch.setattr(engines, "_orca_agent_ids", lambda: [])
    # 这一层只验证「怎么调用」，Popen 已经被替身接管；引擎必须先被找到，
    # 不能让用例依赖本机真的装了 codex。
    monkeypatch.setattr(engines.shutil, "which", lambda cmd: "C:/x/%s.cmd" % cmd)
    _install_engine_popen(monkeypatch, calls,
                          [("回答文本\n", "", 0)])
    text, secs = engines.run("codex", "你好")
    assert text == "回答文本"
    assert secs >= 0
    # cwd 是数据目录下的 ai-work，不是用户当前目录
    codex_calls = [c for c in calls if "codex" in " ".join(c[0])]
    assert codex_calls and "ai-work" in str(codex_calls[0][1])


def test_run_rescue_retry_on_quirk(monkeypatch):
    """codex 配置的 reasoning effort 与接口不匹配（真实事故）：
    第一次失败输出命中特征 → 自动带修正参数重试一次 → 成功。"""
    from wsdock.ai import engines

    calls: list = []
    monkeypatch.setattr(engines, "_orca_agent_ids", lambda: [])
    monkeypatch.setattr(engines.shutil, "which", lambda cmd: "C:/x/%s.cmd" % cmd)
    _install_engine_popen(
        monkeypatch, calls,
        [("", '{"error": "Unexpected reasoning effort high."}', 1),
         ("OK", "", 0)])
    text, _secs = engines.run("codex", "你好")
    assert text == "OK"
    codex_calls = [c for c in calls if "codex" in " ".join(c[0])]
    assert len(codex_calls) == 2
    assert 'model_reasoning_effort="low"' in " ".join(codex_calls[1][0])


def test_run_failure_raises_with_tail(monkeypatch):
    from wsdock.ai import engines, AiError

    calls: list = []
    _install_engine_popen(monkeypatch, calls,
                          [("", "模型不存在，请检查配置", 1)])
    monkeypatch.setattr(engines, "_orca_agent_ids", lambda: [])
    monkeypatch.setattr(engines.shutil, "which", lambda cmd: "C:/x/claude.cmd")
    with pytest.raises(AiError) as exc:
        engines.run("claude", "你好")
    assert "模型不存在" in str(exc.value)


def test_run_unknown_engine_and_empty_prompt():
    from wsdock.ai import engines, AiError

    with pytest.raises(AiError):
        engines.run("不存在", "hi")
    with pytest.raises(AiError):
        engines.run("codex", "  ")


def test_run_cancel_kills(monkeypatch):
    from wsdock.ai import engines, AiCancelled

    cancel = threading.Event()
    cancel.set()

    class _Hanging:
        def __init__(self, argv, **kw):
            pass

        def communicate(self, timeout=None):
            raise engines.subprocess.TimeoutExpired(cmd="x", timeout=timeout)

        def kill(self):
            pass

    monkeypatch.setattr(engines.shutil, "which", lambda cmd: "C:/x/codex.cmd")
    monkeypatch.setattr(engines, "_orca_agent_ids", lambda: [])
    monkeypatch.setattr(engines.subprocess, "Popen", _Hanging)
    with pytest.raises(AiCancelled):
        engines.run("codex", "你好", cancel=cancel)


def test_run_without_cli_installed(monkeypatch):
    from wsdock.ai import engines, AiError

    monkeypatch.setattr(engines.shutil, "which", lambda cmd: None)
    with pytest.raises(AiError, match="codex"):
        engines.run("codex", "你好")


# ---------------------------------------------------------------- 会话
def test_sessions_crud_and_caps(data):
    from wsdock.ai import history

    sessions = []
    for i in range(history.MAX_SESSIONS + 3):
        sessions, _s = history.new_session(sessions, f"会话{i}")
    assert len(sessions) == history.MAX_SESSIONS

    sessions, session = history.new_session(sessions)
    sid = session["id"]
    for i in range(history.MAX_MESSAGES + 5):
        sessions = history.append_message(sessions, sid, "user", f"消息{i}")
    session = next(s for s in sessions if s["id"] == sid)
    assert len(session["messages"]) == history.MAX_MESSAGES
    assert session["title"] == "消息0"

    sessions = history.remove_session(sessions, sid)
    assert all(s["id"] != sid for s in sessions)

    # 聊天内容敏感：必须 vault 密文，不能是明文 JSON
    raw = history.path().read_bytes()
    assert not raw.startswith(b"[")


def test_sessions_survive_bad_disk_data(data, monkeypatch):
    from wsdock.ai import history
    import unittest.mock as mock

    with mock.patch.object(history.vault, "read_json",
                           lambda *a, **kw: ["坏条目", {"id": "ok", "messages": [
                               {"role": "user", "content": "hi"}]}]):
        sessions = history.load_sessions()
    assert len(sessions) == 1 and sessions[0]["id"] == "ok"


# ---------------------------------------------------------------- 提示组装
def test_prompt_with_history():
    from wsdock.ui.pages.ai_chat import _prompt_with_history

    # 无系统提示、无历史：就是问题本身
    assert _prompt_with_history("", [], "你好") == "你好"
    out = _prompt_with_history(
        "你是学习助手",
        [{"role": "user", "content": "第一问"},
         {"role": "assistant", "content": "第一答"},
         {"role": "user", "content": "第二问"}],
        "第三问")
    assert out.startswith("[系统设定]\n你是学习助手")
    assert "[此前对话]" in out
    assert out.endswith("第三问")
    # 只带最近几条：_SEND_LIMIT 之外的不进提示
    long_history = [{"role": "user", "content": f"旧{i}"} for i in range(30)]
    out2 = _prompt_with_history("", long_history, "新问题")
    assert "旧0" not in out2 and "新问题" in out2
