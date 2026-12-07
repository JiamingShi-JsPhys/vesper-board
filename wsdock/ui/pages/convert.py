"""文件转换页（v7：模式化 + 传作业式输入 + 实时预览 + 历史折叠）。

页面自上而下：模式页签（文档·图片 / 文本 / TeX）→ 文件队列 → 实时预览
→ 设置卡 → 折叠的历史。三个模式各自维护独立的队列与选项，互不串台；界面
只负责收集选项、算预览和跑队列，真正碰文件与进程的仍是 `wsdock.convert`。

预览刻意是**纯计算**：不写盘、不起子进程。引擎标注只读内置引擎的能力表
（`HybridEngine.builtin.supports` 是纯查表）；外部引擎的真实能力要等点
「开始」才验证——`route()` 在内置不支持时会起探测子进程，而预览随选项
实时重算，不能把 UI 线程交给一个可能卡在杀软上的探测。
"""

from __future__ import annotations

import csv
import html
import inspect
import logging
import re
import shutil
import threading
import uuid
from pathlib import Path

from PySide6.QtCore import QSize, QRectF, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QButtonGroup, QCheckBox, QComboBox,
    QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from ... import convert as convert_service, paths
from ...convert.options import (
    BRIGHTNESS_RANGE, CONTRAST_RANGE, ImageOptions, QUALITY_RANGE, TextOptions,
)
from ...convert.runner import ConvertError, Job
from ...settings import Settings
from .. import theme
from ..kit import Card, CardRow, Page, _drop_layout, _hline, _label, _muted
from ..localize import translate
from ..widgets import DropArea, ElidedLabel, EmptyState, Switch

log = logging.getLogger("wsdock.convert")

# ------------------------------------------------------------------ 模式表
# 每个模式的目标格式与可收的源扩展名都写死在宿主：插件清单只负责声明外部
# 引擎的运行时（requires），格式表随页面走，插件坏掉页面照常能用。
MODES = (
    ("doc", "文档"),
    ("proc", "文本/图片处理"),
    ("tex", "TeX 编译"),
)
MODE_NAMES = dict(MODES)

MODE_TARGETS = {
    "doc": (
        ("通用", (("PDF", "pdf"), ("PNG", "png"), ("JPG", "jpg"), ("WEBP", "webp"))),
        ("文档输出", (("MD", "md"), ("TXT", "txt"), ("DOCX", "docx"), ("XLSX", "xlsx"))),
        ("图片输出", (("ICO · 仅图片源", "ico"),)),
    ),
    # 处理模式不换格式：输出与源文件同格式，target 在建任务时按文件后缀解析。
    "proc": (
        ("输出", (("保持原格式", "same"),)),
    ),
    "tex": (
        ("输出", (("PDF", "pdf"), ("PNG", "png"), ("JPG", "jpg"))),
    ),
}

_IMAGE_EXTS = frozenset({
    "png", "jpg", "jpeg", "jpe", "jfif", "webp", "bmp", "gif", "tif", "tiff", "ico"})
_TEXT_EXTS = frozenset({
    "txt", "md", "markdown", "html", "htm", "csv", "tsv", "json", "log", "rst",
    "xml", "yaml", "yml", "ini", "conf"})
MODE_SOURCES = {
    "doc": _IMAGE_EXTS | _TEXT_EXTS | {"pdf", "docx", "xlsx", "pptx"},
    # 处理模式：文本与位图原格式处理；svg 处理完只能栅格化，回不成 svg，排除。
    "proc": (_TEXT_EXTS | _IMAGE_EXTS) - {"svg"},
    "tex": frozenset({"tex"}),
}

# 处理模式的输出名默认后缀——和转换模式的 _converted 区分开，
# 让「处理过的副本」在文件列表里一眼可辨。
PROC_DEFAULT_SUFFIX = "_processed"

# JPG / WEBP 才有「质量」这一说；PNG 是无损的，显一个质量数字只会误导。
QUALITY_TARGETS = frozenset({"jpg", "jpeg", "webp"})

# 文件压缩挡位（字节）。挡位值同时是预览里估算输出上界的单价。
SIZE_PRESETS = (("500 KB", 500 * 1024), ("1.0 MB", 1024 * 1024),
                ("2.0 MB", 2 * 1024 * 1024))

# 文件夹扫描的硬上限与必跳目录。跳目录是因为依赖目录动辄上万文件，
# 扫一遍既慢又会把队列塞满没用的东西。
MAX_QUEUE = 500
_SKIP_DIRS = {"node_modules", "__pycache__", "venv"}

_DETAIL_LIMIT = 80          # 详情展开最多列多少行，剩下的折叠成一句提示
# 空队列时「文件名」示例的样张：每个模式各给一个最能代表来源的文件名，
# 避免出现「TeX 模式挂着 课表截图.png」这类别模式的残留。
_HINT_SAMPLE = {"doc": "课表截图.png", "proc": "笔记.md", "tex": "论文.tex"}


def _effective_target(path: Path, mode: str, state_target: str) -> str:
    """一个文件在本模式的真实目标格式。

    处理模式不换格式：target 就是文件自己的后缀（"same" 只是下拉里的
    占位）。其余模式整批共用一个目标。
    """
    if mode == "proc":
        return path.suffix.lower().lstrip(".") or state_target
    return state_target

_STATE_TEXT = {"wait": "等待", "running": "转换中", "done": "完成",
               "failed": "失败", "cancelled": "已取消"}
_FINISHED = ("done", "failed", "cancelled")
_ORPHANS: list = []          # 退出前没等到的线程，留给进程回收


# ------------------------------------------------------------------ 纯函数
def _size(count: int) -> str:
    value = float(max(0, count))
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            if unit == "B":
                return "%d %s" % (value, unit)
            return "%.1f %s" % (value, unit)
        value /= 1024
    return "%.1f GB" % value


def _short(path: Path, keep: int = 44) -> str:
    text = str(path)
    return text if len(text) <= keep else "…" + text[-(keep - 1):]


def _cap_text(cap: int) -> str:
    """压缩挡位的短写法：500 KB / 1.0 MB / 2.0 MB。"""
    for label, value in SIZE_PRESETS:
        if value == cap:
            return label
    return _size(cap)


def _target_ids(mode: str) -> list[str]:
    """一个模式接受的全部目标格式 id（下拉里的分隔行不算）。"""
    return [value for _group, items in MODE_TARGETS.get(mode, ())
            for _label, value in items]


def iter_supported(items, mode: str, limit: int = MAX_QUEUE):
    """把拖入/选择的路径展开成该模式支持的文件队列。

    文件夹递归扫描；隐藏目录和依赖目录整个跳过；到上限就停（为把超限数
    数清而走完整棵树不值得）。返回 (files, skipped, overflow)：
    skipped 是格式不符的文件数，overflow>0 表示有文件因上限被丢弃。
    """
    exts = MODE_SOURCES[mode]
    files: list[Path] = []
    seen: set[str] = set()
    skipped = 0
    overflow = 0
    queue = [Path(item) for item in items]
    while queue:
        item = queue.pop(0)
        try:
            if item.is_dir():
                for child in sorted(item.iterdir()):
                    # 隐藏目录/文件整个不要；依赖目录按名单跳过。
                    if child.name.startswith(".") or child.name in _SKIP_DIRS:
                        continue
                    queue.append(child)
                continue
            if not item.is_file():
                continue
            if item.suffix.lower().lstrip(".") not in exts:
                skipped += 1
                continue
            key = str(item.resolve())
            if key in seen:
                continue
            if len(files) >= limit:
                overflow += 1
                break          # 达到上限就停：深处的文件不再数
        except OSError:
            continue
        seen.add(key)
        files.append(item)
    return files, skipped, overflow


def plan_names(files, *, rule: str, suffix: str, target):
    """按命名规则给每个文件算输出名，返回 [(源, 输出名)]，与 files 等长。

    ``target`` 是固定格式 id，或 ``(path) -> str`` 的逐文件解析（处理模式
    的目标跟着各文件自己的后缀走）。本批内部去重（重名自动 (1)）；和磁盘
    上已有文件撞名时由引擎写盘时再加序号，预览不去 listdir——输出目录
    可能在网络盘上。
    """

    def ext_for(path: Path) -> str:
        t = target(path) if callable(target) else target
        return "." + str(t or "").lower().lstrip(".")

    used: set[str] = set()
    out = []
    for index, path in enumerate(files):
        stem = path.stem or path.name
        ext = ext_for(path)
        if rule == "index":
            base = "%s_%d" % (stem, index + 1)
        elif rule == "suffix" and suffix:
            base = stem + suffix
        else:
            base = stem
        name = base + ext
        bump = 0
        while name in used:
            bump += 1
            name = "%s (%d)%s" % (base, bump, ext)
        used.add(name)
        out.append((path, name))
    return out


_IMG_DEFAULTS = {"max_bytes": None, "rotate": 0, "flip": "none", "filter": "none",
                 "brightness": 100, "contrast": 100, "watermark": ""}
_TXT_DEFAULTS = {"find": "", "replace": "", "regex": False,
                 "strip_trailing": False, "collapse_blank": False, "eol": "keep"}


def coerce_img(raw) -> dict:
    """把磁盘上的图片选项收敛到合法值；坏值回默认，不让设置文件炸 UI。"""
    out = dict(_IMG_DEFAULTS)
    if not isinstance(raw, dict):
        return out
    cap = raw.get("max_bytes")
    out["max_bytes"] = int(cap) if isinstance(cap, (int, float)) and cap > 0 else None
    rotate = raw.get("rotate")
    out["rotate"] = int(rotate) if rotate in (0, 90, 180, 270) else 0
    flip = str(raw.get("flip") or "none")
    out["flip"] = flip if flip in ("none", "h", "v") else "none"
    filt = str(raw.get("filter") or "none")
    out["filter"] = (filt if filt in ("none", "gray", "sharpen", "blur", "emboss")
                     else "none")
    for key in ("brightness", "contrast"):
        value = raw.get(key)
        out[key] = int(value) if isinstance(value, (int, float)) else 100
        out[key] = max(BRIGHTNESS_RANGE[0], min(BRIGHTNESS_RANGE[1], out[key]))
    out["watermark"] = str(raw.get("watermark") or "")[:60]
    return out


def coerce_txt(raw) -> dict:
    out = dict(_TXT_DEFAULTS)
    if not isinstance(raw, dict):
        return out
    out["find"] = str(raw.get("find") or "")
    out["replace"] = str(raw.get("replace") or "")
    out["regex"] = bool(raw.get("regex"))
    out["strip_trailing"] = bool(raw.get("strip_trailing"))
    out["collapse_blank"] = bool(raw.get("collapse_blank"))
    eol = str(raw.get("eol") or "keep")
    out["eol"] = eol if eol in ("keep", "lf", "crlf") else "keep"
    return out


def build_image_options(img: dict, quality: int | None = None) -> ImageOptions:
    return ImageOptions(
        quality=int(quality) if quality is not None else None,
        max_bytes=img.get("max_bytes") or None,
        rotate=int(img.get("rotate") or 0),
        flip=str(img.get("flip") or "none"),
        filter=str(img.get("filter") or "none"),
        brightness=int(img.get("brightness") or 100),
        contrast=int(img.get("contrast") or 100),
        watermark=str(img.get("watermark") or ""),
    )


