"""AI 助手 bug 猎捕的复现测试：会话引用生命周期、队列语义、worker
生命周期、引擎下拉、run_session 流解析、历史裁剪与坏数据。全部离线。

每个用例对应报告里的一个真 bug：先在此复现（红），再做最小修复（绿）。
"""

from __future__ import annotations

import io
import os
import subprocess
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, Signal
from PySide6.QtWidgets import QApplication

from wsdock import paths, vault


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    yield instance


@pytest.fixture()
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path)
    vault.reset_cache()
    yield tmp_path
    vault.reset_cache()


def _flush(app) -> None:
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


_ENGINES = [
    {"id": "claude", "label": "Claude", "cmd": "claude", "base_argv": ["-p"],
     "path": "C:/x/claude.cmd", "rescue": None},
    {"id": "codex", "label": "Codex", "cmd": "codex", "base_argv": ["exec"],
     "path": "C:/x/codex.cmd", "rescue": None},
]


def _seed_config(model: str = "deepseek-flash", key: str = "sk-test") -> None:
    from wsdock.ai import config as ai_config

    ai_config.save_config({"engine": "school", "models": {}, "keys": {},
                           "school": {"key": key, "model": model},
                           "system_prompt": ""})


@pytest.fixture()
def page(app, data, monkeypatch):
    from wsdock.ui import theme
    from wsdock.ui.pages import ai_chat as mod

    theme.install_qss_hook()
    theme.apply_mode("dark")
    monkeypatch.setattr(mod, "found", lambda: _ENGINES)
    _seed_config()
    widget = mod.AiChatPage(None, None)
    yield widget
    widget.shutdown()
    widget.deleteLater()
    _flush(app)


class _FakeWorker(QObject):
    """_StreamWorker 的替身：信号齐全，start 不真正起线程。"""

    delta = Signal(str)
    done = Signal(str, dict, float)
    failed = Signal(str)
    cancelled = Signal()
    session_ref_ready = Signal(str)
    finished = Signal()

    instances: list = []

    def __init__(self, *args, **kwargs):
        super().__init__(kwargs.get("parent"))
        self.args = args
        self.kwargs = kwargs
        self.started = False
        _FakeWorker.instances.append(self)

    def start(self) -> None:
        self.started = True

    def deleteLater(self) -> None:
        pass


@pytest.fixture()
def fake_worker(page, monkeypatch):
    from wsdock.ui.pages import ai_chat as mod

    _FakeWorker.instances.clear()
    monkeypatch.setattr(mod, "_StreamWorker", _FakeWorker)
    return _FakeWorker


# ------------------------------------------------------------ 发送主链路
def test_send_disables_new_session_and_creates_worker(page, fake_worker):
    """发送时禁用「新会话」键：_new_btn 得真实存在（而不是 AttributeError）。"""
    page._input.setPlainText("你好")
    page._send()
    assert len(fake_worker.instances) == 1
    assert page._worker is fake_worker.instances[0]
    assert not page._new_btn.isEnabled()
    assert not page._test_btn.isEnabled()


# ------------------------------------------------------------ 队列语义
def test_busy_send_queues_then_flushes_on_finish(page, fake_worker):
    """worker 忙时消息入队；本轮结束后排队的消息必须真的被发出去。"""
    page._input.setPlainText("第一问")
    page._send()
    page._input.setPlainText("第二问")
    page._send()                       # 忙 → 排队
    assert page._queued == ["第二问"]
    assert len(fake_worker.instances) == 1

    page._on_worker_finished()
    assert page._queued == []          # 没人消费 _queued 就是真 bug
    assert len(fake_worker.instances) == 2
    session = page._current_session()
    assert session["messages"][-1]["content"] == "第二问"


def test_flush_keeps_fresh_school_token(page, fake_worker):
    """排队的消息发出时要重新 load_config：令牌用最新值。"""
    page._input.setPlainText("第一问")
    page._send()
    page._input.setPlainText("第二问")
    page._send()
    _seed_config(key="sk-new")
    page._on_worker_finished()
    assert fake_worker.instances[1].kwargs.get("api_key") == "sk-new"


def test_flush_uses_currently_selected_engine(page, fake_worker):
    """排队期间换了引擎，补发要按新引擎分发。"""
    page._input.setPlainText("第一问")
    page._send()
    page._input.setPlainText("第二问")
    page._send()
    combo = page._engine_combo
    combo.setCurrentIndex(combo.findText("Codex"))
    page._on_worker_finished()
    assert fake_worker.instances[1].args[0] == "codex"


