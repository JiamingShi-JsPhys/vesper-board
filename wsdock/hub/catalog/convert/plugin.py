"""文件处理：插件只声明「能转成什么」和「有哪些现成模板」。

这样拆的理由：碰文件、备份、写回滚日志都要求宿主的权限与代码路径，放进插件
等于让每个插件自己造一遍安全边界。这里保持纯数据，坏掉最多让下拉框里少几项。
"""

from __future__ import annotations

TARGETS = (
    ("PDF", "pdf"),
    ("PNG", "png"),
    ("JPG", "jpg"),
    ("WEBP", "webp"),
    ("DOCX", "docx"),
    ("XLSX", "xlsx"),
)

# 和 `wsdock.convert.model.TEMPLATES` 的 id 对齐；对不上的会被界面忽略，
# 所以这里写错也只是少一个模板，不会崩。
TEMPLATES = (
    ("image-1mb", "图片压到 1 MB 以下"),
    ("watermark", "批量加水印"),
    ("archive-by-date", "照片按日期归档"),
    ("sort-by-ext", "按类型整理"),
    ("doc-text", "文档转文本"),
    ("code-tidy", "代码整理"),
    ("audio", "音频标准化"),
    ("bundle", "打包所有文件"),
    ("dedup", "重复文件清理"),
)


def read_view(view_id: str) -> dict:
    if view_id != "convert":
        raise KeyError(view_id)
    return {
        "targets": [{"id": value, "label": label} for label, value in TARGETS],
        "templates": [{"id": value, "label": label} for value, label in TEMPLATES],
        "default": "pdf",
    }
