"""文件处理流水线：扫描 → 一串步骤 → 预览 → 执行 → 可撤销。

一次处理 = 一批文件 + 一串 `Step`。每个步骤可以只看满足条件的文件（`Filter`），
前一步改过的路径会传给后一步；执行前能先预览，执行后有日志可以整批还原。

模块分工：

| 模块 | 职责 |
|---|---|
| `model` | `Step` / `Filter` / 模板 / 规则 JSON |
| `scan` | 文件夹扫描、分类统计、求公共根 |
| `rollback` | 变更日志、备份、逆序还原 |
| `ops_general` | 重命名、移动、复制、删除、打包、解压 |
| `ops_image` | 缩放、压缩到目标字节、水印、旋转、灰度、亮度对比度 |
| `ops_doc` | docx / pptx / xlsx → 文本、Markdown |
| `ops_text` | 查找替换、格式归一、编码转换 |
| `ops_format` | 格式互转（PDF / 图片 / Office / 文本） |
| `ops_audio` | 音频转格式、音量归一（需要系统 ffmpeg） |
| `executor` | 把步骤跑在文件上：预览与执行共用一条路径 |

**没有**外部引擎这条路了。转换能力全部在本进程完成，做不到的格式就跳过并说明
原因——这比维护一套「找可执行文件 / 起子进程 / 收拾残留」的机制可信得多。
"""

from __future__ import annotations

from . import model, scan
from .errors import Cancelled, ConvertError, FileProcError
from .executor import (PREVIEW_LIMIT, Progress, RunResult, execute, export,
                       needs_confirm, preview, REPORT_FIELDS, REPORT_HEADERS,
                       report_rows, stats, writes_of)
from .model import (TEMPLATES, Filter, Step, default_pipeline, dumps,
                    dumps_modes, load, loads, loads_modes, pipeline_from_dict,
                    pipeline_to_dict, save, suggest_example, template)
from .rollback import RunInfo, latest, listing
from .rollback import load as load_journal
from .rollback import remove
from .rollback import rollback as undo

__all__ = [
    # 模型
    "Filter", "Step", "TEMPLATES", "template", "default_pipeline",
    "pipeline_to_dict", "pipeline_from_dict", "dumps", "loads", "load", "save",
    "dumps_modes", "loads_modes", "suggest_example",
    # 扫描
    "model", "scan",
    # 执行
    "preview", "execute", "writes_of", "needs_confirm", "Progress", "RunResult",
    "PREVIEW_LIMIT",
    # 报告
    "report_rows", "REPORT_FIELDS", "REPORT_HEADERS", "export", "stats",
    # 撤销（`rollback` 这个名字留给子模块，别让函数把它遮住）
    "listing", "latest", "undo", "load_journal", "remove", "RunInfo",
    # 异常
    "FileProcError", "ConvertError", "Cancelled",
]