# ------------------------------------------------------- worker 生命周期
def test_finished_resets_buttons_and_worker(page, fake_worker):
    """worker 结束后：引用清空、发送/新会话/测试键全部复位。"""
    page._input.setPlainText("你好")
    page._send()
    page._on_worker_finished()
    assert page._worker is None
    assert page._cancel is None
    assert page._send_btn.text() == "↑"
    assert page._new_btn.isEnabled()
    assert page._test_btn.isEnabled()


def test_send_button_acts_as_stop_while_busy(page, fake_worker):
    """发送中圆键是停止键：点了要 set 取消事件，而不是走进排队分支。"""
    page._input.setPlainText("你好")
    page._send()
    page._send_btn.click()
    assert page._cancel is not None and page._cancel.is_set()


# ---------------------------------------------------------------- 引擎下拉
def test_cli_rows_resolve_via_item_data(page):
    """CLI 引擎行要解析成 (engine_id, '')，而不是被当成学校模型。"""
    combo = page._engine_combo
    codex = combo.findText("Codex")
    assert codex >= 0
    assert page._engine_from_index(codex) == ("codex", "")
    school = next(i for i in range(combo.count())
                  if combo.itemText(i) == "学校模型 · deepseek-flash")
    assert page._engine_from_index(school) == ("school", "deepseek-flash")


def test_school_options_follow_config_without_duplicates(data, app, monkeypatch):
    """配置了非默认模型时，学校行不能出现重复项。"""
    from wsdock.ui import theme
    from wsdock.ui.pages import ai_chat as mod

    theme.install_qss_hook()
    theme.apply_mode("dark")
    monkeypatch.setattr(mod, "found", lambda: [])
    _seed_config(model="glm-flash")
    options = mod._engine_options()
    school_models = [m for _label, eid, m in options if eid == "school"]
    assert school_models[0] == "glm-flash"
    assert len(school_models) == len(set(school_models)) == 3


def test_model_name_with_dot_survives(data, app, monkeypatch):
    """学校模型名本身含「·」时不能被文案解析吃掉。"""
    from wsdock.ui import theme
    from wsdock.ui.pages import ai_chat as mod

    theme.install_qss_hook()
    theme.apply_mode("dark")
    monkeypatch.setattr(mod, "found", lambda: [])
    _seed_config(model="Qwen·Max")
    widget = mod.AiChatPage(None, None)
    try:
        assert widget._engine_from_index(0) == ("school", "Qwen·Max")
    finally:
        widget.shutdown()
        widget.deleteLater()
        _flush(app)


def test_selecting_school_row_persists_model(page):
    """选学校模型行要把模型落盘（save_config 必须已导入）。"""
    from wsdock.ai import config as ai_config

    combo = page._engine_combo
    combo.setCurrentIndex(combo.findText("学校模型 · glm-flash"))
    assert ai_config.load_config()["school"]["model"] == "glm-flash"


def test_selecting_cli_row_does_not_wipe_school_model(page):
    """切到 CLI 引擎不许把 school.model 抹成空字符串。"""
    from wsdock.ai import config as ai_config

    combo = page._engine_combo
    combo.setCurrentIndex(combo.findText("学校模型 · glm-flash"))
    combo.setCurrentIndex(combo.findText("Codex"))
    assert ai_config.load_config()["school"]["model"] == "glm-flash"


def test_refresh_options_on_show_follows_settings(page, app):
    """设置页改过模型后，重新进入 AI 页下拉要跟上（发新模型而非旧值）。"""
    combo = page._engine_combo
    assert combo.itemText(0) == "学校模型 · deepseek-flash"
    _seed_config(model="glm-flash")
    page.show()
    app.processEvents()
    try:
        assert combo.itemText(0) == "学校模型 · glm-flash"
        assert page._engine_from_index(0) == ("school", "glm-flash")
    finally:
        page.hide()


def test_send_to_cli_engine_builds_prompt(page, fake_worker):
    """CLI 分支要能拿到系统提示配置（cfg 未定义的 NameError）。"""
    combo = page._engine_combo
    combo.setCurrentIndex(combo.findText("Codex"))
    page._input.setPlainText("写个排序")
    page._send()
    worker = fake_worker.instances[0]
    assert worker.args[0] == "codex"
    assert worker.args[1].endswith("写个排序")


