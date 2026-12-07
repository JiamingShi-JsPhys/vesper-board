"""从「一个文件夹」出发：递归扫描、分类、按大小/时间/通配符筛选。

旧版转换页只能一个个添加文件，用户想处理「这学期的课件」得点几十次对话框。
这里补上 FileProcessor 的入口：给一个目录，先看清里面有什么，再决定要不要
动、动哪些。

扫描本身是只读的：只 `stat`，不打开文件内容，也不跟随目录链接——否则一个
指向 `C:\\` 的 junction 就能把整块盘扫进来。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .model import human_size

# 这些目录几乎不可能装着用户想处理的文件，扫进来只会拖慢界面。
DEFAULT_SKIP_DIRS = frozenset({
    ".git", ".svn", ".hg", "__pycache__", "node_modules", ".venv", "venv",
    "$RECYCLE.BIN", "System Volume Information",
})

CATEGORIES: dict[str, tuple[str, ...]] = {
    "图片": ("jpg", "jpeg", "png", "bmp", "gif", "tiff", "tif", "webp", "heic", "svg"),
    "视频": ("mp4", "mov", "avi", "mkv", "flv", "wmv", "webm"),
    "音频": ("mp3", "wav", "flac", "aac", "m4a", "ogg", "wma"),
    "文档": ("docx", "doc", "pptx", "ppt", "xlsx", "xls", "odt", "pdf", "epub"),
    "代码": ("py", "js", "ts", "java", "c", "cpp", "h", "cs", "go", "rs", "rb",
             "php", "sh", "css", "html"),
    "文本": ("txt", "md", "markdown", "csv", "tsv", "json", "xml", "yaml", "yml",
             "log", "ini", "conf"),
    "压缩包": ("zip", "rar", "7z", "tar", "gz", "bz2", "xz"),
}
_EXT_TO_CATEGORY = {ext: name for name, exts in CATEGORIES.items() for ext in exts}


class ScanError(ValueError):
    """目录不可用；消息可以直接展示给用户。"""


@dataclass(frozen=True)
class FileRecord:
    path: Path
    size: int
    mtime: float
    category: str

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def ext(self) -> str:
        return self.path.suffix.lower().lstrip(".")

    @property
    def size_str(self) -> str:
        return human_size(self.size)

    @property
    def mtime_str(self) -> str:
        return datetime.fromtimestamp(self.mtime).strftime("%Y-%m-%d %H:%M")


def categorize(ext: str) -> str:
    return _EXT_TO_CATEGORY.get(ext.lower().lstrip("."), "其他")


def _is_hidden(name: str) -> bool:
    return name.startswith(".") or name.startswith("~$")


def scan(
    root: Path | str,
    *,
    recursive: bool = True,
    include_hidden: bool = False,
    skip_dirs: frozenset[str] = DEFAULT_SKIP_DIRS,
    min_size: int = 0,
    max_size: int | None = None,
    mtime_from: datetime | None = None,
    mtime_to: datetime | None = None,
    category: str = "",
    pattern: str = "",
    cancel=None,
    limit: int = 20000,
) -> list[FileRecord]:
    """扫描目录；任何一个参数不合格就抛 `ScanError`，不返回半份结果。

    `pattern` 支持 `*` 通配（大小写不敏感），其余字符按字面量匹配——把用户
    输入当正则跑，一个 `(` 就能让整次扫描失败。
    """
    base = Path(root).expanduser()
    try:
        base = base.resolve()
    except OSError as exc:
        raise ScanError("这个目录打不开：%s" % exc) from exc
    if not base.is_dir():
        raise ScanError("不是文件夹：%s" % base)

    match = None
    if pattern.strip():
        match = re.compile(re.escape(pattern.strip()).replace(r"\*", ".*"), re.I)
    low = int(min_size or 0)
    high = int(max_size) if max_size is not None else None
    start = mtime_from.timestamp() if mtime_from else None
    end = mtime_to.timestamp() if mtime_to else None
    wanted = (category or "").strip()

    records: list[FileRecord] = []
    stack = [base]
    while stack:
        if cancel is not None and cancel.is_set():
            break
        folder = stack.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue                      # 没权限的子目录跳过，不让整次扫描失败
        for entry in entries:
            if len(records) >= limit:
                return records
            name = entry.name
            if not include_hidden and _is_hidden(name):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    if recursive and name not in skip_dirs:
                        stack.append(Path(entry.path))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                stat = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.st_size < low:
                continue
            if high is not None and stat.st_size > high:
                continue
            if start is not None and stat.st_mtime < start:
                continue
            if end is not None and stat.st_mtime > end:
                continue
            if match is not None and not match.search(name):
                continue
            ext = Path(name).suffix.lower().lstrip(".")
            kind = categorize(ext)
            if wanted and wanted not in ("全部", "其他") and kind != wanted:
                continue
            if wanted == "其他" and kind != "其他":
                continue
            records.append(FileRecord(path=Path(entry.path), size=stat.st_size,
                                      mtime=stat.st_mtime, category=kind))
    records.sort(key=lambda item: (str(item.path.parent).lower(), item.name.lower()))
    return records


def summarize(records: list[FileRecord]) -> dict:
    by_category: dict[str, int] = {}
    total = 0
    for record in records:
        by_category[record.category] = by_category.get(record.category, 0) + 1
        total += record.size
    return {"count": len(records), "size": total, "size_str": human_size(total),
            "by_category": by_category}


def common_root(files: list[Path]) -> Path | None:
    """这些文件的共同父目录；跨盘时返回 None，空列表也返回 None。

    移动类步骤要一个「往哪儿归档」的基准。把基准算成 `C:\\` 是最糟的结果：
    `按类型整理` 会把文件搬到盘根目录；退而求其次拿「第一个文件的目录」也不
    安全——另一块盘上的文件会被整体搬到第一块盘去。所以跨盘一律返回 None，
    调用方改用输出目录，让所有目标都落在用户指定的位置里。
    """
    parents = [Path(item).resolve().parent for item in files if str(item)]
    if not parents:
        return None
    try:
        return Path(os.path.commonpath([str(item) for item in parents]))
    except ValueError:                    # Windows 上跨盘符
        return None
