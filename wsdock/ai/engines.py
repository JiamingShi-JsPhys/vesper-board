"""本机 agent CLI 引擎——像 Orca 一样：完全不碰 API key。

引擎发现的来源就是 Orca 自己：``orca agent installed --json`` 列出本机
装好并登录过的全部命令行代理（claude / codex / opencode2 / antigravity /
qwen-code / copilot / dsh / zcode / kimi …）。Orca 清单之外，再按 PATH
探测已知 CLI 兜底（Orca 不可用时）。

认证在各自 CLI 的用户配置里；本模块只负责找到它们、按各家的非交互
参数拼命令、起进程、收文本。子进程复用 convert.proc 的环境白名单与
不弹窗约束；cwd 用中性工作目录。

各家的本地配置怪癖用「rescue 重试」处理：标准参数失败且输出命中特征
时，自动带修正参数重试一次（codex 的 reasoning effort 是真实案例）。
"""

from __future__ import annotations

import json
import logging
import queue
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from .. import paths
from ..convert.proc import child_env, no_window_flags
from .errors import AiCancelled, AiError

log = logging.getLogger("wsdock.ai")

MAX_OUTPUT = 2 * 1024 * 1024
DEFAULT_TIMEOUT = 300.0

# Orca agent id → 本机 CLI 命令与非交互参数。清单里映射不到命令的
# agent（如纯 IDE 集成）不会成为可选引擎。
CLI_COMMAND_MAP: dict[str, dict] = {
    "claude": {"cmd": "claude", "base_argv": ["-p", "--output-format", "text"]},
    "codex": {"cmd": "codex",
              "base_argv": ["exec", "--skip-git-repo-check"],
              "rescue": {"needle": "reasoning effort",
                         "argv": ["-c", 'model_reasoning_effort="low"']}},
    "qwen-code": {"cmd": "qwen", "base_argv": ["-p"]},
    "opencode2": {"cmd": "opencode", "base_argv": ["run"]},
    "kimi": {"cmd": "kimi", "base_argv": ["-p"]},
    "dsh": {"cmd": "dsh", "base_argv": []},
}

# PATH 兜底探测的已知 CLI（Orca 不可用时）。
_FALLBACK_ENGINES = (
    {"id": "claude", "label": "Claude", "cmd": "claude",
     "base_argv": ["-p", "--output-format", "text"]},
    {"id": "codex", "label": "Codex", "cmd": "codex",
     "base_argv": ["exec", "--skip-git-repo-check"]},
    {"id": "qwen-code", "label": "Qwen Code", "cmd": "qwen",
     "base_argv": ["-p"]},
    {"id": "opencode2", "label": "OpenCode", "cmd": "opencode",
     "base_argv": ["run"]},
)

_AGENT_LABELS = {
    "claude": "Claude", "codex": "Codex", "opencode2": "OpenCode",
    "antigravity": "Antigravity", "qwen-code": "Qwen Code",
    "copilot": "Copilot", "dsh": "DeepSeek Harness", "zcode": "ZCode",
    "kimi": "Kimi",
}


def work_dir() -> Path:
    """agent 的工作目录：数据目录下的 ``ai-work/``。"""
    d = paths.data_dir() / "ai-work"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        d = Path.cwd()
    return d


def _orca_agent_ids() -> list[str]:
    """Orca 的已装 agent 清单（id 列表）；Orca 不可用返回空。"""
    orca = None
    try:
        import os
        orca = os.environ.get("ORCA_CLI_COMMAND") or shutil.which("orca")
    except Exception:                   # noqa: BLE001
        return []
    if not orca:
        return []
    try:
        raw = subprocess.run([orca, "agent", "installed", "--json"],
                             capture_output=True, text=True, timeout=30,
                             env=child_env(), creationflags=no_window_flags())
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("读 Orca agent 清单失败：%s", exc)
        return []
    try:
        payload = json.loads(raw.stdout or "{}")
        agents = payload.get("result", {}).get("agents", [])
        return [str(a.get("id")) for a in agents if a.get("id")]
    except (ValueError, AttributeError) as exc:
        log.warning("Orca agent 清单解析失败：%s", exc)
        return []


def found() -> list[dict]:
    """全部可用引擎：[{id, label, cmd, base_argv, path, rescue?}]。

    顺序：Orca agent 清单（有命令映射的）→ PATH 兜底探测。同一个 CLI
    两个来源都命中时只留一份。
    """
    out: list[dict] = []
    seen: set[str] = set()

    def add(engine_id: str, label: str) -> None:
        template = CLI_COMMAND_MAP.get(engine_id)
        if template is None:
            return
        cmd = template["cmd"]
        path = shutil.which(cmd)
        if not path or engine_id in seen:
            return
        seen.add(engine_id)
        out.append({"id": engine_id, "label": label, "cmd": cmd,
                    "base_argv": list(template["base_argv"]),
                    "rescue": template.get("rescue"), "path": path})

    for agent_id in _orca_agent_ids():
        add(agent_id, _AGENT_LABELS.get(agent_id, agent_id))
    for engine in _FALLBACK_ENGINES:
        add(engine["id"], engine["label"])
    return out