# ---------------------------------------------------------------- 会话引用
def test_store_session_ref_targets_dispatch_session_and_persists(page, data):
    """ref 要写进发起请求的那个会话（切换竞态），并且真的落盘。"""
    from wsdock.ai import history

    page._sessions = [
        {"id": "aaaaaa", "title": "甲", "created": "", "messages": []},
        {"id": "bbbbbb", "title": "乙", "created": "", "messages": []},
    ]
    page._session_id = "aaaaaa"
    page._active_session_id = "aaaaaa"
    page._select_session("bbbbbb")            # 用户在回答完成前切到乙
    page._store_session_ref("claude", "ref-A")
    a = next(s for s in page._sessions if s["id"] == "aaaaaa")
    b = next(s for s in page._sessions if s["id"] == "bbbbbb")
    assert a.get("refs", {}).get("claude") == "ref-A"
    assert not b.get("refs")
    loaded = {s["id"]: s for s in history.load_sessions()}
    assert loaded["aaaaaa"]["refs"]["claude"] == "ref-A"


def test_stream_events_after_switch_land_in_original_session(page, app):
    """切走会话后到达的流片段/最终回答：不崩，且记进原会话。"""
    page._sessions = [
        {"id": "aaaaaa", "title": "甲", "created": "", "messages": []},
        {"id": "bbbbbb", "title": "乙", "created": "", "messages": []},
    ]
    page._session_id = "aaaaaa"
    page._active_session_id = "aaaaaa"
    page._active_label = "Codex"
    page._stream_bubble = page._append_assistant("Codex")
    page._select_session("bbbbbb")
    _flush(app)                               # 旧气泡真正销毁
    page._on_delta("片段")                    # 旧代码：RuntimeError（C++ 已删）
    page._on_done("完整回答", 1.0)
    a = next(s for s in page._sessions if s["id"] == "aaaaaa")
    b = next(s for s in page._sessions if s["id"] == "bbbbbb")
    assert [m["content"] for m in a["messages"]] == ["完整回答"]
    assert a["messages"][-1]["model"] == "Codex"
    assert b["messages"] == []


# ------------------------------------------------------ run_session 流解析
class _Blocked:
    """永远读不出下一行的 stdout（引擎挂死）。"""

    def __init__(self, release: threading.Event):
        self._release = release

    def __iter__(self):
        return self

    def __next__(self):
        self._release.wait(10)
        raise StopIteration


class _StreamProcess:
    """run_session 的假进程：stdout 按行给、stderr 按 Popen 参数给。"""

    def __init__(self, lines=(), stderr=b"", rc=0, release=None):
        self._lines = list(lines)
        self._stderr = stderr
        self._rc = rc
        self._release = release
        self.stdout = iter(self._lines) if release is None \
            else _Blocked(release)
        self.stderr_mode = subprocess.DEVNULL
        self.stdin_value = ""
        self.returncode = None
        self.kill_count = 0
        self.argv: list = []

    @property
    def stdin(self):
        engine = self

        class _Stdin(io.BytesIO):
            def close(self):
                engine.stdin_value = self.getvalue().decode("utf-8",
                                                            "replace")
        return _Stdin()

    @property
    def stderr(self):
        if self.stderr_mode is subprocess.DEVNULL:
            return None
        return io.BytesIO(self._stderr)

    def kill(self):
        self.kill_count += 1

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.returncode = self._rc
        return self._rc


def _install_stream_popen(monkeypatch, proc):
    from wsdock.ai import engines

    monkeypatch.setattr(engines.shutil, "which", lambda cmd: "C:/x/cli.cmd")
    monkeypatch.setattr(engines, "found", lambda: _ENGINES)

    def fake_popen(argv, **kw):
        proc.argv = list(argv)
        proc.stderr_mode = kw.get("stderr", subprocess.DEVNULL)
        return proc

    monkeypatch.setattr(engines.subprocess, "Popen", fake_popen)


def test_run_session_parses_malformed_stream(data, monkeypatch):
    """畸形 JSONL（坏 UTF-8、非 JSON、缺字段、嵌套转义）不崩、语义正确。"""
    from wsdock.ai import engines

    proc = _StreamProcess([
        b"",
        b"\xff\xfe\xfa not-utf8",
        b"plain log line",
        b"{broken json",
        b'{"type": "item.completed", "item": {"type": "agent_message",'
        b' "text": "a\\"b\\n\\u4f60"}}',
        b'{"type": "thread.started", "thread_id": "th-9"}',
        b'{"type": "item.completed"}',
        b'{"type": "turn.completed", "usage": {"input_tokens": 7}}',
    ], rc=0)
    _install_stream_popen(monkeypatch, proc)

    deltas: list[str] = []
    result = engines.run_session("codex", "你好", on_text=deltas.append)
    assert result["text"] == 'a"b\n你'
    assert result["session_ref"] == "th-9"
    assert result["usage"] == {"input_tokens": 7}
    assert deltas == ['a"b\n你']


