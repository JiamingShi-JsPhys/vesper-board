"""Local archive: assignments you decided not to do.

Canvas has no notion of "this one doesn't apply to me" — assistantships,
already-credited transfer work, or homework from a course you dropped. The
archive lives on this machine only and never talks to Canvas.
"""

from __future__ import annotations

from datetime import datetime

from . import paths, vault
from .models import Assignment


def _file():
    return paths.data_dir() / "archived.json"


# 归档文件在两次写入之间不会变；`load()` 之前每次调用都要 AES-GCM 解密 + 解析
# 全量 JSON，一轮刷新里被调用十几次（角标、悬停、作业页……）。按文件戳缓存，
# 写入时失效（审计 O2）。
_CACHE: tuple[object, dict[str, dict]] | None = None


def _stamp() -> object:
    path = _file()
    try:
        stat = path.stat()
        return str(path), stat.st_mtime_ns, stat.st_size
    except OSError:
        return str(path), None, None


def load() -> dict[str, dict]:
    global _CACHE
    stamp = _stamp()
    if _CACHE is not None and _CACHE[0] == stamp:
        return _CACHE[1]
    data = vault.read_json("archived", _file(), {})
    if not isinstance(data, dict):
        result: dict[str, dict] = {}
    else:
        result = {str(k): v for k, v in data.items() if isinstance(v, dict)}
    _CACHE = (stamp, result)
    return result


def ids() -> set[int]:
    out: set[int] = set()
    for key in load():
        try:
            out.add(int(key))
        except ValueError:
            continue
    return out


def count() -> int:
    return len(load())


def add(assignment: Assignment) -> None:
    data = load()
    due = assignment.due_at
    data[str(assignment.id)] = {
        "title": assignment.title,
        "course": assignment.course_name,
        "course_id": assignment.course_id,
        "due": due.isoformat() if due else "",
        "html_url": assignment.html_url,
        "archived_at": datetime.now().isoformat(timespec="seconds"),
    }
    _write(data)


def remove(assignment_id: int) -> None:
    data = load()
    if data.pop(str(assignment_id), None) is not None:
        _write(data)


def entries() -> list[Assignment]:
    """Archived items rendered as read-only assignments (for the 恢复 row)."""
    out: list[Assignment] = []
    for key, meta in sorted(load().items(), key=lambda kv: kv[1].get("archived_at", ""), reverse=True):
        try:
            assignment_id = int(key)
        except ValueError:
            continue
        due = None
        if meta.get("due"):
            try:
                due = datetime.fromisoformat(meta["due"])
            except ValueError:
                due = None
        out.append(Assignment(
            id=assignment_id,
            course_id=int(meta.get("course_id") or 0),
            course_name=str(meta.get("course") or ""),
            title=str(meta.get("title") or "（已归档）"),
            due_at=due,
            html_url=str(meta.get("html_url") or ""),
            submitted=False,
            graded=False,
            submission_types=["none"],
        ))
    return out


def _write(data: dict) -> None:
    global _CACHE
    try:
        vault.write_json("archived", _file(), data)
        _CACHE = None
    except (OSError, vault.VaultError):
        pass