def engine_by_id(engine_id: str) -> dict | None:
    return next((e for e in found() if e["id"] == engine_id), None)


def version_of(cmd: str) -> str:
    """``<cmd> --version`` 首行；失败返回空串（有界，不挂 UI）。"""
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
    """有界轮询等待：取消即杀树，超时即杀树，不留孤儿。"""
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
    """一次非交互调用，返回 (回答文本, 耗时秒)。"""
    engine = engine_by_id(engine_id)
    if engine is None:
        raise AiError("引擎不可用或未安装：%s" % engine_id)
    cmd = engine["cmd"]
    prompt = (prompt or "").strip()
    if not prompt:
        raise AiError("问题是空的")

    def _attempt(extra: list[str]) -> tuple[str, str, int | None]:
        argv = _resolve_cmd(cmd) + engine["base_argv"] + extra
        if cmd in ("claude", "codex", "opencode"):
            # `--` 结束选项解析：以「-」开头的问题不再被当成命令行参数
            #（垫片解析已消掉 cmd 注入面，这里堵的是选项自伤）。
            argv += ["--"]
        argv += [prompt]
        process = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL, cwd=str(work_dir()),
            env=child_env(), creationflags=no_window_flags())
        try:
            return _communicate(process, cancel, timeout)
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


# ---------------------------------------------------------------- 会话化流式
# claude / codex 的 -p/--exec 模式支持 JSONL 流式输出与会话延续（resume），
# 这是 Orca 进程宿主的实现逻辑：每个会话一个 CLI 子进程，增量读 stdout，
# 会话 id 记下来供下一轮 resume。

_SESSION_ENGINES = ("claude", "codex")


def supports_sessions(engine_id: str) -> bool:
    return engine_id in _SESSION_ENGINES


def _resolve_cmd(cmd: str) -> list[str]:
    """Windows 上 .cmd/.bat 垫片的处理：解析出真实入口直接拉起。

    垫片经 ``cmd /c`` 起进程时，提示词会被 cmd 再解析一遍（BatBadBut，
    CVE-2024-24576 同类）：``a " b " & calc`` 可以逃出引号执行任意命令，
    ``%VAR%``、``^`` 也会篡改日常问题。npm 垫片的内容是固定的——读出
    里面的 node 脚本入口，用 node 直接起进程，cmd 解析面归零。解析不出
    的垫片退回老路（cmd /c），此时 argv 里只剩固定参数。
    """
    path = shutil.which(cmd)
    if not path:
        raise AiError("本机没有安装 %s" % cmd)
    if path.lower().endswith((".cmd", ".bat")):
        node = shutil.which("node")
        entry = _shim_entry(Path(path))
        if node and entry:
            return [node, entry]
        return ["cmd", "/c", path]
    return [path]


_JS_ENTRY = re.compile(r'"(%~dp0[^"]+?\.(?:m|c)?js)"')


def _shim_entry(shim: Path) -> str | None:
    """npm 的 .cmd 垫片 → 真实的 node 脚本路径；解析不出返回 None。"""
    try:
        text = shim.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = _JS_ENTRY.search(text)
    if not match:
        return None
    return match.group(1).replace("%~dp0", str(shim.parent))


# 会话引用来自上一轮 CLI 的 JSON 输出（claude 的 session_id / codex 的
# thread_id）。正常是 UUID 或十六进制；不合法的一律丢弃重新开话，别让
# 一份畸形 JSON 借 --resume 往命令行里塞任意参数。
_REF_OK = re.compile(r"^[0-9A-Za-z][0-9A-Za-z\-_]{7,63}$")


def _clean_ref(ref: str) -> str:
    return (ref or "").strip() if _REF_OK.match((ref or "").strip()) else ""