def test_run_session_failure_shows_stderr_tail(data, monkeypatch):
    """失败且无输出时，stderr 的最后一行要进错误消息（不能 stderr=DEVNULL
    把真原因吞掉；stderr 里有 ERROR 行本身不构成失败）。"""
    from wsdock.ai import AiError, engines

    proc = _StreamProcess(
        [b""],
        stderr=b"WARNING x\nERROR: No conversation found with session id abc\n",
        rc=1)
    _install_stream_popen(monkeypatch, proc)
    with pytest.raises(AiError) as exc:
        engines.run_session("claude", "你好", session_ref="gone")
    assert "No conversation found" in str(exc.value)


def test_run_session_keeps_partial_text_when_exit_nonzero(data, monkeypatch):
    """已有部分输出、进程又非零退出：把已收到的内容交回去（与 client.py
    的断流语义一致），不误报为完全失败。"""
    from wsdock.ai import engines

    proc = _StreamProcess(
        [b'{"type": "item.completed", "item": {"type": "agent_message",'
         b' "text": "\\u90e8\\u5206"}}'],
        stderr=b"boom\n", rc=1)
    _install_stream_popen(monkeypatch, proc)
    result = engines.run_session("codex", "你好")
    assert result["text"] == "部分"


def test_run_session_cancel_fires_when_output_hangs(data, monkeypatch):
    """引擎挂死不吐行时，取消也要能杀进程（阻塞迭代会永远卡在 readline）。"""
    from wsdock.ai import AiCancelled, engines

    release = threading.Event()
    proc = _StreamProcess(release=release)
    _install_stream_popen(monkeypatch, proc)
    cancel = threading.Event()
    outcome: dict = {}

    def runner():
        try:
            engines.run_session("claude", "你好", cancel=cancel, timeout=60)
            outcome["ok"] = True
        except Exception as exc:            # noqa: BLE001
            outcome["exc"] = exc

    t = threading.Thread(target=runner, daemon=True)
    t.start()
    time.sleep(0.3)
    try:
        assert t.is_alive()                 # 没输出时确实还在等
        cancel.set()
        t.join(5)
        assert not t.is_alive()             # 旧代码：永远卡死在 readline
        assert isinstance(outcome.get("exc"), AiCancelled)
        assert proc.kill_count >= 1         # 取消要真的杀进程
    finally:
        release.set()


def test_run_session_timeout_fires_when_output_hangs(data, monkeypatch):
    """引擎挂死不吐行时，超时也要能杀进程。"""
    from wsdock.ai import AiError, engines

    release = threading.Event()
    proc = _StreamProcess(release=release)
    _install_stream_popen(monkeypatch, proc)
    outcome: dict = {}

    def runner():
        try:
            engines.run_session("claude", "你好", timeout=0.5)
            outcome["ok"] = True
        except Exception as exc:            # noqa: BLE001
            outcome["exc"] = exc

    t = threading.Thread(target=runner, daemon=True)
    t.start()
    t.join(5)
    try:
        assert not t.is_alive()             # 旧代码：永远卡死
        assert isinstance(outcome.get("exc"), AiError)
        assert "还没有完成" in str(outcome["exc"])
        assert proc.kill_count >= 1
    finally:
        release.set()


# ---------------------------------------------------------------- 历史
def test_session_refs_survive_save_load(data):
    """refs（CLI 会话 id）要能过一轮 save/load，重启后才能继续 resume。"""
    from wsdock.ai import history

    sessions = [{"id": "abc123", "title": "t", "created": "12-10 09:00",
                 "refs": {"claude": "sess-1", "codex": "th-2"},
                 "messages": [{"role": "user", "content": "hi"}]}]
    history.save_sessions(sessions)
    loaded = history.load_sessions()
    assert loaded[0]["refs"] == {"claude": "sess-1", "codex": "th-2"}


def test_save_sessions_never_raises_on_vault_block(data, monkeypatch):
    """vault 拒写（密文解不开被保护）时：历史写不进去不影响对话本身。"""
    from wsdock import vault
    from wsdock.ai import history

    payload = [{"id": "abc", "title": "t", "created": "", "messages": []}]
    history.save_sessions(payload)

    def boom(*a, **kw):
        raise vault.VaultError("解不开，拒绝覆盖")

    monkeypatch.setattr(history.vault, "write_json", boom)
    history.save_sessions(payload)          # 不许抛
