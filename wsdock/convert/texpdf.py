"""TeX → PDF / PNG / JPG：编译用户主动加入的 .tex，再按需渲染成图片。

**TeX 不是沙箱**（与 ``wsdock.hub.texbuild`` 同款警告）：xelatex 带
``--shell-escape`` 能执行任意命令，宏语言本身也能读写文件。这里虽然按
texbuild 的做法加了 ``-no-shell-escape``、把子进程限制在一次性工作目录里，
这些只是减灾，不是隔离——**没有任何机制能把 TeX 关死在笼子里**。只编译
用户主动加入的文件：用户亲手选中它，就等于信任它；来历不明的 .tex 不要碰。

分工：``compile_tex`` 把一个本地 .tex 编成 PDF（xelatex 只能在入口文件旁边
原地产出，所以复制进临时工作目录再编，用户的目录里不留 .aux/.log）；
``convert_tex`` 在它之上对接转换管线——target 是 pdf 就把产物落进输出目录，
是 png/jpg 就交给内置引擎逐页渲染。对 native 用**延迟 import**：主线稍后
把 TeX 接进引擎路由时，native/engine 若反过来引用本模块，模块级的相互
import 就会打成环。
"""

from __future__ import annotations

import atexit
import logging
import shutil
import tempfile
import threading
from pathlib import Path

from . import runner
from ..hub import texbuild

log = logging.getLogger("wsdock.convert")

# TeX 源能转出的目标格式。pdf 是编译的直接产物；png/jpg 交给内置引擎渲染。
TEX_TARGETS = frozenset({"pdf", "png", "jpg"})


def _check_cancel(cancel) -> None:
    """阶段之间调用一次；与 runner/native 同款鸭子类型（.is_set()）。"""
    if cancel is not None and cancel.is_set():
        raise runner.Cancelled("已取消")


def _find_xelatex() -> str | None:
    # texbuild.build() 里就是这么定位的（PATH 上找 xelatex），它没有单独的
    # 定位函数可复用；这里保持同一种探测方式，两边的「有没有 TeX」结论才
    # 不会分叉。
    return shutil.which("xelatex")


def supports_tex(source: Path) -> bool:
    """这个文件当前能不能编译：``.tex`` 后缀，且本机装了 xelatex。"""
    if Path(source).suffix.lower() != ".tex":
        return False
    return _find_xelatex() is not None


def compile_tex(source: Path, *, cancel=None) -> Path:
    """把一个本地 .tex 编译成 PDF，返回 PDF 路径。

    返回的 PDF 在模块自管的一次性工作目录里，本次进程内一直有效，退出时由
    atexit 统一清场——既不往用户源码目录塞东西，也不要求调用方管理临时目录。
    取消抛 ``runner.Cancelled``；失败抛 ``runner.ConvertError``（中文，可直接
    展示）。
    """
    source = Path(source)
    if source.suffix.lower() != ".tex":
        raise runner.ConvertError("不是 TeX 文档：%s" % source.name)
    if not source.is_file():
        raise runner.ConvertError("找不到这个文件：%s" % source.name)
    _check_cancel(cancel)
    exe = _find_xelatex()
    if not exe:
        raise runner.ConvertError(
            "本机没有 xelatex，无法编译 TeX。请先安装 TeX Live（Windows）或 "
            "MacTeX（macOS），再回来试。")
    log.debug("编译 %s → PDF", source.name)
    work = Path(tempfile.mkdtemp(prefix="vesper-texpdf-"))
    # 成功时工作目录要留到进程退出（返回值还指着里面），atexit 兜底清场；
    # 失败路径下再手动 rmtree 一次，对不存在的目录它是无操作。
    atexit.register(shutil.rmtree, work, ignore_errors=True)
    try:
        entry = work / source.name
        try:
            shutil.copy2(source, entry)
        except OSError as exc:
            raise runner.ConvertError("读不了这个文件：%s" % exc) from exc
        _check_cancel(cancel)
        cache = work / "cache"
        try:
            cache.mkdir()
        except OSError as exc:
            raise runner.ConvertError("建不了编译工作目录：%s" % exc) from exc
        # 复用 texbuild 的编译内核：多遍编译、要不要重跑、日志截取、PDF 魔数
        # 校验都在里面。它是内部函数，签名若被上游改动，本模块的测试会先红。
        # cancel 传它自己的事件（_run_pass 会无条件读 is_set，None 要补空事件）。
        event = cancel if cancel is not None else threading.Event()
        try:
            return texbuild._compile_one(exe, entry, cache, event, None)
        except texbuild.Cancelled as exc:
            raise runner.Cancelled("已取消") from exc
        except texbuild.TexBuildError as exc:
            raise runner.ConvertError(str(exc)) from exc
    except BaseException:
        # 没编成（含取消、Ctrl-C）：工作目录立刻清掉，别等 atexit。
        shutil.rmtree(work, ignore_errors=True)
        raise


def _free_dest(folder: Path, stem: str) -> Path:
    """输出 PDF 的落盘名：texbuild.safe_pdf_name 同一套规则，重名不覆盖。"""
    base = texbuild.safe_pdf_name(stem)
    candidate = folder / base
    index = 1
    while candidate.exists() and index < 1000:
        candidate = folder / ("%s (%d).pdf" % (base[:-4], index))
        index += 1
    return candidate


def convert_tex(source: Path, target: str, out_dir: Path, *,
                quality: int | None = None, cancel=None) -> list[Path]:
    """TeX 文档进转换管线：先编译成 PDF，再按 target 落盘或渲染。

    target="pdf" 时把编译产物拷进 out_dir（与源同名，重名不覆盖）；png/jpg
    交给内置引擎逐页渲染，quality 只影响图片编码。失败抛
    ``runner.ConvertError``，取消抛 ``runner.Cancelled``。
    """
    source = Path(source)
    tgt = str(target or "").lower().strip()
    tgt = "jpg" if tgt == "jpeg" else tgt
    if tgt not in TEX_TARGETS:
        detail = "，不支持 %s" % tgt if tgt else ""
        raise runner.ConvertError("TeX 文档只能转成 PDF 或 PNG / JPG 图片" + detail)
    pdf = compile_tex(source, cancel=cancel)      # 文件检查与取消检查都在里面
    if tgt == "pdf":
        out = Path(out_dir)
        try:
            out.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise runner.ConvertError("建不了输出目录：%s" % exc) from exc
        dest = _free_dest(out, source.stem)
        try:
            shutil.copy2(pdf, dest)
        except OSError as exc:
            raise runner.ConvertError("保存 PDF 失败：%s" % exc) from exc
        log.debug("TeX 转换完成：%s", dest.name)
        return [dest]
    try:
        # 延迟 import（见模块 docstring）：防与 native/engine 的 TeX 接线成环。
        from . import native
    except Exception as exc:            # pragma: no cover - QtPdf 缺失的极端环境
        raise runner.ConvertError("内置图片引擎不可用：%s" % exc) from exc
    return native.convert(pdf, tgt, Path(out_dir), quality=quality,
                          cancel=cancel)
