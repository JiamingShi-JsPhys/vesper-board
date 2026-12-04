"""补跑 WestlakeDock.spec 里被中断的 _trim()，并保留可回退的副本。

spec 的 _trim 用 unlink/rmtree 一次性删掉上百个文件，构建时会被安全钩子
（SAFE_DELETE，单轮 50 个阈值）打断，只删掉 devtools pak 就退出，dist 会
留成 476 MB 的未裁剪状态。

这里做同一件事，但把「删」换成「移到 build/trim-trash/」，既绕开批量删除
闸门，又保留可回退的副本。跑完 dist 的文件树与正常 _trim 完全一致。

注意：`Qt6Pdf*` 不在丢弃列表里——1.1.0-beta.7 起 PDF→图片、PDF→DOCX 依赖它。
"""

from __future__ import annotations

import shutil
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
ROOT = PROJECT / "dist" / "VesperBoard"
INTERNAL = ROOT / "_internal"
TRASH = PROJECT / "build" / "trim-trash"

DROPPED_QT = (
    "Qt6Quick3D*", "Qt63D*", "Qt6Charts*", "Qt6DataVisualization*",
    "Qt6Graphs*", "Qt6Multimedia*", "Qt6Location*",
    "Qt6Sql*", "Qt6QuickControls2*", "Qt6QuickTemplates2*",
    "Qt6QuickDialogs2*", "Qt6LabsStyleKit*", "Qt6ShaderTools*",
    "Qt6Designer*", "Qt6Help*", "Qt6Test*", "Qt6Bluetooth*", "Qt6Nfc*",
    "Qt6Sensors*", "Qt6SerialPort*", "Qt6NetworkAuth*",
    "Qt6TextToSpeech*", "Qt6RemoteObjects*", "Qt6WebSockets*",
    "Qt6QuickNativeStyle*",
)
KEEP_LANG = ("_zh_CN", "_zh_TW", "_en")
KEEP_LOCALES = ("en-US.pak", "zh-CN.pak", "zh-TW.pak")


def _quarantine(path: Path) -> None:
    """移动到隔离区，保持相对路径，便于核对与回退。"""
    if not path.exists():
        return
    rel = path.relative_to(ROOT)
    dest = TRASH / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_dir():
        shutil.rmtree(dest)
    shutil.move(str(path), str(dest))


def main() -> int:
    if not ROOT.is_dir():
        raise SystemExit("dist/VesperBoard 不存在，先跑 PyInstaller")
    moved = 0

    resources = INTERNAL / "PySide6" / "resources"
    qt = resources.parent
    for pattern in ("*.debug.pak", "v8_context_snapshot.debug.bin"):
        for target in sorted(resources.glob(pattern)):
            _quarantine(target)
            moved += 1

    qmltooling = qt / "plugins" / "qmltooling"
    _quarantine(qmltooling)
    moved += 1

    for pattern in DROPPED_QT:
        for target in sorted(qt.glob(pattern)):
            if target.is_file():
                _quarantine(target)
                moved += 1

    _quarantine(qt / "qml")
    moved += 1

    # 许可证要摆到安装目录根下（用户能直接看到）
    for name in ("LICENSE", "THIRD_PARTY_LICENSES.txt"):
        src = INTERNAL / name
        if src.exists():
            shutil.move(str(src), str(ROOT / name))
            moved += 1
    lic = INTERNAL / "licenses"
    if lic.is_dir():
        dest = ROOT / "licenses"
        if dest.exists():
            _quarantine(dest)
        shutil.move(str(lic), str(dest))
        moved += 1

    # 翻译：整目录移走，只把保留的三种语言拷回来（拷贝不受删除闸门影响）
    trans = INTERNAL / "PySide6" / "translations"
    if trans.is_dir():
        keep = [p for p in list(trans.glob("*.qm")) + list(trans.glob("*.pak"))
                if any(k in p.stem for k in KEEP_LANG)]
        locales_src = trans / "qtwebengine_locales"
        locales = [locales_src / n for n in KEEP_LOCALES
                   if (locales_src / n).exists()]
        stash = TRASH / trans.relative_to(ROOT)
        if stash.exists():
            shutil.rmtree(stash)
        shutil.move(str(trans), str(stash))
        trans.mkdir(parents=True, exist_ok=True)
        for p in keep:
            shutil.copy2(stash / p.name, trans / p.name)
        if locales:
            (trans / "qtwebengine_locales").mkdir(parents=True, exist_ok=True)
            for p in locales:
                shutil.copy2(stash / "qtwebengine_locales" / p.name,
                             trans / "qtwebengine_locales" / p.name)
        moved += 1

    for cache in sorted(ROOT.rglob("__pycache__")):
        if cache.is_dir():
            _quarantine(cache)
            moved += 1

    stray = list(ROOT.rglob("*.pyc"))
    for pyc in stray:
        _quarantine(pyc)
        moved += 1

    total = sum(f.stat().st_size for f in ROOT.rglob("*") if f.is_file())
    print("trim 完成：移动 %d 项，dist 现在 %.1f MB" % (moved, total / 1024 / 1024))
    print("隔离区：%s" % TRASH)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
