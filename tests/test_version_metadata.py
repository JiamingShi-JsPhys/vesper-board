"""发版元数据必须四处一致：version.json / exe 资源 / 安装器 / 发布脚本。

只读文本，不执行打包，也不写任何文件。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
# build/ 被 .gitignore 排除：它只是本机的发布工具，CI checkout 里不会有。
RELEASE_SCRIPT = ROOT / "build" / "make_release.py"


def _version() -> str:
    return json.loads((ROOT / "version.json").read_text(encoding="utf-8"))["version"]


def test_exe_version_resource_matches_json():
    text = (ROOT / "packaging" / "version_info.txt").read_text(encoding="utf-8")
    version = _version()

    assert "StringStruct('FileVersion', '%s')" % version in text
    assert "StringStruct('ProductVersion', '%s')" % version in text

    nums = [int(x) for x in re.findall(r"\d+", version)[:4]]
    while len(nums) < 4:
        nums.append(0)
    pattern = r"filevers=\(\s*%s\s*\)" % r",\s*".join(str(n) for n in nums)
    assert re.search(pattern, text), "FixedFileInfo 的 filevers 与 version.json 不一致"
    # prodvers 是资源管理器「产品版本」那一栏，只改 filevers 会两边不一致。
    pattern = r"prodvers=\(\s*%s\s*\)" % r",\s*".join(str(n) for n in nums)
    assert re.search(pattern, text), "FixedFileInfo 的 prodvers 与 version.json 不一致"


def test_version_is_a_release_not_a_prerelease():
    """正式版不能带 -beta/-rc 后缀：带后缀会被 GitHub 标成 pre-release。"""
    version = _version()
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), version
    assert (ROOT / "wsdock" / "version.py").read_text(
        encoding="utf-8").find('VERSION = "%s"' % version) >= 0


def test_installer_version_matches_json():
    text = (ROOT / "packaging" / "windows_installer.nsi").read_text(encoding="utf-8")
    version = _version()

    assert '!define APP_VER "%s"' % version in text

    # VIProductVersion 必须是四段数字
    nums = re.findall(r"\d+", version)[:4] + ["0"] * 4
    assert '!define APP_VER4 "%s"' % ".".join(nums[:4]) in text


def test_other_packaging_scripts_match_json():
    """.iss / .sh 这几个脚本不进 CI 产物，但会做出带版本号的文件名。

    只校验「会进产物的那个字段」，不扫全文——历史注释里出现旧版本号是正常的。
    """
    version = _version()

    iss = (ROOT / "packaging" / "windows_installer.iss").read_text(encoding="utf-8")
    assert '#define MyAppVersion "%s"' % version in iss

    deb = (ROOT / "packaging" / "build_deb.sh").read_text(encoding="utf-8")
    assert 'VER="%s"' % version in deb

    wsl = (ROOT / "scripts" / "wsl_pack_linux.sh").read_text(encoding="utf-8")
    assert "VesperBoard-%s-linux-x86_64" % version in wsl


def test_readme_download_names_match_json():
    """README 里写错文件名，用户点了就是 404。"""
    version = _version()

    for name in ("README.md", "README_en.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "version-%s-" % version in text, name
        assert "VesperBoard-%s-setup.exe" % version in text, name
        assert "VesperBoard-%s-win-x64.zip" % version in text, name


@pytest.mark.skipif(not RELEASE_SCRIPT.exists(),
                    reason="build/ 是本地发布工具，CI checkout 里没有")
def test_release_script_matches_json():
    text = RELEASE_SCRIPT.read_text(encoding="utf-8")
    version = _version()

    assert 'TAG = "v%s"' % version in text
    assert 'NAME = "%s"' % version in text
    assert "VesperBoard-%s-setup.exe" % version in text
    assert "VesperBoard-%s-win-x64.zip" % version in text
