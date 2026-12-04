"""调用本机安装的 Filee 做格式转换。

设计上只做三件事：找到可执行文件、把转换跑在独立进程里、把结果读回来。
**所有**文件系统与进程操作都在这里，插件层不碰 `subprocess`——插件只声明
「有哪些可选的转换」，权限判断和路径校验留在宿主。

1.1.0-beta.7 起多了一条路：`engine.select()` 会优先用 `native`（Python 移植），
只有内置引擎做不了的格式才回退到外部 `filee-cli`。两条路对界面是同一个接口。
"""

from __future__ import annotations

from . import history
from .engine import ExternalEngine, HybridEngine, NativeEngine, select
from .locate import candidates, find, version
from .runner import (Cancelled, ConvertError, Job, convert_many, convert_one,
                     supports)

__all__ = ["candidates", "find", "version", "Cancelled", "ConvertError",
           "Job", "convert_many", "convert_one", "supports", "select",
           "ExternalEngine", "NativeEngine", "HybridEngine", "history"]
