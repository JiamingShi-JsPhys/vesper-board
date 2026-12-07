"""转换历史：只记「转过哪些文件」，不记文件内容。

存放位置是应用数据目录下的 `convert_history.json`（明文）。这里刻意**不**用
加密存储：历史里只有文件名、路径、目标格式和时间，没有令牌；加密反而会让
「用户想手动看一眼/删掉」变麻烦。真正的敏感数据（会话、设置里的凭据）仍然
走 `vault`。

上限 80 条，新的在前。删除一条记录**不会**删磁盘上的输出文件——历史只是
索引，删文件是另一个决定，不能顺手替用户做。

v7 起每条记录带 `batch_id`：一次批量转换的多条记录同属一批，UI 按批分组
显示、可整批撤销（撤销先删文件再调 `remove_batch`，本模块始终只动记录）。
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime
from pathlib import Path

from .. import paths

MAX = 80
_LOCK = threading.Lock()


def history_file() -> Path:
    return paths.data_dir() / "convert_history.json"


def _clean(raw) -> dict | None:
    """磁盘上的记录可能是手改过的：逐字段收敛类型，坏记录直接丢掉。"""
    if not isinstance(raw, dict):
        return None
    # 程序内调用（_commit_history）可能传 Path 进来：统一转字符串再验。
    source = str(raw.get("source") or "").strip()
    if not source:
        return None
    outputs = raw.get("outputs")
    if not isinstance(outputs, list):
        outputs = []
    return {
        "id": str(raw.get("id") or uuid.uuid4().hex[:12]),
        # batch_id 是空串的记录（v7 之前写的）各自成组，不跟别的批次合并；
        # 分组逻辑在 UI 层，这里只保证字段存在。
        "batch_id": str(raw.get("batch_id") or ""),
        "mode": str(raw.get("mode") or ""),
        "time": str(raw.get("time") or ""),
        "source": source,
        "name": str(raw.get("name") or Path(source).name),
        "target": str(raw.get("target") or "").upper(),
        "state": "failed" if raw.get("state") == "failed" else "done",
        "error": str(raw.get("error") or "")[:300],
        "engine": str(raw.get("engine") or "")[:60],
        "outputs": [str(item) for item in outputs if isinstance(item, str)][:32],
    }


def load() -> list[dict]:
    path = history_file()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw[:MAX]:
        record = _clean(item)
        if record is not None:
            out.append(record)
    return out


def _write(records: list[dict]) -> None:
    path = history_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(records[:MAX], ensure_ascii=False, indent=1),
                        encoding="utf-8")
        os.replace(temp, path)
    except OSError:
        # 历史写不进去不影响转换本身；下一次成功写入会覆盖。
        pass


def add(source: Path | str, target: str, *, outputs=(), state: str = "done",
        error: str = "", engine: str = "", batch_id: str | None = None,
        mode: str = "") -> list[dict]:
    """记一条；返回新的完整列表。

    `batch_id` 把一次批量转换的多条记录串成一组（UI 按组显示、可整批撤销）；
    不传时每条自成一批。`mode` 存模式显示名（文档·图片 / 文本 / TeX），
    只用于展示与 CSV，不参与分组。
    """
    with _LOCK:
        records = load()
        record = _clean({
            "id": uuid.uuid4().hex[:12],
            "batch_id": batch_id or uuid.uuid4().hex[:12],
            "mode": mode,
            "time": datetime.now().strftime("%m-%d %H:%M"),
            "source": str(source),
            "name": Path(str(source)).name,
            "target": target,
            "state": state,
            "error": error,
            "engine": engine,
            "outputs": list(outputs),
        })
        if record is None:
            return records
        records.insert(0, record)
        records = records[:MAX]
        _write(records)
        return records


def remove(entry_id: str) -> list[dict]:
    with _LOCK:
        records = [item for item in load() if item.get("id") != str(entry_id)]
        _write(records)
        return records


def remove_batch(batch_id: str) -> int:
    """删掉一个批次的全部记录，返回删掉的条数。

    和 `remove` 一样只动记录：磁盘上的输出文件删不删是 UI 的另一个决定
    （先弹确认框、再逐个删文件），这里绝不顺手碰文件。
    """
    with _LOCK:
        wanted = str(batch_id or "")
        kept = [item for item in load() if item.get("batch_id") != wanted]
        removed = len(load()) - len(kept)
        if removed:
            _write(kept)
        return removed


CSV_HEADER = ("时间", "批次", "模式", "源文件", "目标", "状态", "引擎", "输出", "错误")


def export_rows(records) -> list[list[str]]:
    """把历史整理成 CSV 行（含表头）；选路径和写文件由 UI 负责。

    输出列用 "; " 连接：CSV 里一个单元格放多个路径，逗号会被表格软件
    拆列，分号是路径列表里最不碍事的分隔。
    """
    rows = [list(CSV_HEADER)]
    for record in records:
        rows.append([
            str(record.get("time") or ""),
            str(record.get("batch_id") or ""),
            str(record.get("mode") or ""),
            str(record.get("source") or ""),
            str(record.get("target") or ""),
            "失败" if record.get("state") == "failed" else "完成",
            str(record.get("engine") or ""),
            " ; ".join(str(item) for item in record.get("outputs") or []),
            str(record.get("error") or ""),
        ])
    return rows


def clear() -> list[dict]:
    with _LOCK:
        _write([])
    return []
