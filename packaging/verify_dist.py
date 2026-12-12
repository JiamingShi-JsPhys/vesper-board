"""构建后自检：必需模块在、裁剪模块不在、登录窗能起来。

用法（在 dist/VesperBoard 已生成后）：
    python packaging/verify_dist.py [dist/VesperBoard]

退出码 0 = 全部通过；1 = 有缺失/多余/自检失败。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent

# QtWebEngine 的导入表：少一个都会在登录/页面渲染时炸掉。
REQUIRED = (
    "VesperBoard.exe",
    "_internal/PySide6/Qt6Core.dll",
    "_internal/PySide6/Qt6Gui.dll",
    "_internal/PySide6/Qt6Widgets.dll",
    "_internal/PySide6/Qt6Network.dll",
    "_internal/PySide6/Qt6Qml.dll",
    "_internal/PySide6/Qt6Quick.dll",
    "_internal/PySide6/Qt6QuickWidgets.dll",
    "_internal/PySide6/Qt6Positioning.dll",
    "_internal/PySide6/Qt6WebChannel.dll",
    "_internal/PySide6/Qt6WebEngineCore.dll",
    "_internal/PySide6/Qt6WebEngineWidgets.dll",
    "_internal/PySide6/plugins/platforms/qwindows.dll",
    "_internal/PySide6/resources/qtwebengine_resources.pak",
    "_internal/PySide6/resources/icudtl.dat",
    "_internal/assets/pet/mascot/idle.png",
    # 1.1.0-beta.7 起「PDF→图片」「PDF→DOCX」用 QPdfDocument 渲染与取字，
    # 缺了它转换页会静默退化成「引擎不可用」。
    "_internal/PySide6/Qt6Pdf.dll",
    "_internal/PySide6/QtPdf.pyd",
    # Qt 6 的 QWebEngineView 内部走 Qt Quick；这两样缺一个登录页就纯白。
    "_internal/PySide6/Qt6QuickControls2.dll",
    "_internal/PySide6/qml/QtQuick/Controls/qmldir",
)

# 这轮裁剪掉的东西：如果又被打回来，说明 spec 的 _trim 失效了。
TRIMMED = (
    "_internal/PySide6/Qt6Quick3D.dll",
    "_internal/PySide6/Qt6Charts.dll",
    "_internal/PySide6/Qt6Multimedia.dll",
    "_internal/PySide6/plugins/qmltooling",
)


def _expected_version() -> str:
    import json
    try:
        raw = json.loads((PROJECT / "version.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(raw.get("version") or "")


def _version_resource_problem(exe: Path) -> str | None:
    """exe 里有没有正确的 VSVersionInfo。

    版本资源的键名和值都以 UTF-16LE 存在 PE 里。只查键名不够——资源里
    写着 1.1.0-beta.8 也会通过，挡不住「忘了同步 packaging/version_info.txt」，
    而这种失败不报错，只会在用户「属性」里留下旧版本号。
    """
    try:
        blob = exe.read_bytes()
    except OSError as exc:
        return "exe unreadable: %s" % exc
    if "FileVersion".encode("utf-16-le") not in blob:
        return "exe has no version resource: spec 的 version= 没生效"
    want = _expected_version()
    if want and want.encode("utf-16-le") not in blob:
        return "exe version resource is not %s: version_info.txt 没同步" % want
    return None


def check(root: Path) -> list[str]:
    problems: list[str] = []
    for rel in REQUIRED:
        if not (root / rel).exists():
            problems.append("missing required file: %s" % rel)
    for rel in TRIMMED:
        if (root / rel).exists():
            problems.append("trimmed file still present: %s" % rel)
    exe = root / "VesperBoard.exe"
    if exe.exists():
        problem = _version_resource_problem(exe)
        if problem:
            problems.append(problem)
    return problems


def login_check(root: Path) -> str | None:
    exe = root / "VesperBoard.exe"
    if not exe.exists():
        return "VesperBoard.exe missing; skip login check"
    env = dict(os.environ)
    env["VESPER_INSTANCE"] = "verify-dist"
    try:
        out = subprocess.run([str(exe), "--login-check"], cwd=str(root),
                             env=env, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return "login check failed to start: %s" % exc
    if out.returncode != 0:
        return "login check exit code %s" % out.returncode
    return None


def main() -> int:
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else PROJECT / "dist" / "VesperBoard"
    root = root.resolve()
    if not root.is_dir():
        print("FAIL dist dir not found: %s" % root)
        return 1
    problems = check(root)
    problem = login_check(root)
    if problem:
        problems.append(problem)
    if problems:
        for item in problems:
            print("FAIL " + item)
        return 1
    print("PASS required files present, trimmed modules absent, login check ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
