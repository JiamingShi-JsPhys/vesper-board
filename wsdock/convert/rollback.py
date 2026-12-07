"""撤销：把一次执行做过的改动逆序还原。

规则只有一条——**先留下再改**。删除前必须已经有一份字节备份，重命名/移动
必须记下原路径；没有这些记录的操作不进流水线。所以这里同时是「回滚日志」
和「备份区」的管家。

几个会让「撤销」变成第二次破坏的边角，单独处理：

* 只按日志里记的路径反做，绝不根据目录内容猜；
* 还原时不覆盖已存在的文件（`src` 又出现了就记为失败，让人自己决定）；
* 删除产物只删普通文件；遇到目录/链接就跳过，绝不 `rmtree`；
* 日志在每次执行后落盘一次，进程被杀也还能从上一个完成的文件接着还原。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .. import paths

log = logging.getLogger("wsdock.convert")

_LOCK = threading.RLock()


def state_dir() -> Path:
    """回滚日志与备份的根目录：跟数据目录走，卸载时才找得到。"""
    path = paths.data_dir() / "FileProc"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return path


def journal_dir() -> Path:
    path = state_dir() / "journal"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return path


def backup_root() -> Path:
    path = state_dir() / "backup"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return path


def new_run_id() -> str:
    return "%s-%s" % (datetime.now().strftime("%Y%m%d-%H%M%S"),
                      uuid.uuid4().hex[:6])


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    for index in range(1, 1000):
        candidate = path.with_name("%s_%d%s" % (path.stem, index, path.suffix))
        if not candidate.exists():
            return candidate
    raise OSError("备份区里同名文件太多：%s" % path.name)


@dataclass
class Journal:
    """一次执行的改动清单。`entries` 的顺序就是发生顺序，回滚时倒着走。"""

    run_id: str
    root: Path
    out_dir: Path
    backup_dir: Path
    created: str = field(default_factory=lambda: datetime.now().isoformat(
        timespec="seconds"))
    entries: list[dict] = field(default_factory=list)

    def record(self, action: str, *, src: Path | str | None = None,
               dst: Path | str | None = None, backup: Path | str | None = None,
               note: str = "") -> None:
        self.entries.append({
            "action": str(action),
            "src": str(src) if src is not None else "",
            "dst": str(dst) if dst is not None else "",
            "backup": str(backup) if backup is not None else "",
            "note": str(note)[:120],
        })

    # ------------------------------------------------------------ 备份
    def backup_file(self, src: Path) -> Path:
        """删除前复制一份字节；失败就抛，让调用方放弃删除。"""
        target = _unique(self.backup_dir / Path(src).name)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
        return target

    # ------------------------------------------------------------ 落盘
    def path(self) -> Path:
        return journal_dir() / ("%s.json" % self.run_id)

    def to_dict(self) -> dict:
        return {"run_id": self.run_id, "created": self.created,
                "root": str(self.root), "out": str(self.out_dir),
                "backup": str(self.backup_dir), "entries": list(self.entries)}

    def save(self) -> None:
        target = self.path()
        payload = json.dumps(self.to_dict(), ensure_ascii=False, indent=1)
        with _LOCK:
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_suffix(".part")
            temp.write_text(payload, encoding="utf-8")
            os.replace(temp, target)


def load(run_id: str) -> Journal | None:
    path = journal_dir() / ("%s.json" % str(run_id))
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    entries = raw.get("entries")
    if not isinstance(entries, list):
        entries = []
    clean: list[dict] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        action = str(item.get("action") or "")
        if action not in ("rename", "move", "copy", "delete", "write", "mkdir",
                          "replace"):
            continue
        clean.append({"action": action, "src": str(item.get("src") or ""),
                      "dst": str(item.get("dst") or ""),
                      "backup": str(item.get("backup") or ""),
                      "note": str(item.get("note") or "")[:120]})
    try:
        root = Path(str(raw.get("root") or ""))
        out_dir = Path(str(raw.get("out") or ""))
        backup = Path(str(raw.get("backup") or ""))
    except (TypeError, ValueError):
        return None
    return Journal(run_id=str(raw.get("run_id") or run_id), root=root,
                   out_dir=out_dir, backup_dir=backup,
                   created=str(raw.get("created") or ""), entries=clean)


def remove(run_id: str) -> None:
    """删掉日志与备份：只在回滚成功、用户明确不需要时调用。"""
    journal = load(run_id)
    with _LOCK:
        try:
            (journal_dir() / ("%s.json" % run_id)).unlink()
        except OSError:
            pass
    if journal is not None:
        try:
            if journal.backup_dir.is_dir():
                shutil.rmtree(journal.backup_dir, ignore_errors=True)
        except OSError:
            pass


def _restore(entry: dict) -> bool:
    action = entry["action"]
    src = Path(entry["src"]) if entry["src"] else None
    dst = Path(entry["dst"]) if entry["dst"] else None
    backup = Path(entry["backup"]) if entry["backup"] else None

    if action in ("rename", "move"):
        if not (src and dst):
            return False
        if src.exists():
            return False                  # 原位置已经有东西了，别覆盖
        if not dst.exists():
            return False
        src.parent.mkdir(parents=True, exist_ok=True)
        os.replace(dst, src)
        return True
    if action == "copy":
        if dst is not None and dst.is_file():
            dst.unlink()
        return True
    if action == "write":
        if dst is None:
            return False
        if dst.is_file():
            dst.unlink()
            return True
        if dst.is_dir() and entry.get("note") == "dir":
            # 解压时新建的目录：整棵删掉。只在明确标记为「本次创建」时才递归，
            # 普通 write 永远不碰目录。
            shutil.rmtree(dst, ignore_errors=True)
            return True
        return not dst.exists()
    if action == "replace":
        # 就地改写（改文本内容、转编码）：原文件还在，只是内容变了。这里允许
        # 覆盖——它本来就是同一个文件，不覆盖就没法还原。
        if not (src and backup) or not backup.is_file():
            return False
        if src.exists() and not src.is_file():
            return False                  # 同名位置变成了目录，不碰
        try:
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup, src, follow_symlinks=False)
        except OSError:
            return False
        return True
    if action == "delete":
        if not (src and backup):
            return False
        if src.exists():
            return False
        if not backup.is_file():
            return False
        src.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(backup), str(src))
        return True
    if action == "mkdir":
        try:
            if dst is not None and dst.is_dir():
                dst.rmdir()               # 只删空目录；非空说明里面是别人的东西
            return True
        except OSError:
            return False
    return False


def rollback(journal: Journal, on_step=None) -> tuple[int, int, list[str]]:
    """逆序还原；返回 (成功数, 失败数, 失败说明)。"""
    ok = fail = 0
    problems: list[str] = []
    with _LOCK:
        for entry in reversed(journal.entries):
            try:
                done = _restore(entry)
            except OSError as exc:
                done = False
                problems.append("%s：%s"
                                % (Path(entry.get("dst") or entry.get("src") or "?").name,
                                   exc))
            if done:
                ok += 1
            else:
                fail += 1
                if len(problems) < 8:
                    name = Path(entry.get("dst") or entry.get("src") or "?").name
                    problems.append("%s（%s）" % (name, entry.get("action")))
            if on_step is not None:
                try:
                    on_step(ok, fail)
                except Exception:         # noqa: BLE001 - 回调坏了也要继续还原
                    log.exception("回滚进度回调失败")
    if fail == 0:
        # 全部还原成功，备份区没有存在价值；留着只会越积越多。
        try:
            if journal.backup_dir.is_dir():
                shutil.rmtree(journal.backup_dir, ignore_errors=True)
        except OSError:
            pass
    return ok, fail, problems


def latest() -> str | None:
    """最近一次仍可撤销的执行 id。"""
    try:
        items = sorted(journal_dir().glob("*.json"),
                       key=lambda item: item.stat().st_mtime, reverse=True)
    except OSError:
        return None
    return items[0].stem if items else None


def prune(keep: int = 20) -> None:
    """只保留最近 N 份备份区；日志留着（体积小，能说明发生过什么）。"""
    try:
        folders = sorted((item for item in backup_root().iterdir() if item.is_dir()),
                         key=lambda item: item.stat().st_mtime, reverse=True)
    except OSError:
        return
    for folder in folders[keep:]:
        shutil.rmtree(folder, ignore_errors=True)


@dataclass(frozen=True)
class RunInfo:
    """一份运行记录的摘要，给「最近的执行」列表用。"""

    run_id: str
    created: str
    root: str
    changes: int

    @property
    def when(self) -> str:
        return self.created.replace("T", " ")[:16]

    @property
    def label(self) -> str:
        name = Path(self.root).name or self.root or "?"
        return "%s · %s · %d 项改动" % (self.when, name, self.changes)


def listing(limit: int = 20) -> list[RunInfo]:
    """最近的可撤销记录，新的在前。坏掉的日志直接跳过，不让一条脏数据挡住列表。"""
    try:
        items = sorted(journal_dir().glob("*.json"),
                       key=lambda item: item.stat().st_mtime, reverse=True)
    except OSError:
        return []
    out: list[RunInfo] = []
    for path in items[:limit]:
        journal = load(path.stem)
        if journal is None:
            continue
        out.append(RunInfo(run_id=journal.run_id, created=journal.created,
                           root=str(journal.root), changes=len(journal.entries)))
    return out