def build_text_options(txt: dict) -> TextOptions:
    return TextOptions(
        find=str(txt.get("find") or ""),
        replace=str(txt.get("replace") or ""),
        regex=bool(txt.get("regex")),
        strip_trailing=bool(txt.get("strip_trailing")),
        collapse_blank=bool(txt.get("collapse_blank")),
        eol=str(txt.get("eol") or "keep"),
    )


def count_hits(files, txt: dict) -> int | None:
    """数一数「查找」会在队列里命中多少处；读不到就返回 None（摘要不写数）。

    只读小于 2 MB 的文件：文本处理面向笔记/代码，更大的文件要么是数据
    （不该整个读进来数），要么读一遍就够 UI 卡一拍。
    """
    find = str(txt.get("find") or "")
    if not find:
        return None
    pattern = None
    if txt.get("regex"):
        try:
            pattern = re.compile(find)
        except re.error:
            return None
    total = 0
    read_any = False
    for path in files:
        try:
            if path.stat().st_size > 2 * 1024 * 1024:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
        except (OSError, ValueError):
            continue
        total += (len(pattern.findall(text)) if pattern is not None
                  else text.count(find))
        read_any = True
    return total if read_any else None


def mode_img_summary(img: dict) -> str:
    """折叠组标题右侧的常显摘要；没开处理也要说明作用范围。"""
    parts = []
    cap = img.get("max_bytes")
    if cap:
        parts.append("压缩 ≤%s" % _cap_text(int(cap)))
    rotate = int(img.get("rotate") or 0)
    if rotate % 360:
        parts.append("旋转 %d°" % rotate)
    flip = img.get("flip") or "none"
    if flip != "none":
        parts.append("翻转 " + ("水平" if flip == "h" else "垂直"))
    filt = img.get("filter") or "none"
    if filt != "none":
        parts.append("滤镜 " + {"gray": "灰度", "sharpen": "锐化",
                                "blur": "模糊", "emboss": "浮雕"}.get(filt, filt))
    if int(img.get("brightness") or 100) != 100:
        parts.append("亮度 %d" % int(img.get("brightness")))
    if int(img.get("contrast") or 100) != 100:
        parts.append("对比度 %d" % int(img.get("contrast")))
    parts.append("水印开" if str(img.get("watermark") or "").strip() else "水印关")
    parts.append("仅对图片文件生效")
    return " · ".join(parts)


def mode_txt_summary(txt: dict, hits: int | None = None) -> str:
    parts = []
    find = str(txt.get("find") or "")
    if find:
        if txt.get("regex"):
            try:
                re.compile(find)
            except re.error:
                parts.append("正则无效")
            else:
                parts.append("正则替换" + ("" if hits is None else " %d 处" % hits))
        else:
            parts.append("替换" + ("" if hits is None else " %d 处" % hits))
    if txt.get("strip_trailing"):
        parts.append("去行尾空白开")
    if txt.get("collapse_blank"):
        parts.append("折叠空行开")
    eol = txt.get("eol") or "keep"
    if eol != "keep":
        parts.append("换行 " + ("LF" if eol == "lf" else "CRLF"))
    if not parts:
        parts.append("不处理")
    return " · ".join(parts)


def _group_key(record: dict) -> str:
    """历史分组键。旧记录（v7 前）没有批次号：各自成组，不跟陌生记录合并。"""
    batch = str(record.get("batch_id") or "")
    return batch if batch else "id:" + str(record.get("id") or "")


def _group_history(records) -> list[tuple[str, list[dict]]]:
    """按批次分组，新批次在前（records 本身就是新的在前）。"""
    groups: dict[str, list[dict]] = {}
    order: list[str] = []
    for record in records:
        key = _group_key(record)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(record)
    return [(key, groups[key]) for key in order]


# ------------------------------------------------------------------ 小控件
def _ghost(text: str, tip: str = "") -> QPushButton:
    """行内小按钮：默认灰，悬停变浅底；删除类按钮由调用方自己接信号。"""
    button = QPushButton(text)
    button.setFont(theme.font(9))
    button.setFixedHeight(24)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if tip:
        button.setToolTip(tip)
    button.setStyleSheet(
        "QPushButton { color: __MUTED__; background: transparent;"
        " border: 1px solid transparent; border-radius: 12px; padding: 0 6px; }"
        "QPushButton:hover { color: %s; background: __INK10__; }"
        "QPushButton:disabled { color: __INK18__; background: transparent; }"
        % theme.DANGER.name())
    return button


class _Segmented(QWidget):
    """分段按钮（模式页签 / 命名规则共用一套视觉）。

    items 是 ``(标签, 值)`` 序对——`changed` 发出的是**值**；调用方若手里
    是 ``(键, 标签)``（如 MODES），必须先换序，否则点击会发标签出去，
    静默失配（v7 首版模式页签就栽在这里）。
    """

    changed = Signal(str)

    def __init__(self, items, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("segmented")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "QWidget#segmented { background: __INK6__; border: 1px solid __INK12__;"
            " border-radius: 10px; }")
        row = QHBoxLayout(self)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._values: dict[int, str] = {}
        for index, (label, value) in enumerate(items):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setFont(theme.font(8.5))
            btn.setFixedHeight(26)
            btn.setMinimumWidth(52)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                "QPushButton { color: __MUTED__; background: transparent;"
                " border: none; border-radius: 7px; padding: 0 10px; }"
                "QPushButton:hover { color: __TEXT__; }"
                "QPushButton:checked { color: __TEXT__; background: __INK14__; }")
            self._group.addButton(btn, index)
            self._values[index] = value
            row.addWidget(btn)
        self._group.idClicked.connect(
            lambda index: self.changed.emit(self._values[index]))

    def value(self) -> str:
        return self._values.get(self._group.checkedId(), "")

    def set_value(self, value: str) -> None:
        for index, item in self._values.items():
            if item == str(value):
                button = self._group.button(index)
                if button is not None:
                    button.setChecked(True)
                return


class _SettingRow(QWidget):
    """设置卡的一行：左标签列 72px + 右侧控件区。"""

    def __init__(self, title: str) -> None:
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 7, 0, 7)
        row.setSpacing(10)
        label = _label(title, 9)
        # 72px 是「输出到 / 文件类型 / 文件名」这列标签的最长宽度：
        # 所有行共用一列，标签右边线对齐了，卡片才像一张表。
        label.setFixedWidth(72)
        row.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.controls = QHBoxLayout()
        self.controls.setSpacing(8)
        row.addLayout(self.controls, 1)


class _FoldGroup(QWidget):
    """设置卡里的折叠组：标题可点，右侧常显一行摘要。"""

    def __init__(self, title: str, rows: list[QWidget]) -> None:
        super().__init__()
        self._title = title
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(2)
        head = QHBoxLayout()
        head.setSpacing(8)
        self._toggle = QPushButton("▸ " + title)
        self._toggle.setCheckable(True)
        self._toggle.setFont(theme.font(9, QFont.Weight.DemiBold))
        self._toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle.setStyleSheet(
            "QPushButton { color: __TEXT__; background: transparent; border: none;"
            " text-align: left; padding: 4px 0; }"
            "QPushButton:hover { color: __SOFT__; }")
        self._toggle.toggled.connect(self._on_toggle)
        head.addWidget(self._toggle)
        # 摘要常显是给「默认收起」配的：不展开也知道里面开了什么。
        self._summary = ElidedLabel("", theme.font(8), theme.TEXT_MUTED)
        head.addWidget(self._summary, 1)
        box.addLayout(head)
        self.body = QWidget()
        body_box = QVBoxLayout(self.body)
        body_box.setContentsMargins(0, 2, 0, 2)
        body_box.setSpacing(0)
        for index, row in enumerate(rows):
            if index:
                body_box.addWidget(_hline())
            body_box.addWidget(row)
        self.body.setVisible(False)
        box.addWidget(self.body)

    def _on_toggle(self, expanded: bool) -> None:
        self._toggle.setText(("▾ " if expanded else "▸ ") + self._title)
        self.body.setVisible(expanded)

    def set_summary(self, text: str) -> None:
        self._summary.setText(text)
        self._summary.setToolTip(text)


class _QueueRow(QFrame):
    """队列里的一行（视觉同详情页的文件行）：名称 + 大小 + 状态注记 + 圆形×。

    右侧的 × 只把文件移出列表，**不删磁盘文件**。
    """

    removed = Signal(object)

    def __init__(self, path: Path, meta: str, note: str = "",
                 note_color=None, can_remove: bool = True) -> None:
        super().__init__()
        self.path = Path(path)
        self.setObjectName("queueRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(38)
        self.setStyleSheet(
            "QFrame#queueRow { background: __INK8__; border: 1px solid __INK14__;"
            " border-radius: 8px; }")
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 4, 6, 4)
        row.setSpacing(8)
        name = ElidedLabel(self.path.name, theme.font(8.5), theme.TEXT)
        name.setToolTip(str(self.path))
        row.addWidget(name, 1)
        row.addWidget(_muted(meta, 7.5))
        if note:
            note_label = _label(note, 7.5, note_color or theme.TEXT_MUTED)
            row.addWidget(note_label)
        remove = QPushButton("×")
        remove.setFixedSize(22, 22)
        remove.setCursor(Qt.CursorShape.PointingHandCursor)
        remove.setToolTip("从列表移除（不会删除原文件）")
        remove.setStyleSheet(
            "QPushButton { color: __TEXT__; background: transparent; border: none;"
            " font-size: 15px; }"
            "QPushButton:hover { background: __INK26__; border-radius: 11px; }")
        remove.setEnabled(can_remove)
        remove.clicked.connect(lambda: self.removed.emit(self.path))
        row.addWidget(remove)


class _HistoryRow(CardRow):
    """一条历史记录：点行打开输出目录，× 只删记录。"""

    removed = Signal(str)

    def __init__(self, record: dict) -> None:
        failed = record.get("state") == "failed"
        engine = record.get("engine") or ""
        meta = "→ %s · %s%s" % (record.get("target") or "?",
                                record.get("time") or "",
                                (" · " + engine) if engine else "")
        super().__init__(str(record.get("name") or "?"), meta,
                         note="失败" if failed else "完成",
                         note_color=(theme.DANGER if failed else theme.TEXT_MUTED),
                         interactive=True, elide=True)
        if failed and record.get("error"):
            self.setToolTip(str(record["error"]))
        button = _ghost("×", "删除这条记录（不会删除输出文件）")
        button.setFixedWidth(26)
        button.clicked.connect(lambda: self.removed.emit(str(record.get("id"))))
        self.layout().addWidget(button)


