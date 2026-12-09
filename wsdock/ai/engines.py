"""本机 agent CLI 引擎——像 Orca 一样：完全不碰 API key。

认证在各自 CLI 的用户配置里（~/.codex/auth.json、claude 的托管代理、
qwen 的账号缓存…）；本模块只负责找到它们、按各家的非交互参数拼命令、
起进程、收文本。子进程复用 convert.proc 的同一套约束：环境白名单
（令牌类变量不进子进程）、不弹窗、cwd 用中性工作目录（不让 agent 把
用户当前目录当成它的项目去读）。

各家 CLI 的本地配置怪癖用「rescue 重试」处理：先按标准参数跑；失败
输出命中已知特征时，自动带修正参数重试一次（例如 codex 配置里的
reasoning effort 与当前接口不匹配 → 补
``-c model_reasoning_effort="low"``）。特征与修正是纯数据，加一家
CLI 的怪癖不用改流程。
"""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

from .. import paths
from ..convert.proc import child_env, no_window_flags
from .errors import AiCancelled, AiError

log = __import__("logging").getLogger("wsdock.ai")

# 一次调用的读上限与默认超时。LLM 很慢，超时给足；取消随时生效。
MAX_OUTPUT = 2 * 1024 * 1024
DEFAULT_TIMEOUT = 300.0

ENGINES = (
    {"id": "codex", "label": "Codex", "cmd": "codex",
     "base_argv": ["exec", "--skip-git-repo-check"],
     "rescue": {"needle": "reasoning effort",
                "argv": ["-c", 'model_reasoning_effort="low"']}},
    {"id": "claude", "label": "Claude", "cmd": "claude",
     "base_argv": ["-p", "--output-format", "text"]},
    {"id": "qwen", "label": "Qwen Code", "cmd": "qwen", "base_argv": ["-p"]},
    {"id": "opencode", "label": "OpenCode", "cmd": "opencode",
     "base_argv": ["run"]},
)

_ENGINE_IDS = frozenset(e["id"] for e in ENGINES)


def work_dir() -> Path:
    """agent 的工作目录：数据目录下的 ``ai-work/``。

    codex/claude 这类 CLI 会把 cwd 当成它们的项目：指到中性的专用目录，
    用户想让它看什么文件，把文件放进这里即可。
    """
    d = paths.data_dir() / "ai-work"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        d = Path.cwd()
    return d


def found() -> list[dict]:
    """PATH 上找得到的引擎，[ENGINES 项 + "path"]，保持清单顺序。"""
    out = []
    for engine in ENGINES:
        path = shutil.which(engine["cmd"])
        if path:
            out.append({**engine, "path": path})
    return out


def engine_by_id(engine_id: str) -> dict | None:
    return next((e for e in ENGINES if e["id"] == engine_id), None)


def version_of(cmd: str) -> str:
    """``<cmd> --version`` 的首行输出；失败返回空串（有界，不挂 UI）。"""
    path = shutil.which(cmd)
    if not path:
        return ""
    try:
        proc = subprocess.run(
            [path, "--version"], capture_output=True, timeout=10,
            stdin=subprocess.DEVNULL, env=child_env(),
            creationflags=no_window_flags())
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("探测 %s 版本失败：%s", cmd, exc)
        return ""
    text = (proc.stdout or b"").decode("utf-8", "replace").strip()
    return text.splitlines()[0][:60] if text else ""


def _communicate(process, cancel, timeout: float) -> tuple[str, str, int | None]:
    """有界的轮询等待：取消即杀树，超时即杀树，不留孤儿。"""
    started = time.monotonic()
    while True:
        try:
            out, err = process.communicate(timeout=0.25)
            return (out or b"")[:MAX_OUTPUT].decode("utf-8", "replace"), \
                (err or b"")[:MAX_OUTPUT].decode("utf-8", "replace"), \
                process.returncode
        except subprocess.TimeoutExpired:
            if cancel is not None and cancel.is_set():
                process.kill()
                raise AiCancelled("已取消") from None
            if time.monotonic() - started > timeout:
                process.kill()
                raise AiError(f"超过 {int(timeout)} 秒还没有完成，已中止")


def run(engine_id: str, prompt: str, *, cancel=None,
        timeout: float = DEFAULT_TIMEOUT) -> tuple[str, float]:
    """一次非交互调用，返回 (回答文本, 耗时秒)。

    失败抛 AiError（中文，可直接展示）；取消抛 AiCancelled。命中 rescue
    特征时自动带修正参数重试一次——重试结果就是最终结果。
    """
    engine = engine_by_id(engine_id)
    if engine is None:
        raise AiError("未知的引擎：%s" % engine_id)
    cmd = shutil.which(engine["cmd"])
    if not cmd:
        raise AiError("本机没有安装 %s（%s）" % (engine["label"], engine["cmd"]))
    prompt = (prompt or "").strip()
    if not prompt:
        raise AiError("问题是空的")

    def _attempt(extra: list[str]) -> tuple[str, str, int | None]:
        process = subprocess.Popen(
            [cmd] + engine["base_argv"] + extra + [prompt],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL, cwd=str(work_dir()),
            env=child_env(), creationflags=no_window_flags())
        try:
            return _communicate(process, cancel, timeout)
        except AiCancelled:
            raise
        except AiError:
            raise
        finally:
            try:
                process.kill()
            except OSError:
                pass

    log.info("AI 引擎调用 %s（%d 字）", engine["label"], len(prompt))
    started = time.monotonic()
    out, err, rc = _attempt([])
    if rc not in (0, None):
        combined = (err or "") + "\n" + (out or "")
        rescue = engine.get("rescue") or {}
        if rescue.get("needle") and rescue["needle"] in combined:
            log.info("命中 %s 的已知配置怪癖（%s），带修正参数重试",
                     engine["label"], rescue["needle"])
            out, err, rc = _attempt(list(rescue["argv"]))
    elapsed = time.monotonic() - started
    if rc not in (0, None):
        tail = (err or out or "").strip().splitlines()
        detail = tail[-1][:300] if tail else "没有错误输出"
        raise AiError("%s 退出码 %s：%s" % (engine["label"], rc, detail))
    text = (out or "").strip()
    if not text:
        raise AiError("%s 没有返回内容" % engine["label"])
    return text, elapsed
