"""定位可选的外部转换引擎。

原则：**不从 PATH 里随便找一个程序就开始跑**。唯一来源是插件清单声明的
运行时（`[[requires]]`），由宿主统一下载、校验、探测后才交出来。文件名对上
不等于就是同一个程序，候选必须通过 `version` 探测才认。

这里刻意不做「扫描常见安装目录」，也不再接受用户手选的路径：外部引擎是
插件声明的可选依赖，宿主不该猜用户机器上哪个可执行文件可以拿来跑，更不该
把一个路径输入框变成任意程序的执行入口。
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Iterable

from .proc import IS_WIN, run_capture

log = logging.getLogger("wsdock.convert")

_TIMEOUT = 10.0
_EXE = ".exe" if IS_WIN else ""


def _run(tool: Path, *args: str, timeout: float = _TIMEOUT):
    return run_capture([str(tool), *args], timeout)


def _acceptable(path: Path) -> bool:
    """候选必须是个文件，且在 Windows 上必须是 `.exe`。

    候选只来自宿主自己下载并校验过的运行时，但压缩包里仍可能带 `.bat`/
    `.cmd`；它们没有 PE 头、也不吃我们这套参数校验，真跑起来等于执行一段
    任意脚本，所以按扩展名再挡一层。
    """
    try:
        if not path.is_file():
            return False
    except OSError:
        return False
    return path.suffix.lower() == _EXE if IS_WIN else True


def candidates(runtime_ids: Iterable[str] = (),
               owner: str = "") -> list[Path]:
    """按可信程度从高到低的候选路径（去重、只留存在的）。

    ``runtime_ids`` 是插件清单里声明的 ``[[requires]]`` id。宿主统一准备好的
    便携版按 id 存在 ``<data>/runtime/<id>/``，这里只是把路径取出来；id 由
    调用方从清单读，不在本模块里写死——否则清单改了 id，查找还盯着旧名字，
    就变成「下载一次、找不到、再下载一次」。

    ``owner`` 是调用方插件 id：运行时目录可以共享，但只有声明它的插件能把它
    交出来执行，避免另一个插件用同一个 id 顶替。
    """
    out: list[Path] = []

    def add(path: Path) -> None:
        if _acceptable(path) and path not in out:
            out.append(path)

    # 插件安装时自动准备的便携版（在用户目录里，不需要管理员权限）。这是
    # 我们自己下载、自己校验过的，也是唯一可信的来源。
    # 延迟导入：`wsdock.convert` 的 __init__ 会导入本模块，而 hub.runtime 又要
    # 用 convert.proc，顶层互相导入会成环。
    try:
        from ..hub import runtime
        for req_id in list(runtime_ids):
            prepared = runtime.executable(req_id, owner=owner)
            if prepared is not None:
                add(prepared)
    except Exception as exc:          # noqa: BLE001 - 运行时坏了不该拖垮转换页
        log.warning("读不到已准备的外部引擎：%s", exc)

    return out


def version(tool: Path) -> str:
    """能跑就返回版本串，不能跑返回空串。"""
    try:
        proc = _run(Path(tool), "version")
    except (OSError, subprocess.SubprocessError) as exc:
        # 这条曾经是 debug：生产日志只到 INFO，等于什么都没留下。而「exe 在、
        # 但跑不起来」恰恰是用户最需要解释的一种失败。
        log.warning("探测 %s 失败：%s", tool, exc)
        return ""
    if proc.returncode != 0:
        log.warning("探测 %s 失败：退出码 %s，stderr=%r", tool, proc.returncode,
                    (proc.stderr or b"")[:200])
        return ""
    text = (proc.stdout or b"").decode("utf-8", "replace").strip()
    text = text or (proc.stderr or b"").decode("utf-8", "replace").strip()
    # 版本号应该很短；输出一大段说明的多半不是同一个程序。
    if not text or len(text) > 120:
        log.warning("探测 %s 失败：版本输出不像版本号（%d 字符）", tool, len(text))
        return ""
    return text


def find(runtime_ids: Iterable[str] = (),
         owner: str = "") -> tuple[Path | None, str]:
    """返回 (可执行文件, 版本串)。找不到时是 (None, "")。"""
    for path in candidates(runtime_ids, owner):
        found = version(path)
        if found:
            return path, found
    return None, ""
