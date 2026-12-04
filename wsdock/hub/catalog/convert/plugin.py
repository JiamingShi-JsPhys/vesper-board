"""文件转换：插件只声明「能转成什么」，转换本身由宿主跑。

这样拆的理由：起子进程、校验路径、限制内存、杀掉进程树都要求宿主权限，
放进插件就等于让每个插件自己造一遍安全边界。这里保持纯数据，坏掉也只影响
下拉框里少几个选项。
"""

from __future__ import annotations

TARGETS = (
    ("PDF", "pdf"),
    ("PNG", "png"),
    ("JPG", "jpg"),
    ("WEBP", "webp"),
    ("DOCX", "docx"),
    ("XLSX", "xlsx"),
    ("PPTX", "pptx"),
    ("MP3", "mp3"),
    ("MP4", "mp4"),
)


def read_view(view_id: str) -> dict:
    if view_id != "convert":
        raise KeyError(view_id)
    return {
        "targets": [{"id": value, "label": label} for label, value in TARGETS],
        "default": "pdf",
    }
