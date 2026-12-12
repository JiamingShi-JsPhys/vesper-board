"""AI 安全修复的回归测试：垫片命令注入、参数注入、重定向带令牌、SSE 上限。

发布前安全审查（H1/M1/M2/M4）的收口：
- H1：npm .cmd 垫片解析出真实 node 入口，提示词不再过 cmd.exe 的二次解析；
- M1：会话引用白名单 + run() 的 `--` 分隔符；
- M2：网关 30x 一律不跟随，Authorization 头不挪主机；
- M4：SSE 单行/总量上限。
"""

from __future__ import annotations

import io
import re
import subprocess
import sys

import pytest


# ---------------------------------------------------------------- H1 垫片
@pytest.mark.skipif(sys.platform != "win32",
                    reason="npm 的 .cmd 垫片只在 Windows 上存在")
def test_resolve_cmd_uses_node_entry_from_shim(monkeypatch):
    """npm 垫片里的 node 脚本入口被解析出来直接拉起，不走 cmd /c。"""
    from pathlib import Path

    from wsdock.ai import engines

    shim = Path(r"C:\npm\claude.cmd")
    monkeypatch.setattr(engines.shutil, "which",
                        lambda cmd: str(shim) if cmd == "claude" else
                        (r"C:\Program Files\nodejs\node.exe"
                         if cmd == "node" else None))
    monkeypatch.setattr(Path, "read_text",
                        lambda self, *a, **k:
                        '@ECHO off\r\n"%~dp0\\node_modules\\@ant\\cli.js" %*\r\n',
                        raising=False)

    argv = engines._resolve_cmd("claude")
    assert argv[0].endswith("node.exe")
    assert argv[1] == r"C:\npm\node_modules\@ant\cli.js"
    assert "cmd" not in argv


def test_resolve_cmd_falls_back_when_shim_unreadable(monkeypatch):
    """解析不出入口的垫片退回 cmd /c（argv 此时只含固定参数）。"""
    from pathlib import Path

    from wsdock.ai import engines

    shim = Path(r"C:\npm\weird.cmd")
    monkeypatch.setattr(engines.shutil, "which",
                        lambda cmd: str(shim) if cmd != "node" else None)
    monkeypatch.setattr(Path, "read_text",
                        lambda self, *a, **k: "not a npm shim", raising=False)

    argv = engines._resolve_cmd("weird")
    assert argv[:2] == ["cmd", "/c"]


