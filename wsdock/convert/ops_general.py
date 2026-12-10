"""通用文件操作：重命名、移动/复制、删除（带备份）、打包、解压。

这些函数都只处理**一个文件**（打包/解压除外），批量循环交给 `executor`。
这样每一步都能单独测，也能在预览模式（`dry_run=True`）下走同一条代码路径——
预览和行为用两套实现是「预览说 A、执行做 B」的根源。

删除是唯一不可逆的动作，所以它比别的操作多两条硬规则：

* 备份失败就不删（宁可这次失败，也不留一个恢复不了的空缺）；
* 只删普通文件。目录、链接一律拒绝——`shutil.rmtree` 在用户目录里是洪水。
"""

from __future__ import annotations

import functools
import os
import re
import shutil
import tarfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .errors import Cancelled, FileProcError
from .model import Step, human_size
from .rollback import Journal

# 解压的上限：一个压缩包不该在用户没同意的情况下膨胀成一块盘。
MAX_EXTRACT_FILES = 20000
MAX_EXTRACT_BYTES = 4 * 1024 * 1024 * 1024

_INVALID_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


@dataclass(frozen=True)
class OpResult:
    """一个文件走完一步的结果；报告、界面状态都直接用它。"""

    source: Path
    action: str
    status: str                       # success / failed / skipped
    detail: str = ""
    output: Path | None = None
    step_id: str = ""

    def to_row(self) -> dict:
        return {"source": str(self.source), "action": self.action,
                "status": self.status, "detail": self.detail,
                "output": str(self.output) if self.output else ""}


