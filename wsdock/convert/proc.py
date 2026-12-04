"""起外部程序时共用的小工具：给子进程的环境、不要弹黑窗、以及有界的短命令。

调用点只有两处，但两处必须完全一致：`locate` 探测版本、`runner` 真跑转换。
之前各抄了一份白名单，改一处就会漂——环境变量是安全边界（令牌类变量不能
进子进程），这种重复不能留。
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections import namedtuple

CREATE_NO_WINDOW = 0x08000000
IS_WIN = sys.platform.startswith("win")

# 只放行「跑一个本地程序」真正需要的东西：路径、临时目录、系统目录。
# 刻意不含任何凭据类变量（TOKEN / KEY / SECRET / SESSION …）。
# HOME/TMPDIR/LANG 在 Windows 上没有副作用，在 POSIX 上是转换器的必需项
# （`Path.home()`、fontconfig 都靠它们），所以一并留着。
_KEEP = frozenset({
    "PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP",
    "USERPROFILE", "LOCALAPPDATA", "APPDATA", "PROGRAMDATA",
    "HOMEDRIVE", "HOMEPATH", "COMSPEC", "NUMBER_OF_PROCESSORS",
    "HOME", "TMPDIR", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE",
    "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
})

Capture = namedtuple("Capture", "returncode stdout stderr")


def child_env() -> dict[str, str]:
    """最小环境：不带令牌类变量进子进程。"""
    return {k: v for k, v in os.environ.items() if k.upper() in _KEEP}


def no_window_flags() -> int:
    """Windows 上不给子进程开控制台窗口；别的平台没有这个概念。"""
    return CREATE_NO_WINDOW if IS_WIN else 0


def run_capture(args: list[str], timeout: float) -> Capture:
    """跑一条短命令（`version` / `formats`），**保证**在有限时间内返回。

    不能用 `subprocess.run(timeout=...)`：它在 Windows 上只 kill 直接子进程，
    随后调一次**没有超时**的 `communicate()`。孙进程（libreoffice 一类的外壳）
    握着管道写端时那句永远不返回，调用方又跑在 UI 线程上——界面直接冻死，
    而且没有任何取消入口。这里超时后自己收尾，读不到就放弃读取。
    """
    process = subprocess.Popen(
        args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, creationflags=no_window_flags(),
        env=child_env())
    try:
        out, err = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except OSError:
            pass
        try:
            out, err = process.communicate(timeout=2.0)
        except subprocess.TimeoutExpired:
            for stream in (process.stdout, process.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass
        raise
    return Capture(process.returncode, out or b"", err or b"")
