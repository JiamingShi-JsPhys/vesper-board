"""把一次转换跑成独立子进程，并把 JSON 结果读回来。

几条硬规则，和计划里的防护清单一一对应：

* 参数列表，`shell=False`；`cwd` 是输出目录，不是程序目录；
* 子进程进 Windows 作业对象（关句柄即整棵树终止），并设内存上限；
* stdout/stderr 由 `communicate()` 并发读，不走管道手写循环（防写满死锁）；
* 超时/取消都终止整棵树，不给残留进程；
* 输出路径必须落在用户选的目录里，否则整次判失败。
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from .proc import IS_WIN as _IS_WIN, child_env, no_window_flags, run_capture

log = logging.getLogger("wsdock.convert")

MAX_STDOUT = 8 * 1024 * 1024
MAX_STDERR = 64 * 1024
DEFAULT_TIMEOUT = 120.0
MEMORY_LIMIT_MB = 2048

_KILL_ON_JOB_CLOSE = 0x2000
_LIMIT_PROCESS_MEMORY = 0x0100
_JOB_EXTENDED_LIMIT = 9


class ConvertError(RuntimeError):
    """转换失败；消息可以直接展示给用户。"""


class Cancelled(ConvertError):
    """用户取消。"""


@dataclass(frozen=True)
class Job:
    source: Path
    target: str


# --------------------------------------------------------------- 作业对象
if _IS_WIN:                                            # pragma: no cover - 平台相关
    import ctypes
    from ctypes import wintypes

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [("ReadOperationCount", ctypes.c_ulonglong),
                    ("WriteOperationCount", ctypes.c_ulonglong),
                    ("OtherOperationCount", ctypes.c_ulonglong),
                    ("ReadTransferCount", ctypes.c_ulonglong),
                    ("WriteTransferCount", ctypes.c_ulonglong),
                    ("OtherTransferCount", ctypes.c_ulonglong)]

    class _BASIC_LIMIT(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_void_p),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class _EXTENDED_LIMIT(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _BASIC_LIMIT),
                    ("IoInfo", _IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]


class _JobObject:
    """进程树的最小封装：能装人、能一键灭门。"""

    def __init__(self) -> None:
        self._handle = None
        self._kernel32 = None
        if not _IS_WIN:
            return
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            # 必须显式声明原型：不写 restype 时 ctypes 按 c_long 返回，
            # Win64 上高位句柄会被截断，SetInformationJobObject 直接失败——
            # 而失败只是降级成「没有内存上限」，用户完全看不出来。
            kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p,
                                                  wintypes.LPCWSTR]
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
            kernel32.SetInformationJobObject.restype = wintypes.BOOL
            kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE,
                                                          wintypes.HANDLE]
            kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
            kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE,
                                                    wintypes.UINT]
            kernel32.TerminateJobObject.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            handle = kernel32.CreateJobObjectW(None, None)
            if not handle:
                raise ctypes.WinError(ctypes.get_last_error())
            info = _EXTENDED_LIMIT()
            info.BasicLimitInformation.LimitFlags = (
                _KILL_ON_JOB_CLOSE | _LIMIT_PROCESS_MEMORY)
            info.ProcessMemoryLimit = MEMORY_LIMIT_MB * 1024 * 1024
            if not kernel32.SetInformationJobObject(
                    wintypes.HANDLE(handle), _JOB_EXTENDED_LIMIT,
                    ctypes.byref(info), ctypes.sizeof(info)):
                kernel32.CloseHandle(wintypes.HANDLE(handle))
                raise ctypes.WinError(ctypes.get_last_error())
            self._kernel32 = kernel32
            self._handle = handle
        except (OSError, AttributeError) as exc:
            # 建不出来时降级：仍然有 terminate() 兜底，但要留一条日志。
            log.warning("作业对象不可用，转换进程将不受内存上限约束：%s", exc)
            self._handle = None

    def assign(self, process) -> None:
        if self._handle is None or self._kernel32 is None:
            return
        if process.poll() is not None:
            # 已经跑完了（参数错、格式不支持时很快退出）。这时候进程句柄
            # 已经无效，硬 assign 只会得到一个「无法放进隔离作业」的假故障，
            # 把真正的原因挡掉。
            return
        handle = getattr(process, "_handle", None)
        if not handle:
            raise ConvertError("拿不到转换进程的句柄")
        if not self._kernel32.AssignProcessToJobObject(
                wintypes.HANDLE(self._handle), wintypes.HANDLE(int(handle))):
            _terminate(process)
            raise ConvertError("转换进程无法放进隔离作业，已中止")

    def terminate(self) -> None:
        if self._handle is None or self._kernel32 is None:
            return
        try:
            self._kernel32.TerminateJobObject(wintypes.HANDLE(self._handle), 1)
        except OSError as exc:
            log.warning("终止作业对象失败：%s", exc)

    def close(self) -> None:
        if self._handle is None or self._kernel32 is None:
            return
        try:
            self._kernel32.CloseHandle(wintypes.HANDLE(self._handle))
        finally:
            self._handle = None


def _terminate(process) -> None:
    try:
        if _IS_WIN:
            process.kill()
        else:
            os.killpg(os.getpgid(process.pid), 9)
    except (OSError, ProcessLookupError) as exc:
        log.warning("按进程组终止失败（pid=%s）：%s",
                    getattr(process, "pid", "?"), exc)
        try:
            process.kill()
        except OSError as exc2:
            log.warning("强杀转换进程失败（pid=%s）：%s",
                        getattr(process, "pid", "?"), exc2)


def _kill(process, job: "_JobObject") -> None:
    job.terminate()
    _terminate(process)


def _reap(process) -> None:
    """杀掉之后收尾。必须有上限：逃逸的孙进程握着管道时，无超时的
    `communicate()` 会永远等不到 EOF，把工作线程和退出流程一起卡死。"""
    try:
        process.communicate(timeout=3.0)
    except subprocess.TimeoutExpired:
        for stream in (process.stdout, process.stderr):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass
        log.warning("转换进程没有及时收尾，已放弃读取它的输出")


def _communicate(process, timeout: float, cancel, job: "_JobObject"):
    """短周期轮询，既能及时响应取消，也不用手写管道读取。"""
    started = time.monotonic()
    while True:
        try:
            return process.communicate(timeout=0.25)
        except subprocess.TimeoutExpired:
            if cancel is not None and cancel.is_set():
                _kill(process, job)
                _reap(process)
                raise Cancelled("已取消") from None
            if time.monotonic() - started > timeout:
                _kill(process, job)
                _reap(process)
                raise ConvertError("超过 %d 秒还没转完，已中止"
                                   % int(timeout)) from None


def _json_of(text: str):
    text = text.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if 0 <= start < end:
            try:
                return json.loads(text[start:end + 1])
            except ValueError:
                return None
    return None


def convert_one(tool, job: Job, out_dir: Path, *,
                timeout: float = DEFAULT_TIMEOUT, quality: int | None = None,
                cancel=None, image=None, text=None) -> list[Path]:
    """转一个文件，返回校验过的输出路径。

    `tool` 可以是外部引擎程序的路径（起子进程），也可以是一个引擎对象
    （内置 Python 引擎）——后者自己保证输出落在 `out_dir` 里。

    `image` / `text` 是进程内的处理选项（ImageOptions / TextOptions），
    **仅在内置引擎路由生效**：`tool` 是外部程序路径时会被忽略——外部程序
    的命令行不认识这些参数，硬传只会让参数解析失败。
    """
    if hasattr(tool, "convert") and not isinstance(tool, (str, bytes, Path)):
        return tool.convert(job, out_dir, quality=quality, cancel=cancel,
                            image=image, text=text)
    source = Path(job.source)
    if not source.is_file():
        raise ConvertError("找不到这个文件：%s" % source.name)
    out_dir = Path(out_dir)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConvertError("建不了输出目录：%s" % exc) from exc

    args = [str(tool), "convert", str(source), "--to", str(job.target),
            "-o", str(out_dir), "--json"]
    if quality is not None:
        try:
            args += ["--quality", str(int(quality))]
        except (TypeError, ValueError) as exc:
            raise ConvertError("画质参数不合法：%r" % (quality,)) from exc
    # 不加 --overwrite：外部引擎默认给重名文件加序号，原始文件永远不会被盖掉。

    job_object = _JobObject()
    process = None
    try:
        process = subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, cwd=str(out_dir), env=child_env(),
            creationflags=no_window_flags(), start_new_session=not _IS_WIN)
        job_object.assign(process)
        out, err = _communicate(process, timeout, cancel, job_object)
    except OSError as exc:
        raise ConvertError("起不了转换进程：%s" % exc) from exc
    finally:
        # 正常结束时 poll() 有值，这里什么也不做；异常路径（assign 失败、
        # 取消、超时）保证进程被收掉，别留下孤儿。
        if process is not None and process.poll() is None:
            _kill(process, job_object)
            _reap(process)
        job_object.close()

    code = process.returncode
    stdout = (out or b"")[:MAX_STDOUT].decode("utf-8", "replace")
    stderr = (err or b"")[:MAX_STDERR].decode("utf-8", "replace").strip()
    payload = _json_of(stdout)

    if code == 2:
        raise ConvertError(stderr or "参数被拒绝：目标格式可能不支持")
    if code == 3:
        raise ConvertError("没有可转换的内容")
    if payload is None:
        raise ConvertError(stderr or "转换程序没有返回结果")
    if not isinstance(payload, dict):
        raise ConvertError("转换程序返回了无法识别的结果")

    files = payload.get("files")
    if not isinstance(files, list) or not files:
        raise ConvertError(stderr or "转换程序没有报告任何文件")
    if not all(isinstance(item, dict) for item in files):
        raise ConvertError("转换程序返回了无法识别的结果")
    entry = None
    for item in files:
        if Path(str(item.get("source", ""))).name == source.name:
            entry = item
            break
    if entry is None:
        # 名字对不上就按第一条处理：外部引擎会把路径规范化，硬要比字符串反而
        # 容易误伤。但至少留一条痕迹，别让「完成」指向另一个文件的产物。
        log.warning("返回结果里没有 %s 的条目，按第一条处理", source.name)
        entry = files[0]
    if str(entry.get("state")) != "done":
        raise ConvertError(str(entry.get("error") or "转换失败"))

    # 形状必须自己查：`outputs` 是外部程序给的，写成 5 或 "abc" 都合法 JSON。
    raw_outputs = entry.get("outputs")
    if not isinstance(raw_outputs, list):
        raise ConvertError("转换程序返回了无法识别的结果")
    outputs = [str(item) for item in raw_outputs]
    if not outputs:
        raise ConvertError("转换完成，但没有给出输出文件")

    root = out_dir.resolve()
    checked: list[Path] = []
    for item in outputs:
        path = Path(item)
        if not path.is_absolute():
            path = out_dir / path
        try:
            real = path.resolve()
        except OSError as exc:
            raise ConvertError("输出路径不合法：%s" % exc) from exc
        if real != root and root not in real.parents:
            raise ConvertError("输出跑到了选定目录之外：%s" % path.name)
        if not real.is_file():
            raise ConvertError("输出文件不见了：%s" % path.name)
        checked.append(real)
    return checked


def convert_many(tool, jobs: Iterable[Job], out_dir: Path, *,
                 timeout: float = DEFAULT_TIMEOUT,
                 cancel=None,
                 image=None,
                 text=None,
                 on_start: Callable[[Job], None] | None = None,
                 on_done: Callable[[dict], None] | None = None) -> list[dict]:
    """按文件逐个跑。一次一个进程：进度按文件数走，取消也能卡在文件之间。

    约定：返回的 `results` 与传入的 `jobs` 等长。取消时没轮到的文件也各记
    一条 `cancelled`，否则界面会永远把它们显示成「等待」。

    `image` / `text` 原样透传给每次 `convert_one`，语义见它的 docstring
    （仅引擎对象路由生效，外部程序路径忽略）。
    """
    queue = list(jobs)
    results: list[dict] = []

    def notify(callback, payload) -> None:
        if callback is None:
            return
        try:
            callback(payload)
        except Exception:                  # noqa: BLE001 - 回调不该中断队列
            log.exception("转换进度回调失败")

    def cancelled(item: Job) -> dict:
        return {"source": Path(item.source), "state": "cancelled",
                "outputs": [], "error": "已取消"}

    for index, job in enumerate(queue):
        if cancel is not None and cancel.is_set():
            for rest in queue[index:]:
                results.append(cancelled(rest))
                notify(on_done, results[-1])
            break
        notify(on_start, job)
        try:
            outputs = convert_one(tool, job, out_dir, timeout=timeout,
                                  cancel=cancel, image=image, text=text)
            result = {"source": Path(job.source), "state": "done",
                      "outputs": outputs, "error": ""}
        except Cancelled as exc:
            result = {"source": Path(job.source), "state": "cancelled",
                      "outputs": [], "error": str(exc)}
        except ConvertError as exc:
            result = {"source": Path(job.source), "state": "failed",
                      "outputs": [], "error": str(exc)}
        except Exception as exc:            # noqa: BLE001
            # 转换程序是我们不能控制的进程，输出形状谁也保证不了；一个
            # 文件解析炸掉不该让整条队列停在「等待」。
            log.exception("转换 %s 时出现未预期的异常", job.source.name)
            result = {"source": Path(job.source), "state": "failed",
                      "outputs": [],
                      "error": "转换程序出错：%s" % type(exc).__name__}
        results.append(result)
        notify(on_done, result)
        if result["state"] == "cancelled":
            for rest in queue[index + 1:]:
                results.append(cancelled(rest))
                notify(on_done, results[-1])
            break
    return results


def supports(tool: Path, target: str, timeout: float = 20.0) -> bool:
    """这个目标格式在当前安装里能不能转（缺可选引擎时会返回假）。"""
    try:
        process = run_capture([str(tool), "formats", str(target)], timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("探测 %s 是否支持 %s 失败：%s", tool, target, exc)
        return False
    return process.returncode == 0
