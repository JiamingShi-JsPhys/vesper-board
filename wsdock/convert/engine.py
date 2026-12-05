"""转换引擎的选择：内置 Python 引擎，和可选的外部引擎。

两者是同一个接口：`convert(job, out_dir, quality, cancel)`。路由规则只有三条：

1. 用户在设置里**手动指定**了外部引擎，并且它能跑——尊重用户的选择，全走它；
2. 否则先问内置引擎：这个「源格式 → 目标格式」它会不会；
3. 不会时再看有没有已准备好的外部引擎，有就交给它，没有就给出可执行的建议。

之所以不是「有外部引擎就优先用它」：内置引擎不弹进程、不受杀软影响、没有
下载失败的问题，绝大多数日常转换它都能做；只有音视频和复杂版式才真的需要
外部程序。
"""

from __future__ import annotations

import logging
from pathlib import Path

from . import locate, runner

try:                                   # QtPdf 缺失时不让整个转换包导入失败
    from . import native
except Exception as _exc:              # noqa: BLE001 - 降级到只用外部引擎
    native = None                      # type: ignore[assignment]
    _NATIVE_ERROR = _exc
else:
    _NATIVE_ERROR = None

log = logging.getLogger("wsdock.convert")


class ExternalEngine:
    """用户手动指定（或插件运行时准备）的外部转换程序。"""

    kind = "external"

    def __init__(self, path: Path, version: str) -> None:
        self.path = Path(path)
        self.version = version
        self.label = "外部引擎"
        self.detail = (version or "").strip()

    def available(self) -> bool:
        try:
            return self.path.is_file()
        except OSError:
            return False

    def supports(self, source: Path, target: str) -> bool:
        return runner.supports(self.path, target)

    def convert(self, job: "runner.Job", out_dir: Path, *,
                quality: int | None = None, cancel=None) -> list[Path]:
        return runner.convert_one(self.path, job, out_dir,
                                  quality=quality, cancel=cancel)


class NativeEngine:
    """同进程的 Python 实现。"""

    kind = "native"
    label = "内置引擎"
    detail = getattr(native, "VERSION", "1.0.0")

    def available(self) -> bool:
        return native is not None

    def supports(self, source: Path, target: str) -> bool:
        return native is not None and native.supports(source, target)

    def convert(self, job: "runner.Job", out_dir: Path, *,
                quality: int | None = None, cancel=None) -> list[Path]:
        if native is None:
            raise runner.ConvertError("内置转换引擎不可用：%s" % _NATIVE_ERROR)
        return native.convert(job.source, job.target, out_dir,
                              quality=quality, cancel=cancel)


class HybridEngine:
    """按文件路由：内置优先，必要时回退到外部引擎。"""

    def __init__(self, builtin: NativeEngine, external: ExternalEngine | None,
                 prefer_external: bool = False) -> None:
        self.builtin = builtin
        self.external = external
        self.prefer_external = bool(prefer_external and external is not None)
        self.kind = "hybrid" if external is not None else "native"

    # ------------------------------------------------------------ 展示
    @property
    def label(self) -> str:
        if self.prefer_external and self.external is not None:
            return "外部引擎"
        if self.external is not None:
            return "内置引擎 + 外部引擎"
        return self.builtin.label

    @property
    def detail(self) -> str:
        parts = [self.builtin.detail]
        if self.external is not None:
            parts.append(self.external.detail or "外部引擎")
        return " · ".join(parts)

    @property
    def path(self) -> Path | None:
        return self.external.path if self.external is not None else None

    def available(self) -> bool:
        return self.builtin.available() or (
            self.external is not None and self.external.available())

    # ------------------------------------------------------------ 路由
    def route(self, job: "runner.Job"):
        """返回 (engine, reason)；没有可用引擎时是 (None, 原因)。"""
        if self.prefer_external and self.external is not None:
            return self.external, "用户指定的外部引擎"
        if self.builtin.supports(job.source, job.target):
            return self.builtin, "内置引擎"
        if self.external is not None and self.external.available():
            if self.external.supports(job.source, job.target):
                return self.external, "外部引擎补位"
        return None, "没有可用的引擎"

    def supports(self, source: Path, target: str) -> bool:
        return self.route(runner.Job(Path(source), str(target)))[0] is not None

    def convert(self, job: "runner.Job", out_dir: Path, *,
                quality: int | None = None, cancel=None) -> list[Path]:
        engine, reason = self.route(job)
        if engine is None:
            suffix = Path(job.source).suffix.lstrip(".").upper() or "该格式"
            raise runner.ConvertError(
                "%s 转 %s 需要外部引擎：内置引擎不做音视频和复杂版式。"
                "到「设置 → 高级 → 文件转换」选择外部引擎程序。"
                % (suffix, str(job.target).upper()))
        log.info("转换 %s → %s 走%s", Path(job.source).name, job.target, reason)
        return engine.convert(job, out_dir, quality=quality, cancel=cancel)


def select(explicit: str = "", runtime_ids=(), owner: str = "") -> HybridEngine:
    """挑一个引擎组合；任何情况下都返回可用的对象。"""
    path, version = locate.find(explicit, runtime_ids, owner)
    external = ExternalEngine(path, version) if path is not None else None
    if explicit and external is None:
        log.warning("设置的外部引擎路径不可用，本次改用内置引擎：%s", explicit)
    # 只有「用户指定的那个路径」真的可用时才全走外部引擎。指定路径坏了、
    # 由插件运行时补上来一个时，仍按内置优先，否则一次笔误就会把路由换掉。
    chosen = Path(explicit).expanduser() if explicit else None
    return HybridEngine(NativeEngine(), external,
                        prefer_external=bool(chosen is not None and external is not None
                                             and external.path == chosen))