class _BatchHeader(QFrame):
    """一个批次的小节头：时间 · 模式 · 引擎 · 项数，右侧「撤销」整批。"""

    undo_requested = Signal(str)

    def __init__(self, batch_key: str, records: list[dict]) -> None:
        super().__init__()
        self.setObjectName("batchHead")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "QFrame#batchHead { background: transparent;"
            " border-bottom: 1px solid __INK12__; }")
        row = QHBoxLayout(self)
        row.setContentsMargins(2, 7, 2, 5)
        row.setSpacing(8)
        head = records[0] if records else {}
        bits = [str(part) for part in (head.get("time"), head.get("mode"),
                                       head.get("engine")) if part]
        bits.append("%d 项" % len(records))
        row.addWidget(_label(" · ".join(bits), 8.5, weight=QFont.Weight.DemiBold), 1)
        undo = _ghost("撤销", "删除这一批的输出文件并移除记录（源文件不受影响）")
        undo.clicked.connect(lambda: self.undo_requested.emit(batch_key))
        row.addWidget(undo)


# ------------------------------------------------------------------ 引擎侧
class _Worker(QThread):
    """一个后台线程跑完整个队列；进度按文件逐个发回界面。"""

    one_started = Signal(object)
    one_done = Signal(object)
    failed = Signal(str)

    def __init__(self, tool, jobs, out_dir, cancel, *,
                 image=None, text=None, parent=None) -> None:
        super().__init__(parent)
        self._tool = tool
        self._jobs = jobs
        self._out_dir = out_dir
        self._cancel = cancel
        self._image = image
        self._text = text
        # 下面四个由页面在 start() 前填：批次归属随线程走，用户中途切页签
        # 或改选项都不影响这一轮结果记到哪儿。
        self.mode = ""
        self.target = ""
        self.engine_label = ""
        self.batch_id = ""

    def run(self) -> None:                       # noqa: D401 - Qt 入口
        extra: dict = {}
        if self._image is not None:
            extra["image"] = self._image
        if self._text is not None:
            extra["text"] = self._text
        if extra:
            # image=/text= 是引擎侧并行扩展的形参；签名里还没有时退回原样
            # 转换并记日志，比让整条队列起不来强。
            try:
                params = inspect.signature(
                    convert_service.convert_many).parameters
            except (TypeError, ValueError):
                params = {}
            known = any(p.kind is inspect.Parameter.VAR_KEYWORD
                        for p in params.values())
            if not known:
                known = set(extra) <= set(params)
            if not known:
                log.warning("转换引擎暂不支持图片/文本选项参数，本次按原样转换")
                extra = {}
        try:
            convert_service.convert_many(
                self._tool, self._jobs, self._out_dir, cancel=self._cancel,
                on_start=self.one_started.emit, on_done=self.one_done.emit,
                **extra)
        except Exception as exc:                 # noqa: BLE001 - 线程里必须兜住
            self.failed.emit("%s: %s" % (type(exc).__name__, exc))


class _TexTool:
    """tex 模式的引擎适配器。

    队列照常走 convert_many → convert_one；convert_one 认「带 .convert 的
    对象」就不再起子进程，这里把编译委托给 `wsdock.convert.texpdf`
    （并行开发中，guard import：模块还没合进来时按「xelatex 不可用」处理）。
    """

    kind = "tex"
    label = "xelatex"
    detail = "TeX Live"

    @classmethod
    def ready(cls) -> bool:
        try:
            from ...convert import texpdf        # noqa: F401 - 只验存在性
        except ImportError:
            return False
        return shutil.which("xelatex") is not None

    def available(self) -> bool:
        return self.ready()

    def convert(self, job: Job, out_dir: Path, *, quality: int | None = None,
                cancel=None, image=None, text=None) -> list[Path]:
        # image=/text= 由 convert_one 统一透传：tex 编译用不上，收下忽略，
        # 让所有引擎对象的调用形状保持一致。
        if shutil.which("xelatex") is None:
            raise ConvertError("TeX 编译不可用：未找到 xelatex")
        try:
            from ...convert import texpdf
        except ImportError as exc:
            raise ConvertError("TeX 编译不可用：未找到 xelatex") from exc
        return list(texpdf.convert_tex(Path(job.source), str(job.target),
                                       Path(out_dir), quality=quality,
                                       cancel=cancel))


# ------------------------------------------------------------------ 页面
class _ModeState:
    """一个模式的全部现场：队列、状态、输出目录与格式选项各存各的。"""

    def __init__(self) -> None:
        self.files: list[Path] = []
        self.state: dict[Path, str] = {}
        self.note: dict[Path, str] = {}
        self.target: str = "pdf"
        self.dir: str = ""
        self.quality: int = 85
        self.rename: str = "suffix"          # keep | suffix | index
        self.suffix: str = "_converted"
        self.img: dict = dict(_IMG_DEFAULTS)
        self.txt: dict = dict(_TXT_DEFAULTS)