def test_shim_metacharacters_never_reach_a_shell(monkeypatch):
    """提示词带 cmd 元字符时，垫片路径下也不会有任何 cmd /c 中转。"""
    from pathlib import Path

    from wsdock.ai import engines

    seen: list[list] = []

    def fake_popen(argv, **kw):
        seen.append(list(argv))

        class _P:
            returncode = 0

            def communicate(self, timeout=None):
                return b"ok", b""

            def kill(self):
                pass

            def poll(self):
                return 0
        return _P()

    monkeypatch.setattr(engines.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(engines.shutil, "which",
                        lambda cmd: r"C:\npm\qwen.cmd" if cmd == "qwen"
                        else (r"C:\node.exe" if cmd == "node" else None))
    monkeypatch.setattr(Path, "read_text",
                        lambda self, *a, **k:
                        '"%~dp0\\node_modules\\qwen\\cli.js" %*',
                        raising=False)
    monkeypatch.setattr(engines, "found", lambda: [{
        "id": "qwen-code", "label": "Qwen", "cmd": "qwen",
        "base_argv": ["-p"], "path": r"C:\npm\qwen.cmd"}])

    engines.run("qwen-code", 'a " b " & calc %APPDATA%')
    argv = seen[0]
    assert "cmd" not in argv and "/c" not in argv
    assert "& calc" in argv[-1]           # 提示词原样，未被 shell 拆开


# ---------------------------------------------------------------- M1 引用
def test_session_ref_whitelist_drops_malformed():
    """畸形会话引用直接丢弃（重新开话），不给 --resume 塞任意参数。"""
    from wsdock.ai import engines

    assert engines._clean_ref("th-abc123-XYZ_45") == "th-abc123-XYZ_45"
    assert engines._clean_ref("") == ""
    assert engines._clean_ref("   ") == ""
    for bad in ("--dangerously-skip-permissions", "a b", "x; calc",
                "short", "'" + "A" * 200 + "'", "../etc"):
        assert engines._clean_ref(bad) == "", bad


def test_run_adds_end_of_options_separator(monkeypatch):
    """run() 对已知 arg-parse 框架的引擎加 `--`：「-」开头的问题不再
    被当成命令行选项。"""
    from wsdock.ai import engines

    seen: list[list] = []

    def fake_popen(argv, **kw):
        seen.append(list(argv))

        class _P:
            returncode = 0

            def communicate(self, timeout=None):
                return b"ok", b""

            def kill(self):
                pass

            def poll(self):
                return 0
        return _P()

    monkeypatch.setattr(engines.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(engines.shutil, "which", lambda cmd: r"C:\x\claude.exe")
    monkeypatch.setattr(engines, "found", lambda: [{
        "id": "claude", "label": "Claude", "cmd": "claude",
        "base_argv": ["-p"], "path": r"C:\x\claude.exe"}])

    engines.run("claude", "--dangerously-skip-permissions")
    argv = seen[0]
    assert "--" in argv
    assert argv[argv.index("--") + 1] == "--dangerously-skip-permissions"


# ---------------------------------------------------------------- M2 重定向
def test_http_redirect_is_refused_not_followed(monkeypatch):
    """网关 30x：直接报错，Authorization 头绝不挪主机。"""
    import urllib.error
    import urllib.request

    from wsdock.ai import AiError, client

    class _Resp:
        def read(self):
            return b"moved"

        @property
        def code(self):
            return 302

    captured: list[object] = []

    class _FakeOpener:
        def open(self, request, timeout=None):
            captured.append(request)
            raise urllib.error.HTTPError(request.full_url, 302, "Found",
                                         {}, io.BytesIO(b"moved"))

    monkeypatch.setattr(client, "_OPENER", _FakeOpener())
    with pytest.raises(AiError) as exc:
        client.chat("https://gateway.example/v1", "key", "m",
                    [{"role": "user", "content": "hi"}])
    assert "重定向" in str(exc.value)


def test_no_redirect_handler_returns_none():
    from wsdock.ai.client import _NoRedirect

    assert _NoRedirect().redirect_request(None, None, 302, "", {}, "") is None


# ---------------------------------------------------------------- M4 SSE
def test_sse_oversized_line_is_rejected(monkeypatch):
    """单行超上限：断开并报错，不再无界吃内存。"""
    from wsdock.ai import AiError, client

    class _Resp:
        headers = {"Content-Type": "text/event-stream"}

        def __init__(self, lines):
            self._lines = lines

        def __iter__(self):
            return iter(self._lines)

    huge = b"data: " + b"x" * (2 * 1024 * 1024 + 10) + b"\n\n"
    monkeypatch.setattr(client, "_OPENER",
                        type("O", (), {"open": staticmethod(
                            lambda req, timeout=None: _Resp([huge]))})())
    with pytest.raises(AiError) as exc:
        client.chat("https://gateway.example/v1", "k", "m",
                    [{"role": "user", "content": "hi"}])
    assert "超长" in str(exc.value)


def test_sse_total_cap_and_non_dict_event(monkeypatch):
    """总量超上限断开；非对象 JSON 行跳过不崩。"""
    from wsdock.ai import AiError, client

    chunk = b"data: [1,2,3]\n\n"                      # 非对象事件：跳过
    big = b"data: " + b"y" * (1024 * 1024) + b"\n\n"  # 单行 1MB：< 行上限
    lines = [chunk, big] * 10                         # 总量 ≈ 10MB > 8MB

    class _Resp:
        headers = {"Content-Type": "text/event-stream"}

        def __init__(self, lines):
            self._lines = lines

        def __iter__(self):
            return iter(self._lines)

    monkeypatch.setattr(client, "_OPENER",
                        type("O", (), {"open": staticmethod(
                            lambda req, timeout=None: _Resp(lines))})())
    with pytest.raises(AiError) as exc:
        client.chat("https://gateway.example/v1", "k", "m",
                    [{"role": "user", "content": "hi"}])
    assert "上限" in str(exc.value)


# ---------------------------------------------------------------- stdin
def test_run_session_prompt_goes_via_stdin(tmp_path, monkeypatch):
    """run_session 的提示词从 stdin 进：argv 只剩固定参数与白名单引用。"""
    import io

    from wsdock.ai import engines

    monkeypatch.setattr(engines.paths, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(engines.shutil, "which",
                        lambda cmd: r"C:\x\codex.cmd" if cmd == "codex" else
                        (r"C:\node.exe" if cmd == "node" else None))
    monkeypatch.setattr(
        engines.Path, "read_text",
        lambda self, *a, **k: '"%~dp0\\node_modules\\codex\\cli.js" %*',
        raising=False)
    monkeypatch.setattr(engines, "found", lambda: [{
        "id": "codex", "label": "Codex", "cmd": "codex",
        "base_argv": ["exec", "--skip-git-repo-check"],
        "path": r"C:\x\codex.cmd"}])

    state: dict = {}

    class _Stdin(io.BytesIO):
        def close(self):
            state["prompt"] = self.getvalue().decode("utf-8", "replace")

    class _Stream:
        def __init__(self, data):
            self._data = data

        def __iter__(self):
            return iter(self._data)

        def read(self):
            return b""

    class _Proc:
        def __init__(self):
            self.stdin = _Stdin()
            self.stdout = _Stream([
                b'{"type": "thread.started", "thread_id": "th-1"}',
                b'{"type": "item.completed", "item": {"type": "agent_message",'
                b' "text": "ok"}}',
                b'{"type": "turn.completed"}'])
            self.stderr = io.BytesIO(b"")
            self.returncode = None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

        def poll(self):
            return 0

    def fake_popen(argv, **kw):
        state["argv"] = list(argv)
        return _Proc()

    monkeypatch.setattr(engines.subprocess, "Popen", fake_popen)

    result = engines.run_session("codex", "你好", session_ref="th-abc12345")
    assert result["text"] == "ok"
    # stdin 收到原文
    assert state["prompt"] == "你好"
    # argv 里没有提示词，也没有 cmd 中转
    flat = " ".join(str(a) for a in state["argv"])
    assert "你好" not in flat
    assert "cmd" not in state["argv"][0]
