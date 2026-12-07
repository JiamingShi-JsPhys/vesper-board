"""转换选项：一次批量转换中作用于所有文件的附加处理。

模式化界面（文档·图片 / 文本 / TeX）把选项归成两组：
``ImageOptions`` 只作用于图片类源和目标，``TextOptions`` 只作用于文本类源。
两者都是纯数据，引擎层负责解释，界面层负责收集与持久化；本模块刻意不依赖
Qt 与转换包里的其他模块，UI 和引擎可以各自独立 import。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# 数值边界。UI 的数字框与引擎的夹取共用这一份，避免两边各写一遍。
BRIGHTNESS_RANGE = (50, 150)
CONTRAST_RANGE = (50, 150)
QUALITY_RANGE = (1, 100)


@dataclass
class ImageOptions:
    """图片处理选项（内置引擎在渲染/写盘阶段应用；外部引擎不支持）。"""

    quality: int | None = None       # 1–100，JPG / WEBP 编码质量
    max_bytes: int | None = None     # 压缩目标：输出不超过这么多字节；None 不限制
    rotate: int = 0                  # 0 / 90 / 180 / 270
    flip: str = "none"               # none | h | v
    filter: str = "none"             # none | gray | sharpen | blur | emboss
    brightness: int = 100            # 50–150，100 = 原图
    contrast: int = 100              # 50–150，100 = 原图
    watermark: str = ""              # 右下角半透明文字；空串不加

    def is_active(self) -> bool:
        """有没有处理项真正生效（quality 属于编码参数，不算处理）。"""
        return bool(
            self.max_bytes
            or self.rotate % 360
            or self.flip != "none"
            or self.filter != "none"
            or self.brightness != 100
            or self.contrast != 100
            or self.watermark
        )


@dataclass
class TextOptions:
    """文本处理选项（写盘前对文本内容应用；PDF / 图片输出同样先生效）。"""

    find: str = ""
    replace: str = ""
    regex: bool = False
    strip_trailing: bool = False
    collapse_blank: bool = False
    eol: str = "keep"                # keep | lf | crlf

    def is_active(self) -> bool:
        return bool(self.find or self.strip_trailing
                    or self.collapse_blank or self.eol != "keep")

    def apply(self, text: str) -> str:
        """把选项应用到一段文本。

        顺序固定：查找替换 → 去行尾空白 → 折叠空行 → 统一换行符。
        正则非法时抛 ``re.error``，由调用方转成能看懂的用户提示——本模块
        不 import 转换包的其他部分，异常类型保持标准库。
        """
        out = text
        if self.find:
            if self.regex:
                out = re.sub(self.find, self.replace, out)
            else:
                out = out.replace(self.find, self.replace)
        # 行尾空白：CRLF 内容里空格后面跟着 \r，[ \t]+$ 认不出它，必须
        # 用「空格紧邻换行」的前瞻；文件末尾没有换行的那一行单独补一刀。
        if self.strip_trailing:
            out = re.sub(r"[ \t]+(?=\r?\n)", "", out)
            out = re.sub(r"[ \t]+$", "", out)
        if self.collapse_blank:
            kept: list[str] = []
            blanks = 0
            for line in out.splitlines(keepends=True):
                if line.strip("\r\n").strip() == "":
                    blanks += 1
                    if blanks > 1:
                        continue
                else:
                    blanks = 0
                kept.append(line)
            out = "".join(kept)
        if self.eol == "lf":
            out = out.replace("\r\n", "\n")
        elif self.eol == "crlf":
            out = re.sub(r"\r\n|\r|\n", "\r\n", out)
        return out
