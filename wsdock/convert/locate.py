"""找 `filee-cli.exe`。

原则：**不从 PATH 里随便找一个同名程序就开始跑**。顺序是「用户手动指定 →
已知安装位置 → PATH 兜底」，而且候选必须通过 `version` 探测才认——名字对上
不等于就是 Filee，一个叫 filee-cli 的批处理也可能是别的东西。

用户手动指定的路径存在 `settings.filee_path`，每次启动重新探测；坏了就退回
自动查找，不让一个过期的路径把功能永久锁死。回退只是**本次生效**，不会把
用户选的路径改掉。
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Iterable

from .proc import IS_WIN, run_capture

log = logging.getLogger("wsdock.convert")

_TIMEOUT = 10.0
_EXE = ".exe" if IS_WIN else ""
# 插件没声明依赖时的兜底 id：随包的转换插件一直用这个名字。
FALLBACK_RUNTIME_ID = "filee"


def _run(tool: Path, *args: str, timeout: float = _TIMEOUT):
    return run_capture([str(tool), *args], timeout)


def _acceptable(path: Path) -> bool:
    """候选必须是个文件，且在 Windows 上必须是 `.exe`。

    `shutil.which()` 会把 `.bat`/`.cmd`/无扩展名的同名脚本也找出来。批处理
    没有 PE 头、也不吃我们这套参数校验，真跑起来等于执行一段任意脚本。
    """
    try:
        if not path.is_file():
            return False
    except OSError:
        return False
    return path.suffix.lower() == _EXE if IS_WIN else True


def candidates(explicit: str = "",
               runtime_ids: Iterable[str] = ()) -> list[Path]:
    """按可信程度从高到低的候选路径（去重、只留存在的）。

    ``runtime_ids`` 是插件清单里声明的 ``[[requires]]`` id。宿主统一准备好的
    便携版按 id 存在 ``<data>/runtime/<id>/``，这里只是把路径取出来；id 由
    调用方从清单读，不在本模块里写死——否则清单改了 id，查找还盯着旧名字，
    就变成「下载一次、找不到、再下载一次」。
    """
    out: list[Path] = []

    def add(path: Path) -> None:
        if _acceptable(path) and path not in out:
            out.append(path)

    if explicit:
        # 相对路径会按「当前工作目录」解析，而工作目录不受我们控制（从快捷方式、
        # 计划任务、别的程序拉起时都不一样）。只接受绝对路径。
        raw = Path(explicit).expanduser()
        if not raw.is_absolute():
            log.warning("指定的 Filee 路径不是绝对路径，已忽略：%s", explicit)
        else:
            add(raw)

    # 插件安装时自动准备的便携版（在用户目录里，不需要管理员权限）。放在
    # 系统安装位置之前：这是我们自己下载、自己校验过的，比别处的同名程序可信。
    # 延迟导入：`wsdock.convert` 的 __init__ 会导入本模块，而 hub.runtime 又要
    # 用 convert.proc，顶层互相导入会成环。
    try:
        from ..hub import runtime
        for req_id in list(runtime_ids) or [FALLBACK_RUNTIME_ID]:
            prepared = runtime.executable(req_id)
            if prepared is not None:
                add(prepared)
    except Exception as exc:          # noqa: BLE001 - 运行时坏了不该拖垮转换页
        log.warning("读不到已准备的 Filee：%s", exc)

    roots = []
    for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA",
                "ProgramW6432"):
        value = os.environ.get(key)
        if value:
            roots.append(Path(value))
    for root in roots:
        add(root / "Filee" / "cli" / ("filee-cli" + _EXE))
        add(root / "Filee" / ("filee-cli" + _EXE))
        add(root / "Programs" / "Filee" / "cli" / ("filee-cli" + _EXE))
        add(root / "Programs" / "Filee" / ("filee-cli" + _EXE))
        # 安装目录可能带版本号（`Filee 2.5`、`Filee-2.5.0`）。只扫已知根目录下
        # 的一层、上限 8 个目录——不是全盘搜索，找到后仍要过 `version` 探测。
        for base in (root, root / "Programs"):
            try:
                folders = sorted(p for p in base.glob("Filee*") if p.is_dir())
            except OSError:
                folders = []
            for folder in folders[:8]:
                add(folder / "cli" / ("filee-cli" + _EXE))
                add(folder / ("filee-cli" + _EXE))

    # PATH 只作最后兜底，且下面还要过 version 探测。
    for name in ("filee-cli", "filee"):
        found = shutil.which(name)
        if found and Path(found).is_absolute():
            add(Path(found))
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


def find(explicit: str = "",
         runtime_ids: Iterable[str] = ()) -> tuple[Path | None, str]:
    """返回 (可执行文件, 版本串)。找不到时是 (None, "")。"""
    for path in candidates(explicit, runtime_ids):
        found = version(path)
        if found:
            return path, found
    if explicit:
        log.warning("指定的 Filee 路径不可用：%s", explicit)
    return None, ""
