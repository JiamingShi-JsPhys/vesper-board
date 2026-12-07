"""TeX 编译步骤：`.tex` → PDF，需要时再渲染成 PNG / JPG。

**TeX 不是沙箱**：xelatex 带 `--shell-escape` 能执行任意命令，宏语言本身也能
读写文件。这里照 `wsdock.hub.texbuild` 的做法加了 `-no-shell-escape`、把子进程
关进一次性工作目录，但这些都是减灾而不是隔离——没有任何机制能把 TeX 锁死。
所以只编译用户自己加进列表的文件：他亲手选中，就等于他信任这份源码。

编译内核直接复用 `texbuild._compile_one`（多遍编译、要不要重跑、日志截取、
PDF 魔数校验都在里面）。它是内部函数，签名被上游改动时这里的测试会先红。
"""

from __future__ import annotations

import shutil
import tempfile
import threading
from pathlib import Path

from ..hub import texbuild
from . import ops_format
from .errors import Cancelled
from .model import human_size
from .ops_general import Context, OpResult, _fail, _ok, _skip

TEX_TARGETS = frozenset({"pdf", "png", "jpg"})

# xelatex 只认入口文件旁边的相对路径，所以每次都在独立工作目录里编，
# 用户源码目录里不会留下 .aux / .log / .out 这些副产物。


def engine() -> str | None:
    """本机的 xelatex 路径；没有就返回 None（不抛异常，界面要拿它做提示）。"""
    return shutil.which("xelatex")


def is_tex(path: Path) -> bool:
    return Path(path).suffix.lower() == ".tex"


def _compile(ctx: Context, src: Path) -> Path:
    """编译到临时目录，返回 PDF 路径；调用方负责把产物拷走再清理。"""
    exe = engine()
    if not exe:
        raise texbuild.TexBuildError("本机没有 xelatex")
    work = Path(tempfile.mkdtemp(prefix="vesper-tex-"))
    entry = work / src.name
    try:
        shutil.copy2(src, entry)
        cache = work / "cache"
        cache.mkdir()
        event = ctx.cancel if ctx.cancel is not None else threading.Event()
        return texbuild._compile_one(exe, entry, cache, event, None)
    except texbuild.Cancelled as exc:
        shutil.rmtree(work, ignore_errors=True)
        raise Cancelled("已取消") from exc
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise


def compile(ctx: Context, src: Path, params: dict, step_id: str = "") -> OpResult:  # noqa: A001
    """步骤入口。`target` 只决定最终落盘格式，编译产物永远是 PDF。"""
    src = Path(src)
    if not ctx.exists(src):
        return _skip(src, "tex", "不是普通文件", step_id)
    if not is_tex(src):
        suffix = src.suffix.lstrip(".").upper() or "?"
        return _skip(src, "tex", "%s 不是 TeX 文档" % suffix, step_id)

    target = str(params.get("target") or "pdf").lower().strip()
    if target == "jpeg":
        target = "jpg"
    if target not in TEX_TARGETS:
        return _skip(src, "tex", "TeX 只能输出 PDF / PNG / JPG", step_id)

    if engine() is None:
        # 没装 TeX 不是错误，是环境缺件：说清楚怎么办，别把整批标成失败。
        return _skip(src, "tex", "本机没有 xelatex：装好 TeX Live 或 MacTeX 后再试",
                     step_id)

    pdf_name = texbuild.safe_pdf_name(src.stem)
    if ctx.dry_run:
        shown = pdf_name if target == "pdf" else "%s-001.%s" % (src.stem, target)
        return _ok(src, "tex", "→ %s" % shown, ctx.out_dir / shown, step_id)

    try:
        pdf = Path(_compile(ctx, src))
    except Cancelled:
        raise
    except texbuild.TexBuildError as exc:
        return _fail(src, "tex", str(exc), step_id)
    except OSError as exc:
        return _fail(src, "tex", str(exc), step_id)

    work = pdf.parent
    try:
        ctx.out_dir.mkdir(parents=True, exist_ok=True)
        if target == "pdf":
            dest = ctx.unique(ctx.out_dir / pdf_name)
            shutil.copy2(pdf, dest)
            ctx.journal.record("write", dst=dest, note="tex")
            return _ok(src, "tex", "→ %s（%s）"
                       % (dest.name, human_size(dest.stat().st_size)), dest, step_id)
        outputs = ops_format.render(pdf, target, ctx.out_dir)
        if not outputs:
            return _skip(src, "tex", "编译成功但没能渲染成图片", step_id)
        for item in outputs:
            ctx.journal.record("write", dst=item, note="tex")
        first = Path(outputs[0])
        return _ok(src, "tex", "%d 页 → %s%s"
                   % (len(outputs), first.name,
                      " 等" if len(outputs) > 1 else ""), first, step_id)
    except OSError as exc:
        return _fail(src, "tex", str(exc), step_id)
    finally:
        shutil.rmtree(work, ignore_errors=True)
