# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 配置：只打应用代码和形象素材。

刻意不打进包里的东西：
  docs/   —— 里面是本机截图和使用记录
  tools/  —— 立绘生成脚本，会操作键鼠和剪贴板，不该跟着发行
  tests/  —— 测试
  assets/ref_*.jpg —— 个人/校方参考图
  任何 settings.json / *.bin / web-profile —— 运行时才生成，属于用户数据
"""

import os
import re
import sys
from pathlib import Path


def _extra_binaries():
    """conda/mamba 版 Python 把若干运行库放在 Library\bin 里，不在默认搜索路径，
    必须手动带上；python.org 的版本不需要。ffi-8.dll 管 ctypes，sqlite3.dll 管
    _sqlite3（登录窗和 cookie 库都要用），其余几个是同类的运行库。"""
    import sys as _sys
    names = ("ffi-8.dll", "sqlite3.dll", "libssl-3-x64.dll", "libcrypto-3-x64.dll",
             "liblzma.dll", "libbz2.dll", "zlib.dll", "libexpat.dll")
    roots = {Path(_sys.prefix), Path(_sys.base_prefix)}
    out = []
    for name in names:
        for base in roots:
            for cand in (base / "Library" / "bin" / name, base / "DLLs" / name,
                         base / name):
                if cand.exists():
                    out.append((str(cand), "."))
                    break
    return out


PROJECT = Path(SPECPATH).resolve().parent
ICON = PROJECT / "build" / "icon.ico"
# 写进 exe 的版本资源；缺了它 Windows 属性里版本全空，杀软按「来路不明」处理。
VERSION_FILE = PROJECT / "packaging" / "version_info.txt"
if not VERSION_FILE.is_file():
    # 少了它 exe 就没有版本信息，而这在打包日志里不会报错——发出去才发现
    # 「属性」里一片空白，配合无签名更容易被杀软按低信誉处理。宁可打不出包。
    raise SystemExit("缺少 %s：exe 会没有版本信息" % VERSION_FILE)


def _app_version() -> str:
    """版本号只在 version.json 里维护一份，免得打包时和代码报的版本对不上。"""
    import json
    try:
        raw = (PROJECT / "version.json").read_text(encoding="utf-8")
        return str(json.loads(raw)["version"])
    except (OSError, ValueError, KeyError, TypeError):
        return "0.0.0"


APP_VERSION = _app_version()
# CFBundleVersion 只接受点分数字，不能带 `-beta.3` 这类预发布后缀（Apple 会拒）；
# 人能读的完整版本写在 CFBundleShortVersionString 里。
CF_BUNDLE_VERSION = ".".join(re.findall(r"\d+", APP_VERSION)[:3]) or "0.0.0"


def _catalog_datas(project: Path):
    """随包插件的 datas：整目录拷贝会连 ``catalog/ai`` 一起进去。AI 助手
    暂不上线，这里逐个子目录挑，跳过 ``ai``（代码仍在分支里，随时可放行）。"""
    src = project / "wsdock" / "hub" / "catalog"
    out = []
    for sub in sorted(src.iterdir()):
        if sub.name == "ai":
            continue
        if sub.is_dir():
            out.append((str(sub), "wsdock/hub/catalog/" + sub.name))
    out.append((str(src / "README.md"), "wsdock/hub/catalog"))
    return out

a = Analysis(
    [str(PROJECT / "main.py")],
    pathex=[str(PROJECT)],
    binaries=_extra_binaries(),
    datas=[
        (str(PROJECT / "assets" / "pet"), "assets/pet"),
        (str(PROJECT / "assets" / "app_icon.png"), "assets"),
        (str(PROJECT / "assets" / "emblems"), "assets/emblems"),
        # 内置插件是目录 + manifest.toml，PyInstaller 不会自动收
        (str(PROJECT / "wsdock" / "hub" / "builtin"), "wsdock/hub/builtin"),
        # 随包可选插件：插件中心「未安装」里点＋就复制到用户目录。
        # AI 助手暂不上线（代码留在分支里）：从发行包剔除 catalog/ai。
        *_catalog_datas(PROJECT),
        # LGPL / Apache / PSF 要求随发行物附带许可证文本
        (str(PROJECT / "licenses"), "licenses"),
        (str(PROJECT / "LICENSE"), "."),
        (str(PROJECT / "THIRD_PARTY_LICENSES.txt"), "."),
    ],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "tests", "tools"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="VesperBoard",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=os.environ.get("WESTLAKE_CONSOLE") == "1",
    disable_windowed_traceback=False,
    icon=str(ICON) if ICON.exists() else None,
    version=str(VERSION_FILE),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="VesperBoard",
)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="Vesper Board.app",
        icon=str(PROJECT / "build" / "icon.icns") if (PROJECT / "build" / "icon.icns").exists() else None,
        bundle_identifier="com.vesperboard.app",
        info_plist={
            "CFBundleName": "Vesper Board",
            "CFBundleDisplayName": "晚星看板",
            "CFBundleShortVersionString": APP_VERSION,
            "CFBundleVersion": CF_BUNDLE_VERSION,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "11.0",
        },
    )

# ---------------------------------------------------------------- 裁剪
# PyInstaller 会把 Qt 的全套 devtools 调试包和几十种语言的翻译都塞进来。
# 这里删掉用不到的部分：调试包两个（约 83 MB）、非中日英的翻译（约 50 MB）。
def _trim(root: Path) -> None:
    import shutil

    # 有些环境（沙箱、杀软正在扫 dist）不允许构建过程删文件。设了
    # VESPER_TRIM_MOVE 就把该删的东西整批搬过去，而不是中断打包。
    stash = os.environ.get("VESPER_TRIM_MOVE")
    if stash:
        Path(stash).mkdir(parents=True, exist_ok=True)

    def _drop(target) -> None:
        target = Path(target)
        if stash:
            dest = Path(stash) / target.name
            index = 1
            while dest.exists():
                dest = Path(stash) / ("%s.%d" % (target.name, index))
                index += 1
            shutil.move(str(target), str(dest))
        else:
            target.unlink()

    def _drop_tree(target) -> None:
        target = Path(target)
        if stash:
            _drop(target)
        else:
            shutil.rmtree(target)

    resources = root / "_internal" / "PySide6" / "resources" if (root / "_internal").is_dir() else root / "PySide6" / "resources"
    for name in ("qtwebengine_devtools_resources.pak",
                 "qtwebengine_devtools_resources.debug.pak"):
        target = resources / name
        if target.exists():
            _drop(target)

    # QtWebEngine 只依赖 QtQuick/Qml（见 Qt6WebEngineCore.dll 的导入表），
    # 其余 Quick3D / Qt3D / Charts / Multimedia / Controls2 等模块不会被加载。
    # 每个都实测过：删完后 `--login-check`（真实 WebEngine 登录页）与
    # `--window` 启动都正常。qml/ 与 Qt Quick Controls 不能删：Qt 6 的
    # QWebEngineView（Widgets）内部走 Qt Quick，缺了它们登录页会一片空白。
    qt = resources.parent
    # 调试版资源与 QML 调试插件在发行包里用不到（约 5 MB）。
    for pattern in ("*.debug.pak", "v8_context_snapshot.debug.bin"):
        for target in resources.glob(pattern):
            if target.is_file():
                _drop(target)
    qmltooling = qt / "plugins" / "qmltooling"
    if qmltooling.is_dir():
        _drop_tree(qmltooling)
    # Qt6Pdf* 不能删：1.1.0-beta.7 起「PDF→图片」「PDF→DOCX」由内置引擎
    # 直接用 QPdfDocument 渲染与取文字，缺了它转换页会静默退化成「引擎不可用」。
    drop = (
        "Qt6Quick3D*", "Qt63D*", "Qt6Charts*", "Qt6DataVisualization*",
        "Qt6Graphs*", "Qt6Multimedia*", "Qt6Location*",
        "Qt6Sql*", "Qt6ShaderTools*",
        "Qt6Designer*", "Qt6Help*", "Qt6Test*", "Qt6Bluetooth*", "Qt6Nfc*",
        "Qt6Sensors*", "Qt6SerialPort*", "Qt6NetworkAuth*",
        "Qt6TextToSpeech*", "Qt6RemoteObjects*", "Qt6WebSockets*",
        "Qt6QuickNativeStyle*",
    )
    for pattern in drop:
        for target in qt.glob(pattern):
            if target.is_file():
                _drop(target)

    # PyInstaller 6 把 datas 放进 _internal/，许可证应该摆在安装目录根下
    internal = root / "_internal"
    if internal.is_dir():
        for name in ("LICENSE", "THIRD_PARTY_LICENSES.txt"):
            src = internal / name
            if src.exists():
                shutil.copy2(src, root / name)
                _drop(src)
        lic = internal / "licenses"
        if lic.is_dir():
            dest = root / "licenses"
            if dest.exists():
                _drop_tree(dest)
            shutil.move(str(lic), str(dest))

    if (root / "_internal").is_dir():
        trans = root / "_internal" / "PySide6" / "translations"
    else:
        trans = root / "PySide6" / "translations"
    # 发行版默认只带「默认小西」；要连测试角色一起打，就设 WESPER_SHIP_ALL_SKINS=1
    import os as _os
    pet = root / "_internal" / "assets" / "pet"
    if not pet.is_dir():
        pet = root / "assets" / "pet"
    if pet.is_dir() and _os.environ.get("WESPER_SHIP_ALL_SKINS") != "1":
        for child in pet.iterdir():
            if child.is_dir() and child.name != "mascot":
                _drop_tree(child)

    keep = ("_zh_CN", "_zh_TW", "_en")
    if trans.is_dir():
        for qm in list(trans.glob("*.qm")) + list(trans.glob("*.pak")):
            if not any(k in qm.stem for k in keep):
                _drop(qm)
        # Chromium 自己的语言包（qtwebengine_locales/*.pak），一百多种，只留中英
        locales = trans / "qtwebengine_locales"
        if locales.is_dir():
            for pak in locales.iterdir():
                if pak.name not in ("en-US.pak", "zh-CN.pak", "zh-TW.pak"):
                    _drop(pak)

    # datas 会把源码目录里的 __pycache__ 一起带进来，.pyc 里嵌着开发机的
    # 绝对路径（C:\Users\<name>\...）。发行包里一个都不留。
    for cache in root.rglob("__pycache__"):
        if cache.is_dir():
            _drop_tree(cache)
    for pyc in root.rglob("*.pyc"):
        try:
            _drop(pyc)
        except OSError:
            pass


_dist = PROJECT / "dist"
_trim(_dist / "VesperBoard")
# macOS 的 .app 是 COLLECT 的副本，要单独裁一遍
for _app in _dist.glob("*.app"):
    _trim(_app / "Contents" / "Frameworks")
