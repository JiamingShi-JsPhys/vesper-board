"""把一串步骤跑在一批文件上——预览和执行走的是同一个 `_walk()`。

这是整个移植里最要紧的一条：预览与执行**不能是两套代码**。两套实现迟早会分叉，
用户看到「会重命名 12 个」，按下执行却动了 13 个，信任一次就没了。所以这里只有
一个遍历器，靠 `ctx.dry_run` 让每个操作自己决定「只算路径」还是「真动手」。

路径在步骤之间是**流动**的：`rename` / `move` 之后后一步拿到的是新路径，转换、
图片、文档、文本、音频步骤产生的新文件同样接替原文件继续往下走。两个例外：
`copy` 之后继续用原文件（复制是留副本，不是换主体），`delete` 之后文件退出流水线。
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import (ops_audio, ops_doc, ops_format, ops_general, ops_image, ops_text,
               ops_tex, scan)
from .errors import Cancelled, FileProcError
from .model import STEP_LABELS, WRITE_STEPS, Step, human_size
from .ops_general import Context, OpResult, _fail, _skip
from .rollback import Journal, backup_root, new_run_id, prune

log = logging.getLogger("wsdock.convert")

# 预览最多算这么多条。超过之后「再看下去」对用户没有价值，只会让对话框卡住。
PREVIEW_LIMIT = 400
# 判重时超过这个大小就不整篇哈希了：读一个 4 GB 的文件只为了比重复，代价太高。
MAX_HASH_BYTES = 256 * 1024 * 1024
# 这些步骤作用于「整批文件」，不是逐个文件。
GROUP_STEPS = frozenset({"zip", "tar", "dedup"})
# 原地改写也算写操作。
_INPLACE_STEPS = frozenset({"text_replace", "text_normalize", "text_encoding"})

_STATUS_LABELS = {"success": "成功", "failed": "失败", "skipped": "跳过"}
# 报告的表头：给人看的（CSV 首行）走 `translate`，随界面语言变；
# 给机器看的（JSON 的键）用 `REPORT_FIELDS` 里的固定英文，不随语言变。
REPORT_HEADERS = ("序号", "来源", "动作", "结果", "说明", "产出")
REPORT_FIELDS = ("index", "source", "action", "status", "detail", "output")


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# 结果对象
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Progress:
    """进度回调的载荷。界面只需要这几个数，别把 Context 漏出去。"""

    step_index: int
    step_count: int
    done: int
    total: int
    result: OpResult

    @property
    def label(self) -> str:
        return STEP_LABELS.get(self.result.action, self.result.action)

    @property
    def fraction(self) -> float:
        if not self.step_count:
            return 0.0
        base = self.step_index / self.step_count
        inner = (self.done / self.total) if self.total else 0.0
        return min(1.0, base + inner / self.step_count)


@dataclass
class RunResult:
    run_id: str
    root: Path
    out_dir: Path
    results: list[OpResult] = field(default_factory=list)
    cancelled: bool = False
    error: str = ""
    started: str = ""
    finished: str = ""

    def count(self, status: str) -> int:
        return sum(1 for item in self.results if item.status == status)

    @property
    def changed(self) -> int:
        return self.count("success")

    @property
    def failed(self) -> int:
        return self.count("failed")

    @property
    def skipped(self) -> int:
        return self.count("skipped")

    def summary(self) -> str:
        bits = ["成功 %d" % self.changed]
        if self.failed:
            bits.append("失败 %d" % self.failed)
        if self.skipped:
            bits.append("跳过 %d" % self.skipped)
        if self.cancelled:
            bits.append("已取消")
        return "，".join(bits)


# ---------------------------------------------------------------------------
# 写操作识别
# ---------------------------------------------------------------------------
def writes_of(steps: list[Step]) -> list[Step]:
    """执行前需要逐条列给用户确认的步骤。"""
    out: list[Step] = []
    for step in steps:
        if step.type in WRITE_STEPS:
            out.append(step)
        elif step.type in _INPLACE_STEPS and step.params.get("in_place"):
            out.append(step)
    return out


def needs_confirm(steps: list[Step]) -> bool:
    return bool(writes_of(steps))


# ---------------------------------------------------------------------------
# 分发
# ---------------------------------------------------------------------------
def _bucket(ctx: Context, step: Step, src: Path, total: int = 0) -> Path:
    raw = str(step.params.get("dest") or "").strip()
    if raw:
        return Path(raw).expanduser()
    # 只处理一个文件时，再按扩展名/年月套一层子目录只是多一层壳：直接放进
    # 「输出到」。批量归档才需要分组，一个文件分到哪组都是它自己。
    if total == 1:
        return ctx.out_dir
    strategy = str(step.params.get("strategy") or "ext")
    # 没写目标目录时，落点就是「输出到」：页面上的那个设置得说了算，否则
    # 「移动到 / 复制到」会悄悄在源文件旁边造目录，用户根本不知道东西去哪了。
    return ops_general.classify(ctx.out_dir, src, strategy)


def _run_one(ctx: Context, step: Step, src: Path, index: int, total: int) -> OpResult:
    kind = step.type
    if kind == "rename":
        return ops_general.rename(ctx, src, step.params, index, total, step.id)
    if kind == "move":
        return ops_general.move_or_copy(ctx, src, _bucket(ctx, step, src, total),
                                        copy=False, step_id=step.id)
    if kind == "copy":
        return ops_general.move_or_copy(ctx, src, _bucket(ctx, step, src, total),
                                        copy=True, step_id=step.id)
    if kind == "delete":
        return ops_general.delete(ctx, src, step.id)
    if kind == "extract":
        return ops_general.extract(ctx, src, step.id)
    if kind == "image":
        return ops_image.process(ctx, src, step.params, step.id)
    if kind == "convert":
        return ops_format.convert(ctx, src, step.params, step.id)
    if kind == "doc_to_text":
        return ops_doc.to_text(ctx, src, step.params, step.id)
    if kind == "doc_to_md":
        return ops_doc.to_md(ctx, src, step.params, step.id)
    if kind == "text_replace":
        return ops_text.replace(ctx, src, step.params, step.id)
    if kind == "text_normalize":
        return ops_text.normalize(ctx, src, step.params, step.id)
    if kind == "text_encoding":
        return ops_text.convert_encoding(ctx, src, step.params, step.id)
    if kind == "audio_convert":
        return ops_audio.convert(ctx, src, step.params, step.id)
    if kind == "audio_normalize":
        return ops_audio.normalize(ctx, src, step.params, step.id)
    if kind == "tex":
        return ops_tex.compile(ctx, src, step.params, step.id)
    # `model.Step` 已经在构造时挡掉未知类型，走到这里是有人手改了内存里的对象。
    return _skip(src, kind, "不认识的步骤类型", step.id)


def _selected(ctx: Context, step: Step, files: list[Path]) -> list[Path]:
    """按步骤自己的 filter 挑出这一步要处理的文件。"""
    if step.filter.empty():
        return list(files)
    out: list[Path] = []
    for path in files:
        try:
            stat = path.stat()
        except OSError:
            # 预览时前面步骤的产物还没落盘，量不出大小。这里保留它而不是丢掉：
            # 少报一个「会处理」比漏报更安全——用户看到的是可能被动的文件。
            if ctx.dry_run:
                out.append(path)
            continue
        if step.filter.matches(path.name, path.suffix.lower().lstrip("."),
                               stat.st_size):
            out.append(path)
    return out


def _fingerprint(path: Path) -> tuple:
    """判重用的指纹：小文件比内容，大文件退化成「大小 + 文件名」。"""
    stat = path.stat()
    if stat.st_size > MAX_HASH_BYTES:
        return ("name", stat.st_size, path.name.lower())
    digest = hashlib.blake2b(digest_size=16)
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return ("hash", stat.st_size, digest.hexdigest())


def _dedup(ctx: Context, step: Step, files: list[Path]) -> list[OpResult]:
    groups: dict[tuple, list[Path]] = {}
    results: list[OpResult] = []
    for path in files:
        ctx.tick()
        try:
            key = _fingerprint(path)
        except OSError as exc:
            results.append(_fail(path, "dedup", "读不了：%s" % exc, step.id))
            continue
        groups.setdefault(key, []).append(path)

    removed = 0
    for group in groups.values():
        if len(group) < 2:
            continue
        # 留路径最短的那一份：归档目录里的副本通常比原位置更深。
        group.sort(key=lambda item: (len(item.parts), str(item).lower()))
        for extra in group[1:]:
            results.append(ops_general.delete(ctx, extra, step.id))
            removed += 1
    if not removed and not results:
        base = files[0] if files else Path(".")
        results.append(_skip(base, "dedup", "没有发现重复文件", step.id))
    return results


# ---------------------------------------------------------------------------
# 遍历
# ---------------------------------------------------------------------------
def _notify(callback: Callable[[Progress], Any] | None, index: int, count: int,
            done: int, total: int, result: OpResult) -> None:
    if callback is None:
        return
    try:
        callback(Progress(index, count, done, total, result))
    except Exception:                     # noqa: BLE001 - 界面回调坏了不能影响执行
        log.exception("进度回调失败")


def _walk(ctx: Context, files: list[Path], steps: list[Step],
          on_progress: Callable[[Progress], Any] | None = None,
          limit: int = 0) -> list[OpResult]:
    current = [Path(item) for item in files]
    results: list[OpResult] = []
    step_count = len(steps)
    stopped = False

    for index, step in enumerate(steps):
        if not current or stopped:
            break
        ctx.tick()

        if step.type in GROUP_STEPS:
            chosen = _selected(ctx, step, current)
            if step.type == "dedup":
                batch = _dedup(ctx, step, chosen)
            elif not chosen:
                batch = [_skip(current[0], step.type, "没有文件满足这一步的条件",
                               step.id)]
            else:
                maker = (ops_general.make_zip if step.type == "zip"
                         else ops_general.make_tar)
                batch = [maker(ctx, chosen, step, step.id)]
            results.extend(batch)
            if batch:
                _notify(on_progress, index, step_count, len(batch), len(batch),
                        batch[-1])
            if limit and len(results) >= limit:
                stopped = True
            continue

        # 步骤级过滤对**所有**步骤都生效，不只是打包类。之前只有 `GROUP_STEPS`
        # 分支调了 `_selected()`，于是给「重命名」设的扩展名条件被静默忽略——
        # 用户按了过滤、界面上也显示了条件，实际一个文件都没筛。
        chosen = _selected(ctx, step, current)
        if not chosen:
            continue                       # 这一步没有文件命中，原样交给下一步
        wanted = set(chosen)
        total = len(chosen)
        survivors: list[Path] = []
        position = 0
        for path in current:
            if path not in wanted:
                # 没被这一步选中：不处理、也不进报告（报告只记动作），原样往下传。
                survivors.append(path)
                continue
            position += 1
            ctx.tick()
            result = _run_one(ctx, step, path, position, total)
            results.append(result)
            _notify(on_progress, index, step_count, position, total, result)

            if step.type == "delete" and result.status == "success":
                continue                       # 删掉了，退出流水线
            if (step.type != "copy" and result.status == "success"
                    and result.output is not None):
                survivors.append(result.output)  # 新路径接替原文件
            else:
                survivors.append(path)
            if limit and len(results) >= limit:
                stopped = True
                break
        current = survivors

    return results


# ---------------------------------------------------------------------------
# 预览 / 执行
# ---------------------------------------------------------------------------
def preview(files, steps: list[Step], *, root=None, out_dir=None,
            limit: int = PREVIEW_LIMIT) -> list[OpResult]:
    """只算会做什么，不碰磁盘。返回逐条计划，交给确认框展示。"""
    items = [Path(item) for item in files]
    if not items or not steps:
        return []
    base = Path(root) if root else scan.common_root(items)
    out = Path(out_dir) if out_dir else (base or items[0].parent)
    if base is None:
        # 跨盘时 `common_root()` 给 None。这里必须和 `execute()` 一样退回输出
        # 目录：否则预览把目标算在「首个文件旁边」、执行算在输出目录，两边
        # 显示的目标路径不一样，正是预览与执行分叉的老毛病。
        base = out
    root_dir = base
    journal = Journal(run_id="preview", root=root_dir, out_dir=out,
                      backup_dir=backup_root() / "preview")
    ctx = Context(root=root_dir, out_dir=out, journal=journal, dry_run=True)
    try:
        return _walk(ctx, items, steps, None, limit)
    except Cancelled:
        return []


def execute(files, steps: list[Step], *, root=None, out_dir,
            cancel=None, on_progress: Callable[[Progress], Any] | None = None,
            dry_run: bool = False) -> RunResult:
    """真跑。写进 journal，失败可 `rollback` 还原。"""
    items = [Path(item) for item in files]
    if not items:
        raise FileProcError("没有选中任何文件")
    if not steps:
        raise FileProcError("没有可执行的步骤")

    out = Path(out_dir)
    base = Path(root) if root else scan.common_root(items)
    if base is None:
        # 跨盘时 `commonpath` 会退到盘根甚至 `C:\`；那种「根目录」绝不能拿来
        # 当整理基准，改用输出目录，让所有目标都落在用户指定的位置里。
        base = out
    run_id = new_run_id()
    journal = Journal(run_id=run_id, root=base, out_dir=out,
                      backup_dir=backup_root() / run_id)
    ctx = Context(root=base, out_dir=out, journal=journal, dry_run=dry_run,
                  cancel=cancel)
    run = RunResult(run_id=run_id, root=base, out_dir=out, started=now())
    if dry_run:
        run.results = _walk(ctx, items, steps, on_progress)
        run.finished = now()
        return run
    try:
        run.results = _walk(ctx, items, steps, on_progress)
    except Cancelled:
        run.cancelled = True
    except FileProcError as exc:
        run.error = str(exc)
    except OSError as exc:
        run.error = "执行中断：%s" % exc
    finally:
        run.finished = now()
        try:
            journal.save()
        except OSError:
            log.exception("回滚日志写入失败：%s", run_id)
        prune()
    return run


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------
def report_rows(results: list[OpResult], translate=None) -> list[list[str]]:
    """一行一条动作。`translate` 由界面层传进来（英文模式下翻成英文）。"""
    say = translate or (lambda text: text)
    rows: list[list[str]] = []
    for index, item in enumerate(results, 1):
        rows.append([str(index), str(item.source),
                     say(STEP_LABELS.get(item.action, item.action)),
                     say(_STATUS_LABELS.get(item.status, item.status)),
                     say(item.detail or ""),
                     str(item.output or "")])
    return rows


def export(results: list[OpResult], path, *, meta: dict | None = None,
           translate=None) -> Path:
    """按扩展名决定格式：`.csv` 带 BOM（Excel 双击不乱码），其余写 JSON。

    `translate` 只影响给人看的文字（CSV 表头、动作名、状态、说明）；JSON 的
    字段名固定用 `REPORT_FIELDS`，一份报告不该因为界面语言不同就换一套键。
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    say = translate or (lambda text: text)
    if target.suffix.lower() == ".csv":
        with target.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow([say(head) for head in REPORT_HEADERS])
            writer.writerows(report_rows(results, translate))
        return target
    payload = {"format": "vesper-fileproc-report", "version": 1,
               "created": now(), "meta": dict(meta or {}),
               "rows": [dict(zip(REPORT_FIELDS, row))
                        for row in report_rows(results, translate)]}
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                      encoding="utf-8")
    return target


def stats(results: list[OpResult]) -> dict[str, Any]:
    """一句话的成果摘要，界面顶部与报告页眉都用它。"""
    produced = [item for item in results if item.output is not None]
    total = 0
    for item in produced:
        try:
            size = Path(item.output).stat().st_size
        except OSError:
            continue
        total += size if Path(item.output).is_file() else 0
    return {"rows": len(results),
            "success": sum(1 for item in results if item.status == "success"),
            "failed": sum(1 for item in results if item.status == "failed"),
            "skipped": sum(1 for item in results if item.status == "skipped"),
            "outputs": len(produced),
            "bytes": total,
            "size": human_size(total)}