class ConvertPage(Page, DropArea):
    """文件转换：三个模式页签，每模式独立队列、独立选项、独立历史批次。"""

    def __init__(self, registry=None, settings: Settings | None = None,
                 parent=None) -> None:
        # MRO 是 ConvertPage → Page → DropArea → QWidget：Page 的
        # super().__init__ 会顺路跑 DropArea.__init__，接受拖放就生效了。
        super().__init__("文件转换", "", parent)
        self.registry = registry
        self._settings = settings or Settings.load()
        self._plugin_id = ""
        self._view_id = ""
        self._mode = "doc"
        self._modes: dict[str, _ModeState] = {key: _ModeState()
                                              for key, _name in MODES}
        self._load_modes()
        self._workers: dict[str, _Worker] = {}
        self._cancels: dict[str, threading.Event] = {}
        self._pending: dict[str, list[dict]] = {}
        self._engines: dict[tuple[str, str], object] = {}   # (模式, 插件) → 探测缓存
        self._closed = False
        self._loading = False          # 回填控件时压住信号，别把回填当成用户改动
        self._history_open = False
        self._detail_open = False
        self._history: list[dict] = convert_service.history.load()

        self._start_btn = self.add_action("开始", lambda: self._start_all())
        self._stop_btn = self.add_action("停止", lambda: self._stop_all())
        self._clear_btn = self.add_action("清空列表", lambda: self._clear_files())
        self._stop_btn.setEnabled(False)

        # 预览刷新走同步重算（见 _update_preview）：纯计算、不写盘、不起
        # 进程，代价可接受；去抖定时器要在事件处理期触发，是测试环境的
        # 原生崩溃源，不值得为省几毫秒留它。

        self._build()
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    # ---------------------------------------------------------------- 组装
    def _build(self) -> None:
        # 页面里的信号一律连 lambda（发信号的一方持有引用，派发行为确定），
        # 不直接连绑定方法。工作线程的信号除外：跨线程必须让 Qt 找得到
        # 接收方对象，lambda 会在工作线程里直接执行。
        self.files_dropped.connect(lambda items, pg=self: pg._add_paths(items))

        self._mode_tabs = _Segmented([(name, key) for key, name in MODES])
        self._mode_tabs.changed.connect(
            lambda mode, pg=self: pg._switch_mode(mode))
        self._mode_tabs.set_value(self._mode)
        self.body.addWidget(self._mode_tabs)

        # ---- 文件区
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(_label("文件", 8.5, weight=QFont.Weight.DemiBold))
        self._count_label = _muted("0 个", 8)
        head.addWidget(self._count_label)
        head.addStretch(1)
        self.body.addLayout(head)
        self._list_box = QVBoxLayout()
        self._list_box.setSpacing(6)
        self.body.addLayout(self._list_box)

        add_row = QHBoxLayout()
        add_row.setSpacing(8)
        add_files = QPushButton("添加文件")
        add_files.setFont(theme.font(8))
        add_files.setFixedHeight(30)
        add_files.setCursor(Qt.CursorShape.PointingHandCursor)
        add_files.setStyleSheet(
            "QPushButton { color: __ACCENT__; background: transparent;"
            " border: 1px dashed __INK30__; border-radius: 8px; padding: 0 14px; }"
            "QPushButton:hover { background: %s; border-color: %s; }"
            % (theme.accent_rgba(24 / 255), theme.accent_rgba(120 / 255)))
        add_files.clicked.connect(lambda: self._pick_files())
        add_row.addWidget(add_files)
        add_folder = QPushButton("添加文件夹")
        add_folder.setFont(theme.font(8))
        add_folder.setFixedHeight(30)
        add_folder.setCursor(Qt.CursorShape.PointingHandCursor)
        # 次级动作用灰字虚线：和「添加文件」同形但更轻，主次一眼分得开。
        add_folder.setStyleSheet(
            "QPushButton { color: __TEXT__; background: transparent;"
            " border: 1px dashed __INK18__; border-radius: 8px; padding: 0 14px; }"
            "QPushButton:hover { color: __TEXT__; background: __INK8__;"
            " border-color: __INK30__; }")
        add_folder.clicked.connect(lambda: self._pick_folder())
        add_row.addWidget(add_folder)
        hint = _muted("也可以把文件或文件夹拖进页面。", 7.5)
        add_row.addWidget(hint, 1)
        self.body.addLayout(add_row)

        self._status = _muted("", 8)
        self._status.setWordWrap(True)
        self._status.setVisible(False)
        self.body.addWidget(self._status)

        # ---- 预览行 + 详情
        self._preview_row = QWidget()
        preview_box = QHBoxLayout(self._preview_row)
        preview_box.setContentsMargins(0, 0, 0, 0)
        preview_box.setSpacing(8)
        self._preview_label = QLabel()
        self._preview_label.setTextFormat(Qt.TextFormat.RichText)
        self._preview_label.setWordWrap(True)
        self._preview_label.setFont(theme.font(8))
        self._preview_label.setStyleSheet("color: %s;" % theme.TEXT_MUTED.name())
        preview_box.addWidget(self._preview_label, 1)
        self._detail_btn = _ghost("详情", "展开逐文件的输出名与引擎")
        self._detail_btn.clicked.connect(lambda: self._toggle_detail())
        preview_box.addWidget(self._detail_btn)
        self.body.addWidget(self._preview_row)
        self._detail_box = QVBoxLayout()
        self._detail_box.setContentsMargins(0, 0, 0, 0)
        self._detail_box.setSpacing(3)
        self.body.addLayout(self._detail_box)

        # ---- 设置卡
        card = Card()
        self._out_label = _muted("", 8)
        out_row = _SettingRow("输出到")
        out_row.controls.addWidget(self._out_label, 1)
        out_btn = QPushButton("更改")
        out_btn.setFont(theme.font(8.5))
        out_btn.setFixedHeight(28)
        out_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        out_btn.setStyleSheet(
            "QPushButton { color: __TEXT__; background: __INK10__;"
            " border: 1px solid __INK18__; border-radius: 14px;"
            " padding: 0 14px; }"
            "QPushButton:hover { background: __INK20__; }")
        out_btn.clicked.connect(lambda: self._pick_out())
        out_row.controls.addWidget(out_btn)
        card.body.addWidget(out_row)
        card.body.addWidget(_hline())

        self._target = QComboBox()
        self._target.setFont(theme.font(8.5))
        self._target.setFixedHeight(30)
        self._target.setMinimumWidth(150)
        self._target.setCursor(Qt.CursorShape.PointingHandCursor)
        self._target.setStyleSheet(
            "QComboBox { background: __INK10__; border: 1px solid __INK18__;"
            " border-radius: 15px; padding: 0 12px; color: __TEXT__; }"
            "QComboBox QAbstractItemView { background: __CARD__;"
            " color: __TEXT__; selection-background-color: __ACCENT__; }")
        self._target.currentIndexChanged.connect(
            lambda _i, pg=self: pg._on_target_changed(_i))
        self._quality = QSpinBox()
        self._quality.setRange(*QUALITY_RANGE)
        self._quality.setValue(85)
        self._quality.setFont(theme.font(8.5))
        self._quality.setFixedHeight(30)
        self._quality.setMinimumWidth(90)
        self._quality.setStyleSheet(
            "QSpinBox { background: __INK10__; border: 1px solid __INK18__;"
            " border-radius: 8px; padding: 0 8px; color: __TEXT__; }")
        self._quality.valueChanged.connect(
            lambda v, pg=self: pg._on_quality_changed(v))
        type_row = _SettingRow("文件类型")
        type_row.controls.addWidget(self._target)
        self._quality_label = _muted("质量", 8)
        type_row.controls.addWidget(self._quality_label)
        type_row.controls.addWidget(self._quality)
        type_row.controls.addStretch(1)
        card.body.addWidget(type_row)
        card.body.addWidget(_hline())

        name_row = _SettingRow("文件名")
        name_col = QWidget()
        name_box = QVBoxLayout(name_col)
        name_box.setContentsMargins(0, 0, 0, 0)
        name_box.setSpacing(4)
        name_line = QHBoxLayout()
        name_line.setSpacing(8)
        self._rename = _Segmented((("原名", "keep"), ("加后缀", "suffix"),
                                   ("序号", "index")))
        self._rename.changed.connect(
            lambda v, pg=self: pg._on_rename_changed(v))
        name_line.addWidget(self._rename)
        self._suffix_edit = QLineEdit()
        self._suffix_edit.setFont(theme.font(8.5))
        self._suffix_edit.setFixedHeight(30)
        self._suffix_edit.setMinimumWidth(110)
        self._suffix_edit.setPlaceholderText("_converted")
        self._suffix_edit.setStyleSheet(
            "QLineEdit { background: __INK10__; border: 1px solid __INK18__;"
            " border-radius: 8px; padding: 0 8px; color: __TEXT__; }")
        self._suffix_edit.textEdited.connect(
            lambda t, pg=self: pg._on_suffix_changed(t))
        name_line.addWidget(self._suffix_edit)
        name_line.addStretch(1)
        name_box.addLayout(name_line)
        self._example = _muted("", 7.5)
        name_box.addWidget(self._example)
        name_row.controls.addWidget(name_col, 1)
        card.body.addWidget(name_row)
        card.body.addWidget(_hline())
        # TeX 模式的流水线说明：别的模式不需要这行，可见性在 _load_mode_widgets
        # 里按模式切换。
        self._tex_note = _muted(
            "先经 xelatex 编译出 PDF，再按所选类型出图；"
            "本机未装 TeX 时点「开始」会说明。", 8)
        self._tex_note.setWordWrap(True)
        card.body.addWidget(self._tex_note)

        self._img_out_fold = self._build_img_out_fold()
        self._img_fold = self._build_img_fold()
        self._txt_fold = self._build_txt_fold()
        self._fold_line = _hline()
        card.body.addWidget(self._fold_line)
        card.body.addWidget(self._img_out_fold)
        card.body.addWidget(self._img_fold)
        card.body.addWidget(self._txt_fold)
        self.body.addWidget(card)

        # ---- 历史
        history_head = QHBoxLayout()
        history_head.setSpacing(8)
        self._history_toggle = QPushButton()
        self._history_toggle.setCheckable(True)
        self._history_toggle.setChecked(False)
        self._history_toggle.setFont(theme.font(8.5, QFont.Weight.DemiBold))
        self._history_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._history_toggle.setStyleSheet(
            "QPushButton { color: __TEXT__; background: transparent; border: none;"
            " text-align: left; padding: 2px 0; }"
            "QPushButton:hover { color: __SOFT__; }")
        self._history_toggle.toggled.connect(
            lambda on, pg=self: pg._toggle_history(on))
        history_head.addWidget(self._history_toggle)
        self._history_hint = _muted("按批次分组，可撤销整批输出", 8)
        history_head.addWidget(self._history_hint)
        history_head.addStretch(1)
        self._export_btn = _ghost("导出 CSV", "把历史记录导出为 CSV 文件")
        self._export_btn.clicked.connect(lambda: self._export_csv())
        history_head.addWidget(self._export_btn)
        self._history_clear = _ghost("清空", "清空历史记录（不删除已转换的文件）")
        self._history_clear.clicked.connect(lambda: self._clear_history())
        history_head.addWidget(self._history_clear)
        self.body.addLayout(history_head)
        self._history_box = QVBoxLayout()
        self._history_box.setSpacing(6)
        self.body.addLayout(self._history_box)

        self.body.addStretch(1)
        self._load_mode_widgets()
        self._render_list()
        self._render_history()
        self._refresh_header()
        try:
            self._render_preview_now()
        except Exception:
            # 预览是装饰性的：持久化队列非空时启动就会走这里，一个渲染
            # 异常不能连累整个应用起不来（真实事故：escape 未导入 → 启动
            # 即崩）。记日志留证据，页面照常打开。
            log.exception("启动时的预览渲染失败（不影响转换功能）")

    @staticmethod
    def _combo(items) -> QComboBox:
        box = QComboBox()
        box.setFont(theme.font(8.5))
        box.setFixedHeight(30)
        box.setCursor(Qt.CursorShape.PointingHandCursor)
        box.setStyleSheet(
            "QComboBox { background: __INK10__; border: 1px solid __INK18__;"
            " border-radius: 15px; padding: 0 12px; color: __TEXT__; }"
            "QComboBox QAbstractItemView { background: __CARD__;"
            " color: __TEXT__; selection-background-color: __ACCENT__; }")
        for label, value in items:
            box.addItem(label, value)
        return box

    @staticmethod
    def _spin(minimum: int, maximum: int) -> QSpinBox:
        box = QSpinBox()
        box.setRange(minimum, maximum)
        box.setFont(theme.font(8.5))
        box.setFixedHeight(30)
        box.setMinimumWidth(90)
        box.setStyleSheet(
            "QSpinBox { background: __INK10__; border: 1px solid __INK18__;"
            " border-radius: 8px; padding: 0 8px; color: __TEXT__; }")
        return box

    @staticmethod
    def _line_edit(placeholder: str = "") -> QLineEdit:
        edit = QLineEdit()
        edit.setFont(theme.font(8.5))
        edit.setFixedHeight(30)
        edit.setPlaceholderText(placeholder)
        edit.setStyleSheet(
            "QLineEdit { background: __INK10__; border: 1px solid __INK18__;"
            " border-radius: 8px; padding: 0 8px; color: __TEXT__; }")
        return edit

    @staticmethod
    def _alone(widget: QWidget) -> QHBoxLayout:
        """把单个控件包成左对齐的一行（折叠组行内容的样子）。"""
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(widget)
        row.addStretch(1)
        return row

    def _build_img_out_fold(self) -> _FoldGroup:
        """图片输出折叠组（仅 doc 模式）：压缩是转换写盘时的编码参数。"""
        self._doc_compress = Switch()
        self._doc_compress.toggled.connect(
            lambda *a, pg=self: pg._on_doc_img_changed())
        self._doc_cap = self._combo([(label, value)
                                     for label, value in SIZE_PRESETS])
        self._doc_cap.currentIndexChanged.connect(
            lambda *a, pg=self: pg._on_doc_img_changed())
        cap_row = QHBoxLayout()
        cap_row.setSpacing(8)
        cap_row.addWidget(self._doc_compress)
        cap_row.addWidget(self._doc_cap)
        cap_row.addStretch(1)
        cap_holder = QWidget()
        cap_holder.setLayout(cap_row)
        row = _SettingRow("文件压缩")
        row.controls.addWidget(cap_holder, 1)
        fold = _FoldGroup("图片输出", [row])
        fold.set_summary("不压缩 · 仅对图片目标生效")
        return fold

    def _build_img_fold(self) -> _FoldGroup:
        """图片处理折叠组（仅 proc 模式显示）。"""
        self._img_compress = Switch()
        self._img_compress.toggled.connect(lambda *a, pg=self: pg._on_img_changed())
        self._img_cap = self._combo([(label, value)
                                     for label, value in SIZE_PRESETS])
        self._img_cap.currentIndexChanged.connect(lambda *a, pg=self: pg._on_img_changed())
        cap_row = QHBoxLayout()
        cap_row.setSpacing(8)
        cap_row.addWidget(self._img_compress)
        cap_row.addWidget(self._img_cap)
        cap_row.addStretch(1)
        cap_holder = QWidget()
        cap_holder.setLayout(cap_row)

        self._img_rotate = self._combo((("0°", 0), ("90°", 90),
                                        ("180°", 180), ("270°", 270)))
        self._img_rotate.currentIndexChanged.connect(lambda *a, pg=self: pg._on_img_changed())
        rotate_holder = QWidget()
        rotate_holder.setLayout(self._alone(self._img_rotate))

        self._img_flip = self._combo((("无", "none"), ("水平", "h"), ("垂直", "v")))
        self._img_flip.currentIndexChanged.connect(lambda *a, pg=self: pg._on_img_changed())
        flip_holder = QWidget()
        flip_holder.setLayout(self._alone(self._img_flip))

        self._img_filter = self._combo((("无", "none"), ("灰度", "gray"),
                                        ("锐化", "sharpen"), ("模糊", "blur"),
                                        ("浮雕", "emboss")))
        self._img_filter.currentIndexChanged.connect(lambda *a, pg=self: pg._on_img_changed())
        filter_holder = QWidget()
        filter_holder.setLayout(self._alone(self._img_filter))

        self._img_brightness = self._spin(*BRIGHTNESS_RANGE)
        self._img_brightness.valueChanged.connect(lambda *a, pg=self: pg._on_img_changed())
        brightness_holder = QWidget()
        brightness_holder.setLayout(self._alone(self._img_brightness))

        self._img_contrast = self._spin(*CONTRAST_RANGE)
        self._img_contrast.valueChanged.connect(lambda *a, pg=self: pg._on_img_changed())
        contrast_holder = QWidget()
        contrast_holder.setLayout(self._alone(self._img_contrast))

        self._img_mark = Switch()
        self._img_mark.toggled.connect(lambda *a, pg=self: pg._on_img_changed())
        self._img_mark_text = self._line_edit("右下角水印文字")
        self._img_mark_text.setMinimumWidth(150)
        self._img_mark_text.textEdited.connect(lambda *a, pg=self: pg._on_img_changed())
        mark_row = QHBoxLayout()
        mark_row.setSpacing(8)
        mark_row.addWidget(self._img_mark)
        mark_row.addWidget(self._img_mark_text, 1)
        mark_holder = QWidget()
        mark_holder.setLayout(mark_row)

        rows = []
        for title, widget in (("文件压缩", cap_holder), ("旋转", rotate_holder),
                              ("翻转", flip_holder), ("滤镜", filter_holder),
                              ("亮度", brightness_holder),
                              ("对比度", contrast_holder), ("水印", mark_holder)):
            row = _SettingRow(title)
            row.controls.addWidget(widget, 1)
            rows.append(row)
        return _FoldGroup("图片处理", rows)

    def _build_txt_fold(self) -> _FoldGroup:
        """文本处理折叠组（仅 proc 模式显示）。"""
        self._txt_find = self._line_edit("查找")
        self._txt_replace = self._line_edit("替换为")
        self._txt_regex = QCheckBox("正则")
        self._txt_regex.setFont(theme.font(8.5))
        for signal in (self._txt_find.textEdited, self._txt_replace.textEdited,
                       self._txt_regex.toggled):
            signal.connect(lambda *a, pg=self: pg._on_txt_changed())
        find_row = QHBoxLayout()
        find_row.setSpacing(8)
        find_row.addWidget(self._txt_find, 1)
        find_row.addWidget(self._txt_replace, 1)
        find_row.addWidget(self._txt_regex)
        find_holder = QWidget()
        find_holder.setLayout(find_row)

        self._txt_strip = Switch()
        self._txt_strip.toggled.connect(lambda *a, pg=self: pg._on_txt_changed())
        strip_holder = QWidget()
        strip_holder.setLayout(self._alone(self._txt_strip))

        self._txt_collapse = Switch()
        self._txt_collapse.toggled.connect(lambda *a, pg=self: pg._on_txt_changed())
        collapse_holder = QWidget()
        collapse_holder.setLayout(self._alone(self._txt_collapse))

        self._txt_eol = self._combo((("保持原样", "keep"), ("统一 LF", "lf"),
                                     ("统一 CRLF", "crlf")))
        self._txt_eol.currentIndexChanged.connect(lambda *a, pg=self: pg._on_txt_changed())
        eol_holder = QWidget()
        eol_holder.setLayout(self._alone(self._txt_eol))

        rows = []
        for title, widget in (("查找替换", find_holder),
                              ("去行尾空白", strip_holder),
                              ("折叠空行", collapse_holder), ("换行符", eol_holder)):
            row = _SettingRow(title)
            row.controls.addWidget(widget, 1)
            rows.append(row)
        return _FoldGroup("文本处理", rows)

    # ------------------------------------------------------------ 设置存取
    def _load_modes(self) -> None:
        """把 settings.convert_modes 读进内存；坏值回默认，老设置无损迁移。"""
        raw = self._settings.convert_modes
        if not isinstance(raw, dict):
            raw = {}
        seed_dir = (self._settings.convert_dir or "").strip()
        seed_target = (self._settings.convert_target or "").strip().lower()
        for key, _name in MODES:
            state = self._modes[key]
            data = raw.get(key)
            data = data if isinstance(data, dict) else {}
            state.dir = str(data.get("dir") or "")
            target = str(data.get("target") or "").lower()
            if target not in _target_ids(key):
                target = ""
            if key == "doc":
                # 老用户只有一份 convert_dir/convert_target：doc 模式缺省时
                # 拿来当种子，升级后输出目录和格式不丢。
                if not state.dir:
                    state.dir = seed_dir
                if not target and seed_target in _target_ids("doc"):
                    target = seed_target
            state.target = target or _target_ids(key)[0]
            try:
                quality = int(data.get("quality"))
            except (TypeError, ValueError):
                quality = 85
            state.quality = max(1, min(100, quality))
            rename = str(data.get("rename") or "")
            state.rename = (rename if rename in ("keep", "suffix", "index")
                            else "suffix")
            # 处理模式的产物是「处理过的副本」，后缀和转换模式区分开。
            state.suffix = str(data.get("suffix") or (
                PROC_DEFAULT_SUFFIX if key == "proc" else "_converted"))
            state.img = coerce_img(data.get("img"))
            state.txt = coerce_txt(data.get("txt"))
            raw_files = data.get("files")
            raw_files = raw_files if isinstance(raw_files, list) else []
            kept: list[Path] = []
            for item in raw_files:
                try:
                    path = Path(str(item))
                except (TypeError, ValueError):
                    continue
                # 上次会话的队列只恢复还存在的文件：被删掉/移走的文件留在
                # 队列里只会变成一条注定失败的记录。
                if path.is_file():
                    kept.append(path)
            if len(raw_files) - len(kept):
                log.info("模式 %s 的上次队列有 %d 个文件已不存在，未恢复",
                         key, len(raw_files) - len(kept))
            state.files = kept

    def _dump_modes(self) -> dict:
        out = {}
        for key, state in self._modes.items():
            out[key] = {
                "dir": state.dir,
                "target": state.target,
                "quality": int(state.quality),
                "rename": state.rename,
                "suffix": state.suffix,
                "files": [str(path) for path in state.files],
                "img": dict(state.img),
                "txt": dict(state.txt),
            }
        return out

    def _save_modes(self) -> None:
        self._settings.convert_modes = self._dump_modes()
        self._save()

    def _save(self) -> None:
        """设置写不进磁盘不是致命错误，但不能悄无声息。"""
        try:
            self._settings.save()
        except OSError as exc:
            log.warning("转换页的设置没能保存：%s", exc)

    def _out_dir(self, mode: str | None = None) -> Path:
        state = self._modes[mode or self._mode]
        raw = (state.dir or "").strip()
        return Path(raw) if raw else paths.data_dir() / "Converted"

    def _tex_source_dir(self, files: list[Path]) -> Path:
        """TeX 模式「与源文件同目录」：取队列文件的公共父目录。

        队列里文件夹混着来时退回第一个文件的目录——写散到多个目录会让
        「一次批次」的结果无处可看；没有文件时回落到默认输出目录。
        """
        if not files:
            return paths.data_dir() / "Converted"
        parents = {p.resolve().parent for p in files}
        return parents.pop() if len(parents) == 1 else files[0].resolve().parent

    def _out_display(self, mode: str | None = None) -> tuple[str, Path]:
        """输出到那一行的 (显示文本, 实际目录)。

        TeX 模式没手填目录时按「与源文件同目录」处理，显示语义而不是
        一个看起来像默认值的路径。
        """
        mode = mode or self._mode
        state = self._modes[mode]
        if mode == "tex" and not (state.dir or "").strip():
            actual = self._tex_source_dir(state.files)
            return "与源文件同目录", actual
        actual = self._out_dir(mode)
        return _short(actual), actual

    # ------------------------------------------------------------ 模式切换
    def _switch_mode(self, mode: str) -> None:
        if mode == self._mode or mode not in self._modes:
            return
        self._mode = mode
        # 程序化切换也要让页签选中态跟上：真实点击时 Qt 已把按钮置选，
        # 这里再设一次是无害幂等，防的是绕过点击的调用路径。
        self._mode_tabs.set_value(mode)
        self._load_mode_widgets()
        self._render_list()
        self._refresh_header()
        self._render_preview_now()

    def _load_mode_widgets(self) -> None:
        """把当前模式的设置回填到控件；_loading 压住信号，回填不算用户改动。"""
        state = self._modes[self._mode]
        self._loading = True
        try:
            self._fill_targets(state.target)
            self._quality.setValue(int(state.quality))
            self._rename.set_value(state.rename)
            self._suffix_edit.setText(state.suffix)
            self._suffix_edit.setEnabled(state.rename == "suffix")
            img = state.img
            self._img_compress.setChecked(bool(img.get("max_bytes")))
            self._select_data(self._img_cap,
                              int(img.get("max_bytes") or SIZE_PRESETS[1][1]))
            self._img_cap.setEnabled(bool(img.get("max_bytes")))
            self._select_data(self._img_rotate, int(img.get("rotate") or 0))
            self._select_data(self._img_flip, str(img.get("flip") or "none"))
            self._select_data(self._img_filter, str(img.get("filter") or "none"))
            self._img_brightness.setValue(int(img.get("brightness") or 100))
            self._img_contrast.setValue(int(img.get("contrast") or 100))
            watermark = str(img.get("watermark") or "")
            self._img_mark.setChecked(bool(watermark.strip()))
            self._img_mark_text.setText(watermark)
            self._img_mark_text.setEnabled(self._img_mark.isChecked())
            txt = state.txt
            self._txt_find.setText(str(txt.get("find") or ""))
            self._txt_replace.setText(str(txt.get("replace") or ""))
            self._txt_regex.setChecked(bool(txt.get("regex")))
            self._txt_strip.setChecked(bool(txt.get("strip_trailing")))
            self._txt_collapse.setChecked(bool(txt.get("collapse_blank")))
            self._select_data(self._txt_eol, str(txt.get("eol") or "keep"))
            self._img_out_fold.setVisible(self._mode == "doc")
            self._img_fold.setVisible(self._mode == "proc")
            self._txt_fold.setVisible(self._mode == "proc")
            self._fold_line.setVisible(self._mode in ("doc", "proc"))
            self._tex_note.setVisible(self._mode == "tex")
            self._doc_compress.setChecked(bool(img.get("max_bytes")))
            self._select_data(self._doc_cap,
                              int(img.get("max_bytes") or SIZE_PRESETS[1][1]))
            self._doc_cap.setEnabled(bool(img.get("max_bytes")))
            self._img_out_fold.set_summary(
                ("压缩 ≤%s · 仅对图片目标生效"
                 % _size(int(img["max_bytes"]))) if img.get("max_bytes")
                else "不压缩 · 仅对图片目标生效")
            label, tip = self._out_display()
            self._out_label.setText(label)
            self._out_label.setToolTip(str(tip))
            self._update_example()
            self._set_status("")
        finally:
            self._loading = False

    def _fill_targets(self, wanted: str) -> None:
        self._target.blockSignals(True)
        try:
            self._target.clear()
            first = True
            for _group, items in MODE_TARGETS[self._mode]:
                if not first:
                    self._target.insertSeparator(self._target.count())
                first = False
                for label, value in items:
                    self._target.addItem(label, value)
            self._select_data(self._target, wanted)
        finally:
            # 中途抛异常时若没复位，之后用户改格式就再也存不下来了。
            self._target.blockSignals(False)
        self._quality_row_visible()

    def _quality_row_visible(self) -> None:
        shown = str(self._target.currentData() or "") in QUALITY_TARGETS
        self._quality_label.setVisible(shown)
        self._quality.setVisible(shown)

    @staticmethod
    def _select_data(box: QComboBox, value) -> None:
        for index in range(box.count()):
            if box.itemData(index) == value:
                box.setCurrentIndex(index)
                return

    # ------------------------------------------------------------ 文件区
    def _drop_candidates(self, mime) -> list[Path]:
        out = []
        if mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile():
                    out.append(Path(url.toLocalFile()))
        return out

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        # 覆盖 DropArea 的版本：页面级拖入要收文件夹，不只是文件。
        if any(item.exists() for item in self._drop_candidates(event.mimeData())):
            event.acceptProposedAction()
            self._hot = True
            self.update()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if self._drop_candidates(event.mimeData()):
            event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._hot = False
        self.update()

    def dropEvent(self, event) -> None:  # noqa: N802
        items = self._drop_candidates(event.mimeData())
        self._hot = False
        self.update()
        if items:
            event.acceptProposedAction()
            self._add_paths(items)

    def _pick_files(self) -> None:
        files, _selected = QFileDialog.getOpenFileNames(self, "选择要转换的文件")
        if files:
            self._add_paths(files)

    def _pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择要转换的文件夹",
                                                  str(self._out_dir()))
        if folder:
            self._add_paths([folder])

    def _add_paths(self, items) -> None:
        if self._workers.get(self._mode) is not None:
            return
        files, skipped, overflow = iter_supported(items, self._mode)
        state = self._modes[self._mode]
        have = set(state.files)
        added = [path for path in files if path not in have]
        if not added and not overflow:
            if skipped:
                self._set_status("没有可加入的文件：%d 个文件的格式"
                                 "不被当前模式支持。" % skipped, warn=True)
            return
        state.files.extend(added)
        for path in added:
            state.state[path] = "wait"
            state.note.pop(path, None)
        bits = []
        if added:
            bits.append("已加入 %d 个文件" % len(added))
        if skipped:
            bits.append("跳过 %d 个不支持的" % skipped)
        if overflow:
            bits.append("已达 %d 个上限，多余的没有加入" % MAX_QUEUE)
            log.warning("模式 %s 的文件队列达到上限 %d", self._mode, MAX_QUEUE)
        self._set_status("，".join(bits), warn=bool(overflow))
        self._render_list()
        self._refresh_header()
        self._save_modes()
        self._update_preview()

    def _set_status(self, text: str, warn: bool = False) -> None:
        self._status.setText(text)
        self._status.setStyleSheet(
            "color: %s;" % (theme.WARN if warn else theme.TEXT_MUTED).name())
        self._status.setVisible(bool(text))

    def _remove_file(self, path) -> None:
        """把一个文件移出队列。只动列表，不动磁盘。"""
        if self._workers.get(self._mode) is not None:
            return
        try:
            target = Path(path)
        except TypeError:
            return
        state = self._modes[self._mode]
        if target not in state.files:
            return
        state.files.remove(target)
        state.state.pop(target, None)
        state.note.pop(target, None)
        self._render_list()
        self._refresh_header()
        self._save_modes()
        self._update_preview()

    def _clear_files(self) -> None:
        state = self._modes[self._mode]
        if self._workers.get(self._mode) is not None or not state.files:
            return
        box = QMessageBox(
            QMessageBox.Icon.Question, "清空列表",
            "把 %d 个文件移出转换列表？\n\n原文件和已经转换好的结果都不会被删除。"
            % len(state.files), parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        yes = box.addButton("清空", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not yes:
            return
        state.files.clear()
        state.state.clear()
        state.note.clear()
        self._render_list()
        self._refresh_header()
        self._save_modes()
        self._update_preview()

    def _render_list(self) -> None:
        state = self._modes[self._mode]
        _drop_layout(self._list_box)
        self._count_label.setText("%d 个" % len(state.files))
        if not state.files:
            self._list_box.addWidget(EmptyState("还没有添加文件", ""))
            return
        can_remove = self._workers.get(self._mode) is None
        for path in state.files:
            st = state.state.get(path, "wait")
            note = state.note.get(path, "")
            try:
                size = path.stat().st_size
            except OSError as exc:
                # 文件可能在排队期间被删掉/改名；显示 0 B 什么也说明不了。
                log.warning("读不到 %s 的大小：%s", path.name, exc)
                size = 0
            label, color = self._status_text(path, st, note)
            row = _QueueRow(path, _size(size), label, color, can_remove)
            # 连 lambda 而不是绑定方法：PySide6 对「信号 → 别的 QObject 的
            # 绑定方法」这条路径在 emit 时偶发不派发（连接在、收不到），
            # lambda 由发送方持有引用，行为是确定的。
            row.removed.connect(lambda p, pg=self: pg._remove_file(p))
            self._list_box.addWidget(row)

    def _status_text(self, path: Path, st: str, note: str):
        """行的右侧注记：排队中的文件预先标出「需外部引擎」。"""
        if st == "wait":
            if self._needs_external(path):
                return "需外部引擎", theme.WARN
            return _STATE_TEXT[st], None
        color = theme.DANGER if st == "failed" else None
        text = _STATE_TEXT.get(st, st)
        if note:
            text = "%s：%s" % (text, note)
        return text, color

    # ------------------------------------------------------------ 预览
    def _needs_external(self, path: Path) -> bool:
        """内置引擎做不了这件事吗（外部引擎能不能做，点「开始」才验证）。"""
        if self._mode == "tex":
            return not _TexTool.ready()
        engine = self._engine_for(self._mode)
        if engine is None:
            return False
        target = _effective_target(path, self._mode,
                                   self._modes[self._mode].target)
        return not engine.builtin.supports(path, target)

    def _update_preview(self) -> None:
        """同步重算预览：队列/选项一变就算，不等事件循环。

        重算是纯计算（stat 源文件、读小于 2MB 的文本数替换命中、查内置
        引擎能力表），不写盘不起进程；同步做换来「改完立刻见结果」，也
        避免了定时器在对象销毁边界上触发的那类问题。
        """
        self._render_preview_now()

    def _toggle_detail(self) -> None:
        self._detail_open = not self._detail_open
        self._detail_btn.setText("收起" if self._detail_open else "详情")
        self._render_preview_now()

    def _render_preview_now(self) -> None:
        state = self._modes[self._mode]
        files = state.files
        _drop_layout(self._detail_box)
        if not files:
            self._preview_row.hide()
            self._detail_open = False
            self._detail_btn.setText("详情")
            return
        self._preview_row.show()
        state_target = state.target
        target_of = (lambda p: _effective_target(p, self._mode, state_target))
        plan = plan_names(files, rule=state.rename, suffix=state.suffix,
                          target=target_of)
        total_in = 0
        for path in files:
            try:
                total_in += path.stat().st_size
            except OSError:
                continue
        parts = ["将生成 %d 个文件" % len(plan), "输入 %s" % _size(total_in)]
        if self._mode in ("doc", "proc"):
            bound = self._compression_bound(files, state.img)
            if bound:
                parts.append("→ ≤ %s" % bound)
        warn = sum(1 for path, _name in plan if self._needs_external(path))
        text = html.escape(" · ".join(parts))
        if warn:
            text += " · <span style='color:%s'>%d 项需外部引擎</span>" % (
                theme.WARN.name(), warn)
        self._preview_label.setText(text)
        self._update_example()
        self._img_fold.set_summary(mode_img_summary(state.img))
        hits = count_hits(files, state.txt) if self._mode == "proc" else None
        self._txt_fold.set_summary(mode_txt_summary(state.txt, hits))
        if self._detail_open:
            shown = 0
            for path, out_name in plan:
                if shown >= _DETAIL_LIMIT:
                    self._detail_box.addWidget(_muted(
                        "…其余 %d 项没有列出" % (len(plan) - shown), 7.5))
                    break
                self._detail_box.addWidget(
                    self._detail_label(path, out_name,
                                       _effective_target(path, self._mode,
                                                         state_target)))
                shown += 1

    @staticmethod
    def _compression_bound(files, img: dict) -> str:
        """压缩开启且队列里有图片时，输出上界 = 单文件上限 × 图片数。

        只有这条规则能廉价地给出确定的界；JPG 质量对体积的影响没法不算
        就估，宁可省略也不要瞎估。
        """
        cap = img.get("max_bytes")
        if not cap:
            return ""
        count = sum(1 for path in files
                    if path.suffix.lower().lstrip(".") in _IMAGE_EXTS)
        return _size(int(cap) * count) if count else ""

    def _engine_line(self, path: Path, target: str) -> tuple[str, str, bool]:
        """详情里每行的引擎标注：(引擎, 说明, 是否警告)。"""
        if self._mode == "tex":
            if _TexTool.ready():
                return "xelatex", "", False
            return "xelatex", "未找到 xelatex，点「开始」时说明原因", True
        engine = self._engine_for(self._mode)
        if engine is not None and engine.builtin.supports(path, target):
            return engine.builtin.label, "", False
        if (engine is not None and engine.external is not None
                and engine.external.available()):
            # 不起探测进程去问外部引擎「行不行」：预览是纯计算，真实能力
            # 以点「开始」后的转换结果为准。
            return "外部引擎", "由外部引擎处理", False
        return ("需外部引擎", "当前没有可用的外部引擎，点「开始」时说明原因",
                True)

    def _detail_label(self, path: Path, out_name: str, target: str) -> QLabel:
        engine, note, warn = self._engine_line(path, target)
        bits = ["%s → %s" % (html.escape(path.name), html.escape(out_name)),
                html.escape(engine)]
        if note:
            bits.append(html.escape(note))
        if (not warn and target in ("png", "jpg", "jpeg", "webp")
                and path.suffix.lower() == ".pdf"):
            bits.append("PDF 按页生成，可能不止一个文件")
        label = QLabel()
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setFont(theme.font(7.5))
        color = theme.WARN.name() if warn else theme.TEXT_MUTED.name()
        label.setText("<span style='color:%s'>%s</span>" % (color, " · ".join(bits)))
        return label

    def _update_example(self) -> None:
        state = self._modes[self._mode]
        sample = (state.files[0] if state.files
                  else Path(_HINT_SAMPLE.get(self._mode, "课表截图.png")))
        plan = plan_names([sample], rule=state.rename, suffix=state.suffix,
                          target=_effective_target(sample, self._mode,
                                                   state.target))
        self._example.setText("%s → %s" % (sample.name, plan[0][1]))

    # ------------------------------------------------------------ 设置卡
    def _on_target_changed(self, _index: int) -> None:
        if self._loading:
            return
        value = self._target.currentData()
        if not value:
            return
        state = self._modes[self._mode]
        state.target = str(value)
        self._quality_row_visible()
        self._save_modes()
        self._render_list()          # 行上的「需外部引擎」注记随目标变
        self._update_preview()

    def _on_quality_changed(self, value: int) -> None:
        if self._loading:
            return
        self._modes[self._mode].quality = int(value)
        self._save_modes()

    def _on_rename_changed(self, value: str) -> None:
        if self._loading:
            return
        state = self._modes[self._mode]
        state.rename = str(value)
        self._suffix_edit.setEnabled(state.rename == "suffix")
        self._save_modes()
        self._update_preview()

    def _on_suffix_changed(self, text: str) -> None:
        if self._loading:
            return
        self._modes[self._mode].suffix = text
        self._save_modes()
        self._update_preview()

    def _on_img_changed(self, *_args) -> None:
        if self._loading:
            return
        state = self._modes["proc"]
        state.img["max_bytes"] = (int(self._img_cap.currentData())
                                  if self._img_compress.isChecked() else None)
        self._img_cap.setEnabled(self._img_compress.isChecked())
        state.img["rotate"] = int(self._img_rotate.currentData() or 0)
        state.img["flip"] = str(self._img_flip.currentData() or "none")
        state.img["filter"] = str(self._img_filter.currentData() or "none")
        state.img["brightness"] = int(self._img_brightness.value())
        state.img["contrast"] = int(self._img_contrast.value())
        state.img["watermark"] = (self._img_mark_text.text().strip()
                                  if self._img_mark.isChecked() else "")
        self._img_mark_text.setEnabled(self._img_mark.isChecked())
        self._img_fold.set_summary(mode_img_summary(state.img))
        self._save_modes()
        self._update_preview()

    def _on_doc_img_changed(self, *_args) -> None:
        if self._loading:
            return
        state = self._modes["doc"]
        state.img["max_bytes"] = (int(self._doc_cap.currentData())
                                  if self._doc_compress.isChecked() else None)
        self._doc_cap.setEnabled(self._doc_compress.isChecked())
        self._img_out_fold.set_summary(
            ("压缩 ≤%s · 仅对图片目标生效" % _size(int(state.img["max_bytes"])))
            if state.img.get("max_bytes")
            else "不压缩 · 仅对图片目标生效")
        self._save_modes()
        self._update_preview()

    def _on_txt_changed(self, *_args) -> None:
        if self._loading:
            return
        state = self._modes["proc"]
        state.txt["find"] = self._txt_find.text()
        state.txt["replace"] = self._txt_replace.text()
        state.txt["regex"] = self._txt_regex.isChecked()
        state.txt["strip_trailing"] = self._txt_strip.isChecked()
        state.txt["collapse_blank"] = self._txt_collapse.isChecked()
        state.txt["eol"] = str(self._txt_eol.currentData() or "keep")
        self._save_modes()
        self._update_preview()

    def _pick_out(self) -> None:
        _label_text, start = self._out_display()
        folder = QFileDialog.getExistingDirectory(self, "选择输出目录",
                                                  str(start))
        if not folder:
            return
        self._modes[self._mode].dir = folder
        self._out_label.setText(_short(Path(folder)))
        self._out_label.setToolTip(folder)
        self._save_modes()

    # ------------------------------------------------------------ 插件/引擎
    def set_plugin(self, plugin_id: str, view_id: str = "") -> None:
        """切到某个插件的转换页。

        v7 的目标格式表由页面按模式写死，插件不再声明 targets；插件清单里
        的 `requires` 仍然驱动外部引擎的查找与「重新准备」。
        """
        self._plugin_id = plugin_id
        self._view_id = view_id or "convert"
        # 插件换了，旧探测结果全部作废：不同插件可以声明不同的运行时，
        # 沿用旧缓存会把上一个插件的引擎当成这一个的。
        self._engines.clear()
        self._render_list()
        self._update_preview()

    def _engine_for(self, mode: str):
        """按（模式, 插件）缓存探测结果。

        探测会真的起一个子进程（最长 10 秒），切页签不该反复付这个代价；
        tex 模式不用它（走 xelatex）。
        """
        if mode == "tex":
            return None
        key = (mode, self._plugin_id)
        if key not in self._engines:
            self._engines[key] = convert_service.select(
                self._runtime_ids(), owner=self._plugin_id or "")
        return self._engines[key]

    def _detect_engine(self, force: bool = False) -> None:
        """「重新准备」之后强制重探；平时只是让预览把引擎标注刷一遍。"""
        if force:
            self._engines.clear()
        self._render_list()
        self._update_preview()

    def _requirements(self) -> tuple:
        """本条页面对应插件声明的外部程序；读不到就是空。"""
        if self.registry is None or not self._plugin_id:
            return ()
        try:
            manifests = self.registry.manifests()
        except Exception as exc:       # noqa: BLE001 - 清单坏了不该让页面崩
            log.warning("读插件清单失败：%s", exc)
            return ()
        for manifest in manifests:
            if getattr(manifest, "id", "") == self._plugin_id:
                return tuple(getattr(manifest, "requires", ()) or ())
        return ()

    def _runtime_ids(self) -> list[str]:
        """交给查找流程的运行时 id：清单说了算，没声明时是空列表。"""
        return [r.id for r in self._requirements() if getattr(r, "id", "")]

    def _missing_requirement(self):
        """当前系统适用、且还没准备好的那条依赖；没有就返回 None。"""
        try:
            from ...hub import runtime
        except Exception as exc:       # noqa: BLE001 - 导入失败按「没装」处理
            log.warning("读运行时记录失败：%s", exc)
            return None
        for requirement in self._requirements():
            if not requirement.applies():
                continue
            try:
                if runtime.executable(
                        requirement.id,
                        owner=requirement.owner or (self._plugin_id or "")) is not None:
                    continue
            except Exception as exc:   # noqa: BLE001 - 记录坏了就当没装
                log.warning("读运行时记录失败：%s", exc)
            return requirement
        return None

    def _start_blocked(self) -> None:
        """两个引擎都不可用：内置引擎加载失败（缺 Qt 组件），也没有外部引擎。"""
        requirement = self._missing_requirement()
        if requirement is not None:
            text = translate(
                "内置转换引擎没能加载，也没有可用的外部引擎。\n\n"
                "这个插件的转换格式需要外部引擎，点「重新准备」再试一次。")
        else:
            # 没有声明的运行时却让人去「指定程序」是死路：手动入口已经不
            # 存在了。这里只说明现状和能走的路。
            text = translate(
                "内置转换引擎没能加载，也没有可用的外部引擎。\n\n"
                "当前页面没有声明可自动准备的运行时；可以在插件中心确认转换"
                "插件已经启用，或换一台装好转换程序的机器。")
        box = QMessageBox(
            QMessageBox.Icon.Information, translate("转换引擎不可用"),
            text, parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        retry = None
        if requirement is not None:
            retry = box.addButton(translate("重新准备"),
                                  QMessageBox.ButtonRole.AcceptRole)
        box.addButton(translate("取消"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if retry is None or box.clickedButton() is not retry:
            return
        from ..prepare import prepare_requirement
        path = prepare_requirement(self, requirement)
        if path is None:
            # 取消或已经失败：prepare_requirement 自己说明过原因，别追问第二次。
            return
        self._detect_engine(force=True)
        engine = self._engine_for(self._mode)
        if engine is None or not engine.available():
            # 文件到位了却没过探测（被杀软隔离、架构不对、半截下载）。不给
            # 这一条的话，用户点完「重新准备」还是什么都发生不了。
            log.warning("依赖 %s 已准备但仍未通过探测：%s", requirement.id, path)
            self._warn_plain(
                translate("转换程序还是用不了"),
                translate("程序已经下载到 %s，但启动检测没有通过。"
                          "可能是安全软件拦截，或系统架构不匹配。" % path))

    def _warn_plain(self, title: str, text: str) -> None:
        box = QMessageBox(QMessageBox.Icon.Warning, title, text, parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.exec()

    # ------------------------------------------------------------ 页头动作
    def _refresh_header(self) -> None:
        state = self._modes[self._mode]
        # 不能用 isRunning()：`start()` 之后到线程真正起来之间有一段空窗，
        # 用 isRunning() 判断会让「停止」在整个转换期间都点不动。
        busy = self._workers.get(self._mode) is not None
        # 没有转换程序时「开始」仍然可点：点了会解释原因并给一次重新准备的
        # 入口。禁用按钮只会让用户以为页面坏了。
        self._start_btn.setEnabled(not busy and bool(state.files))
        self._stop_btn.setEnabled(busy)
        self._clear_btn.setEnabled(bool(state.files) and not busy)
        self._target.setEnabled(not busy)
        self._history_clear.setEnabled(bool(self._history)
                                       and not any(self._workers.values()))
        # 空闲时副标题留空：引擎名与版本只在历史记录里出现一次就够。
        if not busy:
            self.subtitle.setText("")

    def _start_all(self) -> None:
        mode = self._mode
        # 每个模式的「开始」只管自己：页签之间互不阻塞，也互不误伤。
        if self._workers.get(mode) is not None:
            return
        state = self._modes[mode]
        if not state.files:
            QMessageBox.information(self, "还没有文件",
                                    "先用「添加文件」挑几个要转换的文件。")
            return
        if mode == "tex":
            tool = _TexTool()
            if not tool.ready():
                self._warn_plain(
                    translate("TeX 编译不可用"),
                    translate("没有找到 xelatex。请先安装 TeX Live（或 MacTeX），"
                              "装好后再试一次。"))
                return
            engine_label = tool.label
        else:
            engine = self._engine_for(mode)
            if engine is None or not engine.available():
                self._start_blocked()
                return
            tool = engine
            engine_label = engine.label
        target = state.target
        if not target:
            log.warning("模式 %s 没有可用的目标格式", mode)
            return
        out_dir = self._out_dir(mode)
        if mode == "tex" and not (state.dir or "").strip():
            # TeX 默认写回源文件目录；用户手填了目录就尊重手填值。
            out_dir = self._tex_source_dir(state.files)
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, "输出目录不可用", str(exc))
            return

        # 选项对象按契约传给引擎：is_active() 为假就传 None（编码质量不算
        # 「处理」，引擎侧对 None 有自己的默认值）。处理模式两组都收集，
        # 引擎对不适用的那类（文本选项碰图片、反之）本来就无视。
        image = text = None
        if mode == "doc":
            image = build_image_options(state.img, state.quality)
            if not image.is_active():
                image = None
        elif mode == "proc":
            image = build_image_options(state.img, state.quality)
            if not image.is_active():
                image = None
            text = build_text_options(state.txt)
            if not text.is_active():
                text = None

        for path in state.files:
            state.state[path] = "wait"
            state.note.pop(path, None)
        self._render_list()
        self._set_status("")
        cancel = threading.Event()
        # 处理模式的目标跟着各文件后缀走（"same" 只是下拉占位）。
        jobs = [convert_service.Job(
                    source=p,
                    target=str(_effective_target(p, mode, state.target)))
                for p in state.files]
        worker = _Worker(tool, jobs, out_dir, cancel, image=image, text=text,
                         parent=self)
        worker.mode = mode
        worker.target = ("原格式" if mode == "proc" else str(target))
        worker.engine_label = engine_label
        worker.batch_id = uuid.uuid4().hex[:12]
        worker.one_started.connect(self._on_one_started)
        worker.one_done.connect(self._on_one)
        worker.failed.connect(self._on_failed)
        # 必须连到 Page 的绑定方法上：连裸 lambda 时 Qt 找不到接收方对象，
        # 会退化成「发信号的线程里直接执行」，那就在工作线程里碰控件了。
        worker.finished.connect(self._on_finished)
        self._workers[mode] = worker
        self._cancels[mode] = cancel
        self._pending[mode] = []
        self._refresh_header()
        if mode == self._mode:
            self.subtitle.setText("0 / %d" % len(jobs))
        worker.start()

    def _stop_all(self) -> None:
        cancel = self._cancels.get(self._mode)
        if cancel is not None:
            cancel.set()
        self._stop_btn.setEnabled(False)

    # ------------------------------------------------------------ 进度
    def _on_one_started(self, job) -> None:
        if self._closed:
            return
        worker = self.sender()
        mode = getattr(worker, "mode", self._mode)
        source = Path(getattr(job, "source", "") or "")
        if not source.name:
            log.warning("转换进度里没有源文件：%r", job)
            return
        state = self._modes[mode]
        state.state[source] = "running"
        if mode == self._mode:
            self._render_list()

    def _on_one(self, result: dict) -> None:
        if self._closed:
            return
        worker = self.sender()
        mode = getattr(worker, "mode", self._mode)
        raw = result.get("source") if isinstance(result, dict) else None
        if not raw:
            # 槽对 dict 的字段没有强制约束，少一个键就 TypeError 冒进事件循环，
            # 那一行会永远停在「等待」。
            log.warning("转换结果里没有 source：%r", result)
            return
        source = Path(raw)
        st = str(result.get("state") or "failed")
        state = self._modes[mode]
        state.state[source] = st
        error = str(result.get("error") or "")
        if error:
            state.note[source] = error
        if st in ("done", "failed"):
            self._pending.setdefault(mode, []).append(dict(result))
        if mode == self._mode:
            done = sum(1 for value in state.state.values() if value in _FINISHED)
            self.subtitle.setText("%d / %d" % (min(done, len(state.files)),
                                               len(state.files)))
            self._render_list()

    def _on_failed(self, message: str) -> None:
        """线程整体炸了：别让剩下的文件永远停在「等待」。"""
        if self._closed:
            return
        worker = self.sender()
        mode = getattr(worker, "mode", self._mode)
        state = self._modes[mode]
        for path in state.files:
            if state.state.get(path) not in _FINISHED:
                state.state[path] = "failed"
                state.note.setdefault(path, message)
        if mode == self._mode:
            self.subtitle.setText("")
            self._render_list()
            self._refresh_header()
        # 模态框会起一个嵌套事件循环，把排在前面的 `finished` 拉到这层栈里
        # 执行（那时 worker 会在本函数还没返回时被清掉）。推迟一拍再弹。
        QTimer.singleShot(0, lambda: self._warn(message))

    def _warn(self, message: str) -> None:
        if self._closed:
            return
        box = QMessageBox(QMessageBox.Icon.Warning, "转换没能进行",
                          message, parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.exec()

    def _on_finished(self) -> None:
        if self._closed:
            return
        worker = self.sender()
        mode = str(getattr(worker, "mode", "") or "")
        if worker is None or self._workers.get(mode) is not worker:
            # 上一轮迟到的 finished。绝不能就此 deleteLater，那可能是正在
            # 跑的新线程（QThread 在运行中被析构会直接 abort）。
            return
        self._workers.pop(mode, None)
        self._cancels.pop(mode, None)
        worker.deleteLater()
        self._commit_history(worker)
        self._refresh_header()
        if mode == self._mode:
            state = self._modes[mode]
            failed = sum(1 for value in state.state.values() if value == "failed")
            if state.files:
                self.subtitle.setText("完成 %d / %d%s" % (
                    sum(1 for v in state.state.values() if v == "done"),
                    len(state.files), ("，失败 %d" % failed) if failed else ""))
        # 转完就走：成功的文件移出队列（产物在历史里，点记录能到目录）；
        # 失败/取消的留在列表里带着原因，用户决定重试还是移除。
        state = self._modes[mode]
        done = [p for p in state.files if state.state.get(p) == "done"]
        if done:
            for path in done:
                state.files.remove(path)
                state.state.pop(path, None)
                state.note.pop(path, None)
            if mode == self._mode:
                self._render_list()
                self._render_preview_now()
                self._update_example()
                self.subtitle.setText(
                    "完成 %d%s" % (len(done), ("，失败 %d 待处理" % failed)
                                   if failed else ""))

    def _commit_history(self, worker) -> None:
        """批量结束：这一轮的结果逐条落历史，共用同一个 batch_id。"""
        mode = str(getattr(worker, "mode", "") or self._mode)
        results = self._pending.pop(mode, [])
        if not results:
            return
        batch_id = str(getattr(worker, "batch_id", "") or uuid.uuid4().hex[:12])
        target = str(getattr(worker, "target", "") or "")
        engine_label = str(getattr(worker, "engine_label", "") or "")
        for result in results:
            st = str(result.get("state") or "")
            # 只记完成/失败；「已取消」不算一次转换，不该占一条历史。
            if st not in ("done", "failed"):
                continue
            # source 在 runner 的结果里是 Path：history._clean 只认字符串，
            # 这里必须先转，否则每条记录都会被静默丢掉（历史永远为 0）。
            self._history = convert_service.history.add(
                str(result.get("source") or ""), target,
                outputs=result.get("outputs") or (), state=st,
                error=str(result.get("error") or ""), engine=engine_label,
                batch_id=batch_id, mode=MODE_NAMES.get(mode, mode))
        self._render_history()

    # ------------------------------------------------------------ 历史
    def _toggle_history(self, expanded: bool) -> None:
        self._history_open = expanded
        self._render_history()

    def _render_history(self) -> None:
        _drop_layout(self._history_box)
        total = len(self._history)
        self._history_toggle.setText(
            ("▾ " if self._history_open else "▸ ") + "历史记录"
            + ((" · %d 条" % total) if total else ""))
        self._history_hint.setVisible(bool(total))
        self._export_btn.setEnabled(bool(total))
        self._history_clear.setEnabled(bool(total)
                                       and not any(self._workers.values()))
        if not self._history:
            if self._history_open:
                self._history_box.addWidget(EmptyState("还没有转换记录", ""))
            return
        # 收起时行仍会构建（测试与状态刷新都走同一条路），只是不显示；
        # 展开状态一行不落，避免「折叠了却还占位」的错位。
        for key, records in _group_history(self._history):
            header = _BatchHeader(key, records)
            header.undo_requested.connect(
                lambda k, pg=self: pg._undo_batch(k))
            header.setVisible(self._history_open)
            self._history_box.addWidget(header)
            for record in records:
                row = _HistoryRow(record)
                row.removed.connect(
                    lambda entry_id, pg=self: pg._remove_history(entry_id))
                row.clicked.connect(lambda r=record: self._open_record(r))
                row.setVisible(self._history_open)
                self._history_box.addWidget(row)

    def _remove_history(self, entry_id: str) -> None:
        self._history = convert_service.history.remove(entry_id)
        self._render_history()

    def _clear_history(self) -> None:
        if not self._history:
            return
        box = QMessageBox(
            QMessageBox.Icon.Question, "清空历史记录",
            "删除全部 %d 条转换记录？\n\n只删除记录，已经转换好的文件会保留在输出目录里。"
            % len(self._history), parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        yes = box.addButton("清空", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not yes:
            return
        self._history = convert_service.history.clear()
        self._render_history()

    def _undo_batch(self, batch_key: str) -> None:
        """撤销一批：确认 → 删输出文件 → 删记录 → 刷新。

        记录删了就找不回，输出文件删了也是；所以确认框要把数量和目录说清。
        """
        records = [item for item in self._history
                   if _group_key(item) == batch_key]
        if not records:
            return
        outputs: list[str] = []
        for record in records:
            outputs.extend(record.get("outputs") or [])
        dirs: list[str] = []
        for item in outputs:
            folder = str(Path(item).parent)
            if folder not in dirs:
                dirs.append(folder)
        shown = "\n".join(dirs[:3])
        if len(dirs) > 3:
            shown += "\n…等 %d 个目录" % len(dirs)
        box = QMessageBox(
            QMessageBox.Icon.Question, translate("撤销这一批"),
            "删除这一批的 %d 个输出文件，并移除 %d 条记录？\n\n目录：\n%s\n\n源文件不受影响。"
            % (len(outputs), len(records), shown or "（这批没有记录输出文件）"),
            parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        yes = box.addButton(translate("撤销"), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(translate("取消"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not yes:
            return
        deleted = missing = failed = 0
        for item in outputs:
            path = Path(item)
            try:
                # 输出文件已经不在了算「已删」：用户手动清理过目录不是错误。
                if not path.exists():
                    missing += 1
                    continue
                path.unlink()
                deleted += 1
            except OSError as exc:
                failed += 1
                log.warning("撤销批次时删不掉 %s：%s", item, exc)
        if batch_key.startswith("id:"):
            convert_service.history.remove(batch_key[3:])
        else:
            convert_service.history.remove_batch(batch_key)
        self._history = convert_service.history.load()
        self._render_history()
        bits = ["已撤销"]
        if deleted:
            bits.append("删除 %d 个文件" % deleted)
        if missing:
            bits.append("%d 个本就不存在" % missing)
        if failed:
            bits.append("%d 个删除失败" % failed)
        if len(bits) == 1:
            bits.append("这批没有输出文件")
        self._set_status("，".join(bits), warn=bool(failed))

    def _export_csv(self) -> None:
        if not self._history:
            return
        path, _selected = QFileDialog.getSaveFileName(
            self, "导出历史 CSV", "转换历史.csv", "CSV (*.csv)")
        if not path:
            return
        rows = convert_service.history.export_rows(self._history)
        try:
            # UTF-8-SIG：让 Excel 直接双击打开不乱码。
            with open(path, "w", encoding="utf-8-sig", newline="") as handle:
                csv.writer(handle).writerows(rows)
        except OSError as exc:
            self._warn_plain(translate("导出失败"), str(exc))
            return
        self._set_status("已导出 %d 条记录到 %s" % (len(self._history),
                                                    _short(Path(path), 40)))

    def _open_record(self, record: dict) -> None:
        """点历史行：打开输出目录；输出被移走时退回源文件所在目录。"""
        candidates = [Path(item).parent for item in record.get("outputs") or []]
        candidates.append(Path(str(record.get("source") or "")).parent)
        for folder in candidates:
            try:
                if folder.is_dir():
                    QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
                    return
            except OSError:
                continue
        self._warn_plain("找不到输出位置", "这条记录里的目录已经不在了。")

    # ------------------------------------------------------------ 退出
    def shutdown(self) -> None:
        """退出前给每个模式的线程一个收尾机会；收不住就交出去。"""
        self._closed = True
        for cancel in self._cancels.values():
            cancel.set()
        for mode, worker in list(self._workers.items()):
            # 先断开信号：退出流程里控件树正在析构，工作线程这时候 emit 是
            # 「另一线程 emit + 接收方析构」的并发，属于未定义行为。
            for signal in (worker.one_started, worker.one_done,
                           worker.failed, worker.finished):
                try:
                    signal.disconnect()
                except (RuntimeError, TypeError):
                    pass
            # 取消路径最坏是 0.25s 轮询 + 一次 3s 收尾，再留一次余量；
            # 项目里其它后台线程用的是 8s，这里对齐，别比它们更早放弃。
            if worker.isRunning() and not worker.wait(8000):
                log.warning("退出时 %s 的转换线程还没停下，已转入后台回收", mode)
                worker.setParent(None)
                _ORPHANS.append(worker)
                self._workers.pop(mode, None)
                continue
            self._workers.pop(mode, None)
            worker.deleteLater()