def run_session(engine_id: str, prompt: str, *, session_ref: str = "",
                cancel=None, on_text=None, timeout: float = DEFAULT_TIMEOUT
                ) -> dict:
    """会话化调用：增量回调 + 会话延续。

    返回 {"text", "session_ref", "usage", "elapsed"}——session_ref 传回
    下一轮（claude 的 session_id / codex 的 thread_id）。取消抛
    AiCancelled；失败抛 AiError。
    """
    engine = engine_by_id(engine_id)
    if engine is None:
        raise AiError("引擎不可用或未安装：%s" % engine_id)
    cmd = engine["cmd"]
    prompt = (prompt or "").strip()
    if not prompt:
        raise AiError("问题是空的")

    argv = _resolve_cmd(cmd) + list(engine["base_argv"])
    if engine_id == "claude":
        argv += ["--output-format", "stream-json", "--verbose"]
        clean = _clean_ref(session_ref)
        if clean:
            argv += ["--resume", clean]
        # 提示词走 stdin：argv 里只剩固定参数与白名单过的会话引用——
        # cmd 解析面归零，也不再受 Windows 命令行长度上限约束。
    elif engine_id == "codex":
        argv += ["--json"]
        clean = _clean_ref(session_ref)
        if clean:
            argv += ["resume", clean]
    else:
        raise AiError("该引擎不支持会话：%s" % engine_id)

    process = subprocess.Popen(
        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        stdin=subprocess.PIPE, cwd=str(work_dir()),
        env=child_env(), creationflags=no_window_flags())

    texts: list[str] = []
    usage: dict = {}
    ref = session_ref
    started = time.monotonic()
    deadline = started + timeout

    def _cancelled() -> bool:
        return cancel is not None and cancel.is_set()

    def _emit(chunk: str) -> None:
        if chunk and on_text is not None:
            on_text(chunk)

    # 后台泵：stdout 按行进队列，stderr 只留尾巴。主循环 0.25s 一拍，
    # 这样引擎一行都不吐（挂死）时取消/超时也进得来——直接 for 迭代
    # stdout 会永远卡在 readline 上，cancel 和 deadline 都轮不到检查。
    lines: queue.Queue = queue.Queue()
    err_tail: list[bytes] = [b""]

    def _pump_out() -> None:
        try:
            for raw in process.stdout:
                lines.put(raw)
        except (OSError, ValueError):
            pass
        finally:
            lines.put(None)             # EOF 哨兵

    def _pump_err() -> None:
        try:
            if process.stderr is not None:
                data = process.stderr.read()
                if data:
                    err_tail[0] = data[-8192:]
        except (OSError, ValueError):
            pass

    threading.Thread(target=_pump_out, daemon=True).start()
    threading.Thread(target=_pump_err, daemon=True).start()

    # 提示词从 stdin 送入。泵线程已先启动：引擎如果边读边回，stdout 的
    # 缓冲不会因为还没人读而把两头堵死。
    try:
        process.stdin.write(prompt.encode("utf-8"))
        process.stdin.close()
    except (OSError, ValueError):
        pass                    # 引擎提前退出：EOF 哨兵会走失败路径

    def _stderr_detail(limit: int = 300) -> str:
        text = err_tail[0].decode("utf-8", "replace").strip()
        return text.splitlines()[-1][:limit] if text else ""

    exit_code: int | None = None
    try:
        while True:
            try:
                raw_line = lines.get(timeout=0.25)
            except queue.Empty:
                if _cancelled():
                    raise AiCancelled("已取消") from None
                if time.monotonic() > deadline:
                    raise AiError(
                        f"超过 {int(timeout)} 秒还没有完成，已中止")
                continue
            if raw_line is None:
                break
            # 一直有心跳行的引擎也逃不过截止时间
            if _cancelled():
                raise AiCancelled("已取消") from None
            if time.monotonic() > deadline:
                raise AiError(f"超过 {int(timeout)} 秒还没有完成，已中止")
            line = raw_line.decode("utf-8", "replace").strip()
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            etype = event.get("type")
            if engine_id == "codex":
                if etype == "thread.started" and event.get("thread_id"):
                    ref = str(event["thread_id"])
                elif etype == "item.completed":
                    item = event.get("item") or {}
                    if item.get("type") == "agent_message":
                        chunk = str(item.get("text") or "").strip("\n")
                        if chunk:
                            texts.append(chunk)
                            _emit(chunk)
                elif etype == "turn.completed":
                    u = event.get("usage")
                    if isinstance(u, dict):
                        usage = u
            elif engine_id == "claude":
                if etype == "system" and event.get("subtype") == "init":
                    if event.get("session_id"):
                        ref = str(event["session_id"])
                elif etype == "assistant":
                    message = event.get("message") or {}
                    for block in message.get("content") or []:
                        if isinstance(block, dict) and block.get("type") == "text":
                            chunk = str(block.get("text") or "")
                            if chunk:
                                texts.append(chunk)
                                _emit(chunk)
                elif etype == "result":
                    if event.get("session_id"):
                        ref = str(event["session_id"])
                    if isinstance(event.get("usage"), dict):
                        usage = event["usage"]
                    final = str(event.get("result") or "")
                    if final and not texts:
                        texts.append(final)
            if sum(map(len, texts)) > MAX_OUTPUT:
                break                   # 输出超界：拿已有的收工，别吃爆内存
        # stdout 已经 EOF，进程通常正在收尾；等它一下让退出码落定
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        exit_code = process.poll()
    except AiCancelled:
        raise
    except AiError:
        raise
    except OSError as exc:
        log.warning("会话流中断：%s", exc)
        if not texts:
            raise AiError(f"响应中断：{exc}") from exc
    finally:
        try:
            process.kill()
        except OSError:
            pass

    content = "\n\n".join(t.strip() for t in texts if t.strip())
    detail = _stderr_detail()
    if not content:
        if exit_code not in (0, None):
            raise AiError("%s 退出码 %s：%s"
                          % (engine["label"], exit_code,
                             detail or "没有错误输出"))
        raise AiError("%s 没有返回内容%s"
                      % (engine["label"],
                         ("：" + detail) if detail else ""))
    # 有部分输出就按部分成功交回去（与 client.py 的断流语义一致）；
    # stderr 里有 ERROR 行本身不构成失败。
    return {"text": content, "session_ref": ref, "usage": usage,
            "elapsed": time.monotonic() - started}
