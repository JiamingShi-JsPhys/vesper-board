"""One place for the version string the UI and the installer agree on."""

from __future__ import annotations

import re

APP_NAME = "Vesper Board"
ZH_NAME = "晚星看板"
VERSION = "1.1.0-beta.8"
APP_VERSION = VERSION   # 兼容别名：模块内部用哪个都指同一个

# 超长数字只保留前 N 位，再用 10 的幂补回量级。取 30 是个折中：既躲开
# CPython 的 4300 位上限和 `int` 转换的成本，又比版本号里任何一段真实数字
# 都长。两条不同版本号只在第 31 位之后才有区别时会被判成相等——正常发版
# 不会写出这种版本号。
_SIGNIFICANT_DIGITS = 30


def _number(text: str) -> int:
    """把一段数字转成可比较的 int，位数过多时按量级缩放。

    `version.json`、远端 tag、插件清单都是外部输入：超过 4300 位的十进制串
    会被 CPython 的 int 转换上限直接拒绝（`ValueError`），一次畸形版本号不该
    让插件刷新或更新检查炸掉。只截前几位又会让不同的十位数撞成同一个值
    （`2024010100` 与 `2024010199`），所以保留前 `_SIGNIFICANT_DIGITS` 位、
    再用 10 的幂补回量级：位数不同的两个数仍然按位数分先后，位数相同才比
    前缀。
    """
    digits = str(text or "").lstrip("0") or "0"
    if len(digits) <= _SIGNIFICANT_DIGITS:
        return int(digits)
    return int(digits[:_SIGNIFICANT_DIGITS]) * 10 ** (len(digits) - _SIGNIFICANT_DIGITS)


def version_tuple(text: str) -> tuple[int, ...]:
    """把 `v1.1.0-beta.3` 解析成可比较的元组，按 SemVer 的先后关系。

    只抽数字是不够的：`1.1.0-beta.3` 和 `1.1.0` 都会变成 `(1, 1, 0)`，
    结果 beta 用户既看不到 `beta.4`，也看不到正式版发布。这里第 4 位标记
    「是否正式版」（正式版更大），第 5 位是预发布序号。
    """
    raw = str(text or "").strip().lstrip("vV")
    core, _, rest = raw.partition("-")
    numbers = [_number(x) for x in re.findall(r"\d+", core.split("+", 1)[0])][:3]
    numbers += [0] * (3 - len(numbers))
    if not rest:                       # 正式版：同一个号的预发布都排在它前面
        return (numbers[0], numbers[1], numbers[2], 1, 0)
    tail = re.findall(r"\d+", rest.split("+", 1)[0])
    return (numbers[0], numbers[1], numbers[2], 0, _number(tail[-1]) if tail else 0)


def version_line() -> str:
    return "%s · %s %s" % (ZH_NAME, APP_NAME, VERSION)
