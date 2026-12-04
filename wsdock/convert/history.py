"""转换历史：只记「转过哪些文件」，不记文件内容。

存放位置是应用数据目录下的 `convert_history.json`（明文）。这里刻意**不**用
加密存储：历史里只有文件名、路径、目标格式和时间，没有令牌；加密反而会让
「用户想手动看一眼/删掉」变麻烦。真正的敏感数据（会话、设置里的凭据）仍然
走 `vault`。

上限 80 条，新的在前。删除一条记录**不会**删磁盘上的输出文件——历史只是
索引，删文件是另一个决定，不能顺手替用户做。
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
    source = raw.get("source")
    if not isinstance(source, str) or not source:
        return None
    outputs = raw.get("outputs")
    if not isinstance(outputs, list):
        outputs = []
    return {
        "id": str(raw.get("id") or uuid.uuid4().hex[:12]),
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
        error: str = "", engine: str = "") -> list[dict]:
    """记一条；返回新的完整列表。"""
    with _LOCK:
        records = load()
        record = _clean({
            "id": uuid.uuid4().hex[:12],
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


def clear() -> list[dict]:
    with _LOCK:
        _write([])
    return []