@dataclass
class Context:
    """一次执行/预览共享的上下文。"""

    root: Path
    out_dir: Path
    journal: Journal
    dry_run: bool = False
    cancel: Any = None
    _claimed: set[str] = field(default_factory=set)

    # ------------------------------------------------------------ 小工具
    def tick(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            raise Cancelled("已取消")

    def exists(self, path: Path) -> bool:
        """这一步该不该处理这个路径。

        预览时前一步的产物并没有真的落盘（`rename` 只算了新名字），如果这里
        老老实实查磁盘，第二步就会把第一步的输出全部判成「不存在」而跳过——
        预览于是少报一半动作，正好是「预览说 A、执行做 B」那种偏差。
        """
        return True if self.dry_run else Path(path).is_file()

    def unique(self, path: Path) -> Path:
        """同一次运行里不重名：既看磁盘，也看本次已经占用的名字。"""
        candidate = Path(path)
        key = os.path.normcase(str(candidate))
        index = 0
        while candidate.exists() or key in self._claimed:
            index += 1
            if index > 999:
                raise FileProcError("同名文件太多：%s" % candidate.name)
            candidate = path.with_name("%s (%d)%s"
                                       % (path.stem, index, path.suffix))
            key = os.path.normcase(str(candidate))
        self._claimed.add(key)
        return candidate

    def under(self, path: Path, base: Path) -> bool:
        try:
            child = os.path.normcase(str(Path(path).resolve()))
            root = os.path.normcase(str(Path(base).resolve()))
        except OSError:
            return False
        return child == root or child.startswith(root + os.sep)


def _ok(src: Path, action: str, detail: str = "", output: Path | None = None,
        step_id: str = "") -> OpResult:
    return OpResult(src, action, "success", detail, output, step_id)


def _skip(src: Path, action: str, detail: str, step_id: str = "") -> OpResult:
    return OpResult(src, action, "skipped", detail, None, step_id)


def _fail(src: Path, action: str, detail: str, step_id: str = "") -> OpResult:
    return OpResult(src, action, "failed", detail, None, step_id)


def sanitize(name: str, fallback: str = "unnamed") -> str:
    """去掉 Windows 不接受的文件名字符；保留中文与空格。"""
    text = _INVALID_CHARS.sub("_", str(name)).strip().rstrip(" .")
    return (text or fallback)[:200]


@functools.lru_cache(maxsize=64)
def _compile(pattern: str) -> re.Pattern[str]:
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise FileProcError("正则表达式非法：%s" % exc) from exc


def expand(template: str, *, index: int, total: int, name: str,
           ext: str) -> str:
    """展开 `{seq}` / `{date}` / `{time}` / `{total}` / `{name}` / `{ext}`。"""
    if not template:
        return ""
    try:
        return (template
                .replace("{seq}", str(index))
                .replace("{date}", datetime.now().strftime("%Y%m%d"))
                .replace("{time}", datetime.now().strftime("%H%M%S"))
                .replace("{total}", str(total))
                .replace("{name}", name)
                .replace("{ext}", ext))
    except (TypeError, ValueError) as exc:
        raise FileProcError("命名模板不合法：%s" % exc) from exc


# ---------------------------------------------------------------------------
# 重命名
# ---------------------------------------------------------------------------
_CASE = {"lower": str.lower, "upper": str.upper, "title": str.title}


def new_name(src: Path, params: dict, index: int, total: int) -> str:
    """按参数算出新文件名（含扩展名）；不碰磁盘。

    `name` 优先：填了它就是整名替换（写 `{name}` 则保留原名再接东西）；
    留空才退回「前缀 + 原名 + 后缀」那一套。两种写法都认同一批占位符。
    """
    ext = src.suffix if src.suffix else ""
    stem = src.stem
    case = str(params.get("case") or "none")
    if case in _CASE:
        stem = _CASE[case](stem)

    pattern = str(params.get("regex") or "").strip()
    if pattern:
        stem = _compile(pattern).sub(str(params.get("regex_result") or ""), stem)

    template = str(params.get("name") or "").strip()
    if template:
        stem = expand(template, index=index, total=total, name=stem, ext=ext)
        # 名字里自己带了扩展名，就别再拼一遍 `.txt.txt`。
        if ext and stem.lower().endswith(ext.lower()):
            ext = ""
    else:
        prefix = expand(str(params.get("prefix") or ""), index=index,
                        total=total, name=stem, ext=ext)
        suffix = expand(str(params.get("suffix") or ""), index=index,
                        total=total, name=stem, ext=ext)
        stem = "%s%s%s" % (prefix, stem, suffix)

    if params.get("use_seq"):
        digits = max(1, min(9, int(params.get("seq_digits") or 3)))
        stem += "_%0*d" % (digits, index)
    return sanitize("%s%s" % (stem, ext), fallback=src.name)


def rename(ctx: Context, src: Path, params: dict, index: int, total: int,
           step_id: str = "") -> OpResult:
    if not ctx.exists(src):
        return _skip(src, "rename", "不是普通文件", step_id)
    target = src.with_name(new_name(src, params, index, total))
    if os.path.normcase(str(target)) == os.path.normcase(str(src)):
        return _skip(src, "rename", "名称未变", step_id)
    target = ctx.unique(target)
    if ctx.dry_run:
        return _ok(src, "rename", "→ %s" % target.name, target, step_id)
    try:
        src.rename(target)
    except OSError as exc:
        return _fail(src, "rename", str(exc), step_id)
    ctx.journal.record("rename", src=src, dst=target)
    return _ok(src, "rename", "→ %s" % target.name, target, step_id)


# ---------------------------------------------------------------------------
# 移动 / 复制
# ---------------------------------------------------------------------------
_SIZE_BUCKETS = ((0, "0-1MB"), (1 << 20, "1-10MB"),
                 (10 << 20, "10-100MB"), (100 << 20, "100MB+"))


def classify(root: Path, src: Path, strategy: str) -> Path:
    """按策略算目标子目录；只算路径，不创建。"""
    if strategy == "date":
        moment = datetime.fromtimestamp(src.stat().st_mtime)
        return root / moment.strftime("%Y") / moment.strftime("%m")
    if strategy == "ext":
        return root / (src.suffix.lstrip(".").upper() or "OTHER")
    if strategy == "size":
        size = src.stat().st_size
        label = _SIZE_BUCKETS[0][1]
        for threshold, name in _SIZE_BUCKETS:
            if size >= threshold:
                label = name
        return root / label
    return root


def move_or_copy(ctx: Context, src: Path, bucket: Path, *, copy: bool,
                 step_id: str = "") -> OpResult:
    action = "copy" if copy else "move"
    if not ctx.exists(src):
        return _skip(src, action, "不是普通文件", step_id)
    # 归档的目标必须落在本次给出的根目录或输出目录里：规则文件是可以被手改
    # 的，不能让一个 `../..` 把文件搬到盘外。
    if not (ctx.under(bucket, ctx.root) or ctx.under(bucket, ctx.out_dir)):
        return _fail(src, action, "目标目录不在允许范围内：%s" % bucket, step_id)
    # 已经在目标目录里：跳过。否则 `unique()` 会造出「a (1).txt」——同一条规则
    # 跑第二遍时把每个文件都改名，是用户最难理解的那种「副作用」。
    try:
        if bucket.resolve() == src.parent.resolve():
            return _skip(src, action, "已经在目标目录里", step_id)
    except OSError:
        pass
    target = ctx.unique(bucket / src.name)
    if ctx.dry_run:
        shown = target
        for base in (ctx.root, ctx.out_dir):
            try:
                shown = target.relative_to(base)
                break
            except ValueError:
                continue
        return _ok(src, action, "→ %s" % shown, target, step_id)
    try:
        bucket.mkdir(parents=True, exist_ok=True)
        if copy:
            shutil.copy2(src, target)
        else:
            shutil.move(str(src), str(target))
    except (OSError, shutil.Error) as exc:
        return _fail(src, action, str(exc), step_id)
    ctx.journal.record(action, src=src, dst=target)
    return _ok(src, action, "→ %s" % target.name, target, step_id)


# ---------------------------------------------------------------------------
# 删除
# ---------------------------------------------------------------------------
def delete(ctx: Context, src: Path, step_id: str = "") -> OpResult:
    if not ctx.exists(src):
        return _skip(src, "delete", "不是普通文件（目录不删）", step_id)
    if ctx.dry_run:
        return _ok(src, "delete", "将删除并备份", None, step_id)
    try:
        backup = ctx.journal.backup_file(src)
    except OSError as exc:
        # 备份失败就绝不能删：删掉之后没有任何后悔药。
        return _fail(src, "delete", "备份失败，已放弃删除：%s" % exc, step_id)
    try:
        src.unlink()
    except OSError as exc:
        return _fail(src, "delete", str(exc), step_id)
    ctx.journal.record("delete", src=src, backup=backup)
    return _ok(src, "delete", "已删除（可从备份恢复）", None, step_id)


# ---------------------------------------------------------------------------
# 打包 / 解压
# ---------------------------------------------------------------------------
def _archive_name(step: Step, arc_ext: str) -> str:
    raw = str((step.params or {}).get("name") or "bundle").strip() or "bundle"
    if not raw.lower().endswith(arc_ext):
        raw += arc_ext
    return sanitize(raw, fallback="bundle" + arc_ext)


def make_zip(ctx: Context, files: list[Path], step: Step,
             step_id: str = "") -> OpResult:
    dest = ctx.unique(ctx.out_dir / _archive_name(step, ".zip"))
    if ctx.dry_run:
        return _ok(dest, "zip", "将打包 %d 个文件 → %s"
                   % (len(files), dest.name), dest, step_id)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        count = 0
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as archive:
            for item in files:
                ctx.tick()
                if not item.is_file() or item == dest:
                    continue
                try:
                    if item.is_symlink():
                        continue
                    arcname = item.relative_to(ctx.root)
                except (ValueError, OSError):
                    arcname = Path(item.name)
                archive.write(item, arcname.as_posix())
                count += 1
    except (OSError, zipfile.BadZipFile) as exc:
        return _fail(dest, "zip", str(exc), step_id)
    ctx.journal.record("write", dst=dest, note="zip")
    return _ok(dest, "zip", "%d 个文件 → %s (%s)"
               % (count, dest.name, human_size(dest.stat().st_size)), dest, step_id)


def make_tar(ctx: Context, files: list[Path], step: Step,
             step_id: str = "") -> OpResult:
    dest = ctx.unique(ctx.out_dir / _archive_name(step, ".tar.gz"))
    if ctx.dry_run:
        return _ok(dest, "tar", "将打包 %d 个文件 → %s"
                   % (len(files), dest.name), dest, step_id)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        count = 0
        with tarfile.open(dest, "w:gz") as archive:
            for item in files:
                ctx.tick()
                if not item.is_file() or item == dest or item.is_symlink():
                    continue
                try:
                    arcname = item.relative_to(ctx.root)
                except (ValueError, OSError):
                    arcname = Path(item.name)
                archive.add(item, arcname.as_posix())
                count += 1
    except (OSError, tarfile.TarError) as exc:
        return _fail(dest, "tar", str(exc), step_id)
    ctx.journal.record("write", dst=dest, note="tar")
    return _ok(dest, "tar", "%d 个文件 → %s (%s)"
               % (count, dest.name, human_size(dest.stat().st_size)), dest, step_id)


def _member_parts(name: str) -> list[str]:
    """把压缩包里的成员名拆成安全的分段；越界就抛。"""
    text = str(name or "").replace("\\", "/")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        raise FileProcError("压缩包里有绝对路径：%s" % name)
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise FileProcError("压缩包里有越界路径：%s" % name)
    return parts


def _extract_zip(archive: Path, dest: Path, ctx: Context) -> int:
    count = 0
    total = 0
    with zipfile.ZipFile(archive) as bundle:
        infos = bundle.infolist()
        if len(infos) > MAX_EXTRACT_FILES:
            raise FileProcError("压缩包里的文件太多（%d 个），已中止" % len(infos))
        for info in infos:
            ctx.tick()
            parts = _member_parts(info.filename)
            if not parts:
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise FileProcError("压缩包里有符号链接：%s" % info.filename)
            target = dest.joinpath(*parts)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            total += int(info.file_size)
            if total > MAX_EXTRACT_BYTES:
                raise FileProcError("解压后体积超过 4 GB，已中止")
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(info) as source, open(target, "wb") as sink:
                shutil.copyfileobj(source, sink, 1024 * 1024)
            count += 1
    return count


def _extract_tar(archive: Path, dest: Path, ctx: Context) -> int:
    count = 0
    total = 0
    with tarfile.open(archive, "r:*") as bundle:
        members = bundle.getmembers()
        if len(members) > MAX_EXTRACT_FILES:
            raise FileProcError("压缩包里的文件太多（%d 个），已中止" % len(members))
        for member in members:
            ctx.tick()
            if member.issym() or member.islnk() or member.isdev():
                raise FileProcError("压缩包里有链接/设备文件：%s" % member.name)
            parts = _member_parts(member.name)
            if not parts:
                continue
            target = dest.joinpath(*parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            total += int(member.size)
            if total > MAX_EXTRACT_BYTES:
                raise FileProcError("解压后体积超过 4 GB，已中止")
            source = bundle.extractfile(member)
            if source is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with source, open(target, "wb") as sink:
                shutil.copyfileobj(source, sink, 1024 * 1024)
            count += 1
    return count


def extract(ctx: Context, archive: Path, step_id: str = "") -> OpResult:
    suffix = archive.suffix.lower()
    if suffix not in (".zip", ".tar", ".gz", ".bz2", ".xz"):
        return _skip(archive, "extract", "只支持 zip / tar.gz", step_id)
    dest = ctx.unique(ctx.out_dir / sanitize(archive.stem, "解压"))
    if ctx.dry_run:
        return _ok(archive, "extract", "→ %s/" % dest.name, dest, step_id)
    try:
        dest.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        return _fail(archive, "extract", str(exc), step_id)
    try:
        if suffix == ".zip":
            count = _extract_zip(archive, dest, ctx)
        else:
            count = _extract_tar(archive, dest, ctx)
    except Cancelled:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    except (FileProcError, OSError, zipfile.BadZipFile, tarfile.TarError) as exc:
        # 解到一半失败：把刚建的目录整个撤掉，别留一地半截文件。
        shutil.rmtree(dest, ignore_errors=True)
        return _fail(archive, "extract", str(exc), step_id)
    ctx.journal.record("write", dst=dest, note="dir")
    return _ok(archive, "extract", "%d 个文件 → %s/" % (count, dest.name),
               dest, step_id)
